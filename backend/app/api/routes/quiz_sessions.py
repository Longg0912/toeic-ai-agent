"""API for creating and reviewing TOEIC Reading (Part 5-7) practice sessions."""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import (
    Attempt,
    QuizItem,
    QuizSession,
    User,
)
from backend.app.schemas.questions import Part5OptionPublic
from backend.app.schemas.quiz_sessions import (
    QuizSessionCreateRequest,
    QuizSessionCreateResponse,
    QuizSessionDetailItemPublic,
    QuizSessionDetailResponse,
    QuizSessionHistoryItemPublic,
    QuizSessionHistoryListResponse,
    QuizSessionSubmitItemPublic,
    QuizSessionSubmitRequest,
    QuizSessionSubmitResponse,
    ReadingPassagePublic,
)
from backend.app.services.quiz_session_service import (
    InsufficientQuizQuestionsError,
    create_full_reading_test_for_user,
    create_mini_reading_test_for_user,
    create_quiz_session_for_user,
)
from backend.app.services.quiz_draft_service import (
    QuizDraftNotActiveError,
    QuizDraftNotFoundError,
    clear_quiz_draft,
    get_quiz_draft,
    save_quiz_draft,
)
from backend.app.services.placement_service import (
    record_placement_assessment_from_submission,
)
from backend.app.services.study_plan_service import (
    resolve_part_for_skill_code,
)
from backend.app.services.toeic_scoring import (
    estimate_toeic_reading_score,
)
from backend.app.services.study_plan_quiz_service import (
    StudyPlanQuizPlanNotActiveError,
    StudyPlanQuizTaskNotFoundError,
    StudyPlanQuizTaskNotPendingError,
    complete_task_if_threshold_met,
    get_task_for_quiz_start,
)

router = APIRouter(tags=["Quiz Sessions"])


@router.post(
    "/quiz-sessions",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a TOEIC Reading (Part 5-7) practice session",
)
def create_quiz_session(
    payload: QuizSessionCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionCreateResponse:
    """Create an independent Reading practice session."""

    try:
        return create_quiz_session_for_user(
            db,
            user_id=current_user.id,
            question_count=payload.question_count,
            part=payload.part,
            skill_code=payload.skill_code,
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
    "/quiz-sessions/full-reading-test",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a standard 100-question TOEIC Reading Full Test",
)
def create_full_reading_test(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionCreateResponse:
    """Create a 100-question Reading Full Test (30 Part 5 + 16 Part 6 + 54 Part 7)."""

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
    "/quiz-sessions/mini-reading-test",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a 25-question TOEIC Reading Mini Test (20 minutes)",
)
def create_mini_reading_test(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionCreateResponse:
    """Create a 25-question Reading Mini Test (8 Part 5 + 4 Part 6 + 13 Part 7)."""

    try:
        return create_mini_reading_test_for_user(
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
    "/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a quiz from a Study Plan task",
)
def create_study_plan_task_quiz_session(
    plan_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionCreateResponse:
    """Start a quiz using settings derived from an owned task."""

    try:
        task = get_task_for_quiz_start(
            db,
            plan_id=plan_id,
            task_id=task_id,
            user_id=current_user.id,
        )
    except StudyPlanQuizTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (
        StudyPlanQuizPlanNotActiveError,
        StudyPlanQuizTaskNotPendingError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    question_count = task.target_question_count

    # The existing Quiz API supports 1-50 questions per session.
    if not 1 <= question_count <= 50:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": (
                    "The Study Plan task question count is outside "
                    "the supported Quiz range."
                ),
                "requested": question_count,
                "minimum": 1,
                "maximum": 50,
            },
        )

    # Derive the skill and matching Reading part (5/6/7) from the database.
    skill_code = task.skill.code if task.skill is not None else None
    resolved_part = resolve_part_for_skill_code(skill_code)

    try:
        return create_quiz_session_for_user(
            db,
            user_id=current_user.id,
            question_count=question_count,
            part=resolved_part,
            skill_code=skill_code,
            study_plan_task_id=task.id,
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
    "/quiz-sessions/{session_id}/submit",
    response_model=QuizSessionSubmitResponse,
    status_code=status.HTTP_200_OK,
    summary="Submit and grade a TOEIC Reading quiz session",
)
def submit_quiz_session(
    session_id: int,
    payload: QuizSessionSubmitRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionSubmitResponse:
    """Grade a completed set of answers and save the attempts."""

    quiz_session = db.scalar(
        select(QuizSession)
        .where(
            QuizSession.id == session_id,
            QuizSession.user_id == current_user.id,
        )
        .options(selectinload(QuizSession.items))
    )

    if quiz_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Quiz session not found.",
        )

    if quiz_session.status != "in_progress":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Quiz session has already been submitted or is not active.",
        )

    session_items = sorted(
        quiz_session.items,
        key=lambda item: item.position,
    )

    submitted_ids = [
        answer.quiz_item_id
        for answer in payload.answers
    ]

    if len(submitted_ids) != len(set(submitted_ids)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Each quiz item must have exactly one answer.",
        )

    expected_ids = {item.id for item in session_items}

    if set(submitted_ids) != expected_ids:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Submit exactly one answer for every quiz item in this session.",
        )

    answers_by_item_id = {
        answer.quiz_item_id: answer
        for answer in payload.answers
    }

    now = datetime.now(timezone.utc)
    attempts: list[Attempt] = []
    result_items: list[QuizSessionSubmitItemPublic] = []
    correct_count = 0

    for item in session_items:
        answer = answers_by_item_id[item.id]
        snapshot = item.question_snapshot

        snapshot_options = snapshot.get("options", [])
        available_option_keys = {
            option.get("option_key")
            for option in snapshot_options
            if isinstance(option, dict)
        }

        if answer.selected_option_key not in available_option_keys:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"Option {answer.selected_option_key} is not available "
                    f"for quiz item {item.id}."
                ),
            )

        correct_option_key = item.answer_key_snapshot
        is_correct = (
            answer.selected_option_key == correct_option_key
        )

        if is_correct:
            correct_count += 1

        attempts.append(
            Attempt(
                user_id=current_user.id,
                quiz_item_id=item.id,
                attempt_number=1,
                selected_option_key=answer.selected_option_key,
                is_correct=is_correct,
                is_retry=False,
                time_spent_seconds=answer.time_spent_seconds,
                submitted_at=now,
            )
        )

        raw_passage = snapshot.get("passage")
        passage = (
            ReadingPassagePublic(**raw_passage)
            if isinstance(raw_passage, dict)
            else None
        )

        result_items.append(
            QuizSessionSubmitItemPublic(
                quiz_item_id=item.id,
                question_id=item.question_id,
                position=item.position,
                part=snapshot.get("part", 5),
                content=snapshot["content"],
                difficulty=snapshot.get("difficulty"),
                options=snapshot_options,
                skill_codes=snapshot.get("skill_codes", []),
                passage=passage,
                selected_option_key=answer.selected_option_key,
                correct_option_key=correct_option_key,
                is_correct=is_correct,
                explanation=snapshot.get("explanation"),
            )
        )

    total_questions = len(session_items)

    score_info = estimate_toeic_reading_score(
        correct_count=correct_count,
        total_questions=total_questions,
    )

    response_data = QuizSessionSubmitResponse(
        session_id=quiz_session.id,
        study_plan_task_id=quiz_session.study_plan_task_id,
        status="submitted",
        finished_at=now,
        total_questions=total_questions,
        answered_count=len(payload.answers),
        correct_count=correct_count,
        accuracy_percent=round(
            correct_count / total_questions * 100,
            2,
        ),
        estimated_reading_score=score_info["estimated_reading_score"],
        items=result_items,
    )

    quiz_session.status = "submitted"
    quiz_session.finished_at = now
    db.add_all(attempts)
    clear_quiz_draft(db, quiz_session_id=quiz_session.id)

    if quiz_session.study_plan_task_id is not None:
        complete_task_if_threshold_met(
            db,
            task_id=quiz_session.study_plan_task_id,
            user_id=current_user.id,
            correct_count=correct_count,
            total_questions=total_questions,
        )

    if total_questions >= 100:
        record_placement_assessment_from_submission(
            db,
            user_id=current_user.id,
            quiz_session_id=quiz_session.id,
            result_items=[
                {
                    "part": item.part,
                    "is_correct": item.is_correct,
                    "skill_codes": item.skill_codes,
                }
                for item in result_items
            ],
            score_info=score_info,
        )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Quiz session could not be submitted again.",
        ) from exc

    return response_data


def _build_quiz_session_history_item(
    quiz_session: QuizSession,
) -> QuizSessionHistoryItemPublic:
    """Build a summary without exposing answers before submission."""

    question_count = len(quiz_session.items)

    first_attempts = []
    for item in quiz_session.items:
        attempt = next(
            (
                candidate
                for candidate in item.attempts
                if candidate.attempt_number == 1
            ),
            None,
        )
        if attempt is not None:
            first_attempts.append(attempt)

    answered_count = len(first_attempts)

    if quiz_session.status == "submitted":
        correct_count = sum(
            1 for attempt in first_attempts if attempt.is_correct
        )
        accuracy_percent = (
            round(correct_count / question_count * 100, 2)
            if question_count > 0
            else 0.0
        )
        estimated_reading_score = (
            estimate_toeic_reading_score(
                correct_count=correct_count,
                total_questions=question_count,
            )["estimated_reading_score"]
            if question_count > 0
            else None
        )
    else:
        correct_count = None
        accuracy_percent = None
        estimated_reading_score = None

    return QuizSessionHistoryItemPublic(
        id=quiz_session.id,
        study_plan_task_id=quiz_session.study_plan_task_id,
        status=quiz_session.status,
        started_at=quiz_session.started_at,
        finished_at=quiz_session.finished_at,
        question_count=question_count,
        answered_count=answered_count,
        correct_count=correct_count,
        accuracy_percent=accuracy_percent,
        estimated_reading_score=estimated_reading_score,
    )


@router.get(
    "/quiz-sessions",
    response_model=QuizSessionHistoryListResponse,
    summary="List the authenticated user's quiz history",
)
def list_quiz_sessions(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    study_plan_task_id: Annotated[int | None, Query(gt=0)] = None,
) -> QuizSessionHistoryListResponse:
    """Return paginated quiz history, optionally filtered by task."""

    filters = [
        QuizSession.user_id == current_user.id,
    ]

    if study_plan_task_id is not None:
        filters.append(
            QuizSession.study_plan_task_id == study_plan_task_id
        )

    total = db.scalar(
        select(func.count(QuizSession.id)).where(*filters)
    ) or 0

    sessions = db.scalars(
        select(QuizSession)
        .where(*filters)
        .options(
            selectinload(QuizSession.items).selectinload(
                QuizItem.attempts
            )
        )
        .order_by(
            QuizSession.started_at.desc(),
            QuizSession.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()

    history_items = [
        _build_quiz_session_history_item(quiz_session)
        for quiz_session in sessions
    ]

    return QuizSessionHistoryListResponse(
        items=history_items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/quiz-sessions/{session_id}",
    response_model=QuizSessionDetailResponse,
    summary="Review one quiz session",
)
def get_quiz_session_detail(
    session_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionDetailResponse:
    """Return session details while protecting unfinished answers."""

    quiz_session = db.scalar(
        select(QuizSession)
        .where(
            QuizSession.id == session_id,
            QuizSession.user_id == current_user.id,
        )
        .options(
            selectinload(QuizSession.items).selectinload(
                QuizItem.attempts
            )
        )
    )

    if quiz_session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Quiz session not found.",
        )

    is_submitted = quiz_session.status == "submitted"
    detail_items = []

    for item in sorted(
        quiz_session.items,
        key=lambda quiz_item: quiz_item.position,
    ):
        snapshot = item.question_snapshot
        options = [
            Part5OptionPublic(**option)
            for option in snapshot.get("options", [])
        ]
        raw_passage = snapshot.get("passage")
        passage = (
            ReadingPassagePublic(**raw_passage)
            if isinstance(raw_passage, dict)
            else None
        )

        first_attempt = next(
            (
                attempt
                for attempt in item.attempts
                if attempt.attempt_number == 1
            ),
            None,
        )

        if is_submitted:
            selected_option_key = (
                first_attempt.selected_option_key
                if first_attempt is not None
                else None
            )
            correct_option_key = item.answer_key_snapshot
            is_correct = (
                first_attempt.is_correct
                if first_attempt is not None
                else None
            )
            explanation = snapshot.get("explanation")
        else:
            selected_option_key = None
            correct_option_key = None
            is_correct = None
            explanation = None

        detail_items.append(
            QuizSessionDetailItemPublic(
                quiz_item_id=item.id,
                question_id=item.question_id,
                position=item.position,
                part=snapshot.get("part", 5),
                content=snapshot["content"],
                difficulty=snapshot.get("difficulty"),
                options=options,
                skill_codes=snapshot.get("skill_codes", []),
                passage=passage,
                selected_option_key=selected_option_key,
                correct_option_key=correct_option_key,
                is_correct=is_correct,
                explanation=explanation,
            )
        )

    summary = _build_quiz_session_history_item(quiz_session)

    return QuizSessionDetailResponse(
        **summary.model_dump(),
        items=detail_items,
    )


class QuizDraftUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, str] = Field(default_factory=dict)
    flagged_item_ids: list[int] = Field(default_factory=list)


class QuizDraftResponse(BaseModel):
    session_id: int
    answers: dict[str, str]
    flagged_item_ids: list[int]
    updated_at: float | None = None


@router.get(
    "/quiz-sessions/{session_id}/draft",
    response_model=QuizDraftResponse,
    summary="Retrieve saved draft answers and flagged items for an in-progress session",
)
def read_quiz_session_draft(
    session_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizDraftResponse:
    try:
        data = get_quiz_draft(
            db,
            user_id=current_user.id,
            quiz_session_id=session_id,
        )
    except QuizDraftNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None
    return QuizDraftResponse(**data)


@router.put(
    "/quiz-sessions/{session_id}/draft",
    response_model=QuizDraftResponse,
    summary="Auto-save draft answers and flagged items for an in-progress session",
)
def upsert_quiz_session_draft(
    session_id: int,
    payload: QuizDraftUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizDraftResponse:
    try:
        data = save_quiz_draft(
            db,
            user_id=current_user.id,
            quiz_session_id=session_id,
            answers=payload.answers,
            flagged_item_ids=payload.flagged_item_ids,
        )
    except QuizDraftNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None
    except QuizDraftNotActiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None
    return QuizDraftResponse(**data)
