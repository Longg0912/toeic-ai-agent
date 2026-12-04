"""Tests for /admin/* RBAC, overview, user CRUD, password reset, and question CRUD."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import User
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


def _register_and_login(client: TestClient, email: str, password: str = "AdminPassword@2026") -> str:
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


def test_admin_rbac_and_full_management_crud():
    client, SessionLocal = _setup_test_env()
    try:
        student_token = _register_and_login(client, "student@example.com")
        admin_token = _register_and_login(client, "admin@example.com")

        with SessionLocal() as db:
            admin_user = db.query(User).filter(User.email == "admin@example.com").one()
            student_user = db.query(User).filter(User.email == "student@example.com").one()
            admin_user.role = "admin"
            db.commit()
            admin_id = admin_user.id
            student_id = student_user.id

        student_headers = {"Authorization": f"Bearer {student_token}"}
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        # 1. Student is forbidden from all /admin endpoints
        assert client.get("/admin/overview", headers=student_headers).status_code == 403
        assert client.get("/admin/users", headers=student_headers).status_code == 403
        assert client.get("/admin/questions", headers=student_headers).status_code == 403

        # 2. Admin creates a new question
        create_q = client.post(
            "/admin/questions",
            headers=admin_headers,
            json={
                "part": 5,
                "content": "The new policy will take _____ next Monday.",
                "options": [
                    {"option_key": "A", "content": "effect"},
                    {"option_key": "B", "content": "affect"},
                    {"option_key": "C", "content": "effective"},
                    {"option_key": "D", "content": "effectively"},
                ],
                "correct_option_key": "A",
                "difficulty": 2,
                "explanation": "Idiom: take effect.",
                "review_status": "pending_review",
            },
        )
        assert create_q.status_code == 201
        qid = create_q.json()["id"]

        # 3. Admin searches and edits the question
        search_q = client.get("/admin/questions?search=policy&part=5", headers=admin_headers)
        assert search_q.status_code == 200
        assert search_q.json()["total"] == 1

        edit_q = client.patch(
            f"/admin/questions/{qid}",
            headers=admin_headers,
            json={
                "review_status": "approved",
                "difficulty": 3,
                "explanation": "Updated explanation.",
            },
        )
        assert edit_q.status_code == 200
        assert edit_q.json()["review_status"] == "approved"
        assert edit_q.json()["difficulty"] == 3

        # 4. Admin creates a new user and resets student password
        create_u = client.post(
            "/admin/users",
            headers=admin_headers,
            json={
                "email": "new_member@example.com",
                "password": "NewMemberPass@2026",
                "role": "student",
                "is_active": True,
            },
        )
        assert create_u.status_code == 201

        reset_pw = client.post(
            f"/admin/users/{student_id}/reset-password",
            headers=admin_headers,
            json={"new_password": "ResetByAdmin@2026"},
        )
        assert reset_pw.status_code == 200

        login_after_reset = client.post(
            "/auth/login",
            json={"email": "student@example.com", "password": "ResetByAdmin@2026"},
        )
        assert login_after_reset.status_code == 200

        # 5. Admin cannot self-lock
        self_lock = client.patch(
            f"/admin/users/{admin_id}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert self_lock.status_code == 400

        # 6. Admin deletes unused question
        del_q = client.delete(f"/admin/questions/{qid}", headers=admin_headers)
        assert del_q.status_code == 204
    finally:
        app.dependency_overrides.clear()
