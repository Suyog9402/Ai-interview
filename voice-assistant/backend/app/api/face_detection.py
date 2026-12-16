from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.api.deps import get_current_active_user
from app.core.security import verify_token
from app.db.database import get_db
from app.models.user import User
from app.services.user_service import UserService
from app.services.voice_analysis import voice_analysis_service

logger = logging.getLogger("face-detection")

router = APIRouter(prefix="/face-detection", tags=["face-detection"])


class ConnectionManager:
    """Tracks active proctoring telemetry WebSocket connections."""

    def __init__(self) -> None:
        self.connections: Dict[str, Dict[str, Any]] = {}
        self.is_streaming: bool = False

    async def start_camera(self) -> None:
        self.is_streaming = True

    async def stop_camera(self) -> None:
        self.is_streaming = False


face_manager = ConnectionManager()


def _merge_telemetry(client_analysis: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize client-computed MediaPipe telemetry and merge server voice metrics."""
    voice_state = voice_analysis_service.get_analysis_state()
    merged = dict(client_analysis)
    merged["voice_analysis"] = {
        "speaking": bool(voice_state.get("speaking", False)),
        "confidence": float(voice_state.get("confidence", 0.0)),
        "nervousness": float(voice_state.get("nervousness", 0.0)),
        "speech_patterns": list(voice_state.get("speech_patterns", [])),
    }
    return merged


@router.websocket("/ws/{client_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    client_id: str,
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Accepts lightweight client-side face-proctoring telemetry from an authenticated client."""
    if not token:
        await websocket.close(code=1008, reason="Authentication token required")
        return

    token_data = verify_token(token)
    if token_data is None:
        await websocket.close(code=1008, reason="Invalid or expired token")
        return

    user = UserService.get_user_by_email(db, email=token_data.email)
    if user is None or not user.is_active:
        await websocket.close(code=1008, reason="Unauthorized user")
        return

    await websocket.accept()
    logger.info("Client %s connected to proctoring telemetry", client_id)

    face_manager.connections[client_id] = {
        "websocket": websocket,
        "user_id": user.id,
        "last_active": time.time(),
    }
    try:
        while True:
            msg = await websocket.receive_json()
            msg_type = msg.get("type")

            if msg_type == "telemetry":
                payload = msg.get("data", {})
                raw_analysis = payload.get("analysis")
                if not isinstance(raw_analysis, dict):
                    continue

                face_manager.connections[client_id]["last_active"] = time.time()
                merged = _merge_telemetry(raw_analysis)

                suspicious = merged.get("suspicious_behavior") or []
                if suspicious:
                    logger.info(
                        "Proctoring alert for user_id=%s client=%s: %s",
                        user.id,
                        client_id,
                        suspicious,
                    )

                if websocket.client_state.name == "CONNECTED":
                    await websocket.send_json(
                        {
                            "type": "analysis_result",
                            "data": {"analysis": merged, "timestamp": time.time()},
                        }
                    )

            elif msg_type == "video_frame":
                if websocket.client_state.name == "CONNECTED":
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Server-side frame decoding is disabled; send client-side telemetry.",
                        }
                    )

            elif msg_type == "ping":
                await websocket.send_json({"type": "pong"})

            await asyncio.sleep(0)

    except WebSocketDisconnect:
        logger.info("Client %s disconnected", client_id)
    except Exception as e:
        logger.exception("WebSocket error for client %s: %s", client_id, e)
    finally:
        face_manager.connections.pop(client_id, None)
        logger.info("Removed client %s from connections", client_id)


@router.post("/start")
async def start_face_detection(current_user: User = Depends(get_current_active_user)):
    try:
        await face_manager.start_camera()
        return {"status": "success", "message": "Proctoring telemetry started"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/stop")
async def stop_face_detection(current_user: User = Depends(get_current_active_user)):
    try:
        await face_manager.stop_camera()
        return {"status": "success", "message": "Proctoring telemetry stopped"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/start-camera/{client_id}")
async def start_camera_for_client(
    client_id: str,
    current_user: User = Depends(get_current_active_user),
):
    try:
        if client_id in face_manager.connections:
            await face_manager.start_camera()
            return {"status": "success", "message": "Camera started successfully"}
        return {"status": "error", "message": "Client not connected"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/stop-camera/{client_id}")
async def stop_camera_for_client(
    client_id: str,
    current_user: User = Depends(get_current_active_user),
):
    try:
        if client_id in face_manager.connections:
            await face_manager.stop_camera()
            return {"status": "success", "message": "Camera stopped successfully"}
        return {"status": "error", "message": "Client not connected"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/update-voice-analysis")
async def update_voice_analysis(
    voice_data: Dict[str, Any],
    current_user: User = Depends(get_current_active_user),
):
    """Pass text or audio-derived info to the voice analysis service."""
    try:
        if "text_data" in voice_data:
            voice_analysis_service.update_voice_analysis(text_data=voice_data["text_data"])
        elif "audio_data" in voice_data:
            voice_analysis_service.update_voice_analysis(audio_data=voice_data["audio_data"])
        return {"status": "success", "message": "Voice analysis updated"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/status")
async def get_face_detection_status(current_user: User = Depends(get_current_active_user)):
    """Return the service status (client runs MediaPipe FaceLandmarker in browser)."""
    return {
        "is_streaming": face_manager.is_streaming,
        "camera_available": False,
        "camera_started": face_manager.is_streaming,
        "active_connections": len(face_manager.connections),
        "mode": "client_side_wasm",
        "features": [
            "Browser MediaPipe FaceLandmarker",
            "Eye tracking",
            "Head pose detection",
            "Multiple face detection",
            "Voice analysis integration",
        ],
    }
