"""Regression & feature tests for UX Top 5 features and critical fixes."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import Question, QuestionOption, Skill, StudyPlanTask
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters
from backend.app.services.vocab_service import predict_sm2_intervals
from frontend.text_selection_component import _normalize_selection_event


def _setup_env():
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
    reset_rate_limiters()
    return TestClient(app), TestingSessionLocal


def _register_and_login(client: TestClient, email: str) -> dict[str, str]:
    r = client.post(
        "/auth/register",
        json={"email": email, "password": "UxTop5StrongPass@2026"},
    )
    assert r.status_code == 201
    login = client.post(
        "/auth/login",
        json={"email": email, "password": "UxTop5StrongPass@2026"},
    )
    assert login.status_code == 200
    data = login.json()
    assert data["expires_in"] >= 7200  # 120 minutes default for 75-min Full Test
    return {"Authorization": f"Bearer {data['access_token']}"}


def test_auth_refresh_extends_session_safely() -> None:
    client, _ = _setup_env()
    try:
        headers = _register_and_login(client, "refresh_user@example.com")
        resp = client.post("/auth/refresh", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["token_type"] == "bearer"
        assert body["expires_in"] >= 7200
        assert body["access_token"]

        me = client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        assert me.status_code == 200
        assert me.json()["email"] == "refresh_user@example.com"
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_quiz_draft_save_restore_owner_isolation_and_clear_on_submit() -> None:
    client, SessionLocal = _setup_env()
    try:
        h1 = _register_and_login(client, "draft_owner@example.com")
        h2 = _register_and_login(client, "draft_other@example.com")

        with SessionLocal() as db:
            q = Question(
                part=5,
                content="The report must be submitted _______ Friday.",
                correct_option_key="A",
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="d" * 64,
                options=[
                    QuestionOption(option_key="A", content="by"),
                    QuestionOption(option_key="B", content="at"),
                    QuestionOption(option_key="C", content="on"),
                    QuestionOption(option_key="D", content="into"),
                ],
            )
            db.add(q)
            db.commit()

        created = client.post(
            "/quiz-sessions",
            headers=h1,
            json={"part": 5, "question_count": 1},
        )
        assert created.status_code == 201
        sess = created.json()
        sid = sess["id"]
        item_id = sess["items"][0]["id"]

        put_resp = client.put(
            f"/quiz-sessions/{sid}/draft",
            headers=h1,
            json={"answers": {str(item_id): "B"}, "flagged_item_ids": [item_id]},
        )
        assert put_resp.status_code == 200
        assert put_resp.json()["answers"] == {str(item_id): "B"}
        assert put_resp.json()["flagged_item_ids"] == [item_id]

        get_resp = client.get(f"/quiz-sessions/{sid}/draft", headers=h1)
        assert get_resp.status_code == 200
        assert get_resp.json()["answers"] == {str(item_id): "B"}
        assert get_resp.json()["flagged_item_ids"] == [item_id]

        other_resp = client.get(f"/quiz-sessions/{sid}/draft", headers=h2)
        assert other_resp.status_code == 404

        sub_resp = client.post(
            f"/quiz-sessions/{sid}/submit",
            headers=h1,
            json={"answers": [{"quiz_item_id": item_id, "selected_option_key": "A"}]},
        )
        assert sub_resp.status_code == 200

        after_resp = client.get(f"/quiz-sessions/{sid}/draft", headers=h1)
        assert after_resp.status_code == 200
        assert after_resp.json()["answers"] == {}
        assert after_resp.json()["flagged_item_ids"] == []
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_today_focus_skip_task_and_cancel_plan() -> None:
    client, SessionLocal = _setup_env()
    try:
        headers = _register_and_login(client, "today_hub@example.com")
        with SessionLocal() as db:
            db.add(Skill(code="GRAMMAR_TENSES", name="Verb Tenses", category="grammar"))
            db.commit()

        today = date.today()
        plan_resp = client.post(
            "/study-plans",
            headers=headers,
            json={
                "title": "Reading 350 Plan",
                "target_score": 350,
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=6)).isoformat(),
                "daily_minutes": 40,
            },
        )
        assert plan_resp.status_code == 201
        plan_id = plan_resp.json()["id"]

        focus_resp = client.get("/dashboard/today-focus", headers=headers)
        assert focus_resp.status_code == 200
        focus = focus_resp.json()
        assert focus["active_plan_id"] == plan_id
        assert len(focus["today_tasks"]) >= 1
        first_task_id = focus["today_tasks"][0]["id"]

        skip_resp = client.post(
            f"/study-plans/{plan_id}/tasks/{first_task_id}/skip",
            headers=headers,
        )
        assert skip_resp.status_code == 200
        assert skip_resp.json()["status"] == "skipped"

        with SessionLocal() as db:
            t_db = db.scalar(select(StudyPlanTask).where(StudyPlanTask.id == first_task_id))
            assert t_db is not None and t_db.status == "skipped"

        cancel_resp = client.post(f"/study-plans/{plan_id}/cancel", headers=headers)
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_vocab_ai_autofill_sm2_preview_mistake_notes_and_selection_action() -> None:
    first_intervals = predict_sm2_intervals(repetition=0, interval_days=0, ease_factor=2.5)
    assert first_intervals == {"again": 0, "hard": 1, "good": 1, "easy": 4}

    second_intervals = predict_sm2_intervals(repetition=1, interval_days=1, ease_factor=2.5)
    assert second_intervals["again"] == 0
    assert second_intervals["hard"] == 3
    assert second_intervals["good"] == 6

    ask_evt = _normalize_selection_event(
        {
            "selected_text": "reimbursement",
            "source_type": "quiz_question",
            "surrounding_text": "Travel reimbursement form.",
            "event_id": "evt-1",
        }
    )
    assert ask_evt is not None and "action" not in ask_evt

    save_evt = _normalize_selection_event(
        {
            "selected_text": "reimbursement",
            "source_type": "quiz_question",
            "surrounding_text": "Travel reimbursement form.",
            "event_id": "evt-2",
            "action": "save_vocab",
        }
    )
    assert save_evt is not None and save_evt["action"] == "save_vocab"

    client, SessionLocal = _setup_env()
    try:
        headers = _register_and_login(client, "vocab_mistake@example.com")

        mocked_fill = {
            "word": "reimbursement",
            "part_of_speech": "noun",
            "phonetic": "/ˌriː.ɪmˈbɜːrs.mənt/",
            "meaning": "sự hoàn tiền, bồi hoàn công tác phí",
            "example": "Submit receipts for travel reimbursement.",
            "note": "Thường đi với 'claim reimbursement'.",
        }
        with patch(
            "backend.app.api.routes.vocab.autofill_vocab_with_ai",
            return_value=mocked_fill,
        ):
            fill_resp = client.post(
                "/vocab/ai-autofill",
                headers=headers,
                json={"word": "reimbursement"},
            )
        assert fill_resp.status_code == 200
        assert fill_resp.json()["meaning"] == "sự hoàn tiền, bồi hoàn công tác phí"

        with SessionLocal() as db:
            q = Question(
                part=5,
                content="Please submit _______ receipts.",
                correct_option_key="B",
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="m" * 64,
                options=[
                    QuestionOption(option_key="A", content="you"),
                    QuestionOption(option_key="B", content="your"),
                    QuestionOption(option_key="C", content="yours"),
                    QuestionOption(option_key="D", content="yourself"),
                ],
            )
            db.add(q)
            db.commit()
            qid = q.id

        qs = client.post("/quiz-sessions", headers=headers, json={"part": 5, "question_count": 1}).json()
        item_id = qs["items"][0]["id"]
        client.post(
            f"/quiz-sessions/{qs['id']}/submit",
            headers=headers,
            json={"answers": [{"quiz_item_id": item_id, "selected_option_key": "A"}]},
        )

        note_resp = client.put(
            f"/mistakes/{qid}/note",
            headers=headers,
            json={"reason_tag": "grammar_gap", "personal_note": "Nhầm đại từ nhân xưng và tính từ sở hữu"},
        )
        assert note_resp.status_code == 200
        assert note_resp.json()["reason_tag"] == "grammar_gap"

        mistakes_list = client.get("/mistakes", headers=headers).json()
        assert mistakes_list["total"] == 1
        assert mistakes_list["items"][0]["reason_tag"] == "grammar_gap"
        assert "tính từ sở hữu" in mistakes_list["items"][0]["personal_note"]
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
