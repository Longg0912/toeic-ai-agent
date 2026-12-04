"""API endpoints for the TOEIC Mistake Notebook and Mistake Drill."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import User
from backend.app.services.mistake_service import (
    NoMistakesAvailableError,
    create_mistake_drill_session,
    get_mistake_summary,
    list_user_mistakes,
)

router = APIRouter(
    prefix="/mistakes",
    tags=["Mistakes"],
)


class WeakSkillItem(BaseModel):
    skill_code: str
    mistake_count: int


class PartBreakdown(BaseModel):
    part_5: int
    part_6: int
    part_7: int


class MistakeSummaryResponse(BaseModel):
    total_mistakes: int
    unresolved_count: int
    resolved_count: int
    by_part: PartBreakdown
    unresolved_by_part: PartBreakdown
    top_weak_skills: list[WeakSkillItem]


class MistakeItemPublic(BaseModel):
    question_id: int
    part: int
    content: str
    difficulty: int | None = None
    options: list[dict[str, Any]]
    skill_codes: list[str]
    passage: dict[str, Any] | None = None
    explanation: str | None = None
    wrong_count: int
    total_attempts: int
    last_selected_option_key: str
    correct_option_key: str
    is_resolved: bool
    last_attempted_at: datetime


class MistakeListResponse(BaseModel):
    total: int
    items: list[MistakeItemPublic]


class MistakeDrillCreateRequest(BaseModel):
    question_count: int = Field(default=10, ge=1, le=30)
    part: Literal[5, 6, 7] | None = None
    include_resolved: bool = False


class MistakeDrillItemPublic(BaseModel):
    quiz_item_id: int
    question_id: int
    position: int
    part: int
    content: str
    difficulty: int | None = None
    options: list[dict[str, Any]]
    skill_codes: list[str]
    passage: dict[str, Any] | None = None


class MistakeDrillCreateResponse(BaseModel):
    session_id: int
    status: str
    started_at: datetime
    question_count: int
    items: list[MistakeDrillItemPublic]


@router.get(
    "/summary",
    response_model=MistakeSummaryResponse,
    summary="Get mistake statistics for the current user",
)
def read_mistake_summary(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> MistakeSummaryResponse:
    data = get_mistake_summary(db, user_id=current_user.id)
    return MistakeSummaryResponse(**data)


@router.get(
    "",
    response_model=MistakeListResponse,
    summary="List the current user's missed TOEIC questions",
)
def read_user_mistakes(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    part: Annotated[int | None, Query(ge=5, le=7)] = None,
    status_filter: Annotated[
        Literal["unresolved", "resolved", "all"],
        Query(alias="status"),
    ] = "unresolved",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> MistakeListResponse:
    data = list_user_mistakes(
        db,
        user_id=current_user.id,
        part=part,
        status_filter=status_filter,
        limit=limit,
    )
    return MistakeListResponse(**data)


@router.post(
    "/drill",
    response_model=MistakeDrillCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a Mistake Drill quiz session from missed questions",
)
def start_mistake_drill(
    payload: MistakeDrillCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> MistakeDrillCreateResponse:
    try:
        data = create_mistake_drill_session(
            db,
            user_id=current_user.id,
            question_count=payload.question_count,
            part=payload.part,
            include_resolved=payload.include_resolved,
        )
    except NoMistakesAvailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None

    return MistakeDrillCreateResponse(**data)
