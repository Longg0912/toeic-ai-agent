"""API endpoints for Vocabulary Notebook and SM-2 Spaced Repetition."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import User
from backend.app.security.rate_limit import enforce_ai_rate_and_quota
from backend.app.services.vocab_service import (
    VocabAutofillError,
    autofill_vocab_with_ai,
    VocabDuplicateError,
    VocabNotFoundError,
    create_vocab_card,
    delete_vocab_card,
    export_vocab_anki_csv,
    get_review_queue,
    get_vocab_summary,
    list_vocab_cards,
    review_vocab_card,
    update_vocab_card,
)

router = APIRouter(
    prefix="/vocab",
    tags=["Vocabulary SRS"],
)


class VocabSummaryResponse(BaseModel):
    total_cards: int
    due_count: int
    learning_count: int
    mastered_count: int


class VocabCardPublic(BaseModel):
    id: int
    word: str
    phonetic: str | None = None
    part_of_speech: str | None = None
    meaning: str
    example: str | None = None
    note: str | None = None
    repetition: int
    interval_days: int
    ease_factor: float
    next_review_at: float
    last_reviewed_at: float | None = None
    created_at: float
    is_due: bool
    is_mastered: bool


class VocabListResponse(BaseModel):
    total: int
    items: list[VocabCardPublic]


class VocabReviewQueueResponse(BaseModel):
    total_due: int
    items: list[VocabCardPublic]


class VocabCreateRequest(BaseModel):
    word: str = Field(..., min_length=1, max_length=120)
    meaning: str = Field(..., min_length=1, max_length=500)
    phonetic: str | None = Field(default=None, max_length=100)
    part_of_speech: str | None = Field(default=None, max_length=50)
    example: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=1000)


class VocabUpdateRequest(BaseModel):
    meaning: str | None = Field(default=None, min_length=1, max_length=500)
    phonetic: str | None = Field(default=None, max_length=100)
    part_of_speech: str | None = Field(default=None, max_length=50)
    example: str | None = Field(default=None, max_length=1000)
    note: str | None = Field(default=None, max_length=1000)


class VocabReviewRequest(BaseModel):
    rating: Literal["again", "hard", "good", "easy"]


@router.get(
    "/summary",
    response_model=VocabSummaryResponse,
    summary="Get vocabulary SRS summary metrics",
)
def read_vocab_summary(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VocabSummaryResponse:
    return VocabSummaryResponse(**get_vocab_summary(db, user_id=current_user.id))


@router.get(
    "/review-queue",
    response_model=VocabReviewQueueResponse,
    summary="Get vocabulary cards due for spaced repetition review",
)
def read_vocab_review_queue(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> VocabReviewQueueResponse:
    return VocabReviewQueueResponse(
        **get_review_queue(db, user_id=current_user.id, limit=limit)
    )


@router.get(
    "/export/anki",
    summary="Export the current user's vocabulary cards as an Anki-compatible CSV file",
)
def export_vocab_anki_endpoint(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    status_filter: Annotated[
        Literal["all", "due", "learning", "mastered"],
        Query(alias="status"),
    ] = "all",
) -> Response:
    csv_bytes = export_vocab_anki_csv(
        db,
        user_id=current_user.id,
        status_filter=status_filter,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="toeic_vocab_anki.csv"'
        },
    )


@router.get(
    "",
    response_model=VocabListResponse,
    summary="List the current user's vocabulary cards",
)
def read_vocab_cards(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    search: Annotated[str | None, Query(max_length=120)] = None,
    status_filter: Annotated[
        Literal["all", "due", "learning", "mastered"],
        Query(alias="status"),
    ] = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> VocabListResponse:
    return VocabListResponse(
        **list_vocab_cards(
            db,
            user_id=current_user.id,
            search=search,
            status_filter=status_filter,
            limit=limit,
        )
    )


@router.post(
    "",
    response_model=VocabCardPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Add a new vocabulary card",
)
def create_vocab_endpoint(
    payload: VocabCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VocabCardPublic:
    try:
        card = create_vocab_card(
            db,
            user_id=current_user.id,
            word=payload.word,
            meaning=payload.meaning,
            phonetic=payload.phonetic,
            part_of_speech=payload.part_of_speech,
            example=payload.example,
            note=payload.note,
        )
    except VocabDuplicateError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None

    return VocabCardPublic(**card)


@router.patch(
    "/{card_id}",
    response_model=VocabCardPublic,
    summary="Update an existing vocabulary card",
)
def update_vocab_endpoint(
    card_id: int,
    payload: VocabUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VocabCardPublic:
    try:
        card = update_vocab_card(
            db,
            user_id=current_user.id,
            card_id=card_id,
            meaning=payload.meaning,
            phonetic=payload.phonetic,
            part_of_speech=payload.part_of_speech,
            example=payload.example,
            note=payload.note,
        )
    except VocabNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None

    return VocabCardPublic(**card)


@router.delete(
    "/{card_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a vocabulary card",
)
def delete_vocab_endpoint(
    card_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Response:
    try:
        delete_vocab_card(db, user_id=current_user.id, card_id=card_id)
    except VocabNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{card_id}/review",
    response_model=VocabCardPublic,
    summary="Submit an SRS review rating for a vocabulary card",
)
def review_vocab_endpoint(
    card_id: int,
    payload: VocabReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VocabCardPublic:
    try:
        card = review_vocab_card(
            db,
            user_id=current_user.id,
            card_id=card_id,
            rating=payload.rating,
        )
    except VocabNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None

    return VocabCardPublic(**card)


class VocabAutofillRequest(BaseModel):
    word: str = Field(..., min_length=1, max_length=120)
    context: str | None = Field(default=None, max_length=1000)


class VocabAutofillResponse(BaseModel):
    word: str
    part_of_speech: str | None = None
    phonetic: str | None = None
    meaning: str
    example: str | None = None
    note: str | None = None


@router.post(
    "/ai-autofill",
    response_model=VocabAutofillResponse,
    summary="Auto-fill vocabulary flashcard fields (POS, IPA, meaning, TOEIC example) with Gemini",
)
def autofill_vocab_endpoint(
    payload: VocabAutofillRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VocabAutofillResponse:
    enforce_ai_rate_and_quota(current_user.id, db=db)
    try:
        filled = autofill_vocab_with_ai(
            word=payload.word,
            context=payload.context,
        )
    except VocabAutofillError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None
    return VocabAutofillResponse(**filled)
