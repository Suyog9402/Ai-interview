# Production Deployment Configuration Guide

This project supports two free-tier-friendly deployment topologies using **Vercel** (Next.js 15), **Neon** (PostgreSQL), **Cloudflare R2** (object storage), and **LiveKit Cloud** (WebRTC).

---

## 1. Service & Build Context Matrix

| Service | Dockerfile / Root | Docker Build Context | Startup Command | Port | Healthcheck Endpoint |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Frontend (Vercel)** | `voice-assistant/frontend` | Vercel Root Directory: `voice-assistant/frontend` | `npm run build` / Next.js | `3000` | `/` |
| **Frontend (Docker)** | `voice-assistant/frontend/Dockerfile` | `voice-assistant/frontend` | `node server.js` | `3000` | `/` |
| **FastAPI Backend** | `voice-assistant/backend/Dockerfile` | **Repository root** (`.`) | `./start.sh` (`alembic upgrade head` + `uvicorn`) | `${PORT:-8000}` | `GET /health` (liveness), `GET /ready` (readiness) |
| **LiveKit Voice Worker** | `voice-assistant/backend/Dockerfile.agent` | **Repository root** (`.`) | `python app.py start` | `${PORT:-8080}` | `GET /health` |

> **Why repo root context for backend Dockerfiles?**
> `alembic.ini` references `../../alembic` (at the repository root). Building from the repository root copies both `alembic/` and `voice-assistant/backend/` into `/repo`, keeping `alembic upgrade head` working identically in Docker and local dev.

---

## 2. Deployment Topologies

### Option A: Split PaaS (Vercel + Render / Fly.io / Koyeb)
1. **Database (Neon):** Create a Neon PostgreSQL project and copy the pooled connection string (`?sslmode=require`).
2. **Object Storage (Cloudflare R2):** Create an R2 bucket and API token; configure `STORAGE_PROVIDER=s3` and `STORAGE_S3_ENDPOINT_URL`.
3. **FastAPI Backend (Render / Koyeb / Fly.io):**
   - Build from repo root using `voice-assistant/backend/Dockerfile`.
   - Set environment variables from `voice-assistant/backend/.env.production.example`.
   - Configure healthcheck path `/ready` (or `/health` during initial boot).
   - Attach a persistent volume at `VECTOR_STORE_PATH` (`/repo/voice-assistant/backend/db/vector_store`) if available.
4. **LiveKit Worker (Fly.io / Koyeb / always-on worker host):**
   - Build from repo root using `voice-assistant/backend/Dockerfile.agent`.
   - Share the same `DATABASE_URL`, `LIVEKIT_*`, `GROQ_API_KEY`, and `DEEPGRAM_API_KEY` env vars so `app.py` resolves `ActiveInterviewJD` from Neon PostgreSQL.
   - Configure HTTP healthcheck on port `8080`, path `/health`.
5. **Frontend (Vercel):**
   - Set Root Directory to `voice-assistant/frontend`.
   - Set `NEXT_PUBLIC_API_URL`, `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET` from `voice-assistant/frontend/.env.production.example`.

### Option B: Single Free VM (Oracle Cloud Always Free + Vercel)
1. Provision an Ubuntu/Oracle Linux VM and install Docker + Docker Compose.
2. Clone the repository and copy `voice-assistant/backend/.env.production.example` to `voice-assistant/backend/.env` with real values.
3. Start FastAPI + LiveKit Worker with persistent ChromaDB volume:
   ```bash
   cd voice-assistant
   docker compose -f docker-compose.prod.yml up -d --build
   ```
4. Place Caddy or Nginx with TLS in front of port `8000` (e.g., `https://api.your-domain.com`), and deploy `voice-assistant/frontend` on Vercel pointing `NEXT_PUBLIC_API_URL=https://api.your-domain.com/api/v1`.

---

## 3. Cross-Service Wiring Checklist

- **CORS (`ALLOWED_ORIGINS`):** Must include the exact Vercel origin (e.g., `https://your-app.vercel.app`) with no trailing slash.
- **WebSocket Face Detection:** Frontend automatically derives `wss://api.your-domain.com/api/v1/face-detection/ws/{client_id}?token=<jwt>` from `NEXT_PUBLIC_API_URL`. Ensure your reverse proxy / PaaS forwards `Upgrade: websocket` and `Connection: Upgrade` headers.
- **LiveKit Token Minting:** Vercel's `/api/connection-details` and `/api/livekit-token` validate the user's Bearer JWT against `${NEXT_PUBLIC_API_URL}/users/me` and embed `identity=user_<id>`.
- **LiveKit Egress Webhook:** Configure LiveKit Cloud Egress webhook URL to `https://api.your-domain.com/api/v1/recordings/webhook/egress` (verified using `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET`).
- **Storage URLs (`SERVER_URL`):** Set `SERVER_URL=https://api.your-domain.com` if using local storage; with `STORAGE_PROVIDER=s3` (Cloudflare R2), `/api/v1/recordings/files/*` redirects authenticated callers to presigned R2 URLs.
