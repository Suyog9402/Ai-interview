from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.rate_limiter import rate_limiter
from app.core.security import create_access_token
from app.db.database import Base, get_db
from app.main import app
from app.models.admin import AdminUser
from app.models.candidate import Candidate
from app.models.recording import Recording
from app.models.user import User


def _setup_test_db(tmp_path: Path):
    db_file = tmp_path / "sec_rl_test.db"
    test_engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    db = TestingSessionLocal()
    user_a = User(email="a@example.com", username="usera", hashed_password="x", is_active=True)
    user_b = User(email="b@example.com", username="userb", hashed_password="x", is_active=True)
    admin = AdminUser(username="secadmin", email="admin@example.com", hashed_password="x", is_active=True)
    db.add_all([user_a, user_b, admin])
    db.commit()
    db.refresh(user_a)
    db.refresh(user_b)

    cand_b = Candidate(user_id=user_b.id, email="b@example.com", full_name="User B")
    db.add(cand_b)
    db.commit()
    db.refresh(cand_b)

    rel_path = f"recordings/{cand_b.id}_User_B/sess_1/test.mp4"
    rec_b = Recording(
        candidate_id=cand_b.id,
        session_id="sess_1",
        file_path=rel_path,
        format="video",
        storage_provider="local",
    )
    db.add(rec_b)
    db.commit()
    db.close()

    return test_engine, TestingSessionLocal, rel_path


def test_recording_ownership_and_admin_access(tmp_path):
    test_engine, TestingSessionLocal, rel_path = _setup_test_db(tmp_path)
    storage_dir = tmp_path / "storage"
    target_file = storage_dir / rel_path
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_bytes(b"fake-mp4-bytes")

    def override_get_db():
        s = TestingSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        tok_a = {"Authorization": f"Bearer {create_access_token({'sub': 'a@example.com'})}"}
        tok_b = {"Authorization": f"Bearer {create_access_token({'sub': 'b@example.com'})}"}
        tok_admin = {"Authorization": f"Bearer {create_access_token({'sub': 'admin@example.com'})}"}

        with patch("app.core.config.settings.storage_provider", "local"), \
             patch("app.core.config.settings.storage_local_path", str(storage_dir)):
            # User A cannot download User B's recording
            r_a = client.get(f"/api/v1/recordings/files/{rel_path}", headers=tok_a)
            assert r_a.status_code == 403, r_a.text

            # User B can download own recording
            r_b = client.get(f"/api/v1/recordings/files/{rel_path}", headers=tok_b)
            assert r_b.status_code == 200 and r_b.content == b"fake-mp4-bytes"

            # Admin can download User B's recording
            r_adm = client.get(f"/api/v1/recordings/files/{rel_path}", headers=tok_admin)
            assert r_adm.status_code == 200 and r_adm.content == b"fake-mp4-bytes"
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def test_initialize_jds_requires_admin(tmp_path):
    test_engine, TestingSessionLocal, _ = _setup_test_db(tmp_path)

    def override_get_db():
        s = TestingSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        tok_user = {"Authorization": f"Bearer {create_access_token({'sub': 'a@example.com'})}"}
        tok_admin = {"Authorization": f"Bearer {create_access_token({'sub': 'admin@example.com'})}"}

        r_unauth = client.post("/api/v1/resume/initialize-jds")
        assert r_unauth.status_code in (401, 403)

        r_user = client.post("/api/v1/resume/initialize-jds", headers=tok_user)
        assert r_user.status_code in (401, 403)

        with patch("app.api.resume.rag_service.load_job_descriptions") as mock_load:
            r_admin = client.post("/api/v1/resume/initialize-jds", headers=tok_admin)
            assert r_admin.status_code == 200
            assert mock_load.called
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def test_face_detection_rest_requires_auth():
    client = TestClient(app)
    assert client.get("/api/v1/face-detection/status").status_code in (401, 403)
    assert client.post("/api/v1/face-detection/start").status_code in (401, 403)


def test_auth_login_rate_limiting(tmp_path):
    test_engine, TestingSessionLocal, _ = _setup_test_db(tmp_path)

    def override_get_db():
        s = TestingSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    rate_limiter.reset()
    try:
        client = TestClient(app)
        with patch("app.core.rate_limiter.settings.environment", "production"), \
             patch("app.core.rate_limiter.settings.rate_limit_enabled", True):
            for _ in range(10):
                res = client.post(
                    "/api/v1/auth/login",
                    json={"email": "a@example.com", "password": "wrong"},
                )
                assert res.status_code == 401

            r_limited = client.post(
                "/api/v1/auth/login",
                json={"email": "a@example.com", "password": "wrong"},
            )
            assert r_limited.status_code == 429, r_limited.text
            assert "Retry-After" in r_limited.headers
    finally:
        rate_limiter.reset()
        app.dependency_overrides.clear()
        test_engine.dispose()
