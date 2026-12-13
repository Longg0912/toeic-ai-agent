"""Hardened sliding-window rate limiting and SQLite-persisted daily AI quota."""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session


class SlidingWindowLimiter:
    """Thread-safe in-memory sliding-window rate limiter with periodic stale-key pruning."""

    def __init__(self, *, prune_interval: int = 256) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[int, deque[float]]] = {}
        self._ops = 0
        self._prune_interval = max(16, prune_interval)

    def _prune_stale_locked(self, now: float) -> None:
        stale_keys: list[str] = []
        for key, (win_sec, bucket) in self._buckets.items():
            cutoff = now - win_sec
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale_keys.append(key)
        for key in stale_keys:
            self._buckets.pop(key, None)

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
            self._ops += 1
            if self._ops % self._prune_interval == 0:
                self._prune_stale_locked(current)

            entry = self._buckets.get(key)
            if entry is None:
                bucket: deque[float] = deque()
                self._buckets[key] = (window_seconds, bucket)
            else:
                _, bucket = entry
                self._buckets[key] = (window_seconds, bucket)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                oldest = bucket[0]
                retry_after = max(1, int(math.ceil(window_seconds - (current - oldest))))
                return False, retry_after

            bucket.append(current)
            return True, 0

    def active_key_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._ops = 0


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


def _trusted_proxy_ips() -> frozenset[str]:
    raw = os.getenv("TRUSTED_PROXY_IPS", "").strip()
    if not raw:
        return frozenset()
    return frozenset(ip.strip() for ip in raw.split(",") if ip.strip())


def extract_client_ip(request: Request | None) -> str:
    """Return client IP without trusting spoofable X-Forwarded-For headers.

    `X-Forwarded-For` is ONLY honored when `request.client.host` is explicitly
    listed in the `TRUSTED_PROXY_IPS` environment variable.
    """
    if request is None:
        return "unknown"

    client = getattr(request, "client", None)
    peer_host = str(getattr(client, "host", "") or "").strip() or "unknown"

    trusted = _trusted_proxy_ips()
    if peer_host in trusted:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            # Walk right-to-left skipping trusted proxies to find the first untrusted client IP
            hops = [h.strip() for h in forwarded.split(",") if h.strip()]
            for hop in reversed(hops):
                if hop not in trusted:
                    return hop
            if hops:
                return hops[0]

    return peer_host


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
    """Limit login attempts per email (IP-independent) and per peer IP."""
    ip = extract_client_ip(request)
    norm_email = email.strip().lower()
    per_account_limit = _env_int("RATE_LIMIT_LOGIN_MAX", 20)
    window = _env_int("RATE_LIMIT_LOGIN_WINDOW_SECONDS", 60)

    # IP-independent email limit blocks distributed / spoofed-IP credential stuffing
    _enforce(
        f"login:email:{norm_email}",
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
    """Limit forgot-password and reset-password requests per email (IP-independent) and per IP."""
    ip = extract_client_ip(request)
    norm_email = email.strip().lower()
    limit = _env_int("RATE_LIMIT_RESET_MAX", 10)
    window = _env_int("RATE_LIMIT_RESET_WINDOW_SECONDS", 900)

    # IP-independent email limit prevents rotating IPs to spam forgot-password / reset attempts
    _enforce(
        f"reset:{action}:email:{norm_email}",
        limit=limit,
        window_seconds=window,
        detail="Bạn đã gửi quá nhiều yêu cầu đặt lại mật khẩu. Vui lòng thử lại sau.",
    )
    _enforce(
        f"reset:{action}:ip:{ip}",
        limit=max(limit * 3, 30),
        window_seconds=window,
        detail="Quá nhiều yêu cầu đặt lại mật khẩu từ địa chỉ này. Vui lòng thử lại sau.",
    )


def _ensure_ai_quota_table(db: Session) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS ai_daily_usage (
                user_id INTEGER NOT NULL,
                usage_date TEXT NOT NULL,
                request_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, usage_date)
            )
            """
        )
    )


def _enforce_persistent_daily_ai_quota(
    db: Session,
    *,
    user_id: int,
    daily_quota: int,
) -> None:
    """Atomically increment and check persistent SQLite daily Gemini quota per user."""
    if daily_quota <= 0:
        return

    _ensure_ai_quota_table(db)
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Ensure row exists without failing on concurrent inserts
    db.execute(
        text(
            """
            INSERT OR IGNORE INTO ai_daily_usage (user_id, usage_date, request_count)
            VALUES (:user_id, :usage_date, 0)
            """
        ),
        {"user_id": user_id, "usage_date": today_utc},
    )

    # Atomic conditional increment: succeeds iff request_count < daily_quota
    updated = db.execute(
        text(
            """
            UPDATE ai_daily_usage
            SET request_count = request_count + 1
            WHERE user_id = :user_id
              AND usage_date = :usage_date
              AND request_count < :daily_quota
            """
        ),
        {
            "user_id": user_id,
            "usage_date": today_utc,
            "daily_quota": daily_quota,
        },
    )
    db.commit()

    if updated.rowcount != 1:
        now_utc = datetime.now(timezone.utc)
        seconds_until_midnight = (
            86_400
            - (now_utc.hour * 3600 + now_utc.minute * 60 + now_utc.second)
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Bạn đã sử dụng hết hạn mức {daily_quota} lượt hỏi Gia sư AI trong ngày hôm nay. "
                "Vui lòng quay lại vào ngày mai."
            ),
            headers={"Retry-After": str(max(60, seconds_until_midnight))},
        )


def enforce_ai_rate_and_quota(user_id: int, db: Session | None = None) -> None:
    """Enforce per-minute burst limit and SQLite-persisted daily Gemini quota per user."""
    if not _is_enabled():
        return

    burst_limit = _env_int("RATE_LIMIT_AI_PER_MINUTE", 30)
    daily_quota = _env_int("GEMINI_DAILY_QUOTA_PER_USER", 100)

    _enforce(
        f"ai:burst:{user_id}",
        limit=burst_limit,
        window_seconds=60,
        detail="Bạn đang gửi yêu cầu tới Gia sư AI quá nhanh. Vui lòng chờ một lát.",
    )

    if db is not None:
        _enforce_persistent_daily_ai_quota(
            db,
            user_id=user_id,
            daily_quota=daily_quota,
        )
    else:
        _enforce(
            f"ai:daily:{user_id}",
            limit=daily_quota,
            window_seconds=86_400,
            detail=(
                f"Bạn đã sử dụng hết hạn mức {daily_quota} lượt hỏi Gia sư AI trong ngày hôm nay. "
                "Vui lòng quay lại vào ngày mai."
            ),
        )
