"""API endpoints for Personal RAG document upload, preview, search, and deletion."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import User
from backend.app.schemas.quiz_sessions import QuizSessionCreateResponse
from backend.app.security.rate_limit import enforce_ai_rate_and_quota
from backend.app.services.personal_rag_service import (
    PersonalDocumentQuizError,
    generate_quiz_from_personal_document,
    MAX_UPLOAD_BYTES,
    PersonalDocumentDuplicateError,
    PersonalDocumentNotFoundError,
    PersonalDocumentValidationError,
    delete_personal_document,
    get_personal_document_chunks,
    list_personal_documents,
    search_personal_documents,
    upload_and_index_personal_document,
)

router = APIRouter(
    prefix="/documents/personal",
    tags=["Personal Documents (RAG)"],
)


class PersonalDocumentPublic(BaseModel):
    id: int
    title: str
    original_filename: str
    document_type: str
    processing_status: str
    chunk_count: int
    created_at: datetime


class PersonalDocumentListResponse(BaseModel):
    total: int
    total_chunks: int
    items: list[PersonalDocumentPublic]


class PersonalDocumentChunkPublic(BaseModel):
    chunk_index: int
    page_number: int | None = None
    content: str


class PersonalDocumentChunksResponse(BaseModel):
    document_id: int
    title: str
    original_filename: str
    items: list[PersonalDocumentChunkPublic]


class PersonalDocumentSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=10)
    document_id: int | None = Field(default=None, ge=1)


class PersonalDocumentSearchHit(BaseModel):
    document_id: int
    document_title: str
    original_filename: str
    chunk_index: int
    page_number: int | None = None
    content: str
    score: float


class PersonalDocumentSearchResponse(BaseModel):
    query: str
    total: int
    hits: list[PersonalDocumentSearchHit]


@router.get(
    "",
    response_model=PersonalDocumentListResponse,
    summary="List the authenticated user's personal documents",
)
def read_personal_documents(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> PersonalDocumentListResponse:
    return PersonalDocumentListResponse(
        **list_personal_documents(db, user_id=current_user.id)
    )


UPLOAD_READ_CHUNK_BYTES = 64 * 1024  # 64 KB streaming chunks


def _read_bounded_upload(upload: UploadFile, max_bytes: int) -> bytes:
    """Stream-read an uploaded file with a strict memory cap."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = upload.file.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Kích thước tệp vượt quá giới hạn tối đa 10 MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/upload",
    response_model=PersonalDocumentPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and index a personal study document (PDF, DOCX, TXT, MD, HTML)",
)
def upload_personal_document_endpoint(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    file: UploadFile = File(...),
    title: Annotated[str | None, Form()] = None,
) -> PersonalDocumentPublic:
    """Runs synchronously in FastAPI's worker threadpool so parsing never blocks the event loop."""
    file_bytes = _read_bounded_upload(file, MAX_UPLOAD_BYTES)
    try:
        doc = upload_and_index_personal_document(
            db,
            user_id=current_user.id,
            filename=file.filename or "",
            file_bytes=file_bytes,
            title=title,
        )
    except PersonalDocumentDuplicateError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None
    except PersonalDocumentValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None

    return PersonalDocumentPublic(**doc)


@router.get(
    "/{document_id}/chunks",
    response_model=PersonalDocumentChunksResponse,
    summary="Preview extracted chunks of a personal document",
)
def read_personal_document_chunks(
    document_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> PersonalDocumentChunksResponse:
    try:
        data = get_personal_document_chunks(
            db,
            user_id=current_user.id,
            document_id=document_id,
            limit=limit,
        )
    except PersonalDocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None

    return PersonalDocumentChunksResponse(**data)


@router.post(
    "/search",
    response_model=PersonalDocumentSearchResponse,
    summary="Search inside the authenticated user's personal documents",
)
def search_personal_documents_endpoint(
    payload: PersonalDocumentSearchRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> PersonalDocumentSearchResponse:
    hits = search_personal_documents(
        db,
        user_id=current_user.id,
        query=payload.query,
        top_k=payload.top_k,
        document_id=payload.document_id,
    )
    return PersonalDocumentSearchResponse(
        query=payload.query,
        total=len(hits),
        hits=[PersonalDocumentSearchHit(**hit) for hit in hits],
    )


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a personal document and its indexed chunks",
)
def delete_personal_document_endpoint(
    document_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> Response:
    try:
        delete_personal_document(
            db,
            user_id=current_user.id,
            document_id=document_id,
        )
    except PersonalDocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None

    return Response(status_code=status.HTTP_204_NO_CONTENT)


class PersonalDocumentQuizGenerateRequest(BaseModel):
    question_count: int = Field(default=5, ge=1, le=10)


@router.post(
    "/{document_id}/generate-quiz",
    response_model=QuizSessionCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a private review quiz session directly from a personal document",
)
def generate_quiz_from_personal_document_endpoint(
    document_id: int,
    payload: PersonalDocumentQuizGenerateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> QuizSessionCreateResponse:
    """Create a real TOEIC review quiz grounded in the authenticated user's uploaded document."""
    enforce_ai_rate_and_quota(current_user.id, db=db)
    try:
        return generate_quiz_from_personal_document(
            db,
            user_id=current_user.id,
            document_id=document_id,
            question_count=payload.question_count,
        )
    except PersonalDocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from None
    except PersonalDocumentQuizError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None
