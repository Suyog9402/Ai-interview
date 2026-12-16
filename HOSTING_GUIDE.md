# End-to-End Free-Tier Hosting Guide

This guide walks through deploying the **AI Interview Assistant** from zero accounts to a live, publicly accessible production environment using the configurations in:
- [voice-assistant/DEPLOYMENT_CONFIG.md](voice-assistant/DEPLOYMENT_CONFIG.md)
- [voice-assistant/backend/STORAGE_AND_MIGRATIONS.md](voice-assistant/backend/STORAGE_AND_MIGRATIONS.md)
- [voice-assistant/docker-compose.prod.yml](voice-assistant/docker-compose.prod.yml)
- [voice-assistant/backend/.env.production.example](voice-assistant/backend/.env.production.example)
- [voice-assistant/frontend/.env.production.example](voice-assistant/frontend/.env.production.example)
- [voice-assistant/frontend/vercel.json](voice-assistant/frontend/vercel.json)

---

## 1. Required Free Accounts & API Keys

| Service | Purpose | Free-Tier Allowance |
| :--- | :--- | :--- |
| **Vercel** | Next.js 15 Frontend + LiveKit Token API Routes | Hobby Plan (free) |
| **Neon** | Managed PostgreSQL 16 (`?sslmode=require`) | 0.5 GB storage, auto-suspend compute |
| **Cloudflare R2** | Persistent object storage for resumes & recordings | 10 GB/month storage, zero egress fees |
| **LiveKit Cloud** | WebRTC SFU, BVC noise cancellation, Egress | Free developer quota |
| **Groq** | Primary LLM inference (`qwen/qwen3.8-27b`) | Free API tier (rate-limited) |
| **Google AI Studio (Gemini)** | Dense embeddings (`models/gemini-embedding-001`) + fallback LLM | Free API tier |
| **Deepgram** | Nova-2 STT & Aura TTS | Free starter credits |
| **Compute (Choose Path A or B)** | FastAPI Backend + LiveKit Voice Worker | **Path A:** Oracle Cloud Always Free VM (recommended) · **Path B:** Render / Fly.io / Koyeb |

---

## 2. Database Setup (Neon PostgreSQL)

1. Create a project in [Neon](https://neon.tech/) and copy the pooled connection string (`?sslmode=require`):
   ```env
   DATABASE_URL=postgresql://user:password@ep-example.region.aws.neon.tech/neondb?sslmode=require
   ```
2. Run Alembic migrations against the fresh Neon database from `voice-assistant/backend`:
   ```bash
   cd voice-assistant/backend
   export DATABASE_URL="postgresql://user:password@ep-example.region.aws.neon.tech/neondb?sslmode=require"
   alembic upgrade head
   alembic current
   ```
   *(The container entrypoint `voice-assistant/backend/start.sh` also runs `alembic upgrade head` automatically on startup and exits if migrations fail when `ENVIRONMENT=production`.)*

---

## 3. Object Storage Setup (Cloudflare R2)

1. In the Cloudflare Dashboard, open **R2 Object Storage** → **Create bucket** (e.g., `ai-interview-assets`).
2. Under **Manage R2 API Tokens**, create an API token with **Object Read & Write** permissions for your bucket.
3. Note your **Account ID**, **Access Key ID**, and **Secret Access Key**, and set:
   ```env
   STORAGE_PROVIDER=s3
   STORAGE_S3_ENDPOINT_URL=https://<cloudflare-account-id>.r2.cloudflarestorage.com
   STORAGE_S3_BUCKET=ai-interview-assets
   AWS_ACCESS_KEY_ID=<r2-access-key-id>
   AWS_SECRET_ACCESS_KEY=<r2-secret-access-key>
   STORAGE_AWS_REGION=auto
   ```
   *(Leave `STORAGE_S3_PUBLIC_URL` unset to serve private time-limited presigned URLs via `GET /api/v1/recordings/files/{file_path}`.)*

---

## 4. LiveKit Cloud Setup

1. Create a project in [LiveKit Cloud](https://cloud.livekit.io/).
2. Copy **WebSocket URL** (`wss://...`), **API Key**, and **API Secret**:
   ```env
   LIVEKIT_URL=wss://your-project.livekit.cloud
   LIVEKIT_API_KEY=<livekit-api-key>
   LIVEKIT_API_SECRET=<livekit-api-secret>
   ```
3. In LiveKit Cloud **Settings → Webhooks**, add a webhook pointing to your backend:
   ```text
   https://<api-domain>/api/v1/recordings/webhook/egress
   ```
   *(Signed requests are verified in `app/api/recordings.py` using `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET`.)*

---

## 5. Backend & LiveKit Worker Deployment

### Path A: Single Free VM (Oracle Cloud Always Free — Recommended)
1. Provision an Ubuntu/Oracle Linux VM, open ports `80` and `443` in your security list/firewall, and install Docker + Docker Compose.
2. Clone the repository and create `voice-assistant/backend/.env` from `voice-assistant/backend/.env.production.example`. Generate a strong `SECRET_KEY`:
   ```bash
   openssl rand -hex 32
   ```
3. Start FastAPI (`api` on `:8000`) and the LiveKit worker (`agent` on `:8080`) with the persistent `vector_store` volume:
   ```bash
   docker compose -f voice-assistant/docker-compose.prod.yml up -d --build
   ```
4. Configure a reverse proxy (e.g., Caddy or Nginx) with TLS terminating `https://<api-domain>` → `http://127.0.0.1:8000`, ensuring WebSocket upgrade headers (`Upgrade`, `Connection`) are forwarded.

### Path B: Split Free PaaS (Render / Fly.io / Koyeb)
Because `voice-assistant/backend/alembic.ini` references `../../alembic`, **always use the repository root (`.`) as the Docker build context** for both services:
1. **FastAPI Service:**
   - Dockerfile: `voice-assistant/backend/Dockerfile`
   - Port: `8000` (reads `$PORT`)
   - Healthcheck: `GET /ready` (or `GET /health`)
   - Env vars: copy from `voice-assistant/backend/.env.production.example`
   - Optional persistent disk: mount at `/repo/voice-assistant/backend/db/vector_store` (`VECTOR_STORE_PATH`)
2. **LiveKit Worker Service:**
   - Dockerfile: `voice-assistant/backend/Dockerfile.agent`
   - Port: `8080` (exposes `GET /health`)
   - Env vars: share the same `DATABASE_URL`, `LIVEKIT_*`, `GROQ_API_KEY`, and `DEEPGRAM_API_KEY` so `app.py` reads `ActiveInterviewJD` from Neon.

---

## 6. Frontend Deployment on Vercel

1. Import your GitHub repository in [Vercel](https://vercel.com/).
2. Set **Root Directory** to `voice-assistant/frontend` (Vercel automatically uses `voice-assistant/frontend/vercel.json`).
3. Add the environment variables from `voice-assistant/frontend/.env.production.example`:
   - `NEXT_PUBLIC_API_URL=https://<api-domain>/api/v1`
   - `LIVEKIT_URL=wss://your-project.livekit.cloud`
   - `LIVEKIT_API_KEY=<livekit-api-key>`
   - `LIVEKIT_API_SECRET=<livekit-api-secret>`
4. Deploy and note your live frontend URL (e.g., `https://your-app.vercel.app`).

---

## 7. Cross-Service Wiring

Update your backend `.env` / PaaS environment variables with your live domains and restart `api`:
- `ALLOWED_ORIGINS=https://your-app.vercel.app` (exact origin, no trailing slash)
- `SERVER_URL=https://<api-domain>`
- On Vercel, verify `NEXT_PUBLIC_API_URL=https://<api-domain>/api/v1` (the frontend automatically derives `wss://<api-domain>/api/v1/face-detection/ws/{client_id}?token=<jwt>` from this value).

---

## 8. Post-Deploy Verification Steps

1. **Backend Health & Readiness:**
   - `curl https://<api-domain>/health` → `200` (`{"status":"healthy"}`)
   - `curl https://<api-domain>/ready` → `200` (`database: true`, `llm_provider: true`, `deepgram: true`, `livekit: true`)
2. **Auth & Resume Upload (R2):**
   - Sign up / log in on `https://your-app.vercel.app`, upload a PDF on `/resume`, and confirm it appears in your Cloudflare R2 bucket under `resumes/<user_id>/`.
3. **JD Selection & LiveKit Token:**
   - Select a recommended job on `/jobs` and verify `/api/connection-details` returns `200` (and `401` when requested without a Bearer token).
4. **Live WebRTC Interview & Face Proctoring:**
   - Join the interview on `/interview`, allow camera & microphone, confirm `wss://<api-domain>/api/v1/face-detection/ws/...` connects without `1008`, and verify two-way voice conversation with Groq + Deepgram.
5. **Evaluation & Results:**
   - End the call and verify `/result` loads the evaluated scorecard from Neon PostgreSQL.

---

## 9. Troubleshooting Guide

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`503` on `/ready` or DB timeout on first request** | Neon free-tier compute waking from auto-suspend | Verify `DATABASE_URL` includes `?sslmode=require` and `DATABASE_POOL_TIMEOUT=30`; retry after a few seconds. |
| **Container exits immediately on startup** | `ENVIRONMENT=production` with default/short `SECRET_KEY`, unreachable Postgres, or failed `alembic upgrade head` | Set a 32+ char `SECRET_KEY` (`openssl rand -hex 32`) and verify `DATABASE_URL`. |
| **WebSocket closes with code `1008`** | Missing or expired `?token=<jwt>` on `/api/v1/face-detection/ws/{client_id}` | Sign in again so `localStorage` has a fresh `auth_token`, and confirm `NEXT_PUBLIC_API_URL` is set on Vercel. |
| **CORS errors in browser console** | `ALLOWED_ORIGINS` missing exact Vercel URL or includes trailing slash | Set `ALLOWED_ORIGINS=https://your-app.vercel.app` and restart FastAPI. |
| **Worker falls back to static questions** | No row in `active_interview_jds` or worker using different `DATABASE_URL` | Select a JD via `/jobs` while logged in and confirm `api` and `agent` share the exact same Neon `DATABASE_URL`. |
| **Recordings/resumes return `404` or `StorageException`** | Missing R2 credentials or wrong endpoint | Verify `STORAGE_PROVIDER=s3`, `STORAGE_S3_ENDPOINT_URL`, `STORAGE_S3_BUCKET`, `AWS_ACCESS_KEY_ID`, and `AWS_SECRET_ACCESS_KEY`. |

---

## 10. Free-Tier Quotas, Caveats & Monthly Cost

- **Estimated Monthly Cost:** **$0 / ₹0** within free-tier quotas.
- **RAM Caveat (512 MB PaaS):** `mediapipe`, `opencv-python-headless`, `chromadb`, and `silero` are memory-heavy. If deploying on a 512 MB free PaaS container, prefer Path A (Oracle Cloud Always Free VM) or split `api` and `agent` into separate services.
- **Sleep Caveat:** Render free web services sleep after 15 minutes of inactivity (causing cold-start latency and dropped WebSockets). Keep-alive or an always-on VM avoids mid-interview disconnects.
- **Ephemeral Disk Caveat:** Render/Fly containers without attached volumes wipe local files on redeploy. Always use `STORAGE_PROVIDER=s3` (Cloudflare R2) in production and attach a persistent volume for `VECTOR_STORE_PATH` where supported.
