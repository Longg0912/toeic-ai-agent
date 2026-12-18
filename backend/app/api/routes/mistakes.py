"""API endpoints for the TOEIC Mistake Notebook and Mistake Drill."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import User
from backend.app.services.mistake_service import (
    NoMistakesAvailableError,
    create_mistake_drill_session,
    export_mistakes_docx,
    export_mistakes_html,
    export_mistakes_markdown,
    get_mistake_summary,
    list_user_mistakes,
    upsert_mistake_note,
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
    reason_tag: str | None = None
    personal_note: str | None = None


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


@router.get(
    "/export",
    summary="Export the current user's Mistake Notebook as DOCX, printable HTML (PDF), or Markdown",
)
def export_user_mistakes(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    export_format: Annotated[
        Literal["docx", "html", "md"],
        Query(alias="format"),
    ] = "docx",
    part: Annotated[int | None, Query(ge=5, le=7)] = None,
    status_filter: Annotated[
        Literal["unresolved", "resolved", "all"],
        Query(alias="status"),
    ] = "unresolved",
) -> Response:
    if export_format == "docx":
        content = export_mistakes_docx(
            db,
            user_id=current_user.id,
            part=part,
            status_filter=status_filter,
        )
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": 'attachment; filename="toeic_mistake_notebook.docx"'
            },
        )

    if export_format == "html":
        content = export_mistakes_html(
            db,
            user_id=current_user.id,
            part=part,
            status_filter=status_filter,
        )
        return Response(
            content=content,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="toeic_mistake_notebook_print.html"'
            },
        )

    content = export_mistakes_markdown(
        db,
        user_id=current_user.id,
        part=part,
        status_filter=status_filter,
    )
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="toeic_mistake_notebook.md"'
        },
    )


class MistakeNoteUpsertRequest(BaseModel):
    reason_tag: Literal[
        "careless_reading",
        "vocabulary_gap",
        "grammar_gap",
        "paraphrase_trap",
        "time_pressure",
        "other",
    ] | None = None
    personal_note: str | None = Field(default=None, max_length=500)


class MistakeNoteResponse(BaseModel):
    question_id: int
    reason_tag: str | None = None
    personal_note: str | None = None
    updated_at: float


@router.put(
    "/{question_id}/note",
    response_model=MistakeNoteResponse,
    summary="Save or update a mistake reason tag and reflection note",
)
def upsert_mistake_note_endpoint(
    question_id: int,
    payload: MistakeNoteUpsertRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> MistakeNoteResponse:
    if question_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="question_id must be a positive integer.",
        )
    try:
        saved = upsert_mistake_note(
            db,
            user_id=current_user.id,
            question_id=question_id,
            reason_tag=payload.reason_tag,
            personal_note=payload.personal_note,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    return MistakeNoteResponse(**saved)
