"""Business logic for creating band-personalized TOEIC Reading (0-495) study plans."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import (
    Attempt,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
    StudyPlan,
    StudyPlanTask,
    User,
)
from backend.app.services.placement_service import (
    DEFAULT_BASELINE_READING_SCORE,
    get_student_baseline_score,
)
from backend.app.services.toeic_scoring import reading_cefr_band

MAX_READING_SCORE = 495
MAX_TASK_QUESTION_COUNT = 50
MIN_RECOMMENDED_DAILY_MINUTES = 20
MAX_RECOMMENDED_DAILY_MINUTES = 240

# Progressive study-minute cost per TOEIC Reading point gained across score brackets.
# Climbing from 440 -> 495 requires nearly 5x more study time per point than 100 -> 200.
_SCORE_GAIN_MINUTE_BRACKETS: tuple[tuple[int, int, float], ...] = (
    (0, 200, 10.0),
    (200, 300, 15.0),
    (300, 380, 22.0),
    (380, 440, 32.0),
    (440, 495, 48.0),
)

# Skill curriculum tiers mapped to the database TOEIC Reading skill codes
TIER_FOUNDATION_CODES: tuple[str, ...] = (
    "GRAMMAR_WORD_FORM",
    "GRAMMAR_PRONOUNS",
    "GRAMMAR_TENSES",
    "GRAMMAR_SUBJECT_VERB_AGREEMENT",
    "GRAMMAR_PREPOSITIONS",
    "VOCAB_BUSINESS",
    "GRAMMAR_QUANTIFIERS_DETERMINERS",
    "GRAMMAR_PASSIVE_VOICE",
)

TIER_INTERMEDIATE_CODES: tuple[str, ...] = (
    "GRAMMAR_CLAUSES_CONJUNCTIONS",
    "GRAMMAR_GERUNDS",
    "GRAMMAR_INFINITIVES",
    "GRAMMAR_RELATIVE_CLAUSES",
    "GRAMMAR_COMPARISON",
    "READING_TEXT_COMPLETION",
    "READING_DETAIL",
    "READING_MAIN_IDEA",
    "VOCAB_BUSINESS",
)

TIER_UPPER_CODES: tuple[str, ...] = (
    "READING_TEXT_COMPLETION",
    "READING_SENTENCE_INSERTION",
    "READING_DETAIL",
    "READING_MAIN_IDEA",
    "READING_VOCAB_IN_CONTEXT",
    "READING_INFERENCE",
    "READING_CROSS_TEXT",
    "GRAMMAR_PARTICIPLE_CLAUSES",
    "GRAMMAR_PARALLELISM",
    "GRAMMAR_RELATIVE_CLAUSES",
    "VOCAB_BUSINESS",
)

TIER_MASTERY_CODES: tuple[str, ...] = (
    "READING_CROSS_TEXT",
    "READING_INFERENCE",
    "READING_SENTENCE_INSERTION",
    "READING_VOCAB_IN_CONTEXT",
    "READING_TEXT_COMPLETION",
    "GRAMMAR_INVERSION",
    "GRAMMAR_SUBJUNCTIVE",
    "GRAMMAR_PARTICIPLE_CLAUSES",
    "GRAMMAR_PARALLELISM",
    "VOCAB_BUSINESS",
    "GRAMMAR_CLAUSES_CONJUNCTIONS",
)

_PART6_SKILL_CODES: frozenset[str] = frozenset(
    {
        "READING_TEXT_COMPLETION",
        "READING_SENTENCE_INSERTION",
    }
)

_PART7_SKILL_CODES: frozenset[str] = frozenset(
    {
        "READING_DETAIL",
        "READING_MAIN_IDEA",
        "READING_INFERENCE",
        "READING_CROSS_TEXT",
        "READING_VOCAB_IN_CONTEXT",
    }
)


class StudyPlanError(Exception):
    """Base exception for study plan service errors."""


class StudyPlanValidationError(StudyPlanError):
    """Raised when study plan input is invalid."""


class StudyPlanUserNotFoundError(StudyPlanError):
    """Raised when the requested student does not exist."""


class StudyPlanUserNotEligibleError(StudyPlanError):
    """Raised when the account cannot create a study plan."""


class ActiveStudyPlanExistsError(StudyPlanError):
    """Raised when the student already has an active study plan."""


class StudyPlanNotFoundError(StudyPlanError):
    """Raised when the plan does not exist or is not owned by the student."""


class StudyPlanNotActiveError(StudyPlanError):
    """Raised when an operation requires an active study plan."""


class StudyPlanNotPausedError(StudyPlanError):
    """Raised when an operation requires a paused study plan."""


class StudyPlanTaskNotFoundError(StudyPlanError):
    """Raised when a study plan task does not exist or is not owned by the student."""


class StudyPlanTaskNotPendingError(StudyPlanError):
    """Raised when a task operation requires a pending task."""


class StudyPlanCannotCancelError(StudyPlanError):
    """Raised when trying to cancel an already completed or cancelled study plan."""


def resolve_part_for_skill_code(skill_code: str | None) -> int:
    """Resolve the matching TOEIC Reading part (5, 6, or 7) for a skill code."""
    if not skill_code:
        return 5
    code = skill_code.strip().upper()
    if code in _PART6_SKILL_CODES:
        return 6
    if code in _PART7_SKILL_CODES:
        return 7
    return 5


def _band_profile_for_target(target_score: int) -> dict[str, Any]:
    """Return pedagogy parameters differentiated by target TOEIC Reading band (0-495)."""
    if target_score <= 275:
        return {
            "tier": "foundation",
            "label_vi": "Nền tảng (≤ 275/495)",
            "completion_threshold_percent": 70,
            "minutes_per_question": 2.5,
            "quiz_frequency_days": 7,
            "focus_parts": {"part5": 65, "part6": 20, "part7": 15},
            "intensive_three_blocks": False,
        }
    if target_score <= 380:
        return {
            "tier": "intermediate",
            "label_vi": "Trung cấp (280–380/495)",
            "completion_threshold_percent": 80,
            "minutes_per_question": 2.0,
            "quiz_frequency_days": 7,
            "focus_parts": {"part5": 40, "part6": 25, "part7": 35},
            "intensive_three_blocks": False,
        }
    if target_score <= 450:
        return {
            "tier": "upper",
            "label_vi": "Khá – Giỏi (385–450/495)",
            "completion_threshold_percent": 85,
            "minutes_per_question": 1.5,
            "quiz_frequency_days": 5,
            "focus_parts": {"part5": 25, "part6": 25, "part7": 50},
            "intensive_three_blocks": True,
        }
    return {
        "tier": "mastery",
        "label_vi": "Tối đa – C1 (455–495/495)",
        "completion_threshold_percent": 90,
        "minutes_per_question": 1.2,
        "quiz_frequency_days": 4,
        "focus_parts": {"part5": 20, "part6": 20, "part7": 60},
        "intensive_three_blocks": True,
    }


def _estimate_total_study_minutes(
    current_score: int,
    target_score: int,
    total_days: int,
) -> float:
    """Estimate total study minutes required to progress from current_score to target_score."""
    low = max(0, min(MAX_READING_SCORE, int(current_score)))
    high = max(0, min(MAX_READING_SCORE, int(target_score)))

    if high <= low:
        # Maintenance & consistency study load when already at or above target
        return float(max(total_days * 25, 300))

    total_minutes = 0.0
    for bracket_start, bracket_end, mins_per_point in _SCORE_GAIN_MINUTE_BRACKETS:
        overlap_start = max(low, bracket_start)
        overlap_end = min(high, bracket_end)
        if overlap_end > overlap_start:
            total_minutes += (overlap_end - overlap_start) * mins_per_point

    return max(total_minutes, float(total_days * 20))


def _round_to_nearest_5_minutes(value: float) -> int:
    rounded = int(round(value / 5.0) * 5)
    return max(
        MIN_RECOMMENDED_DAILY_MINUTES,
        min(MAX_RECOMMENDED_DAILY_MINUTES, rounded),
    )


def _build_phase_breakdown(
    *,
    current_score: int,
    target_score: int,
    total_days: int,
) -> list[dict[str, Any]]:
    """Build a human-readable 3-phase curriculum description tailored to (current -> target)."""
    p1_days = max(1, round(total_days * 0.30))
    p2_days = max(1, round(total_days * 0.40)) if total_days >= 3 else 0
    p3_days = max(0, total_days - p1_days - p2_days)

    profile = _band_profile_for_target(target_score)
    tier = profile["tier"]

    if tier == "foundation":
        phases = [
            ("Giai đoạn 1: Vá lỗ hổng đầu vào & Ngữ pháp nền tảng", p1_days, "Tập trung Part 5 cơ bản (từ loại, đại từ, thì, giới từ) để nắm chắc điểm nền."),
            ("Giai đoạn 2: Từ vựng công sở & Hoàn thành câu", p2_days, "Mở rộng Vocab Business, câu bị động, lượng từ và làm quen Part 6."),
            ("Giai đoạn 3: Củng cố tốc độ & Tổng kiểm tra", p3_days, "Ôn tập lỗi sai, luyện đọc hiểu cơ bản và bài kiểm tra tổng hợp."),
        ]
    elif tier == "intermediate":
        phases = [
            ("Giai đoạn 1: Vá lỗ hổng đầu vào & Củng cố Part 5", p1_days, "Xử lý các kỹ năng yếu từ bài thi đầu vào cùng mệnh đề, liên từ, V-ing/To-V."),
            ("Giai đoạn 2: Tăng tốc Part 6 & Đọc hiểu ý chính – chi tiết", p2_days, "Phân bổ cân bằng Part 5–6–7 (Text Completion, Detail, Main Idea)."),
            ("Giai đoạn 3: Nâng độ chính xác lên ngưỡng 80%", p3_days, "Luyện đều bài kiểm tra định kỳ và khắc phục toàn bộ lỗi sai lặp lại."),
        ]
    elif tier == "upper":
        if current_score >= 340:
            p1_desc = "Bỏ qua nền tảng sơ cấp; đi thẳng vào lỗ hổng đầu vào và ngữ pháp nâng cao (mệnh đề quan hệ, phân từ)."
        else:
            p1_desc = "Rút gọn lỗ hổng Part 5 đầu vào nhanh chóng và nâng tốc độ xử lý câu ngữ pháp lên 1.5 phút/câu."
        phases = [
            ("Giai đoạn 1: Khắc phục điểm yếu & Nâng tốc độ Part 5–6", p1_days, p1_desc),
            ("Giai đoạn 2: Trọng tâm Part 6–7 (Điền câu, Từ vựng ngữ cảnh, Suy luận)", p2_days, "50% thời lượng dành cho Part 7 và kỹ năng chèn câu Part 6."),
            ("Giai đoạn 3: Luyện đa đoạn văn & Giữ vững ngưỡng 85%", p3_days, "Tăng tần suất bài kiểm tra (5 ngày/lần) và luyện Cross-Text tốc độ cao."),
        ]
    else:
        if current_score >= 380:
            p1_desc = "Đi thẳng vào nhóm kỹ năng yếu đầu vào, bẫy ngữ pháp C1 (Đảo ngữ, Giả định, Song song) và Part 6 nâng cao."
        else:
            p1_desc = "Tăng tốc lấp đầy khoảng trống đầu vào để nhanh chóng bước vào khối luyện đề C1."
        phases = [
            ("Giai đoạn 1: Xử lý triệt để kỹ năng yếu & Bẫy ngữ pháp C1", p1_days, p1_desc),
            ("Giai đoạn 2: Chuyên sâu Part 7 Suy luận – Liên kết đa đoạn (60%)", p2_days, "Tập trung Cross-Text, Inference, Sentence Insertion ở tốc độ thi thật ~1.2 phút/câu."),
            ("Giai đoạn 3: Nước rút đạt độ chính xác ≥ 90%", p3_days, "Kiểm tra áp lực thời gian 4 ngày/lần, tinh chỉnh các câu bẫy điểm tuyệt đối 495."),
        ]

    return [
        {"phase": title, "days": days, "focus": desc}
        for title, days, desc in phases
        if days > 0
    ]


def recommend_study_plan_parameters(
    *,
    current_score: int,
    target_score: int,
    start_date: date,
    end_date: date,
    user_daily_minutes: int | None = None,
) -> dict[str, Any]:
    """Recommend daily study minutes, feasibility, and curriculum focus for (current -> target)."""
    if (
        not isinstance(current_score, int)
        or isinstance(current_score, bool)
        or not 0 <= current_score <= MAX_READING_SCORE
    ):
        raise StudyPlanValidationError(
            f"Current score must be an integer between 0 and {MAX_READING_SCORE}."
        )
    if (
        not isinstance(target_score, int)
        or isinstance(target_score, bool)
        or not 0 <= target_score <= MAX_READING_SCORE
    ):
        raise StudyPlanValidationError(
            f"Target score must be an integer between 0 and {MAX_READING_SCORE}."
        )
    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise StudyPlanValidationError("Start date must be a date.")
    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise StudyPlanValidationError("End date must be a date.")
    if end_date < start_date:
        raise StudyPlanValidationError("End date must not be earlier than start date.")

    total_days = (end_date - start_date).days + 1
    total_minutes = _estimate_total_study_minutes(current_score, target_score, total_days)
    raw_daily = total_minutes / total_days
    recommended_daily = _round_to_nearest_5_minutes(raw_daily)

    profile = _band_profile_for_target(target_score)
    _, current_band_label = reading_cefr_band(max(5, current_score))
    _, target_band_label = reading_cefr_band(max(5, target_score))
    score_gap = max(0, target_score - current_score)

    if raw_daily > 180:
        feasibility = "very_ambitious"
        feasibility_label = "Rất gấp – Cường độ cực cao"
        suggested_days = int(math.ceil(total_minutes / 120.0))
        advice = (
            f"Để tăng từ {current_score} lên {target_score}/495 trong {total_days} ngày "
            f"cần trung bình ~{int(round(raw_daily))} phút/ngày (đề xuất tối thiểu {recommended_daily} phút/ngày). "
            f"Bạn nên cân nhắc kéo dài lộ trình lên khoảng {suggested_days} ngày để học bền vững hơn."
        )
    elif raw_daily > 110:
        feasibility = "intensive"
        feasibility_label = "Cường độ cao"
        advice = (
            f"Mục tiêu {target_score}/495 đòi hỏi kỷ luật cao ({recommended_daily} phút/ngày trong {total_days} ngày). "
            "Hệ thống sẽ chia nhỏ thành các phiên tập trung Part 6–7 và kiểm tra định kỳ dày hơn."
        )
    elif raw_daily > 55:
        feasibility = "balanced"
        feasibility_label = "Hợp lý & Cân bằng"
        advice = (
            f"Mức đề xuất {recommended_daily} phút/ngày trong {total_days} ngày phù hợp để tăng "
            f"từ {current_score} lên {target_score}/495. Bạn vẫn có thể tăng/giảm theo quỹ thời gian cá nhân."
        )
    else:
        feasibility = "comfortable"
        feasibility_label = "Nhẹ nhàng & Dễ duy trì"
        advice = (
            f"Quỹ thời gian {total_days} ngày khá thoải mái ({recommended_daily} phút/ngày). "
            "Bạn có thể giữ nguyên hoặc tăng nhẹ thời lượng nếu muốn về đích sớm hơn."
        )

    if user_daily_minutes is not None and user_daily_minutes > 0:
        if user_daily_minutes < recommended_daily * 0.7:
            advice += (
                f" Lưu ý: Bạn đang chọn {user_daily_minutes} phút/ngày, thấp hơn mức đề xuất "
                f"{recommended_daily} phút/ngày — có thể cần kéo dài thêm số ngày học để đạt {target_score}/495."
            )

    return {
        "current_score": current_score,
        "current_band_label": current_band_label,
        "target_score": target_score,
        "target_band_label": target_band_label,
        "score_gap": score_gap,
        "total_days": total_days,
        "estimated_total_hours": round(total_minutes / 60.0, 1),
        "recommended_daily_minutes": recommended_daily,
        "feasibility": feasibility,
        "feasibility_label_vi": feasibility_label,
        "advice_vi": advice,
        "target_tier": profile["tier"],
        "target_tier_label_vi": profile["label_vi"],
        "completion_threshold_percent": profile["completion_threshold_percent"],
        "quiz_frequency_days": profile["quiz_frequency_days"],
        "focus_parts": profile["focus_parts"],
        "phase_breakdown": _build_phase_breakdown(
            current_score=current_score,
            target_score=target_score,
            total_days=total_days,
        ),
    }


def validate_plan_input(
    *,
    title: str,
    target_score: int,
    start_date: date,
    end_date: date,
    daily_minutes: int,
    current_score: int | None = None,
) -> str:
    """Validate and normalize TOEIC Reading study plan input (0-495)."""

    if not isinstance(title, str):
        raise StudyPlanValidationError("Title must be a string.")

    normalized_title = title.strip()

    if not normalized_title:
        raise StudyPlanValidationError("Title must not be empty.")

    if len(normalized_title) > 200:
        raise StudyPlanValidationError("Title must not exceed 200 characters.")

    if (
        not isinstance(target_score, int)
        or isinstance(target_score, bool)
        or not 0 <= target_score <= MAX_READING_SCORE
    ):
        raise StudyPlanValidationError(
            f"Target score must be an integer between 0 and {MAX_READING_SCORE}."
        )

    if current_score is not None and (
        not isinstance(current_score, int)
        or isinstance(current_score, bool)
        or not 0 <= current_score <= MAX_READING_SCORE
    ):
        raise StudyPlanValidationError(
            f"Current score must be an integer between 0 and {MAX_READING_SCORE}."
        )

    if (
        not isinstance(daily_minutes, int)
        or isinstance(daily_minutes, bool)
        or daily_minutes <= 0
    ):
        raise StudyPlanValidationError("Daily minutes must be a positive integer.")

    if not isinstance(start_date, date) or isinstance(start_date, datetime):
        raise StudyPlanValidationError("Start date must be a date.")

    if not isinstance(end_date, date) or isinstance(end_date, datetime):
        raise StudyPlanValidationError("End date must be a date.")

    if end_date < start_date:
        raise StudyPlanValidationError("End date must not be earlier than start date.")

    return normalized_title


def get_prioritized_skill_ids(
    db: Session,
    student_id: int,
) -> list[int]:
    """Return skill IDs ordered by weakness, then by skill ID.

    Weakness is calculated from first attempts only.
    A skill requires at least two first attempts and at least one error.
    Only the authenticated student's records are considered.
    """

    incorrect_count = func.sum(
        case(
            (Attempt.is_correct.is_(False), 1),
            else_=0,
        )
    )

    attempt_count = func.count(Attempt.id)
    error_rate = incorrect_count * 1.0 / attempt_count

    weak_skill_statement = (
        select(Skill.id.label("skill_id"))
        .select_from(Attempt)
        .join(QuizItem, QuizItem.id == Attempt.quiz_item_id)
        .join(QuizSession, QuizSession.id == QuizItem.quiz_session_id)
        .join(QuestionSkill, QuestionSkill.question_id == QuizItem.question_id)
        .join(Skill, Skill.id == QuestionSkill.skill_id)
        .where(
            Attempt.user_id == student_id,
            QuizSession.user_id == student_id,
            Attempt.attempt_number == 1,
        )
        .group_by(Skill.id)
        .having(
            attempt_count >= 2,
            incorrect_count > 0,
        )
        .order_by(
            error_rate.desc(),
            attempt_count.desc(),
            Skill.name.asc(),
        )
    )

    weak_skill_ids = list(db.scalars(weak_skill_statement).all())

    all_skill_ids = list(
        db.scalars(select(Skill.id).order_by(Skill.id.asc())).all()
    )

    prioritized_ids = list(weak_skill_ids)
    for skill_id in all_skill_ids:
        if skill_id not in prioritized_ids:
            prioritized_ids.append(skill_id)

    return prioritized_ids


def _get_weak_only_skill_ids(db: Session, student_id: int) -> list[int]:
    """Return only skills with verified first-attempt mistakes for the student."""
    incorrect_count = func.sum(case((Attempt.is_correct.is_(False), 1), else_=0))
    attempt_count = func.count(Attempt.id)
    error_rate = incorrect_count * 1.0 / attempt_count

    stmt = (
        select(Skill.id)
        .select_from(Attempt)
        .join(QuizItem, QuizItem.id == Attempt.quiz_item_id)
        .join(QuizSession, QuizSession.id == QuizItem.quiz_session_id)
        .join(QuestionSkill, QuestionSkill.question_id == QuizItem.question_id)
        .join(Skill, Skill.id == QuestionSkill.skill_id)
        .where(
            Attempt.user_id == student_id,
            QuizSession.user_id == student_id,
            Attempt.attempt_number == 1,
        )
        .group_by(Skill.id)
        .having(attempt_count >= 2, incorrect_count > 0)
        .order_by(error_rate.desc(), attempt_count.desc(), Skill.name.asc())
    )
    return list(db.scalars(stmt).all())


def _resolve_tier_skill_ids(
    tier_codes: tuple[str, ...],
    id_by_code: dict[str, int],
) -> list[int]:
    return [id_by_code[code] for code in tier_codes if code in id_by_code]


def _merge_unique_ids(*lists: list[int]) -> list[int]:
    seen: set[int] = set()
    merged: list[int] = []
    for lst in lists:
        for sid in lst:
            if sid not in seen:
                seen.add(sid)
                merged.append(sid)
    return merged


def _build_phase_skill_pools(
    *,
    prioritized_skill_ids: list[int],
    weak_skill_ids: list[int],
    skill_code_by_id: dict[int, str],
    current_score: int,
    target_score: int,
) -> tuple[list[int], list[int], list[int]]:
    """Build distinct skill pools for Phase 1, Phase 2, and Phase 3 based on (current -> target)."""
    if not prioritized_skill_ids:
        return [], [], []

    id_by_code = {code: sid for sid, code in skill_code_by_id.items()}

    f_ids = _resolve_tier_skill_ids(TIER_FOUNDATION_CODES, id_by_code)
    i_ids = _resolve_tier_skill_ids(TIER_INTERMEDIATE_CODES, id_by_code)
    u_ids = _resolve_tier_skill_ids(TIER_UPPER_CODES, id_by_code)
    m_ids = _resolve_tier_skill_ids(TIER_MASTERY_CODES, id_by_code)

    # Fallback gracefully when DB only contains synthetic test skills
    if not (f_ids or i_ids or u_ids or m_ids):
        return (
            list(prioritized_skill_ids),
            list(prioritized_skill_ids),
            list(prioritized_skill_ids),
        )

    profile = _band_profile_for_target(target_score)
    tier = profile["tier"]

    if tier == "foundation":
        phase1 = _merge_unique_ids(weak_skill_ids, f_ids, prioritized_skill_ids)
        phase2 = _merge_unique_ids(f_ids, i_ids[:3], weak_skill_ids, prioritized_skill_ids)
        phase3 = _merge_unique_ids(weak_skill_ids, f_ids, i_ids[:5], prioritized_skill_ids)
    elif tier == "intermediate":
        if current_score < 220:
            phase1 = _merge_unique_ids(weak_skill_ids, f_ids, i_ids)
        else:
            phase1 = _merge_unique_ids(weak_skill_ids, i_ids, f_ids)
        phase2 = _merge_unique_ids(i_ids, weak_skill_ids, u_ids[:3])
        phase3 = _merge_unique_ids(i_ids[3:], weak_skill_ids, u_ids[:4], i_ids)
    elif tier == "upper":
        if current_score >= 340:
            # Skip basic Tier 1 drills when student already enters at upper-intermediate
            phase1 = _merge_unique_ids(weak_skill_ids, u_ids, i_ids[5:])
        else:
            phase1 = _merge_unique_ids(weak_skill_ids, i_ids, u_ids)
        phase2 = _merge_unique_ids(u_ids, weak_skill_ids, m_ids[:4])
        phase3 = _merge_unique_ids(m_ids[:6], u_ids, weak_skill_ids)
    else:
        # Mastery (455-495): heavily weighted toward Part 7 Cross-Text/Inference + C1 traps
        if current_score >= 380:
            phase1 = _merge_unique_ids(weak_skill_ids, m_ids, u_ids)
        else:
            phase1 = _merge_unique_ids(weak_skill_ids, u_ids, m_ids)
        phase2 = _merge_unique_ids(m_ids, u_ids[:5], weak_skill_ids)
        phase3 = _merge_unique_ids(m_ids, weak_skill_ids)

    return phase1, phase2, phase3


def _get_daily_task_types(
    day_number: int,
    daily_minutes: int,
    *,
    target_score: int = 350,
    total_days: int = 7,
) -> list[str]:
    """Choose task types for one day based on target band, duration, and daily minutes."""
    profile = _band_profile_for_target(target_score)

    # Preserve standard 7-day cadence on short plans (<= 14 days);
    # accelerate quiz checkpoints on longer high-band plans (> 14 days).
    quiz_interval = (
        profile["quiz_frequency_days"]
        if total_days > 14
        else 7
    )
    is_quiz_day = (day_number % quiz_interval == 0) or (
        total_days > 14 and day_number == total_days
    )

    if daily_minutes == 1:
        return ["practice"]

    if is_quiz_day:
        if daily_minutes >= 3:
            return ["practice", "review", "quiz"]
        return ["practice", "quiz"]

    # High-band intensive days (>= 90 mins/day) split into 3 focused sessions
    if profile["intensive_three_blocks"] and daily_minutes >= 90:
        return ["practice", "practice", "review"]

    return ["practice", "review"]


def _split_daily_minutes(
    daily_minutes: int,
    task_count: int,
) -> list[int]:
    """Split minutes into positive task durations whose sum equals daily_minutes."""
    if task_count <= 0 or task_count > daily_minutes:
        raise ValueError(
            "Task count must be positive and cannot exceed daily minutes."
        )

    base_minutes, remainder = divmod(daily_minutes, task_count)
    return [
        base_minutes + (1 if index < remainder else 0)
        for index in range(task_count)
    ]


def _estimate_target_question_count(
    estimated_minutes: int,
    minutes_per_question: float,
) -> int:
    """Estimate target question count by target band pace, capped safely at 50."""
    if estimated_minutes <= 1:
        return 1
    raw = int(round(estimated_minutes / minutes_per_question))
    return max(1, min(MAX_TASK_QUESTION_COUNT, raw))


def generate_study_tasks(
    *,
    plan: StudyPlan,
    prioritized_skill_ids: list[int],
    current_score: int | None = None,
    weak_skill_ids: list[int] | None = None,
    skill_code_by_id: dict[int, str] | None = None,
) -> list[StudyPlanTask]:
    """Generate all band-personalized scheduled tasks for a study plan."""

    tasks: list[StudyPlanTask] = []
    total_days = (plan.end_date - plan.start_date).days + 1
    profile = _band_profile_for_target(plan.target_score)
    threshold = int(profile["completion_threshold_percent"])
    mins_per_q = float(profile["minutes_per_question"])

    resolved_current = (
        DEFAULT_BASELINE_READING_SCORE
        if current_score is None
        else current_score
    )

    phase1_pool, phase2_pool, phase3_pool = _build_phase_skill_pools(
        prioritized_skill_ids=prioritized_skill_ids,
        weak_skill_ids=list(weak_skill_ids or []),
        skill_code_by_id=dict(skill_code_by_id or {}),
        current_score=resolved_current,
        target_score=plan.target_score,
    )

    phase1_end = max(1, round(total_days * 0.30))
    phase2_end = max(phase1_end, round(total_days * 0.70))

    current_date = plan.start_date
    day_number = 1

    while current_date <= plan.end_date:
        if day_number <= phase1_end:
            pool = phase1_pool
            phase_offset = day_number - 1
        elif day_number <= phase2_end:
            pool = phase2_pool
            phase_offset = day_number - phase1_end - 1
        else:
            pool = phase3_pool
            phase_offset = day_number - phase2_end - 1

        pool_len = len(pool)

        task_types = _get_daily_task_types(
            day_number,
            plan.daily_minutes,
            target_score=plan.target_score,
            total_days=total_days,
        )

        durations = _split_daily_minutes(
            plan.daily_minutes,
            len(task_types),
        )

        practice_slot = 0
        for index, task_type in enumerate(task_types):
            skill_id: int | None = None

            if pool_len > 0:
                if task_type == "practice":
                    skill_id = pool[(phase_offset + practice_slot) % pool_len]
                    practice_slot += 1
                elif task_type == "review":
                    # Consolidate primary day skill (or previous day's skill on multi-block days)
                    skill_id = pool[phase_offset % pool_len]

            estimated_minutes = durations[index]
            target_question_count = _estimate_target_question_count(
                estimated_minutes,
                mins_per_q,
            )

            task = StudyPlanTask(
                study_plan=plan,
                skill_id=skill_id,
                task_type=task_type,
                scheduled_date=current_date,
                estimated_minutes=estimated_minutes,
                target_question_count=target_question_count,
                completion_threshold_percent=threshold,
                status="pending",
            )
            tasks.append(task)

        current_date += timedelta(days=1)
        day_number += 1

    return tasks


def create_study_plan(
    db: Session,
    *,
    student_id: int,
    title: str,
    target_score: int,
    start_date: date,
    end_date: date,
    daily_minutes: int,
    current_score: int | None = None,
) -> StudyPlan:
    """Create a band-personalized TOEIC Reading study plan and its daily tasks.

    Transaction policy:
    - Commit the plan and all tasks together.
    - Roll back all changes if any write fails.
    - Only one active plan is allowed per student.
    """

    normalized_title = validate_plan_input(
        title=title,
        target_score=target_score,
        start_date=start_date,
        end_date=end_date,
        daily_minutes=daily_minutes,
        current_score=current_score,
    )

    try:
        # 1. Verify the student account.
        student = db.get(User, student_id)

        if student is None:
            raise StudyPlanUserNotFoundError("Student account does not exist.")

        if student.role != "student" or not student.is_active:
            raise StudyPlanUserNotEligibleError(
                "Only active student accounts can create study plans."
            )

        # 2. Check for an existing active plan.
        existing_plan_id = db.scalar(
            select(StudyPlan.id).where(
                StudyPlan.user_id == student_id,
                StudyPlan.status == "active",
            )
        )

        if existing_plan_id is not None:
            raise ActiveStudyPlanExistsError(
                "The student already has an active study plan."
            )

        # 3. Determine baseline score (placement test -> history -> default) & skill pool.
        resolved_current = current_score
        if resolved_current is None:
            resolved_current, _ = get_student_baseline_score(db, user_id=student_id)

        prioritized_skill_ids = get_prioritized_skill_ids(db, student_id)
        weak_skill_ids = _get_weak_only_skill_ids(db, student_id)
        skill_rows = db.execute(select(Skill.id, Skill.code)).all()
        skill_code_by_id = {int(sid): str(code) for sid, code in skill_rows}

        # 4. Create the plan.
        plan = StudyPlan(
            user_id=student_id,
            title=normalized_title,
            target_score=target_score,
            start_date=start_date,
            end_date=end_date,
            daily_minutes=daily_minutes,
            status="active",
        )

        db.add(plan)
        db.flush()

        # 5. Generate and attach all band-personalized tasks.
        tasks = generate_study_tasks(
            plan=plan,
            prioritized_skill_ids=prioritized_skill_ids,
            current_score=resolved_current,
            weak_skill_ids=weak_skill_ids,
            skill_code_by_id=skill_code_by_id,
        )

        db.add_all(tasks)

        # 6. Commit plan and tasks atomically.
        db.commit()
        db.refresh(plan)

        return plan

    except ActiveStudyPlanExistsError:
        db.rollback()
        raise

    except (
        StudyPlanUserNotFoundError,
        StudyPlanUserNotEligibleError,
    ):
        db.rollback()
        raise

    except IntegrityError:
        db.rollback()

        existing_plan_id = db.scalar(
            select(StudyPlan.id).where(
                StudyPlan.user_id == student_id,
                StudyPlan.status == "active",
            )
        )

        if existing_plan_id is not None:
            raise ActiveStudyPlanExistsError(
                "The student already has an active study plan."
            ) from None

        raise

    except Exception:
        db.rollback()
        raise


def _get_owned_study_plan(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
) -> StudyPlan:
    """Get a study plan only if it belongs to the requested student."""

    plan = db.scalar(
        select(StudyPlan).where(
            StudyPlan.id == plan_id,
            StudyPlan.user_id == student_id,
        )
    )

    if plan is None:
        raise StudyPlanNotFoundError(
            "Study plan does not exist or does not belong to this student."
        )

    return plan


def pause_study_plan(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
) -> StudyPlan:
    """Pause an active study plan without modifying its tasks."""

    try:
        plan = _get_owned_study_plan(
            db,
            student_id=student_id,
            plan_id=plan_id,
        )

        if plan.status != "active":
            raise StudyPlanNotActiveError(
                "Only an active study plan can be paused."
            )

        plan.status = "paused"
        db.commit()
        db.refresh(plan)
        return plan

    except (StudyPlanNotFoundError, StudyPlanNotActiveError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def resume_study_plan(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
) -> StudyPlan:
    """Resume a paused study plan if no other active plan exists."""

    try:
        plan = _get_owned_study_plan(
            db,
            student_id=student_id,
            plan_id=plan_id,
        )

        if plan.status != "paused":
            raise StudyPlanNotPausedError(
                "Only a paused study plan can be resumed."
            )

        existing_active_plan_id = db.scalar(
            select(StudyPlan.id).where(
                StudyPlan.user_id == student_id,
                StudyPlan.status == "active",
                StudyPlan.id != plan.id,
            )
        )

        if existing_active_plan_id is not None:
            raise ActiveStudyPlanExistsError(
                "The student already has an active study plan."
            )

        plan.status = "active"
        db.commit()
        db.refresh(plan)
        return plan

    except (
        StudyPlanNotFoundError,
        StudyPlanNotPausedError,
        ActiveStudyPlanExistsError,
    ):
        db.rollback()
        raise

    except IntegrityError:
        db.rollback()
        existing_active_plan_id = db.scalar(
            select(StudyPlan.id).where(
                StudyPlan.user_id == student_id,
                StudyPlan.status == "active",
            )
        )
        if existing_active_plan_id is not None:
            raise ActiveStudyPlanExistsError(
                "The student already has an active study plan."
            ) from None
        raise

    except Exception:
        db.rollback()
        raise


def complete_study_plan(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
) -> StudyPlan:
    """Complete an active study plan without deleting its tasks."""

    try:
        plan = _get_owned_study_plan(
            db,
            student_id=student_id,
            plan_id=plan_id,
        )

        if plan.status != "active":
            raise StudyPlanNotActiveError(
                "Only an active study plan can be completed."
            )

        plan.status = "completed"
        db.commit()
        db.refresh(plan)
        return plan

    except (StudyPlanNotFoundError, StudyPlanNotActiveError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def cancel_study_plan(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
) -> StudyPlan:
    """Cancel an active or paused study plan without deleting history."""
    try:
        plan = _get_owned_study_plan(
            db,
            student_id=student_id,
            plan_id=plan_id,
        )
        if plan.status not in ("active", "paused"):
            raise StudyPlanCannotCancelError(
                "Only an active or paused study plan can be cancelled."
            )
        plan.status = "cancelled"
        db.commit()
        db.refresh(plan)
        return plan
    except (StudyPlanNotFoundError, StudyPlanCannotCancelError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def skip_study_plan_task(
    db: Session,
    *,
    student_id: int,
    plan_id: int,
    task_id: int,
) -> StudyPlanTask:
    """Mark an owned pending task on an active plan as skipped."""
    try:
        plan = _get_owned_study_plan(
            db,
            student_id=student_id,
            plan_id=plan_id,
        )
        if plan.status != "active":
            raise StudyPlanNotActiveError(
                "Only tasks in an active study plan can be skipped."
            )

        task = db.scalar(
            select(StudyPlanTask).where(
                StudyPlanTask.id == task_id,
                StudyPlanTask.study_plan_id == plan.id,
            )
        )
        if task is None:
            raise StudyPlanTaskNotFoundError("Study plan task not found.")

        if task.status != "pending":
            raise StudyPlanTaskNotPendingError(
                "Only pending study plan tasks can be skipped."
            )

        task.status = "skipped"
        db.commit()
        db.refresh(task)
        return task
    except (
        StudyPlanNotFoundError,
        StudyPlanNotActiveError,
        StudyPlanTaskNotFoundError,
        StudyPlanTaskNotPendingError,
    ):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
