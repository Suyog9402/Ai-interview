from fastapi import APIRouter, Depends, HTTPException, Body
from sqlalchemy.orm import Session
from app.db.database import get_db
from app.core.config import settings
from app.core.rate_limiter import rate_limit
from app.models.user import User
from app.models.interview import ActiveInterviewJD, InterviewResult
from app.api.deps import get_current_active_user
from app.services.rag_service import rag_service
from app.services.interview_service import InterviewService
from app.schemas.interview import ConversationMessage, InterviewSessionCreate, InterviewResultResponse
from typing import List, Dict, Any, Optional
import os

router = APIRouter(prefix="/interview", tags=["interview"])


def _load_questions_from_disk(questions_path: str) -> List[str]:
    """Read question lines from a local question file."""
    with open(questions_path, "r", encoding="utf-8") as f:
        return [ln.strip() for ln in f.readlines() if ln.strip()]


def _upsert_active_jd(
    db: Session,
    jd_filename: str,
    questions: Optional[List[str]] = None,
    user_id: Optional[int] = None,
) -> ActiveInterviewJD:
    """Persist active JD selection and questions in PostgreSQL/SQLAlchemy."""
    record = db.query(ActiveInterviewJD).filter(
        ActiveInterviewJD.user_id == user_id
    ).first()
    if record:
        record.jd_filename = jd_filename
        record.questions_json = questions
    else:
        record = ActiveInterviewJD(
            user_id=user_id,
            jd_filename=jd_filename,
            questions_json=questions,
        )
        db.add(record)
    db.commit()
    db.refresh(record)
    return record

@router.post("/evaluate", response_model=InterviewResultResponse, dependencies=[Depends(rate_limit(10, 60, "interview_evaluate"))])
async def evaluate_interview(
    session_data: InterviewSessionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Evaluate an interview session using the server-persisted authoritative transcript.
    """
    try:
        record = db.query(InterviewResult).filter(
            InterviewResult.session_id == session_data.session_id
        ).first()

        if record and record.user_id is not None and record.user_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail="Not authorized to evaluate this interview session"
            )

        stored_turns = record.transcript if (record and isinstance(record.transcript, list)) else []
        if stored_turns:
            authoritative_conversation = [
                ConversationMessage(
                    role=str(turn.get("role", "user")),
                    content=str(turn.get("content", "")),
                )
                for turn in stored_turns
                if isinstance(turn, dict) and str(turn.get("content", "")).strip()
            ]
            conversation = authoritative_conversation
            questions: List[str] = []
            answers: List[str] = []
        elif not settings.is_production and session_data.conversation:
            # Local development fallback when LiveKit worker is not running
            conversation = session_data.conversation
            questions = session_data.questions
            answers = session_data.answers
        else:
            raise HTTPException(
                status_code=404,
                detail="Authoritative interview transcript not found for session"
            )

        interview_service = InterviewService()
        result = await interview_service.evaluate_session(
            user_id=current_user.id,
            session_id=session_data.session_id,
            conversation=conversation,
            questions=questions,
            answers=answers,
            db=db
        )
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error evaluating interview: {str(e)}"
        )

@router.get("/history", response_model=List[InterviewResultResponse])
async def get_interview_history(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Get user's interview history
    """
    try:
        interview_service = InterviewService()
        history = await interview_service.get_user_history(
            user_id=current_user.id,
            db=db
        )
        return history
        
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching interview history: {str(e)}"
        )

@router.get("/history/latest", response_model=InterviewResultResponse)
async def get_latest_interview(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Get user's latest interview result
    """
    try:
        interview_service = InterviewService()
        history = await interview_service.get_user_history(
            user_id=current_user.id,
            db=db
        )
        
        if not history:
            raise HTTPException(
                status_code=404,
                detail="No interview results found. Please complete an interview first."
            )
        
        # Return the most recent interview (first in the list since it's ordered by created_at desc)
        return history[0]
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching latest interview: {str(e)}"
        )

@router.get("/selected-jd")
async def get_selected_interview_jd(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Get the currently selected JD filename from PostgreSQL.
    """
    try:
        record = db.query(ActiveInterviewJD).filter(
            ActiveInterviewJD.user_id == current_user.id
        ).first()
        if not record:
            record = db.query(ActiveInterviewJD).filter(
                ActiveInterviewJD.user_id.is_(None)
            ).first()
        return {"jd_filename": record.jd_filename if record else None}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading selected JD: {str(e)}")

@router.get("/available-question-files")
async def list_available_question_files(
    current_user: User = Depends(get_current_active_user)
):
    """
    List all available question files in interview_questions/.
    """
    try:
        backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        questions_dir = os.path.join(backend_dir, "interview_questions")
        if not os.path.isdir(questions_dir):
            return {"files": []}
        files = [f for f in os.listdir(questions_dir) if f.endswith(".txt")]
        return {"files": sorted(files)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error listing question files: {str(e)}")

@router.get("/{session_id}", response_model=InterviewResultResponse)
async def get_interview_result(
    session_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Get specific interview result by session ID
    """
    try:
        interview_service = InterviewService()
        result = await interview_service.get_session_result(
            session_id=session_id,
            user_id=current_user.id,
            db=db
        )
        
        if not result:
            raise HTTPException(
                status_code=404,
                detail="Interview session not found"
            )
            
        return result
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching interview result: {str(e)}"
        ) 

# --- Dynamic JD selection stored in PostgreSQL ---

@router.post("/select-jd")
async def select_interview_jd(
    payload: Dict[str, Any],
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Set the selected JD filename in PostgreSQL to drive interview questions.
    Expects payload: { "jd_filename": "backend_developer_senior.txt" }
    """
    try:
        jd_filename = os.path.basename(payload.get("jd_filename", "").strip())
        if not jd_filename or not jd_filename.endswith(".txt"):
            raise HTTPException(status_code=400, detail="Valid jd_filename (.txt) is required")

        backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        questions_dir = os.path.join(backend_dir, "interview_questions")
        questions_path = os.path.join(questions_dir, jd_filename)
        if not os.path.exists(questions_path):
            raise HTTPException(status_code=404, detail="Questions file not found for given jd_filename")

        questions = _load_questions_from_disk(questions_path)
        _upsert_active_jd(db, jd_filename, questions=questions, user_id=current_user.id)
        _upsert_active_jd(db, jd_filename, questions=questions, user_id=None)

        return {"status": "ok", "jd_filename": jd_filename}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error selecting JD: {str(e)}")

@router.post("/select-best-from-matches")
async def select_best_questions_from_matches(
    payload: Dict[str, Any],
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """
    Given RAG matches, pick the best available questions file and persist it in PostgreSQL.
    """
    try:
        backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        questions_dir = os.path.join(backend_dir, "interview_questions")
        if not os.path.isdir(questions_dir):
            raise HTTPException(status_code=404, detail="questions directory not found")

        candidates: list[str] = []
        if isinstance(payload.get("matches"), list):
            for m in payload["matches"]:
                src = os.path.basename((m.get("jd_source") or "").strip())
                if src.endswith(".txt"):
                    candidates.append(src)
        if isinstance(payload.get("jd_sources"), list):
            for src in payload["jd_sources"]:
                s = os.path.basename((src or "").strip())
                if s.endswith(".txt"):
                    candidates.append(s)

        seen = set()
        ordered = []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                ordered.append(c)

        for filename in ordered:
            path = os.path.join(questions_dir, filename)
            if os.path.exists(path):
                questions = _load_questions_from_disk(path)
                _upsert_active_jd(db, filename, questions=questions, user_id=current_user.id)
                _upsert_active_jd(db, filename, questions=questions, user_id=None)
                return {"status": "ok", "jd_filename": filename}

        raise HTTPException(status_code=404, detail="No matching questions file found for provided candidates")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error selecting from matches: {str(e)}")