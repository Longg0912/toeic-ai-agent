"""Tests for /vocab/* Vocabulary Notebook and SM-2 Spaced Repetition."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.main import app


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
    return TestClient(app)


def _register_and_login(client: TestClient, email: str) -> str:
    password = "VocabPassword@2026"
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def test_vocab_srs_end_to_end():
    client = _setup_test_env()
    try:
        token_a = _register_and_login(client, "vocab_a@example.com")
        token_b = _register_and_login(client, "vocab_b@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # 1. Add a new card
        create = client.post(
            "/vocab",
            headers=headers_a,
            json={
                "word": "reimbursement",
                "part_of_speech": "noun",
                "meaning": "sự hoàn tiền",
                "example": "Submit receipts for reimbursement.",
            },
        )
        assert create.status_code == 201
        card_id = create.json()["id"]
        assert create.json()["is_due"] is True

        # 2. Duplicate word for same user returns 409
        dup = client.post(
            "/vocab",
            headers=headers_a,
            json={"word": "Reimbursement", "meaning": "hoàn tiền"},
        )
        assert dup.status_code == 409

        # 3. User B sees 0 cards (strict isolation)
        sum_b = client.get("/vocab/summary", headers=headers_b)
        assert sum_b.status_code == 200
        assert sum_b.json()["total_cards"] == 0

        # 4. Review queue has 1 due card for User A
        queue = client.get("/vocab/review-queue", headers=headers_a)
        assert queue.status_code == 200
        assert queue.json()["total_due"] == 1

        # 5. Rate card as 'good' -> interval becomes 1 day, no longer due
        review_good = client.post(
            f"/vocab/{card_id}/review",
            headers=headers_a,
            json={"rating": "good"},
        )
        assert review_good.status_code == 200
        assert review_good.json()["repetition"] == 1
        assert review_good.json()["interval_days"] == 1
        assert review_good.json()["is_due"] is False

        # 6. Rate card as 'again' -> resets to due immediately
        review_again = client.post(
            f"/vocab/{card_id}/review",
            headers=headers_a,
            json={"rating": "again"},
        )
        assert review_again.status_code == 200
        assert review_again.json()["repetition"] == 0
        assert review_again.json()["interval_days"] == 0
        assert review_again.json()["is_due"] is True

        # 7. Edit & delete card
        edit = client.patch(
            f"/vocab/{card_id}",
            headers=headers_a,
            json={"meaning": "sự bồi hoàn công tác phí"},
        )
        assert edit.status_code == 200
        assert edit.json()["meaning"] == "sự bồi hoàn công tác phí"

        delete = client.delete(f"/vocab/{card_id}", headers=headers_a)
        assert delete.status_code == 204
    finally:
        app.dependency_overrides.clear()
