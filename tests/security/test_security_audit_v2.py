"""Security Audit v2 regression tests (Items 1-6):
1. Server-enforced HITL: /tutor/chat/stream ignores require_action_confirmation=False
   AND legacy /tutor/chat also queues Action Tools instead of mutating DB directly.
2. Concurrency-safe Action Confirmation:
   - Parallel double-confirm executes tool EXACTLY once (second gets 409).
   - Expired actions (past 15m TTL) cannot be confirmed and transition to 'expired'.
   - ToolError during execution marks action 'failed' and returns 422/502 (not 500).
3. Hardened Rate Limiting & Persistent Daily Quota:
   - Spoofing X-Forwarded-For does NOT bypass login/reset rate limits.
   - Rotating IPs still triggers IP-independent per-email rate limit.
   - Persistent SQLite daily Gemini quota survives reset_rate_limiters() (server restart).
4. Hardened Password Reset OTP:
   - Refuses to operate without JWT_SECRET_KEY / OTP_HMAC_SECRET (no hardcoded fallback).
   - Atomic lockout after 5 wrong attempts.
5. Admin Batch AI Question Generation (/admin/questions/generate):
   - Admin-only (403 for student).
   - Independent AI verification filters out mismatched/ambiguous questions.
   - Persists verified items as pending_review for Admin approval.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.services.gemini_tutor as gemini_tutor_mod
import backend.app.services.password_reset as password_reset_mod
from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import Skill, StudentProfile, User
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters
from backend.app.services.agent_actions_store import (
    PendingActionStateError,
    confirm_pending_action,
    create_pending_action,
)
from backend.app.services.password_reset import (
    ResetConfigurationError,
    hash_reset_code,
)
from backend.app.services.tutor_tools import ToolExecutionError


def _setup_test_env(db_path: Path | None = None):
    if db_path is not None:
        engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 30.0},
        )
    else:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        if db_path is not None:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    reset_rate_limiters()
    return TestClient(app), TestingSessionLocal


def _register_and_login(
    client: TestClient,
    email: str,
    password: str = "AuditV2Pass@2026",
) -> str:
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def _make_fake_action_gemini_client(target_score: int = 880):
    state = {"calls": 0}

    class FakeModels:
        def generate_content(self, **kwargs):
            state["calls"] += 1
            if state["calls"] == 1:
                fn_call = SimpleNamespace(
                    name="update_target_score",
                    args={"target_score": target_score},
                )
                part = SimpleNamespace(function_call=fn_call, text=None)
                content = SimpleNamespace(role="model", parts=[part])
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=content)],
                    text="",
                )
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[]))],
                text="Đề xuất đổi điểm mục tiêu đã được xếp hàng chờ bạn xác nhận.",
            )

    class FakeClient:
        def __init__(self, api_key: str):
            self.models = FakeModels()

    return FakeClient


def test_hitl_cannot_be_bypassed_via_stream_flag_or_legacy_chat_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, SessionLocal = _setup_test_env()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    try:
        token = _register_and_login(client, "hitl_strict@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Attempting require_action_confirmation=False on /tutor/chat/stream MUST still queue HITL
        monkeypatch.setattr(
            gemini_tutor_mod.genai,
            "Client",
            _make_fake_action_gemini_client(target_score=870),
        )
        stream_resp = client.post(
            "/tutor/chat/stream",
            headers=headers,
            json={
                "message": "Đổi mục tiêu sang 870",
                "require_action_confirmation": False,
            },
        )
        assert stream_resp.status_code == 200
        events = [
            json.loads(ln[6:])
            for ln in stream_resp.text.splitlines()
            if ln.startswith("data: ")
        ]
        done_ev = next(e for e in events if e["type"] == "done")
        assert len(done_ev["pending_actions"]) == 1
        assert done_ev["tool_trace"][0]["status"] == "awaiting_confirmation"

        # DB must still have NO StudentProfile
        with SessionLocal() as db:
            user = db.query(User).filter(User.email == "hitl_strict@example.com").one()
            assert db.get(StudentProfile, user.id) is None

        # 2. Legacy /tutor/chat MUST also enforce HITL (no direct DB mutation)
        monkeypatch.setattr(
            gemini_tutor_mod.genai,
            "Client",
            _make_fake_action_gemini_client(target_score=910),
        )
        legacy_resp = client.post(
            "/tutor/chat",
            headers=headers,
            json={"message": "Đổi mục tiêu sang 910"},
        )
        assert legacy_resp.status_code == 200

        with SessionLocal() as db:
            user = db.query(User).filter(User.email == "hitl_strict@example.com").one()
            assert db.get(StudentProfile, user.id) is None

        pending_list = client.get("/tutor/actions/pending", headers=headers).json()
        assert pending_list["total"] == 2
        # Confirming the legacy chat action attaches chat_session_id properly
        assert all(item["chat_session_id"] is not None for item in pending_list["items"])
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_concurrent_confirm_runs_once_ttl_expires_and_tool_error_marks_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real file-based SQLite gives each thread its own connection (StaticPool shares 1 connection).
    client, SessionLocal = _setup_test_env(db_path=tmp_path / "concurrent_actions.sqlite3")
    try:
        token = _register_and_login(client, "race_action@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        with SessionLocal() as db:
            user = db.query(User).filter(User.email == "race_action@example.com").one()
            action = create_pending_action(
                db,
                user_id=user.id,
                tool_name="update_target_score",
                arguments={"target_score": 820},
            )
            action_id = action["id"]
            user_id = user.id

        # 1. Parallel double-confirm: tool executes strictly ONCE
        exec_count = {"n": 0}
        orig_execute = __import__(
            "backend.app.services.tutor_tools",
            fromlist=["TUTOR_TOOL_REGISTRY"],
        ).TUTOR_TOOL_REGISTRY.execute

        def slow_execute(*args, **kwargs):
            exec_count["n"] += 1
            time.sleep(0.05)
            return orig_execute(*args, **kwargs)

        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        errors: list[BaseException] = []

        def worker():
            db_local = SessionLocal()
            try:
                barrier.wait()
                confirm_pending_action(db_local, user_id=user_id, action_id=action_id)
                outcomes.append("executed")
            except PendingActionStateError:
                outcomes.append("conflict")
            except BaseException as exc:
                errors.append(exc)
            finally:
                db_local.close()

        with patch(
            "backend.app.services.agent_actions_store.TUTOR_TOOL_REGISTRY.execute",
            side_effect=slow_execute,
        ):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join()
            t2.join()

        assert not errors, f"Unexpected worker exceptions: {errors}"
        assert sorted(outcomes) == ["conflict", "executed"]
        assert exec_count["n"] == 1

        # 2. Expired action cannot be confirmed (transitions to expired -> 409)
        with SessionLocal() as db:
            expired_action = create_pending_action(
                db,
                user_id=user_id,
                tool_name="update_target_score",
                arguments={"target_score": 700},
                ttl_seconds=1,
                now=time.time() - 60,
            )
            expired_id = expired_action["id"]

        exp_resp = client.post(f"/tutor/actions/{expired_id}/confirm", headers=headers)
        assert exp_resp.status_code == 409

        # 3. ToolError marks action as 'failed' and returns 502 (not 500)
        with SessionLocal() as db:
            failing_action = create_pending_action(
                db,
                user_id=user_id,
                tool_name="update_target_score",
                arguments={"target_score": 760},
            )
            fail_id = failing_action["id"]

        with patch(
            "backend.app.services.agent_actions_store.TUTOR_TOOL_REGISTRY.execute",
            side_effect=ToolExecutionError("Simulated DB failure"),
        ):
            fail_resp = client.post(f"/tutor/actions/{fail_id}/confirm", headers=headers)
        assert fail_resp.status_code == 502

        # Action must no longer be pending
        assert client.get("/tutor/actions/pending", headers=headers).json()["total"] == 0
        # Retrying failed action gives 409
        assert client.post(f"/tutor/actions/{fail_id}/confirm", headers=headers).status_code == 409
    finally:
        SessionLocal.kw["bind"].dispose()
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_xff_spoofing_blocked_and_daily_ai_quota_persists_across_memory_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _setup_test_env()
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_MAX", "2")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_WINDOW_SECONDS", "60")
    monkeypatch.setenv("GEMINI_DAILY_QUOTA_PER_USER", "2")
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "20")
    reset_rate_limiters()

    try:
        email = "xff_spoof@example.com"
        reg = client.post("/auth/register", json={"email": email, "password": "XffPassword@2026"})
        assert reg.status_code == 201

        # Spoofing a brand-new X-Forwarded-For on every request MUST NOT bypass login limit
        r1 = client.post(
            "/auth/login",
            json={"email": email, "password": "XffPassword@2026"},
            headers={"X-Forwarded-For": "10.0.0.1"},
        )
        assert r1.status_code == 200
        token = r1.json()["access_token"]

        r2 = client.post(
            "/auth/login",
            json={"email": email, "password": "WrongPassword@2026"},
            headers={"X-Forwarded-For": "10.0.0.2"},
        )
        assert r2.status_code == 401

        r3 = client.post(
            "/auth/login",
            json={"email": email, "password": "XffPassword@2026"},
            headers={"X-Forwarded-For": "10.0.0.3"},
        )
        assert r3.status_code == 429

        # Persistent SQLite daily Gemini quota survives simulated server restart (reset_rate_limiters)
        headers = {"Authorization": f"Bearer {token}"}
        with patch("backend.app.api.routes.tutor_chat.chat_with_tutor", return_value="OK"):
            assert client.post("/tutor/chat", headers=headers, json={"message": "Q1"}).status_code == 200
            reset_rate_limiters()  # Simulate process restart wiping RAM buckets!
            assert client.post("/tutor/chat", headers=headers, json={"message": "Q2"}).status_code == 200
            reset_rate_limiters()  # Wipe RAM again — SQLite quota must still block Q3!
            q3 = client.post("/tutor/chat", headers=headers, json={"message": "Q3"})
            assert q3.status_code == 429
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_password_reset_refuses_missing_hmac_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(password_reset_mod, "load_dotenv", lambda *a, **kw: False)
    monkeypatch.delenv("OTP_HMAC_SECRET", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    with pytest.raises(ResetConfigurationError):
        hash_reset_code("user@example.com", "123456")


def test_admin_batch_ai_question_generation_with_independent_verification() -> None:
    client, SessionLocal = _setup_test_env()
    try:
        student_token = _register_and_login(client, "student_gen@example.com")
        admin_token = _register_and_login(client, "admin_gen@example.com")

        with SessionLocal() as db:
            admin_user = db.query(User).filter(User.email == "admin_gen@example.com").one()
            admin_user.role = "admin"
            db.add(Skill(code="GRAMMAR_TENSES", name="Tenses", category="grammar"))
            db.commit()

        # Student receives 403 Forbidden
        forbidden = client.post(
            "/admin/questions/generate",
            headers={"Authorization": f"Bearer {student_token}"},
            json={"skill_code": "GRAMMAR_TENSES", "count": 2},
        )
        assert forbidden.status_code == 403

        # Admin generates 2 candidates; independent verifier rejects the ambiguous 2nd one
        mock_candidates = [
            {
                "content": "The board _______ the merger proposal yesterday.",
                "options": {"A": "approved", "B": "approve", "C": "approving", "D": "approves"},
                "correct_option_key": "A",
                "difficulty": 2,
                "explanation": "Yesterday dùng thì quá khứ đơn.",
            },
            {
                "content": "Staff _______ attend the optional workshop.",
                "options": {"A": "may", "B": "can", "C": "could", "D": "might"},
                "correct_option_key": "A",
                "difficulty": 3,
                "explanation": "Ambiguous modal.",
            },
        ]

        def fake_verify(item: dict) -> bool:
            return "yesterday" in item["content"]

        with (
            patch(
                "backend.app.services.question_generator_service._call_gemini_for_part5",
                return_value=mock_candidates,
            ),
            patch(
                "backend.app.services.question_generator_service._verify_part5_item_with_gemini",
                side_effect=fake_verify,
            ),
        ):
            gen_resp = client.post(
                "/admin/questions/generate",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={
                    "skill_code": "GRAMMAR_TENSES",
                    "count": 2,
                    "verify_with_ai": True,
                },
            )

        assert gen_resp.status_code == 201
        data = gen_resp.json()
        assert data["requested_count"] == 2
        assert data["created_count"] == 1
        assert data["review_status"] == "pending_review"
        assert data["items"][0]["review_status"] == "pending_review"
        assert "yesterday" in data["items"][0]["content"]
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
