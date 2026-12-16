# Storage, Vector Store, and Database Migrations Guide

This guide covers configuring PostgreSQL (Neon), Alembic migrations, S3-compatible object storage (Cloudflare R2), and ChromaDB for free-tier production hosting.

---

## 1. PostgreSQL & Alembic Migrations (Neon Free Tier)

### Connection String
Set `DATABASE_URL` in your production environment (Neon provides a pooled connection string with TLS):

```env
ENVIRONMENT=production
DATABASE_URL=postgresql://user:password@ep-example.us-east-2.aws.neon.tech/neondb?sslmode=require
DATABASE_POOL_SIZE=5
DATABASE_MAX_OVERFLOW=10
DATABASE_POOL_TIMEOUT=30
DATABASE_POOL_RECYCLE=1800
```

- Both `postgres://` and `postgresql://` prefixes are normalized automatically in `app/db/database.py` and `alembic/env.py`.
- `DATABASE_POOL_TIMEOUT=30` allows serverless Neon instances enough time to wake from cold start.
- When `ENVIRONMENT=production`, SQLite fallback is disabled; the application fails fast if PostgreSQL is unreachable.
- For local development (`ENVIRONMENT=development`), SQLite (`sqlite:///./interview_assistant.db`) remains supported.

### Running Migrations on a Fresh Neon Database

You can run Alembic from **`voice-assistant/backend`** (recommended) or from the repository root:

```bash
# From voice-assistant/backend
cd voice-assistant/backend
export DATABASE_URL="postgresql://user:password@ep-example.us-east-2.aws.neon.tech/neondb?sslmode=require"
alembic upgrade head
```

Or from the repository root:

```bash
alembic -c alembic.ini upgrade head
```

To verify migration state:

```bash
alembic current
alembic history
```

---

## 2. Persistent Object Storage (Cloudflare R2 Free Tier)

Cloudflare R2 provides **10 GB/month free** with zero egress fees and an S3-compatible API.

### Environment Variables

```env
STORAGE_PROVIDER=s3
STORAGE_AWS_ACCESS_KEY=<r2-access-key-id>
STORAGE_AWS_SECRET_KEY=<r2-secret-access-key>
STORAGE_AWS_BUCKET=ai-interview-assets
STORAGE_AWS_REGION=auto
STORAGE_S3_ENDPOINT_URL=https://<cloudflare-account-id>.r2.cloudflarestorage.com
# Optional: custom public R2/CDN domain; leave unset to use signed URLs
# STORAGE_S3_PUBLIC_URL=https://files.yourdomain.com
```

### How Uploads Work
- **Resumes (`/api/v1/resume/upload`)**: Uploaded to `resumes/{user_id}/resume_{timestamp}.pdf` via `S3Storage`. A short-lived temporary file is created only for `PyPDFLoader` parsing and deleted immediately in a `finally` block.
- **Recordings (`/api/v1/recordings/{candidate_id}/upload` & `/webhook/egress`)**: Uploaded to `recordings/{candidate_id}_{name}/{session_id}/...` via `S3Storage`.
- **Authenticated Downloads (`GET /api/v1/recordings/files/{file_path}`)**: When `STORAGE_PROVIDER=s3`, authenticated requests redirect to a time-limited presigned S3/R2 URL.

---

## 3. ChromaDB & Free-Tier Hosting Storage Constraints

### Recommended Production Setup: `pgvector` in Neon
Set `VECTOR_STORE_PROVIDER=pgvector` in production (uses `DATABASE_URL` automatically). Enable the extension once in Neon's SQL Editor:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

This makes FastAPI **100% stateless** with no persistent volume required for vectors.

### Local Development Alternative: ChromaDB
For local SQLite development without Postgres, `VECTOR_STORE_PROVIDER=chroma` reads its path and collection names from `app/core/config.py`:

```env
VECTOR_STORE_PROVIDER=chroma
VECTOR_STORE_PATH=./db/vector_store
VECTOR_STORE_COLLECTION_RESUMES=resumes
VECTOR_STORE_COLLECTION_TRANSCRIPTS=transcripts
VECTOR_STORE_COLLECTION_JDS=job_descriptions
```

### Free-Tier Hosting Constraints

| Platform | Disk Behavior | Impact on ChromaDB & Local Files | Recommendation |
| :--- | :--- | :--- | :--- |
| **Render Free Web Service** | Ephemeral filesystem (wiped on deploy/restart/sleep) | Local `VECTOR_STORE_PATH` and `storage/` are lost on restart | Use `STORAGE_PROVIDER=s3` (R2) for files; re-index JDs on startup or migrate vectors to **pgvector** in Neon / Qdrant Cloud free tier. |
| **Fly.io** | Ephemeral rootfs unless a volume is attached (`fly volumes`) | Persistent only on attached volume (single-machine affinity) | Attach a 1 GB volume mounted at `/app/db/vector_store` and set `VECTOR_STORE_PATH=/app/db/vector_store`. |
| **Oracle Cloud Always Free VM** | Persistent block volume (up to 200 GB free) | Full persistence across container restarts | Mount a host directory to `/app/db/vector_store` for ChromaDB and still use R2 (`STORAGE_PROVIDER=s3`) for durable backups/CDN delivery. |
| **Vercel (Frontend)** | Read-only serverless filesystem | N/A for frontend | No persistent disk needed; Next.js only serves UI and mints LiveKit JWTs. |

### Alternative to Local ChromaDB
For stateless multi-instance deployments on Render/Koyeb without persistent volumes, **pgvector** (supported natively on Neon PostgreSQL) or **Qdrant Cloud** (1 GB free tier) avoids local vector store disk state entirely.
