"""Main FastAPI application for the TOEIC Tutor Agent."""

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.app.api.routes.admin import (
    router as admin_router,
)
from backend.app.api.routes.auth import (
    router as auth_router,
)
from backend.app.api.routes.dashboard import (
    router as dashboard_router,
)
from backend.app.api.routes.documents import (
    router as documents_router,
)
from backend.app.api.routes.mistakes import (
    router as mistakes_router,
)
from backend.app.api.routes.questions import (
    router as questions_router,
)
from backend.app.api.routes.quiz_sessions import (
    router as quiz_sessions_router,
)
from backend.app.api.routes.study_plans import (
    router as study_plans_router,
)
from backend.app.api.routes.tutor import (
    router as tutor_router,
)
from backend.app.api.routes.tutor_chat import (
    router as tutor_chat_router,
)
from backend.app.api.routes.vocab import (
    router as vocab_router,
)

app = FastAPI(
    title="TOEIC Tutor Agent API",
    description=(
        "Backend API for the personalized TOEIC learning "
        "and exam preparation system."
    ),
    version="0.1.0",
)


# Register API routers.
app.include_router(auth_router)
app.include_router(questions_router)
app.include_router(quiz_sessions_router)
app.include_router(mistakes_router)
app.include_router(tutor_router)
app.include_router(tutor_chat_router)
app.include_router(study_plans_router)
app.include_router(dashboard_router)
app.include_router(admin_router)
app.include_router(vocab_router)
app.include_router(documents_router)


@app.exception_handler(RequestValidationError)
async def safe_request_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Prevent sensitive input from appearing in validation errors."""

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "detail": "Invalid request data.",
        },
    )


@app.get(
    "/health",
    tags=["System"],
    summary="Check API health",
)
def health_check() -> dict[str, str]:
    """Check whether the API is running."""

    return {"status": "ok"}
