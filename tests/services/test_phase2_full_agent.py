"""Tests for Phase 2 Full Agent upgrades:
- Hybrid Search (Vector + Lexical RRF) in Global RAG
- Streaming SSE (/tutor/chat/stream) + Agent Tool Trace
- Human-in-the-loop (HITL) confirmation & cancellation + user isolation
- Proactive Daily Check-in (/tutor/proactive-checkin)
- Secure Admin CLI (scripts/create_admin.py)
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    QuizSession,
    StudentProfile,
    StudyPlan,
    StudyPlanTask,
    User,
)
from backend.app.main import app
from backend.app.services.retrieval_service import RetrievalService
from backend.app.services.vector_store import VectorSearchResult
from scripts.create_admin import upsert_admin_user


def _setup_test_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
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
    return TestClient(app), TestingSessionLocal


def _register_and_login(client: TestClient, email: str) -> str:
    password = "Phase2AgentPass@2026"
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def test_hybrid_search_boosts_exact_grammar_keyword_over_weak_vector_match() -> None:
    """Lexical/BM25 RRF fusion promotes exact grammar keyword matches (e.g., inversion with hardly)."""

    class FakeEmbed:
        def embed_queries(self, texts):
            return [[0.1, 0.2, 0.3]]

    class FakeStore:
        def search(self, **kwargs):
            return [
                VectorSearchResult(
                    vector_id="v-generic",
                    content="General verb tense overview.",
                    metadata={"document_id": "1"},
                    distance=0.08,
                ),
                VectorSearchResult(
                    vector_id="v-exact",
                    content="Inversion with hardly: Hardly had the meeting started when the alarm rang.",
                    metadata={"document_id": "1"},
                    distance=0.14,
                ),
            ]

    def _row(vid, content):
        ch = SimpleNamespace(
            vector_id=vid,
            document_id=1,
            chunk_index=0,
            content=content,
            page_number=5,
        )
        doc = SimpleNamespace(
            id=1,
            title="TOEIC Grammar Handbook",
            original_filename="grammar.pdf",
            source_name="Internal",
            source_reference=None,
            source_license="Owned",
            processing_status="indexed",
            usage_permission_status="granted",
        )
        return ch, doc

    db = MagicMock()
    db.execute.return_value.all.return_value = [
        _row("v-generic", "General English verb tenses and basic sentence structure."),
        _row("v-exact", "Inversion with hardly: Hardly had the meeting started when the alarm rang."),
    ]

    service = RetrievalService(
        embedding_service=FakeEmbed(),
        vector_store=FakeStore(),
        hybrid_rerank=True,
    )
    results = service.retrieve(db=db, query="inversion with hardly", top_k=2)

    assert len(results) == 2
    assert "Hardly had" in results[0].content
    assert results[0].hybrid_score is not None
    assert results[0].hybrid_score > results[1].hybrid_score


def test_streaming_sse_tool_trace_and_hitl_confirmation_flow(monkeypatch) -> None:
    """Verify SSE streaming, Tool Trace, HITL queueing, confirmation, cancellation, and isolation."""
    client, SessionLocal = _setup_test_env()
    try:
        token_a = _register_and_login(client, "hitl_a@example.com")
        token_b = _register_and_login(client, "hitl_b@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

        # Fake Gemini client: round 1 calls update_target_score(850), round 2 returns final text
        call_counter = {"n": 0}

        class FakeModels:
            def generate_content(self, **kwargs):
                call_counter["n"] += 1
                if call_counter["n"] == 1:
                    fn_call = SimpleNamespace(
                        name="update_target_score",
                        args={"target_score": 850},
                    )
                    part = SimpleNamespace(function_call=fn_call, text=None)
                    content = SimpleNamespace(role="model", parts=[part])
                    return SimpleNamespace(
                        candidates=[SimpleNamespace(content=content)],
                        text="",
                    )
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[]))],
                    text="Tôi đã chuẩn bị đề xuất cập nhật mục tiêu TOEIC lên 850. Vui lòng bấm Xác nhận thực thi bên dưới.",
                )

        class FakeGenAIClient:
            def __init__(self, api_key: str):
                self.models = FakeModels()

        import backend.app.services.gemini_tutor as gemini_tutor_mod
        monkeypatch.setattr(gemini_tutor_mod.genai, "Client", FakeGenAIClient)

        # 1. Stream chat with require_action_confirmation=True
        resp = client.post(
            "/tutor/chat/stream",
            headers=headers_a,
            json={
                "message": "Đổi mục tiêu TOEIC của tôi sang 850",
                "require_action_confirmation": True,
            },
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]

        events = []
        for line in resp.text.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

        event_types = [e["type"] for e in events]
        assert "status" in event_types
        assert "tool_call" in event_types
        assert "pending_action" in event_types
        assert "token" in event_types
        assert "done" in event_types

        done_ev = next(e for e in events if e["type"] == "done")
        assert len(done_ev["tool_trace"]) == 1
        assert done_ev["tool_trace"][0]["status"] == "awaiting_confirmation"
        assert len(done_ev["pending_actions"]) == 1
        action_id = done_ev["pending_actions"][0]["id"]

        # DB must NOT be mutated before user confirms!
        with SessionLocal() as db:
            user_a = db.query(User).filter(User.email == "hitl_a@example.com").one()
            assert db.get(StudentProfile, user_a.id) is None

        # 2. User B cannot see or confirm User A's pending action
        assert client.get("/tutor/actions/pending", headers=headers_b).json()["total"] == 0
        assert client.post(f"/tutor/actions/{action_id}/confirm", headers=headers_b).status_code == 404

        # 3. User A confirms -> DB updates to 850
        confirm = client.post(f"/tutor/actions/{action_id}/confirm", headers=headers_a)
        assert confirm.status_code == 200
        assert confirm.json()["status"] == "executed"
        assert confirm.json()["result"]["target_score"] == 850

        with SessionLocal() as db:
            user_a = db.query(User).filter(User.email == "hitl_a@example.com").one()
            profile = db.get(StudentProfile, user_a.id)
            assert profile is not None
            assert profile.target_score == 850

        # Confirming again returns 409 Conflict
        assert client.post(f"/tutor/actions/{action_id}/confirm", headers=headers_a).status_code == 409
    finally:
        app.dependency_overrides.clear()


def test_proactive_checkin_detects_inactivity_vocab_and_overdue_tasks() -> None:
    client, SessionLocal = _setup_test_env()
    try:
        token = _register_and_login(client, "proactive@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        # Add 1 due vocab card
        v_resp = client.post(
            "/vocab",
            headers=headers,
            json={"word": "itinerary", "meaning": "lịch trình công tác"},
        )
        assert v_resp.status_code == 201

        # Seed a quiz submitted 5 days ago + an active study plan with an overdue task
        with SessionLocal() as db:
            user = db.query(User).filter(User.email == "proactive@example.com").one()
            five_days_ago = datetime.now(timezone.utc) - timedelta(days=5)
            db.add(
                QuizSession(
                    user_id=user.id,
                    status="submitted",
                    started_at=five_days_ago,
                    finished_at=five_days_ago,
                )
            )
            today = date.today()
            plan = StudyPlan(
                user_id=user.id,
                title="TOEIC 750 Plan",
                target_score=750,
                start_date=today - timedelta(days=7),
                end_date=today + timedelta(days=20),
                daily_minutes=45,
                status="active",
            )
            db.add(plan)
            db.flush()
            db.add(
                StudyPlanTask(
                    study_plan_id=plan.id,
                    task_type="practice",
                    scheduled_date=today - timedelta(days=1),
                    estimated_minutes=30,
                    target_question_count=10,
                    status="pending",
                )
            )
            db.commit()

        resp = client.get("/tutor/proactive-checkin", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["days_inactive"] >= 4
        assert data["vocab_due_count"] == 1
        assert data["overdue_tasks_count"] == 1
        codes = {rec["code"] for rec in data["recommendations"]}
        assert "inactivity_nudge" in codes
        assert "vocab_srs_due" in codes
        assert "study_plan_tasks" in codes
    finally:
        app.dependency_overrides.clear()


def test_secure_create_admin_cli_upserts_and_validates() -> None:
    _, SessionLocal = _setup_test_env()
    try:
        with pytest.raises(ValueError):
            upsert_admin_user(
                email="invalid-email",
                password="StrongPassword@2026",
                session_factory=SessionLocal,
            )

        with pytest.raises(ValueError):
            upsert_admin_user(
                email="admin@example.com",
                password="short",
                session_factory=SessionLocal,
            )

        user, created = upsert_admin_user(
            email="Admin@Example.com",
            password="StrongAdminPass@2026",
            session_factory=SessionLocal,
        )
        assert created is True
        assert user.email == "admin@example.com"
        assert user.role == "admin"
        assert user.is_active is True

        user2, created2 = upsert_admin_user(
            email="admin@example.com",
            password="NewStrongAdminPass@2026",
            session_factory=SessionLocal,
        )
        assert created2 is False
        assert user2.id == user.id
    finally:
        app.dependency_overrides.clear()
