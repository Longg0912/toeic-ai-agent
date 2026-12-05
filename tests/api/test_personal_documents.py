"""Tests for Personal RAG upload, chunking, search, isolation, and Tutor tool integration."""

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.services.personal_rag_service as personal_rag_service
from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import User
from backend.app.main import app
from backend.app.services.tutor_tools import TUTOR_TOOL_REGISTRY


def _setup_test_env(tmp_path: Path):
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
    password = "PersonalRagPass@2026"
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def test_personal_rag_upload_search_tutor_tool_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(personal_rag_service, "DATA_DIR", tmp_path)
    # Also ensure upload route default kwarg uses tmp_path by patching default
    original_upload = personal_rag_service.upload_and_index_personal_document
    original_delete = personal_rag_service.delete_personal_document

    def patched_upload(*args, **kwargs):
        kwargs.setdefault("data_dir", tmp_path)
        return original_upload(*args, **kwargs)

    def patched_delete(*args, **kwargs):
        kwargs.setdefault("data_dir", tmp_path)
        return original_delete(*args, **kwargs)

    import backend.app.api.routes.documents as documents_route
    monkeypatch.setattr(documents_route, "upload_and_index_personal_document", patched_upload)
    monkeypatch.setattr(documents_route, "delete_personal_document", patched_delete)

    client, SessionLocal = _setup_test_env(tmp_path)
    try:
        token_a = _register_and_login(client, "rag_a@example.com")
        token_b = _register_and_login(client, "rag_b@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        note_bytes = (
            "TOEIC Part 5 Grammar Notes\n\n"
            "Rule 1: Subjunctive mood after verbs like recommend, suggest, insist, demand "
            "always uses the bare infinitive (e.g., The manager recommended that he attend the meeting).\n\n"
            "Rule 2: Despite and in spite of are followed by a noun phrase or gerund, never a full clause."
        ).encode("utf-8")

        # 1. Upload personal note
        up = client.post(
            "/documents/personal/upload",
            headers=headers_a,
            data={"title": "Part 5 Subjunctive Notes"},
            files={"file": ("grammar_notes.txt", note_bytes, "text/plain")},
        )
        assert up.status_code == 201
        doc_data = up.json()
        doc_id = doc_data["id"]
        assert doc_data["processing_status"] == "indexed"
        assert doc_data["chunk_count"] >= 1

        # 2. Duplicate upload rejected with 409
        dup = client.post(
            "/documents/personal/upload",
            headers=headers_a,
            data={"title": "Duplicate Notes"},
            files={"file": ("grammar_notes.txt", note_bytes, "text/plain")},
        )
        assert dup.status_code == 409

        # 3. Unsupported file type rejected with 422
        bad_ext = client.post(
            "/documents/personal/upload",
            headers=headers_a,
            files={"file": ("script.exe", b"binary", "application/octet-stream")},
        )
        assert bad_ext.status_code == 422

        # 4. User A can preview chunks and search
        chunks = client.get(f"/documents/personal/{doc_id}/chunks", headers=headers_a)
        assert chunks.status_code == 200
        assert len(chunks.json()["items"]) >= 1

        search_a = client.post(
            "/documents/personal/search",
            headers=headers_a,
            json={"query": "subjunctive mood bare infinitive", "top_k": 3},
        )
        assert search_a.status_code == 200
        assert search_a.json()["total"] == 1
        assert "recommended" in search_a.json()["hits"][0]["content"]

        # 5. User B cannot list, search, preview, or delete User A's document
        assert client.get("/documents/personal", headers=headers_b).json()["total"] == 0
        assert (
            client.post(
                "/documents/personal/search",
                headers=headers_b,
                json={"query": "subjunctive mood"},
            ).json()["total"]
            == 0
        )
        assert client.get(f"/documents/personal/{doc_id}/chunks", headers=headers_b).status_code == 404
        assert client.delete(f"/documents/personal/{doc_id}", headers=headers_b).status_code == 404

        # 6. AI Tutor tool `retrieve_personal_documents` works and respects user isolation
        with SessionLocal() as db:
            user_a = db.query(User).filter(User.email == "rag_a@example.com").one()
            user_b = db.query(User).filter(User.email == "rag_b@example.com").one()

            res_a = TUTOR_TOOL_REGISTRY.execute(
                name="retrieve_personal_documents",
                arguments={"query": "subjunctive mood", "top_k": 3},
                db=db,
                student_id=user_a.id,
            )
            assert res_a["has_results"] is True
            assert res_a["sources"][0]["document_title"] == "Part 5 Subjunctive Notes"

            res_b = TUTOR_TOOL_REGISTRY.execute(
                name="retrieve_personal_documents",
                arguments={"query": "subjunctive mood", "top_k": 3},
                db=db,
                student_id=user_b.id,
            )
            assert res_b["has_results"] is False

        # 7. Delete cleans up DB and disk file
        delete_resp = client.delete(f"/documents/personal/{doc_id}", headers=headers_a)
        assert delete_resp.status_code == 204
        assert client.get("/documents/personal", headers=headers_a).json()["total"] == 0
        stored_files = list(tmp_path.rglob("*.txt"))
        assert stored_files == []
    finally:
        app.dependency_overrides.clear()
