"""Streamlit UI for TOEIC Reading placement testing and band-personalized study plans (0-495)."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any, Callable

import streamlit as st
from backend.app.services.toeic_scoring import reading_cefr_band
from frontend.auth_ui import get_active_token
from frontend.quiz_api_client import QuizAPIClient, QuizAPIError
from frontend.quiz_ui import (
    ACTIVE_QUIZ_KEY,
    DETAIL_KEY,
    RESULT_KEY,
    _render_active_quiz,
    _render_result,
)
from frontend.study_plan_api_client import (
    StudyPlanAPIClient,
    StudyPlanAPIError,
)


STATUS_LABELS = {
    "active": "Đang hoạt động",
    "paused": "Đã tạm dừng",
    "completed": "Đã hoàn thành",
    "cancelled": "Đã hủy",
}

TASK_TYPE_LABELS = {
    "practice": "Luyện tập",
    "review": "Ôn tập",
    "quiz": "Kiểm tra",
}

TASK_STATUS_LABELS = {
    "pending": "Chưa hoàn thành",
    "completed": "Đã hoàn thành",
    "skipped": "Đã bỏ qua",
}

_LOCAL_BRACKETS: tuple[tuple[int, int, float], ...] = (
    (0, 200, 10.0),
    (200, 300, 15.0),
    (300, 380, 22.0),
    (380, 440, 32.0),
    (440, 495, 48.0),
)


def _format_date(value: str) -> str:
    """Format an ISO date for display."""
    try:
        return date.fromisoformat(value).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return value


def _format_reading_target(score: int) -> str:
    """Format Reading target score (0-495), keeping legacy (>495) plans readable."""
    if score > 495:
        return f"{score} (thang cũ)"
    return f"{score}/495"


def _local_recommend_fallback(
    *,
    current_score: int,
    target_score: int,
    start_date: date,
    end_date: date,
    user_daily_minutes: int | None = None,
) -> dict[str, Any]:
    """Pure-Python fallback recommendation used if API client omits recommend_study_plan."""
    total_days = max(1, (end_date - start_date).days + 1)
    low = max(0, min(495, current_score))
    high = max(0, min(495, target_score))
    if high <= low:
        total_minutes = float(max(total_days * 25, 300))
    else:
        total_minutes = 0.0
        for b0, b1, cost in _LOCAL_BRACKETS:
            s = max(low, b0)
            e = min(high, b1)
            if e > s:
                total_minutes += (e - s) * cost
        total_minutes = max(total_minutes, float(total_days * 20))

    raw_daily = total_minutes / total_days
    recommended_daily = max(20, min(240, int(round(raw_daily / 5.0) * 5)))

    if target_score <= 275:
        threshold, quiz_days, focus = 70, 7, {"part5": 65, "part6": 20, "part7": 15}
        tier_label = "Nền tảng (≤ 275/495)"
    elif target_score <= 380:
        threshold, quiz_days, focus = 80, 7, {"part5": 40, "part6": 25, "part7": 35}
        tier_label = "Trung cấp (280–380/495)"
    elif target_score <= 450:
        threshold, quiz_days, focus = 85, 5, {"part5": 25, "part6": 25, "part7": 50}
        tier_label = "Khá – Giỏi (385–450/495)"
    else:
        threshold, quiz_days, focus = 90, 4, {"part5": 20, "part6": 20, "part7": 60}
        tier_label = "Tối đa – C1 (455–495/495)"

    if raw_daily > 180:
        feas, feas_label = "very_ambitious", "Rất gấp – Cường độ cực cao"
        suggested_days = int(math.ceil(total_minutes / 120.0))
        advice = (
            f"Để tăng từ {current_score} lên {target_score}/495 trong {total_days} ngày "
            f"cần trung bình ~{int(round(raw_daily))} phút/ngày. "
            f"Gợi ý kéo dài lên ~{suggested_days} ngày."
        )
    elif raw_daily > 110:
        feas, feas_label = "intensive", "Cường độ cao"
        advice = f"Đề xuất {recommended_daily} phút/ngày trong {total_days} ngày để đạt {target_score}/495."
    elif raw_daily > 55:
        feas, feas_label = "balanced", "Hợp lý & Cân bằng"
        advice = f"Đề xuất {recommended_daily} phút/ngày trong {total_days} ngày; bạn có thể tùy chỉnh theo lịch cá nhân."
    else:
        feas, feas_label = "comfortable", "Nhẹ nhàng & Dễ duy trì"
        advice = f"Mức đề xuất {recommended_daily} phút/ngày khá thoải mái trong {total_days} ngày."

    if user_daily_minutes and user_daily_minutes < recommended_daily * 0.7:
        advice += (
            f" Lưu ý: Mức bạn chọn ({user_daily_minutes} phút/ngày) thấp hơn đáng kể so với "
            f"đề xuất ({recommended_daily} phút/ngày)."
        )

    _, cur_band = reading_cefr_band(max(5, current_score))
    _, tgt_band = reading_cefr_band(max(5, target_score))
    return {
        "current_score": current_score,
        "current_band_label": cur_band,
        "target_score": target_score,
        "target_band_label": tgt_band,
        "score_gap": max(0, target_score - current_score),
        "total_days": total_days,
        "estimated_total_hours": round(total_minutes / 60.0, 1),
        "recommended_daily_minutes": recommended_daily,
        "feasibility": feas,
        "feasibility_label_vi": feas_label,
        "advice_vi": advice,
        "target_tier_label_vi": tier_label,
        "completion_threshold_percent": threshold,
        "quiz_frequency_days": quiz_days,
        "focus_parts": focus,
        "phase_breakdown": [],
    }


def _start_placement_test(
    client: StudyPlanAPIClient,
    api_base_url: str,
    token: str,
) -> None:
    """Start a Full 100-question TOEIC Reading placement test and open it."""
    active_quiz = st.session_state.get(ACTIVE_QUIZ_KEY)
    if (
        isinstance(active_quiz, dict)
        and active_quiz.get("status") == "in_progress"
    ):
        st.warning(
            "Bạn đang có một bài làm chưa nộp. Hãy hoàn thành hoặc tạm rời bài đó "
            "trong mục 'Luyện thi TOEIC' trước khi bắt đầu bài thi đầu vào mới."
        )
        return

    try:
        if hasattr(client, "start_placement_test"):
            session_data = client.start_placement_test()
        else:
            with QuizAPIClient(
                base_url=api_base_url,
                access_token=token,
            ) as quiz_client:
                session_data = quiz_client.create_full_reading_test()
    except (StudyPlanAPIError, QuizAPIError, ValueError) as error:
        st.error(str(error))
        return

    st.session_state[ACTIVE_QUIZ_KEY] = session_data
    st.session_state[RESULT_KEY] = None
    st.session_state[DETAIL_KEY] = None
    st.session_state["toeic_active_nav"] = "quiz"
    st.rerun()


def _render_placement_section(
    client: StudyPlanAPIClient,
    api_base_url: str,
    token: str,
) -> dict[str, Any] | None:
    """Display the 100-question Reading placement test status and entry button."""
    if not hasattr(client, "get_placement_summary"):
        return None

    try:
        summary = client.get_placement_summary()
    except (StudyPlanAPIError, ValueError):
        return None

    with st.container(border=True):
        st.markdown("#### Kiểm tra trình độ đầu vào (Full Reading 100 câu · 75 phút)")

        if summary.get("has_placement_test") and summary.get("latest_assessment"):
            assessment = summary["latest_assessment"]
            c1, c2, c3, c4 = st.columns(4)
            c1.metric(
                "Điểm Reading đầu vào",
                f"{assessment['estimated_reading_score']}/495",
                help=f"Khoảng tin cậy: {assessment['score_min']}–{assessment['score_max']}/495",
            )
            c2.metric("Band đầu vào", assessment["band_label"])
            c3.metric(
                "Số câu đúng",
                f"{assessment['correct_count']}/{assessment['total_questions']}",
            )
            c4.metric("Độ chính xác", f"{assessment['accuracy_percent']:.1f}%")

            parts = assessment.get("part_breakdown") or {}
            if parts:
                p_cols = st.columns(len(parts))
                for col, p_key in zip(p_cols, sorted(parts.keys())):
                    p_info = parts[p_key]
                    col.caption(
                        f"**Part {p_info['part']}:** {p_info['correct']}/{p_info['total']} "
                        f"({p_info['accuracy_percent']}%)"
                    )

            weak_skills = assessment.get("weak_skills") or []
            if weak_skills:
                weak_names = ", ".join(
                    f"{s['name']} ({s['accuracy_percent']}%)"
                    for s in weak_skills[:4]
                )
                st.caption(f"Kỹ năng cần vá đầu tiên từ bài thi đầu vào: {weak_names}")

            if st.button(
                "Thi lại bài đầu vào Full Reading (100 câu)",
                key="toeic_retake_placement_test",
            ):
                _start_placement_test(client, api_base_url, token)
        else:
            src = summary.get("baseline_source")
            base_score = summary.get("baseline_reading_score", 150)
            if src == "quiz_history":
                st.info(
                    f"Bạn chưa làm bài thi đầu vào Full 100 câu Reading. Hệ thống đang tạm ước lượng "
                    f"trình độ hiện tại khoảng **{base_score}/495** từ lịch sử làm bài. "
                    "Làm bài thi đầu vào 100 câu (30 Part 5 + 16 Part 6 + 54 Part 7) sẽ chẩn đoán "
                    "chính xác từng Part để xây dựng lộ trình sát nhất."
                )
            else:
                st.info(
                    "Làm bài thi đầu vào **Full Reading 100 câu (75 phút)** để đo chính xác band điểm "
                    "hiện tại (5–495) và phát hiện lỗ hổng từng Part 5–6–7 trước khi tạo lộ trình học."
                )

            if st.button(
                "Bắt đầu thi đầu vào Full Reading (100 câu · 75 phút)",
                key="toeic_start_placement_test",
                type="primary",
            ):
                _start_placement_test(client, api_base_url, token)

    return summary


def _start_task_quiz(
    api_base_url: str,
    token: str,
    plan_id: int,
    task_id: int,
) -> None:
    """Create a quiz session linked to a Study Plan Task."""

    active_quiz = st.session_state.get(ACTIVE_QUIZ_KEY)

    if (
        isinstance(active_quiz, dict)
        and active_quiz.get("status") == "in_progress"
    ):
        st.warning(
            "Bạn đang có một bài luyện chưa nộp. "
            "Hãy hoàn thành bài đó trước khi bắt đầu bài mới."
        )
        return

    try:
        with QuizAPIClient(
            base_url=api_base_url,
            access_token=token,
        ) as client:
            session_data = client.create_session_for_study_plan_task(
                plan_id,
                task_id,
            )

    except (QuizAPIError, ValueError) as error:
        st.error(str(error))
        return

    st.session_state[ACTIVE_QUIZ_KEY] = session_data
    st.session_state[RESULT_KEY] = None
    st.session_state[DETAIL_KEY] = None

    st.rerun()


def _render_create_form(
    client: StudyPlanAPIClient,
    placement_summary: dict[str, Any] | None = None,
) -> None:
    """Render band-aware study plan creator with dynamic daily-minutes suggestion."""

    st.subheader("Tạo kế hoạch học tập")

    baseline_default = 150
    baseline_help = (
        "Thang điểm TOEIC Reading từ 5 đến 495. "
        "Nên làm bài thi đầu vào 100 câu ở trên để lấy mức điểm chính xác nhất."
    )
    if placement_summary:
        baseline_default = max(
            5,
            min(495, int(placement_summary.get("baseline_reading_score", 150))),
        )
        if placement_summary.get("has_placement_test"):
            baseline_help = (
                f"Tự động điền từ bài thi đầu vào 100 câu gần nhất ({baseline_default}/495). "
                "Bạn vẫn có thể điều chỉnh nếu muốn thử kịch bản khác."
            )

    title = st.text_input(
        "Tên kế hoạch",
        value="Kế hoạch luyện thi TOEIC Reading",
        max_chars=200,
        key="toeic_plan_title",
    )

    col1, col2 = st.columns(2)
    with col1:
        current_score = st.number_input(
            "Điểm Reading hiện tại / đầu vào (5–495)",
            min_value=5,
            max_value=495,
            value=baseline_default,
            step=5,
            key="toeic_plan_current_score",
            help=baseline_help,
        )
        start_date = st.date_input(
            "Ngày bắt đầu",
            value=date.today(),
            key="toeic_plan_start_date",
        )

    with col2:
        target_score = st.number_input(
            "Điểm TOEIC Reading mục tiêu (5–495)",
            min_value=5,
            max_value=495,
            value=350,
            step=5,
            key="toeic_plan_target_score",
            help="Hệ thống hiện tập trung luyện thi TOEIC Reading (tối đa 495 điểm).",
        )
        end_date = st.date_input(
            "Ngày kết thúc",
            value=date.today() + timedelta(days=30),
            min_value=date.today(),
            key="toeic_plan_end_date",
        )

    # Compute dynamic daily minutes & band curriculum preview whenever inputs change
    rec: dict[str, Any] | None = None
    if end_date >= start_date:
        rec_sig = (int(current_score), int(target_score), start_date.isoformat(), end_date.isoformat())
        if hasattr(client, "recommend_study_plan"):
            try:
                rec = client.recommend_study_plan(
                    current_score=int(current_score),
                    target_score=int(target_score),
                    start_date=start_date,
                    end_date=end_date,
                    daily_minutes=(
                        int(st.session_state["toeic_plan_daily_minutes"])
                        if "toeic_plan_daily_minutes" in st.session_state
                        and st.session_state.get("toeic_plan_rec_sig") == rec_sig
                        else None
                    ),
                )
            except (StudyPlanAPIError, ValueError):
                rec = None
        if rec is None:
            rec = _local_recommend_fallback(
                current_score=int(current_score),
                target_score=int(target_score),
                start_date=start_date,
                end_date=end_date,
                user_daily_minutes=(
                    int(st.session_state["toeic_plan_daily_minutes"])
                    if "toeic_plan_daily_minutes" in st.session_state
                    and st.session_state.get("toeic_plan_rec_sig") == rec_sig
                    else None
                ),
            )

        # Auto-sync suggested daily minutes when band or duration changes,
        # while still letting the user override daily_minutes freely afterwards.
        if st.session_state.get("toeic_plan_rec_sig") != rec_sig:
            st.session_state["toeic_plan_rec_sig"] = rec_sig
            st.session_state["toeic_plan_daily_minutes"] = int(
                rec["recommended_daily_minutes"]
            )

        with st.container(border=True):
            st.markdown(
                f"**Đề xuất lộ trình: {current_score}/495 ({rec['current_band_label']}) "
                f"→ {target_score}/495 ({rec['target_band_label']}) · {rec['total_days']} ngày**"
            )
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Đề xuất phút/ngày", f"{rec['recommended_daily_minutes']} phút")
            m2.metric("Tổng giờ ước tính", f"~{rec['estimated_total_hours']} giờ")
            m3.metric("Ngưỡng đạt nhiệm vụ", f"{rec['completion_threshold_percent']}%")
            m4.metric("Độ khả thi", rec["feasibility_label_vi"])

            focus = rec.get("focus_parts") or {}
            if focus:
                st.caption(
                    f"Phân bổ trọng tâm ({rec.get('target_tier_label_vi', '')}): "
                    f"Part 5 ({focus.get('part5', 40)}%) · "
                    f"Part 6 ({focus.get('part6', 25)}%) · "
                    f"Part 7 ({focus.get('part7', 35)}%) · "
                    f"Kiểm tra định kỳ mỗi {rec.get('quiz_frequency_days', 7)} ngày."
                )

            if rec.get("feasibility") == "very_ambitious":
                st.warning(rec["advice_vi"])
            else:
                st.info(rec["advice_vi"])

            phases = rec.get("phase_breakdown") or []
            if phases:
                with st.expander("Xem cấu trúc giai đoạn dự kiến theo band điểm"):
                    for ph in phases:
                        st.markdown(f"- **{ph['phase']}** ({ph['days']} ngày): {ph['focus']}")

    default_daily = (
        int(rec["recommended_daily_minutes"])
        if rec is not None
        else 60
    )
    daily_minutes = st.number_input(
        "Thời gian học mỗi ngày của bạn (phút — có thể tăng/giảm tùy lịch cá nhân)",
        min_value=1,
        max_value=600,
        value=int(st.session_state.get("toeic_plan_daily_minutes", default_daily)),
        step=5,
        key="toeic_plan_daily_minutes",
    )

    if rec is not None and int(daily_minutes) < int(rec["recommended_daily_minutes"]) * 0.7:
        st.caption(
            f"Mức bạn chọn ({int(daily_minutes)} phút/ngày) thấp hơn mức đề xuất "
            f"({rec['recommended_daily_minutes']} phút/ngày). Bạn vẫn có thể tạo kế hoạch "
            "nhưng có thể cân nhắc tăng thêm số ngày học để dễ đạt mục tiêu."
        )

    submitted = st.button(
        "Tạo kế hoạch",
        type="primary",
        width="stretch",
        key="toeic_create_study_plan_submit",
    )

    if not submitted:
        return

    clean_title = title.strip()

    if not clean_title:
        st.error("Vui lòng nhập tên kế hoạch.")
        return

    if end_date < start_date:
        st.error("Ngày kết thúc không được trước ngày bắt đầu.")
        return

    try:
        try:
            plan = client.create_study_plan(
                title=clean_title,
                target_score=int(target_score),
                start_date=start_date,
                end_date=end_date,
                daily_minutes=int(daily_minutes),
                current_score=int(current_score),
            )
        except TypeError:
            # Backward compatibility for minimal mock clients in tests
            plan = client.create_study_plan(
                title=clean_title,
                target_score=int(target_score),
                start_date=start_date,
                end_date=end_date,
                daily_minutes=int(daily_minutes),
            )

    except (StudyPlanAPIError, ValueError) as error:
        st.error(str(error))
        return

    st.success(f'Đã tạo kế hoạch "{plan["title"]}" thành công.')
    st.rerun()


def _render_plan_list(
    plans_data: dict[str, Any],
) -> int | None:
    """Render the student's plans and return the selected plan ID."""

    st.subheader("Danh sách kế hoạch")

    plans = plans_data["items"]

    st.caption(f'Tổng số kế hoạch: {plans_data["total"]}')

    if not plans:
        st.info(
            "Bạn chưa có kế hoạch học tập nào. "
            "Hãy làm bài thi đầu vào hoặc tạo kế hoạch đầu tiên ở trên."
        )
        return None

    rows = [
        {
            "Tên kế hoạch": plan["title"],
            "Mục tiêu Reading": _format_reading_target(plan["target_score"]),
            "Bắt đầu": _format_date(plan["start_date"]),
            "Kết thúc": _format_date(plan["end_date"]),
            "Phút/ngày": plan["daily_minutes"],
            "Trạng thái": STATUS_LABELS[plan["status"]],
        }
        for plan in plans
    ]

    st.dataframe(
        rows,
        width="stretch",
        hide_index=True,
    )

    plan_by_id = {plan["id"]: plan for plan in plans}

    selected_id = st.selectbox(
        "Chọn kế hoạch để xem chi tiết",
        options=list(plan_by_id),
        format_func=lambda plan_id: (
            f'{plan_by_id[plan_id]["title"]} '
            f'({_format_reading_target(plan_by_id[plan_id]["target_score"])} · '
            f'{STATUS_LABELS[plan_by_id[plan_id]["status"]]})'
        ),
        key="toeic_selected_study_plan_id",
    )

    return selected_id


def _render_plan_detail(
    client: StudyPlanAPIClient,
    plan_id: int,
    api_base_url: str,
    token: str,
) -> None:
    """Render plan details, tasks, and lifecycle actions."""

    st.subheader("Chi tiết kế hoạch")

    try:
        plan = client.get_study_plan_detail(plan_id)

    except (StudyPlanAPIError, ValueError) as error:
        st.error(str(error))
        return

    st.markdown(f'### {plan["title"]}')

    col1, col2, col3 = st.columns(3)

    col1.metric(
        "Mục tiêu Reading",
        _format_reading_target(plan["target_score"]),
    )

    col2.metric(
        "Thời gian mỗi ngày",
        f'{plan["daily_minutes"]} phút',
    )

    col3.metric(
        "Trạng thái",
        STATUS_LABELS[plan["status"]],
    )

    col1, col2 = st.columns(2)
    col1.write(f'**Ngày bắt đầu:** {_format_date(plan["start_date"])}')
    col2.write(f'**Ngày kết thúc:** {_format_date(plan["end_date"])}')

    _render_lifecycle_actions(client, plan)

    tasks = plan["tasks"]
    task_ids = {task["id"] for task in tasks}
    active_quiz = st.session_state.get(ACTIVE_QUIZ_KEY)

    if (
        isinstance(active_quiz, dict)
        and active_quiz.get("status") == "in_progress"
        and active_quiz.get("study_plan_task_id") in task_ids
    ):
        st.divider()
        st.markdown("#### Bài luyện của nhiệm vụ")

        _render_active_quiz(
            api_base_url,
            token,
            active_quiz,
        )

    result = st.session_state.get(RESULT_KEY)

    if (
        isinstance(result, dict)
        and result.get("study_plan_task_id") in task_ids
    ):
        result_task = next(
            (
                task
                for task in tasks
                if task["id"] == result["study_plan_task_id"]
            ),
            None,
        )

        if result_task is not None:
            threshold = result_task.get("completion_threshold_percent", 80)
            accuracy = result["accuracy_percent"]
            total_q = result.get("total_questions", 0)
            correct_q = result.get("correct_count", 0)
            meets_threshold = (
                total_q > 0
                and correct_q * 100 >= threshold * total_q
            )

            st.divider()
            st.markdown("#### Kết quả nhiệm vụ")

            if meets_threshold:
                st.success(
                    f"Bạn đạt {accuracy:.2f}%, "
                    f"đã đạt ngưỡng hoàn thành {threshold}%."
                )
            else:
                st.warning(
                    f"Bạn đạt {accuracy:.2f}%, "
                    f"chưa đạt ngưỡng {threshold}%. "
                    "Bạn có thể luyện lại nhiệm vụ này."
                )

            _render_result(result, api_base_url, token)

    st.divider()
    st.markdown("#### Lịch nhiệm vụ học tập")

    if not tasks:
        st.info("Kế hoạch chưa có nhiệm vụ học tập.")
        return

    rows = []

    for task in tasks:
        skill = task["skill"]
        skill_name = (
            skill["name"]
            if skill is not None
            else "Kiểm tra tổng hợp"
        )

        rows.append(
            {
                "Ngày": _format_date(task["scheduled_date"]),
                "Loại nhiệm vụ": TASK_TYPE_LABELS[task["task_type"]],
                "Kỹ năng": skill_name,
                "Thời lượng (phút)": task["estimated_minutes"],
                "Số câu mục tiêu": task["target_question_count"],
                "Ngưỡng đạt (%)": f'{task.get("completion_threshold_percent", 80)}%',
                "Trạng thái": TASK_STATUS_LABELS[task["status"]],
            }
        )

    st.dataframe(
        rows,
        width="stretch",
        hide_index=True,
    )

    completed = sum(task["status"] == "completed" for task in tasks)
    completion = completed / len(tasks) if tasks else 0.0

    st.progress(
        completion,
        text=f"Hoàn thành {completed}/{len(tasks)} nhiệm vụ",
    )
    st.divider()
    st.markdown("#### Thực hiện nhiệm vụ")

    today_iso = date.today().isoformat()
    week_end_iso = (date.today() + timedelta(days=6)).isoformat()
    filter_choices = [
        "Tất cả nhiệm vụ",
        "Hôm nay & Quá hạn",
        "7 ngày tới (Chưa hoàn thành)",
        "Tất cả chưa hoàn thành",
    ]
    default_filter_idx = 2 if len(tasks) > 10 else 0
    selected_task_filter = st.selectbox(
        "Lọc danh sách nhiệm vụ",
        options=filter_choices,
        index=default_filter_idx,
        key=f"toeic_plan_task_filter_{plan_id}",
    )

    if selected_task_filter == "Hôm nay & Quá hạn":
        visible_tasks = [
            t for t in tasks
            if t["status"] == "pending" and t["scheduled_date"] <= today_iso
        ]
    elif selected_task_filter == "7 ngày tới (Chưa hoàn thành)":
        visible_tasks = [
            t for t in tasks
            if t["status"] == "pending" and t["scheduled_date"] <= week_end_iso
        ]
    elif selected_task_filter == "Tất cả chưa hoàn thành":
        visible_tasks = [t for t in tasks if t["status"] == "pending"]
    else:
        visible_tasks = tasks

    if not visible_tasks:
        st.info("Không có nhiệm vụ nào khớp bộ lọc hiện tại.")

    for task in visible_tasks:
        task_id = task["id"]
        task_status = task["status"]
        task_type = TASK_TYPE_LABELS[task["task_type"]]
        threshold = task.get("completion_threshold_percent", 80)

        skill = task["skill"]
        skill_name = (
            skill["name"]
            if skill is not None
            else "Kiểm tra tổng hợp"
        )

        with st.container(border=True):
            st.markdown(
                f"**{_format_date(task['scheduled_date'])} "
                f"· {task_type}**"
            )

            st.write(f"Kỹ năng: {skill_name}")

            st.caption(
                f"{task['target_question_count']} câu hỏi · "
                f"{task['estimated_minutes']} phút · "
                f"Ngưỡng hoàn thành: {threshold}%"
            )

            if task_status == "completed":
                st.success("Nhiệm vụ đã hoàn thành.")

            elif task_status == "skipped":
                st.info("Nhiệm vụ đã được bỏ qua.")

            elif plan["status"] != "active":
                st.caption("Cần tiếp tục kế hoạch để thực hiện nhiệm vụ.")

            elif (
                isinstance(active_quiz, dict)
                and active_quiz.get("status") == "in_progress"
            ):
                st.caption(
                    "Bạn đang có một bài luyện chưa nộp. "
                    "Hãy hoàn thành bài đó trước."
                )

            else:
                has_skip = hasattr(client, "skip_study_plan_task")
                if has_skip:
                    c_start, c_skip = st.columns([3, 1])
                else:
                    c_start, c_skip = st.container(), None

                with c_start:
                    if st.button(
                        "Bắt đầu luyện tập",
                        key=f"toeic_start_task_quiz_{plan_id}_{task_id}",
                        type="primary",
                        width="stretch",
                    ):
                        _start_task_quiz(
                            api_base_url=api_base_url,
                            token=token,
                            plan_id=plan_id,
                            task_id=task_id,
                        )

                if c_skip is not None:
                    with c_skip:
                        if st.button(
                            "Bỏ qua",
                            key=f"toeic_skip_task_{plan_id}_{task_id}",
                            width="stretch",
                        ):
                            try:
                                client.skip_study_plan_task(plan_id, task_id)
                            except (StudyPlanAPIError, ValueError) as error:
                                st.error(str(error))
                            else:
                                st.info("Đã bỏ qua nhiệm vụ này.")
                                st.rerun()


def _run_lifecycle_action(
    action: Callable[[int], dict[str, Any]],
    plan_id: int,
    success_message: str,
) -> None:
    """Execute one lifecycle action and refresh the UI."""

    try:
        action(plan_id)

    except (StudyPlanAPIError, ValueError) as error:
        st.error(str(error))
        return

    st.success(success_message)
    st.rerun()


def _render_lifecycle_actions(
    client: StudyPlanAPIClient,
    plan: dict[str, Any],
) -> None:
    """Display lifecycle actions allowed by the current plan status."""

    plan_id = plan["id"]
    status = plan["status"]

    st.markdown("#### Quản lý trạng thái")

    if status == "active":
        col1, col2, col3 = st.columns(3)

        if col1.button(
            "Tạm dừng kế hoạch",
            key=f"toeic_pause_plan_{plan_id}",
            width="stretch",
        ):
            _run_lifecycle_action(
                client.pause_study_plan,
                plan_id,
                "Đã tạm dừng kế hoạch học tập.",
            )

        if col2.button(
            "Cập nhật lộ trình thích ứng",
            key=f"toeic_adapt_plan_{plan_id}",
            width="stretch",
        ):
            try:
                adapt_result = client.adapt_study_plan(plan_id)
            except (StudyPlanAPIError, ValueError) as error:
                st.error(str(error))
            else:
                updated_count = adapt_result["updated_task_count"]
                if updated_count > 0:
                    st.success(
                        f"Đã tối ưu lại {updated_count} nhiệm vụ sắp tới "
                        "theo các kỹ năng yếu của bạn."
                    )
                else:
                    st.info(
                        "Lộ trình hiện tại đã phù hợp hoặc chưa đủ dữ liệu "
                        "lỗi sai để điều chỉnh thêm."
                    )
                st.rerun()

        if col3.button(
            "Hoàn thành kế hoạch",
            key=f"toeic_complete_plan_{plan_id}",
            width="stretch",
        ):
            st.session_state[f"toeic_confirm_complete_{plan_id}"] = True

        if st.session_state.get(
            f"toeic_confirm_complete_{plan_id}",
            False,
        ):
            st.warning(
                "Bạn có chắc chắn muốn đánh dấu kế hoạch này "
                "là đã hoàn thành?"
            )

            confirm_col, cancel_col = st.columns(2)

            if confirm_col.button(
                "Xác nhận hoàn thành",
                key=f"toeic_confirm_complete_button_{plan_id}",
                width="stretch",
            ):
                st.session_state[f"toeic_confirm_complete_{plan_id}"] = False
                _run_lifecycle_action(
                    client.complete_study_plan,
                    plan_id,
                    "Đã hoàn thành kế hoạch học tập.",
                )

            if cancel_col.button(
                "Hủy",
                key=f"toeic_cancel_complete_{plan_id}",
                width="stretch",
            ):
                st.session_state[f"toeic_confirm_complete_{plan_id}"] = False
                st.rerun()

        if hasattr(client, "cancel_study_plan"):
            if st.button(
                "Hủy kế hoạch này",
                key=f"toeic_cancel_plan_btn_{plan_id}",
            ):
                st.session_state[f"toeic_confirm_cancel_plan_{plan_id}"] = True

            if st.session_state.get(f"toeic_confirm_cancel_plan_{plan_id}", False):
                st.warning(
                    "Bạn có chắc chắn muốn hủy kế hoạch này? "
                    "Sau khi hủy, bạn có thể tạo kế hoạch mới ngay lập tức."
                )
                cc1, cc2 = st.columns(2)
                if cc1.button(
                    "Xác nhận hủy kế hoạch",
                    key=f"toeic_confirm_cancel_plan_yes_{plan_id}",
                    type="primary",
                    width="stretch",
                ):
                    st.session_state[f"toeic_confirm_cancel_plan_{plan_id}"] = False
                    _run_lifecycle_action(
                        client.cancel_study_plan,
                        plan_id,
                        "Đã hủy kế hoạch học tập.",
                    )
                if cc2.button(
                    "Giữ lại kế hoạch",
                    key=f"toeic_confirm_cancel_plan_no_{plan_id}",
                    width="stretch",
                ):
                    st.session_state[f"toeic_confirm_cancel_plan_{plan_id}"] = False
                    st.rerun()

    elif status == "paused":
        if st.button(
            "Tiếp tục kế hoạch",
            key=f"toeic_resume_plan_{plan_id}",
            width="stretch",
        ):
            _run_lifecycle_action(
                client.resume_study_plan,
                plan_id,
                "Đã tiếp tục kế hoạch học tập.",
            )

    elif status == "completed":
        st.success("Kế hoạch này đã hoàn thành.")

    elif status == "cancelled":
        st.info("Kế hoạch này đã bị hủy.")


def render_study_plan_interface(
    api_base_url: str,
) -> None:
    """Render the authenticated student's study planner."""

    st.header("Lộ trình học tập")

    token = get_active_token(st.session_state)

    if not token:
        st.info("Vui lòng đăng nhập để quản lý kế hoạch học tập.")
        return

    st.caption(
        "Đánh giá trình độ đầu vào (Full 100 câu Reading) và xây dựng lộ trình "
        "cá nhân hóa theo band điểm mục tiêu (tối đa 495 điểm Reading)."
    )

    try:
        with StudyPlanAPIClient(
            base_url=api_base_url,
            access_token=token,
        ) as client:

            placement_summary = _render_placement_section(
                client,
                api_base_url,
                token,
            )

            _render_create_form(
                client,
                placement_summary=placement_summary,
            )

            st.divider()

            plans_data = client.get_study_plans(
                limit=20,
                offset=0,
            )

            selected_plan_id = _render_plan_list(plans_data)

            if selected_plan_id is not None:
                st.divider()

                _render_plan_detail(
                    client,
                    selected_plan_id,
                    api_base_url,
                    token,
                )

    except (StudyPlanAPIError, ValueError) as error:
        st.error(str(error))
