"""Proactive Daily Check-in service for the TOEIC AI Tutor Agent."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    QuizSession,
    Skill,
    StudyPlan,
    StudyPlanTask,
)
from backend.app.services.adaptive_planner_service import get_weak_skill_ids
from backend.app.services.mistake_service import get_mistake_summary
from backend.app.services.vocab_service import get_vocab_summary


def build_proactive_checkin(
    db: Session,
    *,
    user_id: int,
    today: date | None = None,
) -> dict[str, Any]:
    """Proactively inspect the student's progress and propose concrete study actions.

    Checks:
    1. Inactivity gap since last submitted quiz session.
    2. Vocabulary SRS cards due today.
    3. Unresolved mistakes awaiting Mistake Drill.
    4. Active Study Plan tasks due today or overdue.
    5. Top weak skills from first-attempt error rates.
    """
    ref_date = today if today is not None else date.today()
    now_utc = datetime.now(timezone.utc)

    # 1. Last submitted quiz session -> days_inactive
    last_finished = db.scalar(
        select(func.max(QuizSession.finished_at)).where(
            QuizSession.user_id == user_id,
            QuizSession.status == "submitted",
        )
    )
    days_inactive: int | None = None
    if isinstance(last_finished, datetime):
        last_dt = (
            last_finished.replace(tzinfo=timezone.utc)
            if last_finished.tzinfo is None
            else last_finished.astimezone(timezone.utc)
        )
        days_inactive = max(0, (now_utc - last_dt).days)

    # 2. Vocabulary SRS due count
    vocab_summary = get_vocab_summary(db, user_id=user_id)
    vocab_due_count = int(vocab_summary.get("due_count", 0))
    vocab_total_count = int(vocab_summary.get("total_cards", 0))

    # 3. Unresolved mistakes count
    mistake_summary = get_mistake_summary(db, user_id=user_id)
    unresolved_mistakes_count = int(mistake_summary.get("unresolved_count", 0))

    # 4. Active study plan tasks due today or overdue
    active_plan = db.scalar(
        select(StudyPlan).where(
            StudyPlan.user_id == user_id,
            StudyPlan.status == "active",
        )
    )
    active_plan_title: str | None = None
    today_tasks_count = 0
    overdue_tasks_count = 0

    if active_plan is not None:
        active_plan_title = active_plan.title
        pending_tasks = db.scalars(
            select(StudyPlanTask).where(
                StudyPlanTask.study_plan_id == active_plan.id,
                StudyPlanTask.status == "pending",
            )
        ).all()
        for task in pending_tasks:
            if task.scheduled_date < ref_date:
                overdue_tasks_count += 1
            elif task.scheduled_date == ref_date:
                today_tasks_count += 1

    # 5. Top weak skills
    weak_skill_ids = get_weak_skill_ids(db, user_id)[:3]
    top_weak_skills: list[str] = []
    if weak_skill_ids:
        skill_rows = db.scalars(
            select(Skill).where(Skill.id.in_(weak_skill_ids))
        ).all()
        skill_map = {s.id: s.name for s in skill_rows}
        top_weak_skills = [
            skill_map[sid] for sid in weak_skill_ids if sid in skill_map
        ]

    # Build prioritized proactive recommendations
    recommendations: list[dict[str, Any]] = []

    if days_inactive is not None and days_inactive >= 3:
        recommendations.append(
            {
                "code": "inactivity_nudge",
                "priority": "high",
                "title": f"Bạn đã tạm nghỉ luyện đề {days_inactive} ngày",
                "message": (
                    "Hãy làm một bài luyện ngắn 5–10 câu hoặc Mini Test để lấy lại nhịp "
                    "đọc hiểu TOEIC hôm nay."
                ),
                "target_nav": "quiz",
                "suggested_prompt": (
                    f"Tôi đã nghỉ luyện TOEIC {days_inactive} ngày. Hãy kiểm tra tiến độ, "
                    "điểm yếu của tôi và gợi ý 3 câu hỏi khởi động phù hợp."
                ),
            }
        )

    if overdue_tasks_count > 0 or today_tasks_count > 0:
        parts = []
        if overdue_tasks_count > 0:
            parts.append(f"{overdue_tasks_count} nhiệm vụ trễ hạn")
        if today_tasks_count > 0:
            parts.append(f"{today_tasks_count} nhiệm vụ hôm nay")
        recommendations.append(
            {
                "code": "study_plan_tasks",
                "priority": "high" if overdue_tasks_count > 0 else "medium",
                "title": f"Lộ trình '{active_plan_title}': " + " & ".join(parts),
                "message": (
                    "Bạn có thể hoàn thành nhiệm vụ ngay trong mục Lộ trình học hoặc nhờ AI "
                    "tối ưu lại lịch sắp tới theo điểm yếu."
                ),
                "target_nav": "planner",
                "suggested_prompt": (
                    "Hãy xem điểm yếu của tôi và tối ưu lại lộ trình học đang hoạt động "
                    "để tôi ưu tiên đúng kỹ năng cần cải thiện."
                ),
            }
        )

    if vocab_due_count > 0:
        recommendations.append(
            {
                "code": "vocab_srs_due",
                "priority": "high" if vocab_due_count >= 5 else "medium",
                "title": f"{vocab_due_count} thẻ từ vựng SRS đến hạn ôn hôm nay",
                "message": (
                    "Ôn tập đúng chu kỳ SM-2 giúp giữ trí nhớ dài hạn và tăng tốc đọc Part 5–7."
                ),
                "target_nav": "vocab",
                "suggested_prompt": (
                    "Tôi có từ vựng đến hạn ôn hôm nay. Hãy gợi ý cho tôi 3 mẹo ghi nhớ "
                    "từ vựng kinh doanh TOEIC hiệu quả."
                ),
            }
        )

    if unresolved_mistakes_count > 0:
        recommendations.append(
            {
                "code": "unresolved_mistakes",
                "priority": "medium",
                "title": f"{unresolved_mistakes_count} câu lỗi sai chưa khắc phục",
                "message": (
                    "Tạo một phiên Mistake Drill ngắn để luyện lại các câu đã sai cho đến khi "
                    "đạt trạng thái Đã khắc phục."
                ),
                "target_nav": "mistakes",
                "suggested_prompt": (
                    "Hãy phân tích nhóm kỹ năng yếu nhất của tôi và gợi ý cách tránh lỗi sai "
                    "lặp lại trong TOEIC Reading."
                ),
            }
        )

    if top_weak_skills:
        skills_text = ", ".join(top_weak_skills)
        recommendations.append(
            {
                "code": "weak_skills_focus",
                "priority": "low",
                "title": f"Kỹ năng cần ưu tiên: {skills_text}",
                "message": (
                    "Dựa trên kết quả lần làm đầu tiên, đây là các chủ điểm có tỷ lệ sai cao nhất."
                ),
                "target_nav": "tutor",
                "suggested_prompt": (
                    f"Hãy tóm tắt ngắn gọn quy tắc ngữ pháp trọng tâm cho nhóm kỹ năng yếu "
                    f"của tôi ({skills_text}) và gợi ý bài tập luyện thêm."
                ),
            }
        )

    if not recommendations:
        headline = (
            "Tiến độ hôm nay rất ổn định. Bạn có thể bắt đầu một phiên luyện đề Part 5–7 "
            "hoặc đặt câu hỏi bất kỳ cho Gia sư AI."
        )
    else:
        headline = (
            f"Gia sư AI đã tự động rà soát dữ liệu học tập và đề xuất "
            f"{len(recommendations)} ưu tiên cho phiên học hôm nay."
        )

    return {
        "headline": headline,
        "days_inactive": days_inactive,
        "vocab_due_count": vocab_due_count,
        "vocab_total_count": vocab_total_count,
        "unresolved_mistakes_count": unresolved_mistakes_count,
        "active_plan_title": active_plan_title,
        "today_tasks_count": today_tasks_count,
        "overdue_tasks_count": overdue_tasks_count,
        "top_weak_skills": top_weak_skills,
        "recommendations": recommendations,
    }
