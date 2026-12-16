from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import JSONResponse
from typing import List, Dict, Any
import io
import os
import tempfile
from datetime import datetime
from ..core.config import settings
from ..core.rate_limiter import rate_limit
from ..services.rag_service import rag_service
from ..services.storage import get_storage
from .deps import get_admin_user, get_current_user
from ..models.admin import AdminUser
from ..models.user import User

router = APIRouter(prefix="/resume", tags=["resume"])

ALLOWED_RESUME_CONTENT_TYPES = {"application/pdf", "application/octet-stream"}

@router.post("/upload", dependencies=[Depends(rate_limit(5, 60, "resume_upload"))])
async def upload_resume(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user)
):
    """
    Upload a resume PDF file and process it for JD matching
    """
    try:
        # Validate file type and size
        if not file.filename or not file.filename.lower().endswith('.pdf'):
            raise HTTPException(status_code=400, detail="Only PDF files are allowed")
        if file.content_type and file.content_type.lower() not in ALLOWED_RESUME_CONTENT_TYPES:
            raise HTTPException(status_code=400, detail="Invalid content type; expected PDF")

        max_bytes = settings.max_resume_upload_mb * 1024 * 1024
        content = await file.read()
        if len(content) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Resume exceeds maximum size of {settings.max_resume_upload_mb} MB"
            )
        if not content.startswith(b"%PDF-"):
            raise HTTPException(status_code=400, detail="Invalid PDF file signature")
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"resume_{timestamp}.pdf"
        storage_key = f"resumes/{current_user.id}/{filename}"

        # Upload to configured storage provider (local or S3/R2)
        storage = get_storage()
        stored_path = await storage.upload_file(
            file_content=io.BytesIO(content),
            file_path=storage_key,
            metadata={"content_type": "application/pdf", "user_id": str(current_user.id)},
        )

        # Write to temporary file for PyPDFLoader processing and always clean up
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            result = rag_service.process_resume(tmp_path, str(current_user.id))
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        if "Error" in result:
            raise HTTPException(status_code=500, detail=result)

        return JSONResponse(
            status_code=200,
            content={
                "message": "Resume uploaded and processed successfully",
                "filename": filename,
                "storage_path": stored_path,
                "user_id": str(current_user.id),
            },
        )
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error uploading resume: {str(e)}")

@router.get("/match-jds")
async def get_jd_matches(
    threshold: float = 0.65,
    current_user: User = Depends(get_current_user)
):
    """
    Get job description matches for the user's uploaded resume
    """
    try:
        # Get matches from RAG service
        matches = rag_service.match_resume_with_jds(str(current_user.id), threshold)
        
        return JSONResponse(
            status_code=200,
            content={
                "matches": matches,
                "total_matches": len(matches),
                "threshold": threshold,
                "user_id": str(current_user.id)
            }
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error getting JD matches: {str(e)}")

@router.get("/jd/{jd_filename}")
async def get_jd_content(
    jd_filename: str,
    current_user: User = Depends(get_current_user)
):
    """
    Get the content of a specific job description file
    """
    try:
        content = rag_service.get_jd_content(jd_filename)
        
        if not content:
            raise HTTPException(status_code=404, detail="Job description not found")
        
        return JSONResponse(
            status_code=200,
            content={
                "filename": jd_filename,
                "content": content
            }
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error getting JD content: {str(e)}")

@router.post("/initialize-jds")
async def initialize_job_descriptions(
    admin_user: AdminUser = Depends(get_admin_user)
):
    """
    Initialize job descriptions in the vector store (admin function)
    """
    try:
        rag_service.load_job_descriptions()
        
        return JSONResponse(
            status_code=200,
            content={
                "message": "Job descriptions loaded into vector store successfully"
            }
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error initializing JDs: {str(e)}")

@router.get("/resume-status")
async def get_resume_status(
    current_user: User = Depends(get_current_user)
):
    """
    Check if user has uploaded a resume
    """
    try:
        resume_content = rag_service.get_resume_content(str(current_user.id))
        
        return JSONResponse(
            status_code=200,
            content={
                "has_resume": len(resume_content) > 0,
                "user_id": str(current_user.id)
            }
        )
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error checking resume status: {str(e)}") 