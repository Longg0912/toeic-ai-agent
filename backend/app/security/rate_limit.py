"""Thread-safe sliding-window rate limiting and per-user daily AI quota."""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, status


class SlidingWindowLimiter:
    """In-memory sliding-window rate limiter safe across FastAPI worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_and_record(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Record a hit if within limit.

        Returns (allowed, retry_after_seconds).
        """
        if limit <= 0 or window_seconds <= 0:
            return True, 0

        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                oldest = bucket[0]
                retry_after = max(1, int(math.ceil(window_seconds - (current - oldest))))
                return False, retry_after

            bucket.append(current)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_LIMITER = SlidingWindowLimiter()


def reset_rate_limiters() -> None:
    """Clear all in-memory rate-limit counters (intended for tests)."""
    _LIMITER.reset()


def _is_enabled() -> bool:
    raw = os.getenv("RATE_LIMIT_ENABLED", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def extract_client_ip(request: Request | None) -> str:
    """Return best-effort client IP from FastAPI Request."""
    if request is None:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return str(host) if host else "unknown"


def _enforce(key: str, *, limit: int, window_seconds: int, detail: str) -> None:
    if not _is_enabled():
        return
    allowed, retry_after = _LIMITER.check_and_record(
        key,
        limit=limit,
        window_seconds=window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )


def enforce_login_rate_limit(request: Request | None, email: str) -> None:
    """Limit login attempts per (IP, email) and per IP."""
    ip = extract_client_ip(request)
    norm_email = email.strip().lower()
    per_account_limit = _env_int("RATE_LIMIT_LOGIN_MAX", 20)
    window = _env_int("RATE_LIMIT_LOGIN_WINDOW_SECONDS", 60)

    _enforce(
        f"login:acct:{ip}:{norm_email}",
        limit=per_account_limit,
        window_seconds=window,
        detail="Bạn đã thử đăng nhập quá nhiều lần. Vui lòng thử lại sau ít phút.",
    )
    _enforce(
        f"login:ip:{ip}",
        limit=max(per_account_limit * 3, 60),
        window_seconds=window,
        detail="Quá nhiều yêu cầu đăng nhập từ địa chỉ này. Vui lòng thử lại sau.",
    )


def enforce_reset_rate_limit(request: Request | None, email: str, action: str) -> None:
    """Limit forgot-password and reset-password requests per (IP, email)."""
    ip = extract_client_ip(request)
    norm_email = email.strip().lower()
    limit = _env_int("RATE_LIMIT_RESET_MAX", 10)
    window = _env_int("RATE_LIMIT_RESET_WINDOW_SECONDS", 900)

    _enforce(
        f"reset:{action}:{ip}:{norm_email}",
        limit=limit,
        window_seconds=window,
        detail="Bạn đã gửi quá nhiều yêu cầu đặt lại mật khẩu. Vui lòng thử lại sau.",
    )


def enforce_ai_rate_and_quota(user_id: int) -> None:
    """Enforce per-minute burst limit and daily Gemini request quota per user."""
    burst_limit = _env_int("RATE_LIMIT_AI_PER_MINUTE", 30)
    daily_quota = _env_int("GEMINI_DAILY_QUOTA_PER_USER", 100)

    _enforce(
        f"ai:burst:{user_id}",
        limit=burst_limit,
        window_seconds=60,
        detail="Bạn đang gửi yêu cầu tới Gia sư AI quá nhanh. Vui lòng chờ một lát.",
    )
    _enforce(
        f"ai:daily:{user_id}",
        limit=daily_quota,
        window_seconds=86_400,
        detail=(
            f"Bạn đã sử dụng hết hạn mức {daily_quota} lượt hỏi Gia sư AI trong ngày hôm nay. "
            "Vui lòng quay lại vào ngày mai."
        ),
    )
