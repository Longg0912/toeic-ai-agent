"""Study plan & placement assessment API endpoints.

Routes:
- GET  /study-plans/placement-summary
- POST /study-plans/placement-test/start
- POST /study-plans/recommend
- POST /study-plans
- GET  /study-plans
- GET  /study-plans/{plan_id}
- POST /study-plans/{plan_id}/pause
- POST /study-plans/{plan_id}/resume
- POST /study-plans/{plan_id}/complete
- POST /study-plans/{plan_id}/adapt
"""

from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.api.authorization import require_role
from backend.app.api.deps import get_db
from backend.app.db.models import StudyPlan, StudyPlanTask, User
from backend.app.schemas.quiz_sessions import QuizSessionCreateResponse
from backend.app.schemas.study_plans import (
    PlacementSummaryResponse,
    StudyPlanCreateRequest,
    StudyPlanDetailResponse,
    StudyPlanListResponse,
    StudyPlanPublic,
    StudyPlanRecommendRequest,
    StudyPlanRecommendResponse,
    StudyPlanTaskPublic,
)
from backend.app.services.adaptive_planner_service import (
    AdaptivePlanNotActiveError,
    AdaptivePlanNotFoundError,
    adapt_study_plan,
)
from backend.app.services.placement_service import (
    get_placement_summary,
    get_student_baseline_score,
)
from backend.app.services.quiz_session_service import (
    InsufficientQuizQuestionsError,
    create_full_reading_test_for_user,
)
from backend.app.services.study_plan_service import (
    ActiveStudyPlanExistsError,
    StudyPlanCannotCancelError,
    StudyPlanNotActiveError,
    StudyPlanTaskNotFoundError,
    StudyPlanTaskNotPendingError,
    StudyPlanNotFoundError,
    StudyPlanNotPausedError,
    StudyPlanUserNotEligibleError,
    StudyPlanUserNotFoundError,
    StudyPlanValidationError,
    cancel_study_plan,
    complete_study_plan,
    create_study_plan,
    pause_study_plan,
    recommend_study_plan_parameters,
    resume_study_plan,
    skip_study_plan_task,
)


router = APIRouter(
    prefix="/study-plans",
    tags=["Study Plans"],
)


class StudyPlanAdaptResponse(BaseModel):
    """Summary returned after adapting an active study plan."""

    plan_id: int
    updated_task_count: int
    prioritized_skill_ids: list[int]


@router.get(
    "/placement-summary",
    response_model=PlacementSummaryResponse,
    summary="Get the student's latest 100-question Reading placement assessment",
)
def read_placement_summary(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_role("student"))],
) -> PlacementSummaryResponse:
    summary = get_placement_summary(db, user_id=current_user.id)
    return PlacementSummaryResponse(**summary)


@router.post(
    "/placement-test/start",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a Full 100-question TOEIC Reading placement test (75 minutes)",
)
def start_placement_test(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_role("student"))],
) -> QuizSessionCreateResponse:
    """Create a 100-question Full Reading Test used to measure entry Reading band (5-495)."""
    try:
        return create_full_reading_test_for_user(
            db,
            user_id=current_user.id,
        )
    except InsufficientQuizQuestionsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": str(exc),
                "requested": exc.requested,
                "available": exc.available,
            },
        ) from exc


@router.post(
    "/recommend",
    response_model=StudyPlanRecommendResponse,
    summary="Recommend daily study minutes and roadmap focus from current & target Reading score",
)
def recommend_study_plan_endpoint(
    payload: StudyPlanRecommendRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_role("student"))],
) -> StudyPlanRecommendResponse:
    """Compute recommended daily minutes and 3-phase focus tailored to band gap & duration."""
    resolved_current = payload.current_score
    if resolved_current is None:
        resolved_current, _ = get_student_baseline_score(
            db,
            user_id=current_user.id,
        )

    try:
        rec = recommend_study_plan_parameters(
            current_score=resolved_current,
            target_score=payload.target_score,
            start_date=payload.start_date,
            end_date=payload.end_date,
            user_daily_minutes=payload.daily_minutes,
        )
    except StudyPlanValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None

    return StudyPlanRecommendResponse(**rec)


@router.post(
    "",
    response_model=StudyPlanPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a personalized TOEIC Reading study plan",
)
def create_study_plan_endpoint(
    payload: StudyPlanCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanPublic:
    """Create a study plan for the authenticated student."""

    try:
        plan = create_study_plan(
            db,
            student_id=current_user.id,
            title=payload.title,
            target_score=payload.target_score,
            start_date=payload.start_date,
            end_date=payload.end_date,
            daily_minutes=payload.daily_minutes,
            current_score=payload.current_score,
        )

        return StudyPlanPublic.model_validate(plan)

    except ActiveStudyPlanExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active study plan already exists.",
        ) from None

    except StudyPlanValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None

    except StudyPlanUserNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student account not found.",
        ) from None

    except StudyPlanUserNotEligibleError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account cannot create a study plan.",
        ) from None


@router.get(
    "",
    response_model=StudyPlanListResponse,
    summary="List the authenticated student's study plans",
)
def list_study_plans(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> StudyPlanListResponse:
    """Return a paginated list of the current student's plans."""

    owner_filter = StudyPlan.user_id == current_user.id

    total = db.scalar(
        select(func.count(StudyPlan.id)).where(owner_filter)
    ) or 0

    plans = db.scalars(
        select(StudyPlan)
        .where(owner_filter)
        .order_by(
            StudyPlan.created_at.desc(),
            StudyPlan.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()

    return StudyPlanListResponse(
        items=[
            StudyPlanPublic.model_validate(plan)
            for plan in plans
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{plan_id}",
    response_model=StudyPlanDetailResponse,
    summary="Get study plan details",
)
def get_study_plan_detail(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanDetailResponse:
    """Return a study plan and its tasks for the owning student."""

    plan = db.scalar(
        select(StudyPlan)
        .where(
            StudyPlan.id == plan_id,
            StudyPlan.user_id == current_user.id,
        )
        .options(
            selectinload(StudyPlan.tasks).selectinload(
                StudyPlanTask.skill
            )
        )
    )

    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        )

    ordered_tasks = sorted(
        plan.tasks,
        key=lambda task: (
            task.scheduled_date,
            task.id,
        ),
    )

    plan_summary = StudyPlanPublic.model_validate(plan)

    return StudyPlanDetailResponse(
        **plan_summary.model_dump(),
        tasks=[
            StudyPlanTaskPublic.model_validate(task)
            for task in ordered_tasks
        ],
    )


@router.post(
    "/{plan_id}/pause",
    response_model=StudyPlanPublic,
    summary="Pause an active study plan",
)
def pause_study_plan_endpoint(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanPublic:
    """Pause the authenticated student's active study plan."""

    try:
        plan = pause_study_plan(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
        )
        return StudyPlanPublic.model_validate(plan)
    except StudyPlanNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        ) from None
    except StudyPlanNotActiveError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only an active study plan can be paused.",
        ) from None


@router.post(
    "/{plan_id}/resume",
    response_model=StudyPlanPublic,
    summary="Resume a paused study plan",
)
def resume_study_plan_endpoint(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanPublic:
    """Resume the authenticated student's paused study plan."""

    try:
        plan = resume_study_plan(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
        )
        return StudyPlanPublic.model_validate(plan)
    except StudyPlanNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        ) from None
    except StudyPlanNotPausedError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a paused study plan can be resumed.",
        ) from None
    except ActiveStudyPlanExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active study plan already exists.",
        ) from None


@router.post(
    "/{plan_id}/complete",
    response_model=StudyPlanPublic,
    summary="Complete an active study plan",
)
def complete_study_plan_endpoint(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanPublic:
    """Complete the authenticated student's active study plan."""

    try:
        plan = complete_study_plan(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
        )
        return StudyPlanPublic.model_validate(plan)
    except StudyPlanNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        ) from None
    except StudyPlanNotActiveError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only an active study plan can be completed.",
        ) from None


@router.post(
    "/{plan_id}/adapt",
    response_model=StudyPlanAdaptResponse,
    summary="Adapt future tasks based on weak skills",
)
def adapt_study_plan_endpoint(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanAdaptResponse:
    """Re-prioritize future pending practice/review tasks for weak skills."""

    try:
        result = adapt_study_plan(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
        )

        return StudyPlanAdaptResponse(
            plan_id=result.plan_id,
            updated_task_count=result.updated_task_count,
            prioritized_skill_ids=list(result.prioritized_skill_ids),
        )
    except AdaptivePlanNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        ) from None
    except AdaptivePlanNotActiveError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only an active study plan can be adapted.",
        ) from None


@router.post(
    "/{plan_id}/cancel",
    response_model=StudyPlanPublic,
    summary="Cancel an active or paused study plan",
)
def cancel_study_plan_endpoint(
    plan_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanPublic:
    """Cancel an active or paused study plan owned by the student."""
    try:
        plan = cancel_study_plan(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
        )
        return StudyPlanPublic.model_validate(plan)
    except StudyPlanNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan not found.",
        ) from None
    except StudyPlanCannotCancelError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None


@router.post(
    "/{plan_id}/tasks/{task_id}/skip",
    response_model=StudyPlanTaskPublic,
    summary="Skip a pending study plan task",
)
def skip_study_plan_task_endpoint(
    plan_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[
        User,
        Depends(require_role("student")),
    ],
) -> StudyPlanTaskPublic:
    """Mark one pending task on the student's active plan as skipped."""
    try:
        task = skip_study_plan_task(
            db,
            student_id=current_user.id,
            plan_id=plan_id,
            task_id=task_id,
        )
    except (StudyPlanNotFoundError, StudyPlanTaskNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study plan task not found.",
        ) from None
    except (StudyPlanNotActiveError, StudyPlanTaskNotPendingError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None

    loaded = db.scalar(
        select(StudyPlanTask)
        .where(StudyPlanTask.id == task.id)
        .options(selectinload(StudyPlanTask.skill))
    )
    return StudyPlanTaskPublic.model_validate(loaded or task)
