"""Request and response schemas for TOEIC Reading (0-495) study plans and placement."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


StudyPlanStatus = Literal[
    "active",
    "paused",
    "completed",
    "cancelled",
]

StudyPlanTaskType = Literal[
    "practice",
    "review",
    "quiz",
]

StudyPlanTaskStatus = Literal[
    "pending",
    "completed",
    "skipped",
]


class StudyPlanCreateRequest(BaseModel):
    """Request payload for creating a TOEIC Reading study plan (target 0-495)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=200,
    )

    target_score: int = Field(
        ge=0,
        le=495,
        strict=True,
    )

    start_date: date

    end_date: date

    daily_minutes: int = Field(
        gt=0,
        strict=True,
    )

    current_score: int | None = Field(
        default=None,
        ge=0,
        le=495,
        strict=True,
    )


class StudyPlanRecommendRequest(BaseModel):
    """Request payload for dynamic daily-minutes & band roadmap recommendation."""

    model_config = ConfigDict(extra="forbid")

    current_score: int | None = Field(
        default=None,
        ge=0,
        le=495,
        strict=True,
    )

    target_score: int = Field(
        ge=0,
        le=495,
        strict=True,
    )

    start_date: date

    end_date: date

    daily_minutes: int | None = Field(
        default=None,
        gt=0,
        strict=True,
    )


class StudyPlanPhaseSummary(BaseModel):
    """One curriculum phase inside the recommended roadmap."""

    phase: str
    days: int
    focus: str


class StudyPlanRecommendResponse(BaseModel):
    """Dynamic study-load recommendation based on current band, target band, and duration."""

    current_score: int
    current_band_label: str
    target_score: int
    target_band_label: str
    score_gap: int
    total_days: int
    estimated_total_hours: float
    recommended_daily_minutes: int
    feasibility: Literal["comfortable", "balanced", "intensive", "very_ambitious"]
    feasibility_label_vi: str
    advice_vi: str
    target_tier: Literal["foundation", "intermediate", "upper", "mastery"]
    target_tier_label_vi: str
    completion_threshold_percent: int
    quiz_frequency_days: int
    focus_parts: dict[str, int]
    phase_breakdown: list[StudyPlanPhaseSummary]


class PlacementPartStat(BaseModel):
    part: int
    total: int
    correct: int
    accuracy_percent: float


class PlacementWeakSkill(BaseModel):
    code: str
    name: str
    attempts: int
    incorrect: int
    accuracy_percent: float


class PlacementAssessmentPublic(BaseModel):
    id: int
    quiz_session_id: int
    total_questions: int
    correct_count: int
    accuracy_percent: float
    estimated_reading_score: int
    score_min: int
    score_max: int
    cefr_level: str
    band_label: str
    part_breakdown: dict[str, PlacementPartStat]
    weak_skills: list[PlacementWeakSkill]
    created_at: float


class PlacementSummaryResponse(BaseModel):
    has_placement_test: bool
    baseline_source: Literal["placement_test", "quiz_history", "default"]
    baseline_reading_score: int
    baseline_band_label: str
    latest_assessment: PlacementAssessmentPublic | None = None


class StudyPlanSkillPublic(BaseModel):
    """Public skill information attached to a task."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    category: str


class StudyPlanTaskPublic(BaseModel):
    """Public representation of one scheduled task."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    skill_id: int | None
    skill: StudyPlanSkillPublic | None
    task_type: StudyPlanTaskType
    scheduled_date: date
    estimated_minutes: int
    target_question_count: int
    completion_threshold_percent: int = Field(ge=0, le=100)
    status: StudyPlanTaskStatus
    completed_at: datetime | None


class StudyPlanPublic(BaseModel):
    """Summary information for one study plan."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    target_score: int
    start_date: date
    end_date: date
    daily_minutes: int
    status: StudyPlanStatus
    created_at: datetime
    updated_at: datetime


class StudyPlanDetailResponse(StudyPlanPublic):
    """Study plan details including its scheduled tasks."""

    tasks: list[StudyPlanTaskPublic]


class StudyPlanListResponse(BaseModel):
    """Paginated list of the authenticated student's plans."""

    items: list[StudyPlanPublic]
    total: int
    limit: int
    offset: int


class AdaptiveStudyPlanResponse(BaseModel):
    """Result returned after adapting a study plan."""

    plan_id: int
    updated_task_count: int
    prioritized_skill_ids: list[int]
