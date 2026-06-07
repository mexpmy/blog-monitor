# Standalone Studio Monitor

**Professional, always-on homelab observability dashboard** for the full blog system (blog-api + PocketBase + local LLMs).

Runs completely independently. Perfect for a dedicated monitor screen, second monitor, or `monitor.mymexp.com`.

## Key Features (v1.3)

- **Real-time auto-refresh** (configurable 3–60s) with robust per-endpoint error handling, connection status, consecutive error tracking, and graceful degradation.
- **Engine Health tab**: Full diagnostics from `GET /health/engines` (Ollama, Gemma4/gemma3:27b, OpenClaw). Reachability, models, errors with beautiful status badges.
- **Social Posting Status tab**: X/Twitter, TikTok, Instagram, Facebook (and more). Live "Test Post" buttons that call the real `/social/post` endpoint + persistent client-side attempt history table (status badges, messages).
- **Database & Schema Health tab**:
  - Live PocketBase collection health (drafts, users, settings + easily extensible).
  - Record counts via cheap `?perPage=1` queries using your existing PB JWT.
  - Status badges: healthy / protected (admin) / unreachable.
  - Schema Registry: all strongly-typed Pydantic models from `app/models/schemas.py` (Quiz, SocialKit with TikTok support, PublishJob, etc.).
  - Notes for coordination with schema subagent when new PB collections are introduced.
- **Improved UI**:
  - Rich KPI row (6+ metrics) with hover states.
  - Professional `ui.table` everywhere (jobs, LLM calls, social attempts, collections, engines).
  - Latency line chart + beautiful mini **sparkline**.
  - Expandable schema viewer, status badges (emerald/amber/red), live `ui.log`.
  - Settings dialog with full token + base URL management.
- **Authentication polish**:
  - Token + API/PB bases in beautiful modal.
  - **localStorage persistence** (Save/Load buttons + auto-hydrate on load if .env empty).
  - Still fully supports `.env` at startup.
- **Self health endpoint**: `GET /health` returns rich JSON (uptime, connection state, features, last refresh). Perfect for Docker healthchecks, uptime monitors, Caddy, Prometheus, etc.
- **Overall**: Dark professional theme, zero external deps beyond existing, immediately impressive on a homelab screen.

## Run it (unchanged flow)

### Local

```bash
cd /home/syahmi/blog-monitor
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# .env (recommended)
BLOG_API_BASE=http://localhost:8000/api/v1
POCKETBASE_BASE=http://localhost:8090
BLOG_API_TOKEN=eyJhbGciOiJIUzI1NiIs...your-pb-jwt...

python app/main.py
```

Open **http://localhost:8088**

### Production (Docker + Caddy)

```yaml
  studio-monitor:
    build: ./blog-monitor
    restart: unless-stopped
    env_file: .env
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8088/health"]
      interval: 30s
      timeout: 5s
      retries: 3
    expose:
      - "8088"
```

Caddyfile example:
```
monitor.mymexp.com {
    reverse_proxy studio-monitor:8088
    encode gzip
}
```

**Health endpoint usage**:
```bash
curl https://monitor.mymexp.com/health | jq
# or for container orchestration
```

## Environment Variables

| Var                  | Default                        | Purpose |
|----------------------|--------------------------------|-------|
| `BLOG_API_BASE`      | http://localhost:8000/api/v1   | blog-api (metrics + social + health) |
| `POCKETBASE_BASE`    | http://localhost:8090          | Direct PB queries for collection counts |
| `BLOG_API_TOKEN`     | (empty)                        | PocketBase JWT (user token is sufficient for most features) |

## Architecture Notes & Coordination

- Consumes existing blog-api surface (`/metrics/*`, `/health/engines`, `/social/post`).
- Direct (authenticated) PocketBase calls for DB health — no new backend endpoints required.
- **Schema subagent coordination**: The "Database & Schemas" panel is ready. When you add new PB collections (e.g. `social_posts`, `publish_jobs`), extend the `known_collections` list in `fetch_db_health()` and the schema registry list in the UI. The Pydantic models in blog-api already provide the contract.

## Future Polish Ideas (low effort)
- Webhook alerts on sustained high latency or publish failures
- Prometheus `/metrics` exporter format from the `/health` endpoint
- Per-platform social credential status (once tokens are stored encrypted in PB `settings`)

This is now a **production-grade, always-on homelab dashboard**.
