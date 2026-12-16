import importlib.util
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.security import create_access_token
from app.db.database import Base, get_db
from app.main import app
from app.models.interview import InterviewResult
from app.models.user import User
from app.schemas.interview import InterviewResultResponse

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _load_worker_module():
    spec = importlib.util.spec_from_file_location("worker_app_test", str(BACKEND_DIR / "app.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_authoritative_transcript_ignores_client_tampering(tmp_path):
    db_file = tmp_path / "auth_transcript_test.db"
    test_engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    db = TestingSessionLocal()
    owner = User(email="owner@example.com", username="owner", hashed_password="x", is_active=True)
    other = User(email="other@example.com", username="other", hashed_password="x", is_active=True)
    db.add_all([owner, other])
    db.commit()
    db.refresh(owner)
    db.refresh(other)
    owner_id = owner.id
    db.close()

    def override_get_db():
        s = TestingSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        worker_mod = _load_worker_module()
        authoritative_turns = [
            {"role": "assistant", "content": "Explain Python GIL."},
            {"role": "user", "content": "I am not sure."},
        ]

        with patch("app.db.database.SessionLocal", TestingSessionLocal):
            worker_mod._persist_authoritative_transcript(
                session_id="interview_room_tamper_1",
                user_id=owner_id,
                turns=authoritative_turns,
            )

        client = TestClient(app)
        owner_headers = {"Authorization": f"Bearer {create_access_token({'sub': 'owner@example.com'})}"}
        other_headers = {"Authorization": f"Bearer {create_access_token({'sub': 'other@example.com'})}"}

        # 1. Another user cannot evaluate owner's session -> 403
        r_forbidden = client.post(
            "/api/v1/interview/evaluate",
            json={"session_id": "interview_room_tamper_1", "conversation": [], "questions": [], "answers": []},
            headers=other_headers,
        )
        assert r_forbidden.status_code == 403, r_forbidden.text

        # 2. Missing session in production -> 404
        with patch("app.api.interview.settings.environment", "production"):
            r_missing = client.post(
                "/api/v1/interview/evaluate",
                json={
                    "session_id": "nonexistent_session",
                    "conversation": [{"role": "user", "content": "forged"}],
                    "questions": ["Q"],
                    "answers": ["forged"],
                },
                headers=owner_headers,
            )
            assert r_missing.status_code == 404, r_missing.text

        # 3. Owner submits tampered payload -> evaluate_session must receive DB transcript, not tampered data
        mock_eval_resp = InterviewResultResponse(
            session_id="interview_room_tamper_1",
            user_id=owner_id,
            total_score=10,
            max_score=100,
            percentage=10.0,
            questions_evaluated=1,
            overall_analysis="Evaluated from DB",
            detailed_feedback=[],
            strengths=[],
            areas_for_improvement=[],
            recommendations=[],
            transcript=authoritative_turns,
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )

        with patch("app.api.interview.InterviewService.evaluate_session", new_callable=AsyncMock, return_value=mock_eval_resp) as mock_eval:
            r_ok = client.post(
                "/api/v1/interview/evaluate",
                json={
                    "session_id": "interview_room_tamper_1",
                    "conversation": [
                        {"role": "assistant", "content": "Explain Python GIL."},
                        {"role": "user", "content": "TAMPERED PERFECT ANSWER"},
                    ],
                    "questions": ["Explain Python GIL."],
                    "answers": ["TAMPERED PERFECT ANSWER"],
                },
                headers=owner_headers,
            )
            assert r_ok.status_code == 200, r_ok.text
            called_kwargs = mock_eval.call_args.kwargs
            assert [m.content for m in called_kwargs["conversation"]] == [
                "Explain Python GIL.",
                "I am not sure.",
            ]
            assert called_kwargs["questions"] == []
            assert called_kwargs["answers"] == []
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
