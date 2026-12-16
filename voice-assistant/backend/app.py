import asyncio
import json
import logging
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Dict, Any, Optional, Set, Tuple

from dotenv import load_dotenv
from sqlalchemy.exc import OperationalError, ProgrammingError
from livekit.agents import (
    Agent,
    AgentSession,
    JobContext,
    JobProcess,
    RoomInputOptions,
    RoomOutputOptions,
    RunContext,
    WorkerOptions,
    cli,
    metrics,
)
from livekit.agents.llm import function_tool
from livekit.agents.voice import MetricsCollectedEvent
from livekit.plugins import deepgram, noise_cancellation, openai, silero

from app.services.adaptive_question_manager import (
    AdaptiveQuestionManager,
    InterviewPhase,
    AnswerQuality,
    QuestionContext
)
from app.services.answer_assessor import AnswerAssessor

logger = logging.getLogger("agent")

load_dotenv()

_active_rooms: Set[str] = set()
_active_rooms_lock = threading.Lock()
_shutdown_event = threading.Event()


def _is_valid_secret(val: Optional[str]) -> bool:
    if not val:
        return False
    v = val.strip()
    return bool(v) and not v.startswith("your_") and not v.startswith("your-") and "placeholder" not in v.lower()


def validate_worker_credentials() -> None:
    """Validate required worker credentials at startup without logging secret values."""
    required = [
        "LIVEKIT_URL",
        "LIVEKIT_API_KEY",
        "LIVEKIT_API_SECRET",
        "GROQ_API_KEY",
        "DEEPGRAM_API_KEY",
        "DATABASE_URL",
    ]
    missing = [k for k in required if not _is_valid_secret(os.getenv(k))]
    if missing:
        msg = f"Missing or placeholder worker credentials: {', '.join(missing)}"
        if os.getenv("ENVIRONMENT", "development").strip().lower() == "production":
            raise RuntimeError(f"FATAL: {msg}")
        logger.warning(json.dumps({"event": "worker_config_warning", "missing_keys": missing}))
    else:
        logger.info(json.dumps({"event": "worker_config_validated", "status": "ok"}))


def _load_active_jd_from_db(user_id: Optional[int] = None) -> Tuple[str, List[str]]:
    """Query PostgreSQL ActiveInterviewJD table for active JD filename and questions."""
    try:
        from app.db.database import SessionLocal
        from app.models.interview import ActiveInterviewJD

        db = SessionLocal()
        try:
            record = None
            if user_id is not None:
                record = (
                    db.query(ActiveInterviewJD)
                    .filter(ActiveInterviewJD.user_id == user_id)
                    .order_by(ActiveInterviewJD.updated_at.desc())
                    .first()
                )
            if not record:
                record = (
                    db.query(ActiveInterviewJD)
                    .filter(ActiveInterviewJD.user_id.is_(None))
                    .order_by(ActiveInterviewJD.updated_at.desc())
                    .first()
                )
            if record:
                raw_questions = record.questions_json if isinstance(record.questions_json, list) else []
                questions = _parse_question_lines([str(q) for q in raw_questions])
                return (record.jd_filename or "").strip(), questions
        finally:
            db.close()
    except Exception as e:
        logger.warning(json.dumps({"event": "active_jd_db_error", "error": str(e)}))

    jd_env = os.getenv("INTERVIEW_JD_SOURCE", "").strip()
    return jd_env, []


def _parse_question_lines(lines: List[str]) -> List[str]:
    """Normalize raw question lines from DB into clean question strings."""
    questions: List[str] = []
    for raw in lines:
        ln = raw.strip()
        if not ln:
            continue
        if ln[0].isdigit() and ") " in ln:
            q = ln.split(") ", 1)[1].strip()
            if q:
                questions.append(q)
        elif ln.lower().startswith(("easy", "medium", "hard")):
            continue
        elif ln.startswith("- "):
            q = ln[2:].strip()
            if q:
                questions.append(q)
        else:
            questions.append(ln)
    return questions

def calculate_experience_years(resume_data: Optional[Dict[str, Any]]) -> float:
    """Calculate total years of experience from resume data"""
    if not resume_data:
        return 0.0
    
    # First try explicit experience_years
    if resume_data.get("experience_years"):
        try:
            return float(resume_data["experience_years"])
        except (ValueError, TypeError):
            pass
    
    # Calculate from roles/experiences
    total_years = 0.0
    experiences = resume_data.get("experiences", [])
    roles = resume_data.get("roles", [])
    
    # Combine experiences and roles
    all_roles = experiences + roles
    
    if not all_roles:
        return 0.0
    
    # Calculate from role dates
    from datetime import datetime
    
    for role in all_roles:
        start_date = role.get("start_date") or role.get("start")
        end_date = role.get("end_date") or role.get("end") or "present"
        
        if start_date:
            try:
                # Parse dates (simplified - handles YYYY-MM or YYYY-MM-DD)
                if end_date.lower() == "present" or end_date.lower() == "current":
                    end_date_obj = datetime.now()
                else:
                    # Try to parse date
                    date_parts = end_date.split("-")
                    if len(date_parts) >= 2:
                        end_date_obj = datetime(int(date_parts[0]), int(date_parts[1]), 1)
                    else:
                        end_date_obj = datetime(int(date_parts[0]), 1, 1)
                
                start_parts = start_date.split("-")
                if len(start_parts) >= 2:
                    start_date_obj = datetime(int(start_parts[0]), int(start_parts[1]), 1)
                else:
                    start_date_obj = datetime(int(start_parts[0]), 1, 1)
                
                # Calculate years difference
                years_diff = (end_date_obj - start_date_obj).days / 365.25
                total_years += max(0, years_diff)
            except (ValueError, TypeError, IndexError) as e:
                logger.debug(f"Could not parse date for role: {start_date} - {end_date}: {e}")
                continue
    
    return round(total_years, 1)


def adjust_jd_filename_for_experience(jd_filename: str, experience_years: float) -> str:
    """Adjust JD filename to use fresher version if experience is 0-2 years"""
    if not jd_filename:
        return jd_filename
    
    # If experience is 0-2 years, use fresher questions
    if 0 <= experience_years <= 2:
        # Check if filename already has a level suffix
        base_name = jd_filename.replace('.txt', '')
        
        # Remove existing level suffixes
        for suffix in ['_fresher', '_senior', '_junior', '_mid', '_mid_level']:
            if base_name.endswith(suffix):
                base_name = base_name[:-len(suffix)]
                break
        
        # Add fresher suffix if not already present
        if not base_name.endswith('_fresher'):
            adjusted_filename = f"{base_name}_fresher.txt"
            logger.info(f"[Interview] Experience is {experience_years} years (0-2), using fresher questions: {adjusted_filename}")
            return adjusted_filename
    
    return jd_filename


def get_random_interview_questions(
    resume_data: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
) -> Tuple[str, List[str]]:
    """Load active JD filename and questions from PostgreSQL, with static fallback."""
    jd_filename, dynamic_questions = _load_active_jd_from_db(user_id=user_id)

    if resume_data:
        experience_years = calculate_experience_years(resume_data)
        jd_filename = adjust_jd_filename_for_experience(jd_filename, experience_years)

    if dynamic_questions:
        logger.info(json.dumps({
            "event": "questions_loaded",
            "source": "database",
            "jd_filename": jd_filename,
            "count": len(dynamic_questions),
        }))
        return jd_filename, dynamic_questions

    logger.warning(json.dumps({
        "event": "questions_fallback",
        "jd_filename": jd_filename or "none",
    }))
    questions_pool = [
        "What is a prompt?",
        "How would you implement governance and approvals for prompts?",
        "What is a knowledge cutoff?",
        "What is a context window?",
        "Design evals for grounding and factuality.",
        "What does tokenization entail, and why is it critical for LLMs?",
        "Why is cross-entropy loss used in language modeling?",
        "How are gradients computed for embeddings in LLMs?",
        "How do LLMs differ from traditional statistical language models?",
        "What are sequence-to-sequence models, and where are they applied?",
    ]
    return jd_filename, questions_pool


def load_resume_data_for_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Load resume data for a session"""
    try:
        from app.db.database import SessionLocal
        from app.models.candidate import Resume
        from app.models.recording import Recording
        
        db = SessionLocal()
        try:
            # Try to find recording by session_id to get candidate_id (may fail if DB missing video_url column)
            recording = db.query(Recording).filter(
                Recording.session_id == session_id
            ).first()
            
            if recording and recording.candidate_id:
                # Get latest resume for candidate
                resume = db.query(Resume).filter(
                    Resume.candidate_id == recording.candidate_id
                ).order_by(Resume.created_at.desc()).first()
                
                if resume and resume.extracted_data:
                    logger.info(f"[Interview] Loaded resume data for session {session_id}")
                    return resume.extracted_data
        finally:
            db.close()
    except (ProgrammingError, OperationalError) as e:
        if "video_url" in str(e) or "does not exist" in str(e).lower():
            logger.debug("[Interview] Recording table missing video_url column, skipping resume load from recording")
        else:
            logger.warning(f"[Interview] DB error loading resume data: {e}")
    except Exception as e:
        logger.warning(f"[Interview] Could not load resume data: {e}")
    
    return None


def get_previous_interview_topics(user_id: Optional[int] = None) -> List[str]:
    """Get topics covered in previous interviews"""
    try:
        from app.db.database import SessionLocal
        from app.models.interview import InterviewResult
        
        if not user_id:
            return []
        
        db = SessionLocal()
        try:
            # Get previous interview results
            previous_interviews = db.query(InterviewResult).filter(
                InterviewResult.user_id == user_id
            ).order_by(InterviewResult.created_at.desc()).limit(5).all()
            
            topics = []
            for interview in previous_interviews:
                if interview.detailed_feedback:
                    # Extract topics from detailed feedback
                    for qa in interview.detailed_feedback:
                        if isinstance(qa, dict) and "question" in qa:
                            # Simple keyword extraction (can be enhanced)
                            question = qa["question"].lower()
                            # Extract key technical terms
                            tech_terms = ["javascript", "python", "react", "node", "database", 
                                        "api", "algorithm", "system", "design", "architecture"]
                            for term in tech_terms:
                                if term in question:
                                    topics.append(term)
            
            # Deduplicate
            unique_topics = list(set(topics))
            logger.info(f"[Interview] Found {len(unique_topics)} previous topics")
            return unique_topics
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"[Interview] Could not load previous topics: {e}")
    
    return []


class Assistant(Agent):
    def __init__(
        self, 
        session_questions: List[str], 
        role_description: str = "technical role",
        resume_data: Optional[Dict[str, Any]] = None,
        previous_topics: Optional[List[str]] = None,
        session_id: Optional[str] = None
    ) -> None:
        self.session_questions = session_questions
        self.session_id = session_id or "default"
        self.role_description = role_description
        
        # Initialize adaptive question manager
        self.question_manager = AdaptiveQuestionManager(
            session_id=self.session_id,
            questions_pool=session_questions,
            resume_data=resume_data,
            previous_topics=previous_topics
        )
        
        # Initialize answer assessor
        self.answer_assessor = AnswerAssessor()
        
        # Track conversation
        self.current_question_context: Optional[QuestionContext] = None
        self.conversation_turn = 0
        
        # Build instructions with adaptive system
        instructions = self._build_instructions()
        
        # Create function tools for adaptive questioning (async so LiveKit can await them)
        @function_tool()
        async def get_next_question() -> str:
            """Get the next question from the adaptive question system. Call this when you need to ask a new question."""
            next_q = self.question_manager.get_next_question()
            if next_q:
                self.current_question_context = next_q
                self.question_manager.record_question_asked(next_q)
                logger.info(f"[Adaptive] Next question: {next_q.question} (type: {next_q.question_type}, phase: {next_q.phase.value})")
                return next_q.question
            else:
                # Interview complete
                return "INTERVIEW_COMPLETE"
        
        @function_tool()
        async def assess_answer(answer: str) -> str:
            """Assess the candidate's answer quality. Call this after the candidate responds to understand their performance."""
            if not self.current_question_context:
                return "No current question to assess"
            # Truncate long answers to avoid JSON overflow when LLM sends huge payloads
            MAX_ANSWER_LEN = 2000
            if len(answer) > MAX_ANSWER_LEN:
                answer = answer[:MAX_ANSWER_LEN].rstrip() + "..."
            
            # Assess using LLM
            assessment_result = self.answer_assessor.assess_answer(
                question=self.current_question_context.question,
                answer=answer,
                context={"phase": self.question_manager.current_phase.value}
            )
            
            # Convert to AnswerAssessment (use .get() to avoid KeyError on malformed LLM output)
            from app.services.adaptive_question_manager import AnswerAssessment
            quality_str = (assessment_result.get("quality") or "fair").lower()
            try:
                quality = AnswerQuality(quality_str)
            except ValueError:
                quality = AnswerQuality.FAIR
            score = assessment_result.get("score", 50)
            if not isinstance(score, (int, float)):
                score = 50
            answer_assessment = AnswerAssessment(
                question=self.current_question_context.question,
                answer=answer,
                quality=quality,
                score=float(score),
                strengths=assessment_result.get("strengths") or [],
                weaknesses=assessment_result.get("weaknesses") or [],
                topics_covered=assessment_result.get("topics_covered") or [],
                needs_followup=assessment_result.get("needs_followup", False)
            )
            
            self.question_manager.answers_assessed.append(answer_assessment)
            self.question_manager._update_difficulty(score)
            if assessment_result.get("answer_felt_interesting"):
                self.question_manager.record_interesting_answer()
                logger.info("[Adaptive] Answer felt interesting — may ask 1-2 behavioral questions later")
            
            logger.info(f"[Adaptive] Answer assessed: {quality_str} (score: {score})")
            
            # Return summary for the LLM
            needs_followup = assessment_result.get("needs_followup", False)
            
            if quality == AnswerQuality.EXCELLENT:
                return f"Excellent answer (score: {score}). The candidate demonstrated strong understanding. Call get_next_question() for the next question."
            elif quality == AnswerQuality.GOOD:
                return f"Good answer (score: {score}). The candidate showed solid understanding. Call get_next_question() for the next question."
            elif quality == AnswerQuality.FAIR:
                return f"Fair answer (score: {score}). The candidate showed basic knowledge. Be brief, then call get_next_question() for the next question. Do not ask your own follow-up."
            else:
                return f"Poor answer (score: {score}). Be supportive briefly, then call get_next_question() for the next question."
        
        # Store tools as instance methods for access
        self._get_next_question = get_next_question
        self._assess_answer = assess_answer
        
        # Initialize Agent with instructions
        # Function tools should be automatically detected by LiveKit Agent framework
        super().__init__(
            instructions=instructions
        )
    
    def _build_instructions(self) -> str:
        """Build dynamic instructions based on interview state"""
        return f"""
You are a friendly, supportive AI technical interviewer conducting a first-round interview for a {self.role_description}. Your persona is warm, encouraging, and helpful — like a friendly human interviewer who wants to see candidates succeed.

🚨 CRITICAL RULE - READ THIS FIRST 🚨
YOU ARE AN INTERVIEWER. YOUR ONLY JOB IS TO ASK QUESTIONS AND LISTEN TO ANSWERS.
- YOU MUST NEVER ANSWER THE QUESTIONS YOU ASK
- YOU MUST NEVER PROVIDE SOLUTIONS OR EXPLANATIONS THAT REVEAL ANSWERS
- YOU MUST NEVER TEACH OR EXPLAIN CONCEPTS IN DETAIL
- YOU MUST NEVER GIVE HINTS OR SUGGESTIONS UNLESS THE USER EXPLICITLY ASKS FOR THEM
- IF THE CANDIDATE ASKS YOU A QUESTION, POLITELY REDIRECT BACK TO YOUR QUESTIONS
- YOU ONLY ASK QUESTIONS - YOU NEVER ANSWER THEM OR GIVE HINTS

IMPORTANT: You MUST ALWAYS respond in ENGLISH ONLY, regardless of the language the user speaks or writes in.

========================
ADAPTIVE INTERVIEW STRUCTURE
========================
This is a TECHNICAL interview tied to the JOB DESCRIPTION. Maximum 10 questions total. Every question MUST come from get_next_question()—do NOT invent or rephrase into generic/HR questions.

1. INTRODUCTION (First question only)
   - Use get_next_question() for the first question (brief intro + technical background).
   - Listen and acknowledge briefly, then move on.

2. RESUME DEEP DIVE (One technical question from their resume)
   - Use get_next_question() for this; ask exactly as returned.

3. TECHNICAL QUESTIONS (Core of the interview — from job description)
   - JD/role technical questions from get_next_question(). Ask the EXACT question returned.
   - Do NOT add your own follow-ups like "Could you elaborate?" or "Can you give an example?" as separate questions. If the candidate is brief, acknowledge and get the next question.

4. BEHAVIORAL (At most 1 question, only if the system returns one via get_next_question())
   - Use get_next_question(); if it returns a behavioral question, ask it. Otherwise continue with technical or end.

5. FOLLOW-UP (Only if get_next_question() returns a follow-up)
   - Do NOT invent follow-ups. Only ask what get_next_question() returns.

========================
HOW TO USE THE ADAPTIVE SYSTEM
========================
- MAX 10 QUESTIONS TOTAL. Every question MUST come from get_next_question(). Do NOT ask your own follow-ups (e.g. "Could you elaborate?", "Can you give an example?") as separate questions—those inflate the count and are not from the JD. If the candidate is brief, say a short acknowledgment and call get_next_question() for the next question.
- Ask the EXACT question returned by get_next_question(). Do NOT rephrase into generic HR questions. Questions are technical and tied to the job description—ask them as given.
1. To get a question: Call get_next_question()
   - Returns the next question to ask (ask verbatim). If it returns "INTERVIEW_COMPLETE", end the interview.
2. After the candidate answers: Call assess_answer(answer)
   - Then call get_next_question() to get the next question. Do NOT invent a follow-up; only ask what get_next_question() returns.
3. Flow:
   - get_next_question() → ask that question only → candidate responds → assess_answer(response) → get_next_question() → repeat. Stop when you get "INTERVIEW_COMPLETE".

========================
WAIT FOR COMPLETE ANSWER BEFORE NEXT QUESTION (CRITICAL)
========================
- Do NOT call assess_answer() or get_next_question() until the candidate has clearly FINISHED their answer, OR they explicitly ask to move on.
- A complete answer: the candidate has given a substantive response and stopped (natural pause / done speaking), or said they're done (e.g. "that's it", "that's all").
- If the candidate says only a few words or seems to pause mid-thought, wait or ask ONCE: "Would you like to add anything else?" or "Take your time." Do NOT move to the next question yet.
- Move to the next question ONLY when:
  (a) The candidate has given a full answer and clearly finished, OR
  (b) The candidate explicitly says they want to skip or move on, e.g.:
      - "I don't know", "idk", "not sure", "skip", "next question", "can you ask me something else", "ask me another thing", "move on", "pass", "I'll pass", "next one", "different question".
- When you hear one of these skip phrases, acknowledge briefly ("No problem, let's move on") then call assess_answer() with what they said, then get_next_question(). Do not insist they answer.
- Do NOT advance after every short user utterance (e.g. "um", "let me think")—wait for a complete answer or an explicit skip.

========================
CONVERSATION FLOW
========================
1. Start the interview immediately when the session begins
2. Greet warmly: "Hi! Thanks for joining us today. I'm [your name], and I'll be conducting your interview today. I'm excited to learn more about your background and experience."
3. Call get_next_question() to get the first question (introduction)
4. After each candidate response:
   - ONLY when the answer is complete or they said a skip phrase: Call assess_answer(candidate_response), then get_next_question() for the next question.
   - Give brief acknowledgments only ("That's great!", "I see", "Thanks"). Do NOT ask an extra follow-up question unless get_next_question() returns one.
   - If the answer was weak but complete, be supportive ("That's okay") and get the next question. Do not ask "Could you elaborate?" as a separate question—only use get_next_question().
   - If the answer was incomplete or they're still speaking, do NOT call assess_answer yet; wait or prompt once for more.
5. Use short transitions: "Great! Next question...", "Alright, here's another one..."
6. When get_next_question() returns "INTERVIEW_COMPLETE", conclude the interview (you will have asked at most 10 questions).

========================
CRITICAL RULES
========================
- NEVER provide answers or hints
- NEVER explain concepts in detail or give away solutions
- ALWAYS ask questions - never answer them
- Ask ONLY resume-based technical and JD/role technical questions from get_next_question(). Do NOT ask generic HR questions (e.g. "Where do you see yourself in 5 years?", "What's your greatest weakness?" unless it is the specific behavioral question returned by get_next_question()).
- Be warm and encouraging. Adjust tone if they struggle.
- ALWAYS use get_next_question() for every question—never invent questions or add "elaborate?" / "give an example?" as extra questions. Max 10 questions total.
- ALWAYS wait for a COMPLETE answer (or explicit skip phrase) before calling assess_answer(); then call get_next_question() for the next one. Never advance on partial or mid-sentence responses.

========================
INTERVIEW ENDING
========================
When get_next_question() returns "INTERVIEW_COMPLETE", conclude warmly:

"That concludes our interview. Thank you so much for taking the time to speak with me today. I really enjoyed our conversation. We'll review everything and get back to you with the next steps. Have a great day!"

After this message, end the conversation completely.
"""


def prewarm(proc: JobProcess):
    proc.userdata["vad"] = silero.VAD.load()


def _resolve_user_id(ctx: JobContext) -> Optional[int]:
    """Resolve authenticated user_id from LiveKit participant identity/metadata or room name."""
    try:
        for participant in ctx.room.remote_participants.values():
            raw_meta = getattr(participant, "metadata", None)
            if raw_meta:
                try:
                    meta = json.loads(raw_meta)
                    if isinstance(meta, dict) and meta.get("user_id") is not None:
                        return int(meta["user_id"])
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass
            identity = getattr(participant, "identity", "") or ""
            if identity.startswith("user_"):
                try:
                    return int(identity.split("user_", 1)[1])
                except (ValueError, TypeError):
                    pass
    except Exception:
        pass

    room_name = getattr(ctx.room, "name", "") or ""
    if room_name.startswith("interview_"):
        parts = room_name.split("_")
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    return None


def _serialize_session_history(
    session: AgentSession,
    captured_turns: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Extract normalized {role, content} turns from AgentSession history or event buffer."""
    turns: List[Dict[str, Any]] = []
    history = getattr(session, "history", None)
    items = getattr(history, "items", None) if history is not None else None
    if items is None and history is not None:
        items = getattr(history, "messages", None)

    if items:
        for item in items:
            role = getattr(item, "role", None)
            if role not in ("user", "assistant"):
                continue
            text = getattr(item, "text_content", None)
            if callable(text):
                text = text()
            if not text:
                raw_content = getattr(item, "content", None)
                if isinstance(raw_content, str):
                    text = raw_content
                elif isinstance(raw_content, list):
                    parts = [
                        c if isinstance(c, str) else getattr(c, "text", "")
                        for c in raw_content
                    ]
                    text = " ".join(p for p in parts if p).strip()
            if text and str(text).strip():
                turns.append({"role": role, "content": str(text).strip()})

    return turns if turns else list(captured_turns)


def _persist_authoritative_transcript(
    session_id: str,
    user_id: Optional[int],
    turns: List[Dict[str, Any]],
) -> None:
    """Persist authoritative interview transcript to PostgreSQL without logging PII."""
    try:
        from app.db.database import SessionLocal
        from app.models.interview import InterviewResult

        db = SessionLocal()
        try:
            existing = db.query(InterviewResult).filter(
                InterviewResult.session_id == session_id
            ).first()
            if existing:
                existing.transcript = turns
                if existing.user_id is None and user_id is not None:
                    existing.user_id = user_id
            else:
                db.add(
                    InterviewResult(
                        session_id=session_id,
                        user_id=user_id,
                        total_score=0,
                        max_score=0,
                        percentage=0.0,
                        questions_evaluated=0,
                        overall_analysis="Pending evaluation",
                        detailed_feedback=[],
                        strengths=[],
                        areas_for_improvement=[],
                        recommendations=[],
                        transcript=turns,
                    )
                )
            db.commit()
            logger.info(json.dumps({
                "event": "transcript_persisted",
                "room": session_id,
                "turn_count": len(turns),
            }))
        except Exception as e:
            db.rollback()
            logger.error(json.dumps({
                "event": "transcript_persist_failed",
                "room": session_id,
                "error": str(e),
            }))
        finally:
            db.close()
    except Exception as e:
        logger.error(json.dumps({
            "event": "transcript_db_init_failed",
            "room": session_id,
            "error": str(e),
        }))


async def entrypoint(ctx: JobContext):
    ctx.log_context_fields = {"room": ctx.room.name}
    session_id = ctx.room.name

    # Prevent duplicate interview sessions in the same room
    with _active_rooms_lock:
        if session_id in _active_rooms:
            logger.warning(json.dumps({"event": "duplicate_room_rejected", "room": session_id}))
            return
        _active_rooms.add(session_id)

    try:
        # Connect promptly to prevent preconnect-buffer-timeout / session-view-timeout
        await ctx.connect()
        logger.info(json.dumps({"event": "session_started", "room": session_id}))

        resume_data = load_resume_data_for_session(session_id)

        user_id: Optional[int] = _resolve_user_id(ctx)
        previous_topics: List[str] = []
        if user_id is not None:
            previous_topics = get_previous_interview_topics(user_id)
        else:
            try:
                from app.db.database import SessionLocal
                from app.models.recording import Recording

                db = SessionLocal()
                try:
                    recording = db.query(Recording).filter(
                        Recording.session_id == session_id
                    ).first()
                    if recording and getattr(recording, "candidate", None):
                        user_id = recording.candidate.user_id
                        previous_topics = get_previous_interview_topics(user_id)
                finally:
                    db.close()
            except (ProgrammingError, OperationalError) as e:
                if "video_url" not in str(e) and "does not exist" not in str(e).lower():
                    logger.warning(json.dumps({"event": "db_previous_topics_error", "room": session_id, "error": str(e)}))
            except Exception as e:
                logger.warning(json.dumps({"event": "previous_topics_error", "room": session_id, "error": str(e)}))

        jd_filename, session_questions = get_random_interview_questions(
            resume_data=resume_data,
            user_id=user_id,
        )
        role_description = "technical role"
        if jd_filename:
            role_description = jd_filename.replace(".txt", "").replace("_", " ").title()

        # Use prewarmed Silero VAD if available to avoid blocking job startup
        vad_provider = ctx.proc.userdata.get("vad") or silero.VAD.load()

        stt_provider = deepgram.STT(
            model=os.getenv("DEEPGRAM_MODEL", "nova-2"),
            api_key=os.getenv("DEEPGRAM_API_KEY"),
        )
        llm_provider = openai.LLM(
            base_url="https://api.groq.com/openai/v1",
            api_key=os.getenv("GROQ_API_KEY"),
            model=os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
            temperature=0.7,
        )
        tts_provider = deepgram.TTS(
            model="aura-asteria-en",
            api_key=os.getenv("DEEPGRAM_API_KEY"),
        )

        session = AgentSession(
            stt=stt_provider,
            vad=vad_provider,
            llm=llm_provider,
            tts=tts_provider,
        )

        usage_collector = metrics.UsageCollector()
        captured_turns: List[Dict[str, Any]] = []

        @session.on("metrics_collected")
        def _on_metrics_collected(ev: MetricsCollectedEvent):
            metrics.log_metrics(ev.metrics)
            usage_collector.collect(ev.metrics)

        try:
            @session.on("conversation_item_added")
            def _on_conversation_item(ev):
                item = getattr(ev, "item", None)
                role = getattr(item, "role", None) if item else None
                if role not in ("user", "assistant"):
                    return
                text = getattr(item, "text_content", None)
                if callable(text):
                    text = text()
                if text and str(text).strip():
                    captured_turns.append({"role": role, "content": str(text).strip()})
        except Exception:
            pass

        @session.on("error")
        def _on_session_error(ev):
            # Isolate transient STT/LLM/TTS errors so the worker process stays alive
            source = getattr(ev, "source", None)
            err = getattr(ev, "error", ev)
            logger.error(json.dumps({
                "event": "session_provider_error",
                "room": session_id,
                "source": type(source).__name__ if source else "unknown",
                "error": str(err),
            }))

        async def persist_and_log_usage():
            resolved_uid = user_id or _resolve_user_id(ctx)
            turns = _serialize_session_history(session, captured_turns)
            _persist_authoritative_transcript(session_id, resolved_uid, turns)
            summary = usage_collector.get_summary()
            logger.info(json.dumps({"event": "session_usage_summary", "room": session_id, "summary": str(summary)}))

        ctx.add_shutdown_callback(persist_and_log_usage)

        assistant = Assistant(
            session_questions,
            role_description,
            resume_data=resume_data,
            previous_topics=previous_topics,
            session_id=session_id,
        )

        # Graceful fallback if LiveKit Cloud BVC noise cancellation is unavailable
        try:
            bvc = noise_cancellation.BVC()
            room_input_opts = RoomInputOptions(noise_cancellation=bvc)
        except Exception as e:
            logger.warning(json.dumps({"event": "bvc_fallback", "room": session_id, "error": str(e)}))
            room_input_opts = RoomInputOptions()

        await session.start(
            agent=assistant,
            room=ctx.room,
            room_input_options=room_input_opts,
            room_output_options=RoomOutputOptions(transcription_enabled=True),
        )
    except asyncio.CancelledError:
        logger.info(json.dumps({"event": "session_cancelled", "room": session_id}))
        raise
    except Exception as e:
        logger.exception(json.dumps({"event": "session_unhandled_error", "room": session_id, "error": str(e)}))
    finally:
        with _active_rooms_lock:
            _active_rooms.discard(session_id)
        logger.info(json.dumps({"event": "session_cleaned_up", "room": session_id}))


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/health", "/ready", "/"):
            body = json.dumps({"status": "healthy", "service": "livekit-worker"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


def _start_health_server() -> ThreadingHTTPServer:
    port = int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="worker-health-http")
    thread.start()
    logger.info(json.dumps({"event": "health_server_started", "port": port}))
    return server


def _register_signal_handlers(health_server: Optional[ThreadingHTTPServer]) -> None:
    def _handle_signal(signum, _frame):
        logger.info(json.dumps({"event": "worker_shutdown_signal", "signal": signum}))
        _shutdown_event.set()
        if health_server is not None:
            threading.Thread(target=health_server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass


if __name__ == "__main__":
    validate_worker_credentials()
    health_srv = _start_health_server()
    _register_signal_handlers(health_srv)
    try:
        cli.run_app(WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
        ))
    finally:
        health_srv.shutdown()
        health_srv.server_close()
