"""Tests for /admin/* RBAC, overview, user management, and question review."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import Question, QuestionOption, User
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
    return TestClient(app), TestingSessionLocal


def _register_and_login(client: TestClient, email: str) -> str:
    password = "AdminPassword@2026"
    reg = client.post(
        "/auth/register",
        json={"email": email, "password": password},
    )
    assert reg.status_code == 201
    login = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def test_admin_rbac_and_management_flow():
    client, SessionLocal = _setup_test_env()
    try:
        student_token = _register_and_login(client, "student@example.com")
        admin_token = _register_and_login(client, "admin@example.com")

        # Promote admin@example.com to admin in DB and seed 1 AI question
        with SessionLocal() as db:
            admin_user = db.query(User).filter(User.email == "admin@example.com").one()
            student_user = db.query(User).filter(User.email == "student@example.com").one()
            admin_user.role = "admin"

            q = Question(
                part=5,
                content="The new policy will take _____ next Monday.",
                explanation="Idiom: take effect.",
                correct_option_key="A",
                difficulty=2,
                review_status="pending_review",
                source_type="ai_generated",
                usage_permission_status="granted",
                visibility="public",
                content_hash="c" * 64,
            )
            db.add(q)
            db.flush()
            for k in ("A", "B", "C", "D"):
                db.add(QuestionOption(question_id=q.id, option_key=k, content=f"Opt {k}"))
            db.commit()
            admin_id = admin_user.id
            student_id = student_user.id
            question_id = q.id

        student_headers = {"Authorization": f"Bearer {student_token}"}
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        # 1. Student is forbidden from all /admin endpoints
        assert client.get("/admin/overview", headers=student_headers).status_code == 403
        assert client.get("/admin/users", headers=student_headers).status_code == 403
        assert client.get("/admin/questions", headers=student_headers).status_code == 403

        # 2. Admin can read overview
        ov = client.get("/admin/overview", headers=admin_headers)
        assert ov.status_code == 200
        ov_data = ov.json()
        assert ov_data["total_users"] == 2
        assert ov_data["admin_users"] == 1
        assert ov_data["total_questions"] == 1
        assert ov_data["ai_generated_questions"] == 1
        assert ov_data["questions_by_review_status"]["pending_review"] == 1

        # 3. Admin cannot deactivate or demote themselves
        self_lock = client.patch(
            f"/admin/users/{admin_id}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert self_lock.status_code == 400

        # 4. Admin can deactivate student
        lock_student = client.patch(
            f"/admin/users/{student_id}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert lock_student.status_code == 200
        assert lock_student.json()["is_active"] is False

        # 5. Admin can filter and approve AI question
        q_list = client.get(
            "/admin/questions?part=5&source_type=ai_generated&review_status=pending_review",
            headers=admin_headers,
        )
        assert q_list.status_code == 200
        assert q_list.json()["total"] == 1

        approve = client.patch(
            f"/admin/questions/{question_id}/review",
            headers=admin_headers,
            json={"review_status": "approved"},
        )
        assert approve.status_code == 200
        assert approve.json()["review_status"] == "approved"
    finally:
        app.dependency_overrides.clear()
