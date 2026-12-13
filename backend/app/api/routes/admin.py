"""Admin API endpoints with strict role-based access control (RBAC)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import Question, QuestionOption, QuizSession, Skill, User
from backend.app.security.password import hash_password
from backend.app.services.question_generator_service import (
    generate_missing_part5_questions,
)
from backend.app.services.registration import find_user_by_email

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


class AdminUserCreateRequest(BaseModel):
    email: EmailStr
    password: SecretStr = Field(..., min_length=12, max_length=128)
    role: Literal["student", "admin"] = "student"
    is_active: bool = True


class AdminUserUpdateRequest(BaseModel):
    role: Literal["student", "admin"] | None = None
    is_active: bool | None = None


class AdminResetPasswordRequest(BaseModel):
    new_password: SecretStr = Field(..., min_length=12, max_length=128)


class AdminQuestionOptionInput(BaseModel):
    option_key: Literal["A", "B", "C", "D"]
    content: str = Field(..., min_length=1, max_length=2000)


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


class AdminQuestionCreateRequest(BaseModel):
    part: Literal[5, 6, 7] = 5
    content: str = Field(..., min_length=5, max_length=5000)
    options: list[AdminQuestionOptionInput] = Field(..., min_length=4, max_length=4)
    correct_option_key: Literal["A", "B", "C", "D"]
    difficulty: int | None = Field(default=3, ge=1, le=5)
    explanation: str | None = Field(default=None, max_length=5000)
    review_status: Literal["draft", "pending_review", "approved", "rejected"] = "approved"


class AdminQuestionUpdateRequest(BaseModel):
    part: Literal[5, 6, 7] | None = None
    content: str | None = Field(default=None, min_length=5, max_length=5000)
    options: list[AdminQuestionOptionInput] | None = Field(
        default=None, min_length=4, max_length=4
    )
    correct_option_key: Literal["A", "B", "C", "D"] | None = None
    difficulty: int | None = Field(default=None, ge=1, le=5)
    explanation: str | None = Field(default=None, max_length=5000)
    review_status: Literal["draft", "pending_review", "approved", "rejected"] | None = None


class AdminQuestionReviewRequest(BaseModel):
    review_status: Literal["draft", "pending_review", "approved", "rejected"]


def _serialize_question(q: Question) -> AdminQuestionPublic:
    return AdminQuestionPublic(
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


def _compute_question_hash(part: int, content: str, options: list[tuple[str, str]]) -> str:
    normalized = f"{part}|{content.strip()}|" + "|".join(
        f"{k}:{v.strip()}" for k, v in sorted(options)
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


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


@router.post(
    "/users",
    response_model=AdminUserPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user account as administrator",
)
def create_admin_user(
    payload: AdminUserCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminUserPublic:
    email = str(payload.email).strip().lower()
    if find_user_by_email(db, email) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email này đã được đăng ký.",
        )

    user = User(
        email=email,
        password_hash=hash_password(payload.password.get_secret_value()),
        role=payload.role,
        is_active=payload.is_active,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email này đã được đăng ký.",
        ) from None

    db.refresh(user)
    return AdminUserPublic(
        id=user.id,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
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


@router.post(
    "/users/{user_id}/reset-password",
    status_code=status.HTTP_200_OK,
    summary="Reset a user's password directly as administrator",
)
def reset_admin_user_password(
    user_id: int,
    payload: AdminResetPasswordRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> dict[str, str]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    user.password_hash = hash_password(payload.new_password.get_secret_value())
    db.commit()
    return {"message": f"Đã đặt lại mật khẩu cho {user.email}."}


@router.get(
    "/questions",
    response_model=AdminQuestionListResponse,
    summary="List questions for administrative management",
)
def list_admin_questions(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    search: Annotated[str | None, Query(max_length=200)] = None,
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
    if search and search.strip():
        filters.append(func.lower(Question.content).contains(search.strip().lower()))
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

    return AdminQuestionListResponse(
        total=int(total),
        items=[_serialize_question(q) for q in questions],
    )


@router.post(
    "/questions",
    response_model=AdminQuestionPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new TOEIC question as administrator",
)
def create_admin_question(
    payload: AdminQuestionCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminQuestionPublic:
    keys = {opt.option_key for opt in payload.options}
    if keys != {"A", "B", "C", "D"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Cần cung cấp đủ 4 đáp án A, B, C, D.",
        )

    cleaned_content = payload.content.strip()
    cleaned_options = [(opt.option_key, opt.content.strip()) for opt in payload.options]
    if not cleaned_content or any(not text for _, text in cleaned_options):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Nội dung câu hỏi và các đáp án không được để trống.",
        )

    content_hash = _compute_question_hash(payload.part, cleaned_content, cleaned_options)

    question = Question(
        part=payload.part,
        content=cleaned_content,
        explanation=payload.explanation.strip() if payload.explanation else None,
        correct_option_key=payload.correct_option_key,
        difficulty=payload.difficulty,
        review_status=payload.review_status,
        source_type="original",
        usage_permission_status="granted",
        visibility="public",
        content_hash=content_hash,
    )
    db.add(question)
    db.flush()

    for key, text in cleaned_options:
        db.add(QuestionOption(question_id=question.id, option_key=key, content=text))

    db.commit()
    created = db.scalar(
        select(Question)
        .where(Question.id == question.id)
        .options(selectinload(Question.options))
    )
    assert created is not None
    return _serialize_question(created)


@router.patch(
    "/questions/{question_id}",
    response_model=AdminQuestionPublic,
    summary="Edit a question's content, options, answer key, or review status",
)
def update_admin_question(
    question_id: int,
    payload: AdminQuestionUpdateRequest,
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

    if payload.part is not None:
        question.part = payload.part
    if payload.content is not None:
        cleaned = payload.content.strip()
        if not cleaned:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Nội dung câu hỏi không được để trống.",
            )
        question.content = cleaned
    if payload.correct_option_key is not None:
        question.correct_option_key = payload.correct_option_key
    if payload.difficulty is not None:
        question.difficulty = payload.difficulty
    if payload.explanation is not None:
        question.explanation = payload.explanation.strip() or None
    if payload.review_status is not None:
        question.review_status = payload.review_status

    if payload.options is not None:
        keys = {opt.option_key for opt in payload.options}
        if keys != {"A", "B", "C", "D"}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Cần cung cấp đủ 4 đáp án A, B, C, D.",
            )
        opt_map = {opt.option_key: opt.content.strip() for opt in payload.options}
        if any(not v for v in opt_map.values()):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Nội dung các đáp án không được để trống.",
            )
        existing_by_key = {opt.option_key: opt for opt in question.options}
        for key, text in opt_map.items():
            if key in existing_by_key:
                existing_by_key[key].content = text
            else:
                db.add(QuestionOption(question_id=question.id, option_key=key, content=text))

    current_opts = [(o.option_key, o.content) for o in question.options]
    question.content_hash = _compute_question_hash(question.part, question.content, current_opts)

    db.commit()
    db.refresh(question)
    updated = db.scalar(
        select(Question)
        .where(Question.id == question.id)
        .options(selectinload(Question.options))
    )
    assert updated is not None
    return _serialize_question(updated)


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
    return _serialize_question(question)


@router.delete(
    "/questions/{question_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a question if it has not been used in quiz sessions",
)
def delete_admin_question(
    question_id: int,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> Response:
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )

    db.delete(question)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Không thể xóa câu hỏi đã xuất hiện trong bài thi. Hãy chuyển trạng thái sang 'rejected' để ẩn khỏi ngân hàng đề.",
        ) from None

    return Response(status_code=status.HTTP_204_NO_CONTENT)


class AdminSkillPublic(BaseModel):
    id: int
    code: str
    name: str
    category: str


class AdminSkillListResponse(BaseModel):
    total: int
    items: list[AdminSkillPublic]


class AdminGenerateQuestionsRequest(BaseModel):
    skill_code: str | None = Field(default=None, max_length=64)
    count: int = Field(default=5, ge=1, le=10)
    verify_with_ai: bool = Field(
        default=True,
        description="Run independent Gemini verification to keep only single-answer unambiguous items.",
    )


class AdminGenerateQuestionsResponse(BaseModel):
    requested_count: int
    created_count: int
    review_status: Literal["pending_review"] = "pending_review"
    items: list[AdminQuestionPublic]


@router.get(
    "/skills",
    response_model=AdminSkillListResponse,
    summary="List available TOEIC skills for Admin authoring and AI generation",
)
def list_admin_skills(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminSkillListResponse:
    skills = db.scalars(select(Skill).order_by(Skill.category.asc(), Skill.code.asc())).all()
    return AdminSkillListResponse(
        total=len(skills),
        items=[
            AdminSkillPublic(
                id=s.id,
                code=s.code,
                name=s.name,
                category=s.category,
            )
            for s in skills
        ],
    )


@router.post(
    "/questions/generate",
    response_model=AdminGenerateQuestionsResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a batch of Part 5 AI questions into pending_review for Admin approval",
)
def generate_admin_questions(
    payload: AdminGenerateQuestionsRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
) -> AdminGenerateQuestionsResponse:
    cleaned_skill = payload.skill_code.strip() if payload.skill_code and payload.skill_code.strip() else None
    if cleaned_skill is not None:
        exists = db.scalar(select(Skill.id).where(Skill.code == cleaned_skill))
        if exists is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy kỹ năng '{cleaned_skill}'.",
            )

    created = generate_missing_part5_questions(
        db,
        needed_count=payload.count,
        skill_code=cleaned_skill,
        verify_with_ai=payload.verify_with_ai,
    )
    db.commit()

    created_ids = [q.id for q in created]
    loaded: list[Question] = []
    if created_ids:
        loaded = list(
            db.scalars(
                select(Question)
                .where(Question.id.in_(created_ids))
                .options(selectinload(Question.options))
                .order_by(Question.id.asc())
            ).all()
        )

    return AdminGenerateQuestionsResponse(
        requested_count=payload.count,
        created_count=len(loaded),
        review_status="pending_review",
        items=[_serialize_question(q) for q in loaded],
    )
