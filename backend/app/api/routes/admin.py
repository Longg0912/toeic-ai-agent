"""Admin API endpoints with strict role-based access control (RBAC)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import Question, QuizSession, User

router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
)


def require_admin(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Ensure the authenticated user has the admin role."""
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required.",
        )
    return current_user


class AdminOverviewResponse(BaseModel):
    total_users: int
    active_users: int
    admin_users: int
    submitted_quiz_sessions: int
    total_questions: int
    ai_generated_questions: int
    questions_by_part: dict[str, int]
    questions_by_review_status: dict[str, int]


class AdminUserPublic(BaseModel):
    id: int
    email: str
    role: str
    is_active: bool
    created_at: datetime


class AdminUserListResponse(BaseModel):
    total: int
    items: list[AdminUserPublic]


class AdminUserUpdateRequest(BaseModel):
    role: Literal["student", "admin"] | None = None
    is_active: bool | None = None


class AdminQuestionOptionPublic(BaseModel):
    option_key: str
    content: str


class AdminQuestionPublic(BaseModel):
    id: int
    part: int
    content: str
    correct_option_key: str
    difficulty: int | None = None
    review_status: str
    source_type: str
    visibility: str
    explanation: str | None = None
    options: list[AdminQuestionOptionPublic]
    created_at: datetime


class AdminQuestionListResponse(BaseModel):
    total: int
    items: list[AdminQuestionPublic]


class AdminQuestionReviewRequest(BaseModel):
    review_status: Literal["draft", "pending_review", "approved", "rejected"]


@router.get(
    "/overview",
    response_model=AdminOverviewResponse,
    summary="Get system-wide metrics for administrators",
)
def read_admin_overview(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminOverviewResponse:
    total_users = db.scalar(select(func.count(User.id))) or 0
    active_users = (
        db.scalar(select(func.count(User.id)).where(User.is_active.is_(True)))
        or 0
    )
    admin_users = (
        db.scalar(select(func.count(User.id)).where(User.role == "admin"))
        or 0
    )
    submitted_sessions = (
        db.scalar(
            select(func.count(QuizSession.id)).where(
                QuizSession.status == "submitted"
            )
        )
        or 0
    )
    total_questions = db.scalar(select(func.count(Question.id))) or 0
    ai_questions = (
        db.scalar(
            select(func.count(Question.id)).where(
                Question.source_type == "ai_generated"
            )
        )
        or 0
    )

    part_rows = db.execute(
        select(Question.part, func.count(Question.id)).group_by(Question.part)
    ).all()
    part_map = {"part_5": 0, "part_6": 0, "part_7": 0}
    for part_val, count_val in part_rows:
        key = f"part_{part_val}"
        if key in part_map:
            part_map[key] = int(count_val)

    status_rows = db.execute(
        select(Question.review_status, func.count(Question.id)).group_by(
            Question.review_status
        )
    ).all()
    status_map = {
        "approved": 0,
        "pending_review": 0,
        "draft": 0,
        "rejected": 0,
    }
    for status_val, count_val in status_rows:
        if status_val in status_map:
            status_map[status_val] = int(count_val)

    return AdminOverviewResponse(
        total_users=int(total_users),
        active_users=int(active_users),
        admin_users=int(admin_users),
        submitted_quiz_sessions=int(submitted_sessions),
        total_questions=int(total_questions),
        ai_generated_questions=int(ai_questions),
        questions_by_part=part_map,
        questions_by_review_status=status_map,
    )


@router.get(
    "/users",
    response_model=AdminUserListResponse,
    summary="List registered users",
)
def list_admin_users(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    search: Annotated[str | None, Query(max_length=120)] = None,
    role: Annotated[Literal["student", "admin"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AdminUserListResponse:
    filters = []
    if search and search.strip():
        filters.append(func.lower(User.email).contains(search.strip().lower()))
    if role is not None:
        filters.append(User.role == role)

    total = db.scalar(select(func.count(User.id)).where(*filters)) or 0
    users = db.scalars(
        select(User)
        .where(*filters)
        .order_by(User.id.desc())
        .limit(limit)
    ).all()

    return AdminUserListResponse(
        total=int(total),
        items=[
            AdminUserPublic(
                id=u.id,
                email=u.email,
                role=u.role,
                is_active=u.is_active,
                created_at=u.created_at,
            )
            for u in users
        ],
    )


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserPublic,
    summary="Update a user's role or active status",
)
def update_admin_user(
    user_id: int,
    payload: AdminUserUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin)],
) -> AdminUserPublic:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    if user.id == admin_user.id:
        if payload.is_active is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bạn không thể tự khóa tài khoản quản trị của chính mình.",
            )
        if payload.role is not None and payload.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bạn không thể tự hạ quyền quản trị của chính mình.",
            )

    if payload.role is not None:
        user.role = payload.role
    if payload.is_active is not None:
        user.is_active = payload.is_active

    db.commit()
    db.refresh(user)

    return AdminUserPublic(
        id=user.id,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
    )


@router.get(
    "/questions",
    response_model=AdminQuestionListResponse,
    summary="List questions for administrative review",
)
def list_admin_questions(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    part: Annotated[int | None, Query(ge=5, le=7)] = None,
    review_status: Annotated[
        Literal["draft", "pending_review", "approved", "rejected"] | None,
        Query(),
    ] = None,
    source_type: Annotated[
        Literal["original", "licensed", "ai_generated", "user_uploaded", "third_party"]
        | None,
        Query(),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AdminQuestionListResponse:
    filters = []
    if part is not None:
        filters.append(Question.part == part)
    if review_status is not None:
        filters.append(Question.review_status == review_status)
    if source_type is not None:
        filters.append(Question.source_type == source_type)

    total = db.scalar(select(func.count(Question.id)).where(*filters)) or 0
    questions = db.scalars(
        select(Question)
        .where(*filters)
        .options(selectinload(Question.options))
        .order_by(Question.id.desc())
        .limit(limit)
    ).all()

    items = [
        AdminQuestionPublic(
            id=q.id,
            part=q.part,
            content=q.content,
            correct_option_key=q.correct_option_key,
            difficulty=q.difficulty,
            review_status=q.review_status,
            source_type=q.source_type,
            visibility=q.visibility,
            explanation=q.explanation,
            options=[
                AdminQuestionOptionPublic(
                    option_key=opt.option_key,
                    content=opt.content,
                )
                for opt in sorted(q.options, key=lambda o: o.option_key)
            ],
            created_at=q.created_at,
        )
        for q in questions
    ]

    return AdminQuestionListResponse(total=int(total), items=items)


@router.patch(
    "/questions/{question_id}/review",
    response_model=AdminQuestionPublic,
    summary="Update a question's review status",
)
def review_admin_question(
    question_id: int,
    payload: AdminQuestionReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminQuestionPublic:
    question = db.scalar(
        select(Question)
        .where(Question.id == question_id)
        .options(selectinload(Question.options))
    )
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )

    question.review_status = payload.review_status
    db.commit()
    db.refresh(question)

    return AdminQuestionPublic(
        id=question.id,
        part=question.part,
        content=question.content,
        correct_option_key=question.correct_option_key,
        difficulty=question.difficulty,
        review_status=question.review_status,
        source_type=question.source_type,
        visibility=question.visibility,
        explanation=question.explanation,
        options=[
            AdminQuestionOptionPublic(
                option_key=opt.option_key,
                content=opt.content,
            )
            for opt in sorted(question.options, key=lambda o: o.option_key)
        ],
        created_at=question.created_at,
    )
