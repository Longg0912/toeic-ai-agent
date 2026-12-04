"""Authentication API endpoints.

Routes:
- POST /auth/register
- POST /auth/login
- GET  /auth/me
- POST /auth/forgot-password
- POST /auth/reset-password
"""

from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    status,
)
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlalchemy.orm import Session

from backend.app.api.auth_deps import get_current_user
from backend.app.api.deps import get_db
from backend.app.db.models import User
from backend.app.schemas.auth import (
    UserPublic,
    UserRegisterRequest,
)
from backend.app.schemas.login import (
    TokenResponse,
    UserLoginRequest,
)
from backend.app.services.authentication import (
    InvalidCredentialsError,
    login_user,
)
from backend.app.services.password_reset import (
    InvalidResetCodeError,
    create_password_reset_code,
    reset_user_password,
)
from backend.app.services.registration import (
    EmailAlreadyRegisteredError,
    register_student,
)


router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str
    reset_code: str | None = None


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    reset_code: str = Field(..., min_length=6, max_length=6)
    new_password: SecretStr = Field(..., min_length=12, max_length=128)


class ResetPasswordResponse(BaseModel):
    message: str


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Register a student account",
)
def register_user(
    registration_data: UserRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
) -> UserPublic:
    """Register a student account and return public data."""

    try:
        return register_student(
            session=db,
            registration_data=registration_data,
        )

    except EmailAlreadyRegisteredError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered.",
        ) from None


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Log in and obtain an access token",
)
def login_endpoint(
    login_data: UserLoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """Authenticate a student and return a signed JWT."""

    try:
        token_response = login_user(
            session=db,
            login_data=login_data,
        )

    except InvalidCredentialsError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={
                "WWW-Authenticate": "Bearer",
            },
        ) from None

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"

    return token_response


@router.get(
    "/me",
    response_model=UserPublic,
    status_code=status.HTTP_200_OK,
    summary="Get the current authenticated user",
)
def read_current_user(
    current_user: Annotated[
        User,
        Depends(get_current_user),
    ],
) -> UserPublic:
    """Return public information about the authenticated user."""

    return UserPublic(
        id=current_user.id,
        email=current_user.email,
        role=current_user.role,
        is_active=current_user.is_active,
    )


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    status_code=status.HTTP_200_OK,
    summary="Request a password reset code",
)
def forgot_password_endpoint(
    payload: ForgotPasswordRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ForgotPasswordResponse:
    """Generate a short-lived 6-digit password reset code."""

    code = create_password_reset_code(
        session=db,
        email=str(payload.email),
    )

    return ForgotPasswordResponse(
        message="Nếu email đã được đăng ký, mã xác nhận đặt lại mật khẩu đã được tạo.",
        reset_code=code,
    )


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset password using a verification code",
)
def reset_password_endpoint(
    payload: ResetPasswordRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ResetPasswordResponse:
    """Verify the reset code and update the account password."""

    try:
        reset_user_password(
            session=db,
            email=str(payload.email),
            reset_code=payload.reset_code,
            new_password=payload.new_password.get_secret_value(),
        )
    except InvalidResetCodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    return ResetPasswordResponse(
        message="Đặt lại mật khẩu thành công. Bạn có thể đăng nhập bằng mật khẩu mới."
    )
