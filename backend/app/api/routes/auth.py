"""Authentication API endpoints.

Routes:
- POST /auth/register
- POST /auth/login
- GET  /auth/me
- POST /auth/refresh
- GET  /auth/account-settings
- PATCH /auth/account-settings
- POST /auth/change-password
- POST /auth/forgot-password
- POST /auth/reset-password
"""

from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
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
from backend.app.security.jwt_tokens import (
    create_access_token,
    get_jwt_settings,
)
from backend.app.security.rate_limit import (
    enforce_login_rate_limit,
    enforce_reset_rate_limit,
)
from backend.app.services.account_service import (
    AccountValidationError,
    InvalidCurrentPasswordError,
    change_user_password,
    get_account_settings,
    update_account_settings,
)
from backend.app.services.authentication import (
    InvalidCredentialsError,
    login_user,
)
from backend.app.services.email_service import (
    EmailConfigurationError,
    EmailDeliveryError,
    send_password_reset_email,
)
from backend.app.services.password_reset import (
    InvalidResetCodeError,
    ResetConfigurationError,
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
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """Authenticate a student and return a signed JWT."""

    enforce_login_rate_limit(request, str(login_data.email))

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
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Issue a fresh access token for an active authenticated user",
)
def refresh_access_token_endpoint(
    response: Response,
    current_user: Annotated[
        User,
        Depends(get_current_user),
    ],
) -> TokenResponse:
    """Silently extend an active session without requiring re-login."""
    config = get_jwt_settings()
    token = create_access_token(
        current_user.id,
        settings=config,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in=config.access_token_expire_minutes * 60,
    )


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    status_code=status.HTTP_200_OK,
    summary="Send a 6-digit password reset code to the user's email",
)
def forgot_password_endpoint(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> ForgotPasswordResponse:
    """Generate a 6-digit reset code and deliver it via SMTP email."""

    enforce_reset_rate_limit(request, str(payload.email), action="forgot")

    try:
        code = create_password_reset_code(
            session=db,
            email=str(payload.email),
        )
    except ResetConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None

    if code is not None:
        try:
            send_password_reset_email(
                to_email=str(payload.email),
                reset_code=code,
            )
        except EmailConfigurationError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from None
        except EmailDeliveryError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from None

    return ForgotPasswordResponse(
        message=(
            "Nếu email đã được đăng ký, mã xác nhận 6 chữ số đã được gửi "
            "đến hộp thư của bạn (hiệu lực 15 phút)."
        )
    )


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset password using a verification code",
)
def reset_password_endpoint(
    payload: ResetPasswordRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> ResetPasswordResponse:
    """Verify the reset code and update the account password."""

    enforce_reset_rate_limit(request, str(payload.email), action="reset")

    try:
        reset_user_password(
            session=db,
            email=str(payload.email),
            reset_code=payload.reset_code,
            new_password=payload.new_password.get_secret_value(),
        )
    except ResetConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None
    except InvalidResetCodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None

    return ResetPasswordResponse(
        message="Đặt lại mật khẩu thành công. Bạn có thể đăng nhập bằng mật khẩu mới."
    )


class AccountSettingsPublic(BaseModel):
    user_id: int
    email: str
    role: str
    target_score: int | None = None
    timezone: str
    ai_quota_used_today: int
    ai_quota_daily_limit: int
    personal_docs_count: int
    personal_docs_max: int
    personal_storage_used_bytes: int
    personal_storage_max_bytes: int


class AccountSettingsUpdateRequest(BaseModel):
    target_score: int | None = Field(default=None, ge=0, le=495)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class ChangePasswordRequest(BaseModel):
    current_password: SecretStr = Field(..., min_length=1, max_length=128)
    new_password: SecretStr = Field(..., min_length=12, max_length=128)


class ChangePasswordResponse(BaseModel):
    message: str


@router.get(
    "/account-settings",
    response_model=AccountSettingsPublic,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated user's profile settings and quota telemetry",
)
def read_account_settings_endpoint(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AccountSettingsPublic:
    return AccountSettingsPublic(
        **get_account_settings(db, user=current_user)
    )


@router.patch(
    "/account-settings",
    response_model=AccountSettingsPublic,
    status_code=status.HTTP_200_OK,
    summary="Update authenticated user's Reading target score (0-495) and timezone",
)
def update_account_settings_endpoint(
    payload: AccountSettingsUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AccountSettingsPublic:
    update_ts = "target_score" in payload.model_fields_set
    try:
        updated = update_account_settings(
            db,
            user=current_user,
            target_score=payload.target_score,
            update_target_score=update_ts,
            tz_name=payload.timezone,
        )
    except AccountValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    return AccountSettingsPublic(**updated)


@router.post(
    "/change-password",
    response_model=ChangePasswordResponse,
    status_code=status.HTTP_200_OK,
    summary="Change password for the currently authenticated user",
)
def change_password_endpoint(
    payload: ChangePasswordRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> ChangePasswordResponse:
    try:
        change_user_password(
            db,
            user=current_user,
            current_password=payload.current_password.get_secret_value(),
            new_password=payload.new_password.get_secret_value(),
        )
    except InvalidCurrentPasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None
    except AccountValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None

    return ChangePasswordResponse(
        message="Đổi mật khẩu thành công."
    )
