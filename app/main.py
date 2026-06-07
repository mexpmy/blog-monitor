"""
Standalone Studio Monitor v2
============================
A dedicated, always-on monitoring dashboard for the blog system.
First-class citizen for Database/Schema health + 4-platform social posting monitoring.

Runs independently from the main writing studio.
Access via monitor.mymexp.com (recommended) or localhost.

Key integrations:
- /metrics/* + new /metrics/pb-collections (recommended for counts)
- /health/engines
- Direct PB queries (fallback) + social_posts sampling
- Token placeholders for X/TikTok/FB/Insta (server-side in PB settings/user_integrations)
"""

from nicegui import ui, app
import httpx
import os
from datetime import datetime, timezone
from dotenv import load_dotenv
import asyncio
import time

load_dotenv()

# Configuration
API_BASE = os.getenv("BLOG_API_BASE", "http://localhost:8000/api/v1")  # e.g. https://api.mymexp.com/api/v1
PB_BASE = os.getenv("POCKETBASE_BASE", "http://localhost:8090")
AUTH_TOKEN = os.getenv("BLOG_API_TOKEN", "")

MONITOR_VERSION = "2.0.0"
START_TIME = datetime.now(timezone.utc)

# Derived
def get_api_root():
    """Strip /api/v1 suffix to reach top-level endpoints like /health/engines"""
    if API_BASE.endswith("/api/v1"):
        return API_BASE[:-7].rstrip("/")
    return API_BASE.rstrip("/")

# State
metrics_data = {}
events_data = []
latency_data = []
llm_data = []
publishing_data = []
engine_health = {}
db_health = {"collections": [], "pb_reachable": False, "last_checked": None}
pb_lite_health: dict = {"reachable": False}  # populated by /health/pb (unauth, for monitor + orchestration)
social_attempts: list[dict] = []   # history of attempts (real calls + tests)
logs: list[str] = [f"[Monitor] Professional homelab dashboard v{MONITOR_VERSION} started"]

# Enhanced monitoring state (v2)
social_platform_status: dict[str, dict] = {}  # platform -> {last_ts, status, success_count, error_count, last_error, last_url}
PLATFORM_KEYS = ["x", "tiktok", "facebook", "instagram"]  # canonical (aligns with social router)
loading = {"overview": False, "engines": False, "social": False, "db": False, "all": False}
last_errors: list[str] = []
config_persisted = False  # for UI indicator

# Detail modal state (populated on demand)
detail_dialog_ref = None
current_detail: dict = {"title": "", "content": ""}

# Controls
refresh_interval = 6.0
auto_refresh_enabled = True
last_refresh_ts: float | None = None
consecutive_errors = 0
connection_status = "disconnected"
timer_ref = None  # will hold the ui.timer instance

def get_headers():
    if not AUTH_TOKEN:
        return {}
    return {"Authorization": f"Bearer {AUTH_TOKEN}"}

def get_pb_headers():
    h = get_headers()
    h.setdefault("Content-Type", "application/json")
    return h

def add_log(message: str, level: str = "info"):
    ts = datetime.now().strftime("%H:%M:%S")
    prefix = {"error": "❌", "warn": "⚠️", "success": "✅"}.get(level, "•")
    logs.append(f"[{ts}] {prefix} {message}")
    if len(logs) > 120:
        logs.pop(0)

def get_connection_badge_text():
    if connection_status == "ok":
        return "🟢 CONNECTED"
    elif connection_status == "degraded":
        return "🟡 DEGRADED"
    return "🔴 DISCONNECTED"

def update_connection_status(ok: bool):
    global connection_status, consecutive_errors
    if ok:
        connection_status = "ok"
        consecutive_errors = 0
    else:
        consecutive_errors += 1
        connection_status = "degraded" if consecutive_errors < 3 else "disconnected"

async def fetch_overview() -> bool:
    global metrics_data
    try:
        async with httpx.AsyncClient(timeout=9) as client:
            r = await client.get(f"{API_BASE}/metrics/overview", headers=get_headers())
            if r.status_code == 200:
                metrics_data = r.json()
                return True
            else:
                add_log(f"Overview fetch returned {r.status_code}", "warn")
    except Exception as e:
        add_log(f"Overview fetch error: {str(e)[:80]}", "error")
    return False

async def fetch_events() -> bool:
    global events_data
    try:
        async with httpx.AsyncClient(timeout=7) as client:
            r = await client.get(f"{API_BASE}/metrics/events?limit=40", headers=get_headers())
            if r.status_code == 200:
                events_data = r.json()
                return True
    except Exception as e:
        add_log(f"Events error: {str(e)[:60]}", "warn")
    return False

async def fetch_latency() -> bool:
    global latency_data
    try:
        async with httpx.AsyncClient(timeout=7) as client:
            r = await client.get(f"{API_BASE}/metrics/latency", headers=get_headers())
            if r.status_code == 200:
                latency_data = r.json()[-80:]
                return True
    except Exception:
        pass
    return False

async def fetch_llm_usage() -> bool:
    global llm_data
    try:
        async with httpx.AsyncClient(timeout=7) as client:
            r = await client.get(f"{API_BASE}/metrics/llm-usage", headers=get_headers())
            if r.status_code == 200:
                llm_data = r.json()[-40:]
                return True
    except Exception:
        pass
    return False

async def fetch_publishing_jobs() -> bool:
    global publishing_data
    try:
        async with httpx.AsyncClient(timeout=7) as client:
            r = await client.get(f"{API_BASE}/metrics/publishing-jobs?limit=20", headers=get_headers())
            if r.status_code == 200:
                publishing_data = r.json()
                return True
    except Exception:
        pass
    return False

async def fetch_engine_health() -> bool:
    """Hit the real /health/engines (top-level, not under /api/v1)"""
    global engine_health
    root = get_api_root()
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(f"{root}/health/engines", headers=get_headers())
            if r.status_code == 200:
                engine_health = r.json()
                add_log("Engine health refreshed", "success")
                return True
            else:
                engine_health = {"error": f"HTTP {r.status_code}"}
    except Exception as e:
        engine_health = {"error": str(e)[:120]}
        add_log(f"Engine health unreachable: {str(e)[:70]}", "error")
    return False


async def fetch_pb_health_lite() -> bool:
    """Simple unauthenticated health check for PocketBase liveness + basic schema presence.
    Uses the new blog-api /health/pb endpoint (no token needed). Complements the richer
    authenticated /metrics/pb-collections used by Schema & Collection Monitor.
    """
    global pb_lite_health
    root = get_api_root()
    url = f"{root}/health/pb"
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            r = await client.get(url)
            if r.status_code == 200:
                pb_lite_health = r.json()
                add_log("PB lite health refreshed via /health/pb", "success")
                return True
            else:
                pb_lite_health = {"reachable": False, "error": f"HTTP {r.status_code}"}
    except Exception as e:
        pb_lite_health = {"reachable": False, "error": str(e)[:120]}
        add_log(f"PB lite health error: {str(e)[:60]}", "warn")
    return False


async def test_social_post(platform: str, content: str = "Test post from Studio Monitor dashboard"):
    """Call the (currently stubbed) social post endpoint and record attempt locally."""
    global social_attempts
    root = get_api_root()
    # Always construct correct social URL under the v1 prefix
    api_prefix = "/api/v1" if "/api/v1" in API_BASE else ""
    url = f"{root}{api_prefix}/social/post"
    payload = {
        "platform": platform,
        "content": content,
        "blog_title": "Monitor Test",
        "blog_url": "https://mymexp.com/test"
    }
    attempt = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "platform": platform,
        "status": "pending",
        "message": "",
        "url": None
    }
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            r = await client.post(url, json=payload, headers=get_headers())
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:200]}
            attempt["status"] = data.get("status", "failed" if r.status_code >= 400 else "success")
            attempt["message"] = data.get("message", str(data)[:160])
            attempt["url"] = data.get("url")
            add_log(f"Social test → {platform}: {attempt['status']}", "success" if attempt["status"]=="success" else "warn")
    except Exception as e:
        attempt["status"] = "failed"
        attempt["message"] = str(e)[:140]
        add_log(f"Social post to {platform} failed: {str(e)[:60]}", "error")
    social_attempts.insert(0, attempt)
    if len(social_attempts) > 25:
        social_attempts.pop()
    # v2: feed into platform status aggregator (real-time monitoring)
    update_social_platform(platform, attempt["status"], attempt["message"], attempt.get("url"))
    return attempt

async def fetch_db_health() -> bool:
    """Query PocketBase collection metadata using the same PB JWT for accessible collections."""
    global db_health
    collections_info = []
    pb_ok = False
    known_collections = ["drafts", "users", "settings"]  # extend as schema subagent defines more (posts, social_posts, publish_jobs...)

    try:
        async with httpx.AsyncClient(timeout=6) as client:
            # Quick root reachability
            try:
                root_resp = await client.get(f"{PB_BASE}/", timeout=4)
                pb_ok = root_resp.status_code < 500
            except Exception:
                pb_ok = False

            for coll in known_collections:
                info = {"name": coll, "totalItems": "?", "status": "unknown", "note": ""}
                try:
                    # Use perPage=1 (still returns totalItems + totalPages). Works great for user-scoped like drafts.
                    params = {"perPage": 1}
                    if coll == "drafts":
                        # drafts are user-owned; without filter we may get 0 or permission error depending on rules
                        pass
                    resp = await client.get(
                        f"{PB_BASE}/api/collections/{coll}/records",
                        params=params,
                        headers=get_pb_headers()
                    )
                    if resp.status_code == 200:
                        j = resp.json()
                        info["totalItems"] = j.get("totalItems", len(j.get("items", [])))
                        info["status"] = "healthy"
                        info["note"] = "readable"
                    elif resp.status_code == 403:
                        info["status"] = "protected"
                        info["note"] = "admin token or listRule required"
                        info["totalItems"] = "—"
                    else:
                        info["status"] = "error"
                        info["note"] = f"HTTP {resp.status_code}"
                except Exception as ex:
                    info["status"] = "unreachable"
                    info["note"] = str(ex)[:70]
                collections_info.append(info)

        db_health = {
            "collections": collections_info,
            "pb_reachable": pb_ok,
            "last_checked": datetime.now(timezone.utc).isoformat()
        }
        add_log(f"DB health checked ({len([c for c in collections_info if c['status']=='healthy'])} healthy collections)", "success")
        return True
    except Exception as e:
        db_health = {"collections": collections_info or [], "pb_reachable": False, "last_checked": None, "error": str(e)}
        add_log(f"DB/PB health error: {str(e)[:80]}", "error")
        return False


# ---------- NEW ROBUST HELPERS (v2) ----------
def make_status_badge(status: str) -> ui.html:
    """Custom styled badge (fallback; prefer ui.badge where possible)."""
    cls = {
        "success": "bg-emerald-500/90 text-white",
        "healthy": "bg-emerald-500/90 text-white",
        "ok": "bg-emerald-500/90 text-white",
        "failed": "bg-red-500/90 text-white",
        "error": "bg-red-500/90 text-white",
        "unreachable": "bg-red-500/90 text-white",
        "protected": "bg-amber-500/90 text-black",
        "skipped": "bg-zinc-600 text-zinc-200",
        "pending": "bg-blue-500/90 text-white",
        "missing": "bg-zinc-700 text-zinc-400",
    }.get(status.lower(), "bg-zinc-700 text-zinc-200")
    return ui.html(f'<span class="px-2.5 py-0.5 text-[10px] font-semibold rounded-full {cls}">{status.upper()}</span>')


def nice_badge(text: str, color: str = "gray") -> ui.badge:
    """Use NiceGUI's native badge for polish (emerald theme)."""
    color_map = {
        "green": "positive", "emerald": "positive", "success": "positive",
        "red": "negative", "error": "negative", "failed": "negative",
        "amber": "warning", "warn": "warning", "protected": "warning",
        "blue": "info", "pending": "info",
        "gray": "grey", "missing": "grey", "unknown": "grey",
    }
    return ui.badge(text.upper(), color=color_map.get(color, "grey")).props('dense')


async def safe_fetch(url: str, method: str = "GET", json: dict | None = None, timeout: float = 8.0) -> tuple[bool, dict | str]:
    """Error-boundary fetch helper. Returns (ok, data_or_error)."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            if method == "POST":
                r = await client.post(url, json=json or {}, headers=get_headers())
            else:
                r = await client.get(url, headers=get_headers())
            if r.status_code == 200:
                try:
                    return True, r.json()
                except Exception:
                    return True, r.text[:300]
            else:
                return False, f"HTTP {r.status_code}: {r.text[:120]}"
    except Exception as e:
        return False, str(e)[:140]


def update_social_platform(platform: str, status: str, message: str = "", url: str | None = None):
    """Centralized updater for real-time social platform health (ties to social_posts + attempts)."""
    global social_platform_status
    p = platform.lower()
    if p not in social_platform_status:
        social_platform_status[p] = {"last_ts": None, "status": "unknown", "success_count": 0, "error_count": 0, "last_error": "", "last_url": None}
    rec = social_platform_status[p]
    rec["last_ts"] = datetime.now(timezone.utc).isoformat()
    rec["status"] = status
    if status == "success":
        rec["success_count"] += 1
        rec["last_url"] = url
        rec["last_error"] = ""
    else:
        rec["error_count"] += 1
        rec["last_error"] = message[:160]
    # Also mirror to attempts history for legacy table
    social_attempts.insert(0, {
        "ts": rec["last_ts"],
        "platform": p,
        "status": status,
        "message": message[:120],
        "url": url
    })
    if len(social_attempts) > 30:
        social_attempts.pop()


async def fetch_pb_collections_via_api() -> bool:
    """Preferred: Use the new blog-api /metrics/pb-collections endpoint (server-side, robust)."""
    global db_health, loading
    loading["db"] = True
    root = get_api_root()
    # The endpoint lives under /api/v1/metrics
    url = f"{API_BASE}/metrics/pb-collections"
    ok, data = await safe_fetch(url, timeout=9)
    loading["db"] = False
    if ok and isinstance(data, dict):
        db_health = {
            "collections": data.get("collections", []),
            "pb_reachable": True,
            "last_checked": data.get("queried_at"),
            "source": "api-endpoint",
            "note": data.get("note", "")
        }
        add_log("DB health via /metrics/pb-collections (recommended path)", "success")
        return True
    else:
        add_log(f"PB collections endpoint fallback: {data}", "warn")
        # fallback to legacy direct
        return await fetch_db_health()


async def fetch_social_status() -> bool:
    """Real-time social platform monitoring. Prefers PB social_posts via collections endpoint + local attempts."""
    global social_platform_status, loading
    loading["social"] = True
    try:
        # 1. Seed from recent attempts (always)
        for att in social_attempts[:15]:
            plat = att.get("platform", "").lower()
            if plat in PLATFORM_KEYS:
                update_social_platform(plat, att.get("status", "unknown"), att.get("message", ""), att.get("url"))

        # 2. Try to pull real social_posts from PB via the new collections endpoint (if collection exists)
        root = get_api_root()
        url = f"{API_BASE}/metrics/pb-collections?collections=social_posts"
        ok, data = await safe_fetch(url, timeout=6)
        if ok and isinstance(data, dict):
            cols = data.get("collections", [])
            for c in cols:
                if c.get("name") == "social_posts" and c.get("status") == "healthy" and c.get("sample"):
                    # Could parse platform from sample fields if schema has platform + status + created
                    sample = c["sample"]
                    plat = (sample.get("platform") or sample.get("target_platform") or "x").lower()
                    if plat in PLATFORM_KEYS:
                        st = sample.get("status", "success")
                        update_social_platform(plat, st, sample.get("error") or sample.get("message", "synced from PB"), sample.get("url"))
                        add_log(f"Social status synced from PB social_posts sample ({plat})", "success")

        # Ensure all 4 platforms have entries
        for p in PLATFORM_KEYS:
            if p not in social_platform_status:
                social_platform_status[p] = {
                    "last_ts": None, "status": "unknown", "success_count": 0,
                    "error_count": 0, "last_error": "No attempts yet", "last_url": None
                }

        loading["social"] = False
        return True
    except Exception as e:
        loading["social"] = False
        add_log(f"Social status fetch issue: {str(e)[:60]}", "warn")
        return False


async def show_detail(title: str, data: dict):
    """Open a polished modal with full details (error boundary friendly)."""
    global current_detail, detail_dialog_ref
    current_detail = {"title": title, "content": data}
    if detail_dialog_ref:
        detail_dialog_ref.open()
    else:
        # Fallback notify
        ui.notify(f"{title}: see logs / console (dialog not mounted)", type="info")
        print("DETAIL:", title, data)


# (make_status_badge already defined earlier with v2 extensions — duplicate removed for cleanliness)

@ui.page('/')
async def monitor_page():
    ui.page_title("Studio Monitor • mymexp")
    ui.dark_mode()

    # Inject a little extra professional styling
    ui.add_head_html('''
    <style>
      .kpi-value { font-variant-numeric: tabular-nums; }
      .section-title { letter-spacing: -.025em; }
      .nice-badge { font-size: 10px; padding: 1px 7px; border-radius: 9999px; }
      .spark { height: 52px !important; }
    </style>
    ''')

    # ========== HEADER ==========
    with ui.header().classes('items-center justify-between bg-zinc-950 border-b border-zinc-800 px-6 py-3 shadow-lg'):
        with ui.row().classes('items-center gap-3'):
            ui.label("🧭 STUDIO MONITOR").classes('text-2xl font-bold tracking-tighter text-emerald-400')
            ui.label("homelab • always-on").classes('text-xs px-2 py-0.5 bg-zinc-900 border border-zinc-800 rounded text-zinc-500')

        # Live status + controls
        with ui.row().classes('items-center gap-3'):
            status_label = ui.label(get_connection_badge_text()).classes('font-mono text-sm px-3 py-1 rounded-full bg-zinc-900 border border-zinc-700')
            last_updated_label = ui.label("—").classes('text-xs text-zinc-500 font-mono')

            ui.button("⟳ REFRESH", on_click=lambda: asyncio.create_task(refresh_all())).props('dense outline').classes('text-emerald-400')
            auto_switch = ui.switch('Auto', value=auto_refresh_enabled).props('dense')
            interval_input = ui.number('Every (s)', value=refresh_interval, min=3, max=60, step=1, format='%.0f').props('dense outlined').classes('w-20')

            ui.button(icon='settings', on_click=lambda: settings_dialog.open()).props('flat dense')

    # ========== TOP KPI ROW (richer) ==========
    with ui.row().classes('w-full gap-3 p-4'):
        kpi_defs = [
            ("totalGenerations", "Generations", "All-time content gen"),
            ("avgLatencyMs", "Avg Latency", "Last 6h window"),
            ("publish_success_rate", "Publish Success", "Attempts → live"),
            ("llm_calls", "LLM Calls", "Recent samples"),
            ("totalRefinements", "Refinements", "Draft iterations"),
            ("storageUsedBytes", "Storage", "Assets tracked"),
        ]
        kpi_cards = {}
        for key, title, sub in kpi_defs:
            with ui.card().classes('flex-1 bg-zinc-900/80 border border-zinc-800 p-3 hover:border-emerald-900 transition-colors'):
                ui.label(title).classes('text-[10px] uppercase tracking-widest text-zinc-400')
                val = ui.label("—").classes('kpi-value text-3xl font-semibold tabular-nums text-white mt-0.5')
                ui.label(sub).classes('text-[10px] text-zinc-500')
                kpi_cards[key] = val

    # Quick system summary row (kept compact)
    with ui.row().classes('px-4 pb-2 gap-2 items-center'):
        ui.label("System:").classes('text-xs text-zinc-500')
        engine_summary = ui.label("Engines: checking...").classes('text-xs font-medium')
        social_summary = ui.label("Social: 4 platforms • last attempt —").classes('text-xs font-medium')
        db_summary = ui.label("DB: —").classes('text-xs font-medium')
        ui.label("  |  ").classes('text-zinc-700')
        ui.badge("v" + MONITOR_VERSION, color="grey").props("dense outline")

    # Sidebar via NiceGUI left_drawer (robust, no indent hell, professional)
    with ui.left_drawer(top_corner=True, bottom_corner=True).classes('bg-zinc-950 border-r border-zinc-800 p-2 text-sm'):
        ui.label("⚡ QUICK NAV").classes('text-[10px] uppercase tracking-[1px] text-emerald-400 mb-1 font-semibold')
        
        def open_external(url: str, label: str = ""):
            ui.run_javascript(f'window.open("{url}", "_blank")')
            add_log(f"Opened external: {label or url}")

        ui.button("Blog Studio", icon="open_in_new", on_click=lambda: open_external("http://localhost:5173", "Studio")).props('dense flat no-caps size=sm').classes('w-full justify-start mb-0.5')
        ui.button("API Docs /swagger", icon="code", on_click=lambda: open_external(get_api_root() + "/docs", "API")).props('dense flat no-caps size=sm').classes('w-full justify-start mb-0.5')
        ui.button("PB Admin UI", icon="storage", on_click=lambda: open_external(PB_BASE + "/_/", "PB")).props('dense flat no-caps size=sm').classes('w-full justify-start mb-0.5')
        ui.button("Monitor /health", icon="favorite", on_click=lambda: open_external(get_api_root() + "/health", "Health")).props('dense flat no-caps size=sm').classes('w-full justify-start mb-1')

        ui.separator().classes('my-2')
        ui.label("🔗 LINKS").classes('text-[10px] text-zinc-500')
        ui.link("monitor.mymexp", "https://monitor.mymexp.com", new_tab=True).classes('text-xs text-emerald-400 block')
        ui.link("pb.mymexp", f"{PB_BASE}/_/", new_tab=True).classes('text-xs text-emerald-400 block')
        ui.link("api root", get_api_root(), new_tab=True).classes('text-xs text-emerald-400 block')

        ui.separator().classes('my-2')
        with ui.column().classes('text-[10px]'):
            ui.label("CONFIG").classes('text-zinc-500')
            ui.label(f"API:{API_BASE[:38]}").classes('font-mono text-[9px] text-zinc-400 break-all')
            ui.label(f"PB:{PB_BASE}").classes('font-mono text-[9px] text-zinc-400')
            ui.button("⚙ Settings", on_click=lambda: settings_dialog.open()).props('dense size=xs outline mt-1').classes('w-full')

        ui.separator().classes('my-2')
        ui.label("Use /metrics/pb-collections").classes('text-[9px] text-amber-400')

    # ========== TABS (restored original top-level structure + enhancements) ==========
    with ui.tabs().classes('w-full px-4') as tabs:
        tab_overview = ui.tab('Overview')
        tab_engines = ui.tab('Engine Health')
        tab_social = ui.tab('Social Posting')
        tab_drafts = ui.tab('My Drafts')
        tab_social_posts = ui.tab('My Social Posts')
        tab_latency = ui.tab('Latency & Perf')
        tab_llm = ui.tab('LLM Usage')
        tab_publish = ui.tab('Publishing')
        tab_db = ui.tab('Database & Schemas')
        tab_logs = ui.tab('Logs & Events')

    with ui.tab_panels(tabs, value=tab_overview).classes('w-full px-4'):

        # OVERVIEW
        with ui.tab_panel(tab_overview):
            with ui.row().classes('gap-4 w-full'):
                with ui.card().classes('flex-1'):
                    ui.label("Recent System Events").classes('section-title font-semibold mb-2 text-sm')
                    events_container = ui.column().classes('text-xs font-mono max-h-[260px] overflow-auto pr-2 space-y-0.5')

                with ui.card().classes('flex-1'):
                    ui.label("Recent Publishing Jobs").classes('section-title font-semibold mb-2 text-sm')
                    pub_container = ui.column().classes('text-xs max-h-[260px] overflow-auto pr-2')

        # ENGINE HEALTH (Ollama / Gemma4 / OpenClaw)
        with ui.tab_panel(tab_engines):
            ui.label("Local Inference Engines • Powered by /health/engines").classes('text-emerald-400 text-sm mb-3')
            engine_table_container = ui.column().classes('w-full')
            with ui.row().classes('gap-2 mt-2'):
                ui.button("Re-check Engines", on_click=lambda: asyncio.create_task(refresh_all())).props('outline')
                ui.label("Ollama + Gemma 3/4 family + OpenClaw diagnostics").classes('text-xs text-zinc-500 self-center')

        # SOCIAL POSTING STATUS (X, TikTok, FB, Insta) — FIRST CLASS REAL-TIME MONITORING
        with ui.tab_panel(tab_social):
            ui.label("Cross-Platform Social • Real-time Status + Token Placeholders (tied to social_posts + attempts)").classes('text-pink-400 text-sm mb-2')

            # Real-time platform health cards (4 platforms)
            with ui.row().classes('gap-2 flex-wrap mb-3'):
                for plat in PLATFORM_KEYS:
                    with ui.card().classes('w-[23%] min-w-[168px] p-2.5 bg-zinc-900 border border-zinc-800 hover:border-pink-900 transition-colors'):
                        plat_label = plat.upper().replace("X", "𝕏")
                        ui.label(plat_label).classes('font-bold text-base tracking-tight')
                        
                        # Dynamic status (populated in refresh)
                        status_row = ui.row().classes('items-center gap-1.5 mt-0.5')
                        with status_row:
                            # placeholder labels updated later in refresh
                            plat_status_label = ui.label("—").classes('text-xs font-medium')
                            plat_counts = ui.label("").classes('text-[10px] text-zinc-500')

                        ui.label("Last:").classes('text-[9px] text-zinc-500 mt-1')
                        plat_last = ui.label("never").classes('font-mono text-[10px] text-zinc-400')

                        err_label = ui.label("").classes('text-[9px] text-red-400 truncate max-w-[150px]')

                        with ui.row().classes('gap-1 mt-1.5'):
                            ui.button("Test", on_click=lambda p=plat: asyncio.create_task(run_social_test(p))).props('dense size=xs outline').classes('flex-1 text-[10px]')
                            ui.button("Details", on_click=lambda p=plat: asyncio.create_task(show_social_detail(p))).props('dense size=xs flat').classes('flex-1 text-[10px]')

                        # store refs for live update (hack via container attrs)
                        # (in real NiceGUI we'd use refreshable components)
                        # For now we update whole panel on refresh_all

            # TOKEN MANAGEMENT UI (placeholders, since tokens server-side in PB settings / user_integrations)
            ui.separator().classes('my-2')
            with ui.row().classes('items-center justify-between mb-1'):
                ui.label("🔐 Social Integration Tokens (server-side only)").classes('font-semibold text-sm')
                nice_badge("encrypted in PB", "amber")
            ui.markdown("Tokens live in PocketBase `settings` (or planned `user_integrations`). Never exposed to monitor. Update via PB Admin or future `/settings` endpoint.").classes('text-[10px] text-zinc-500 mb-2')

            with ui.row().classes('gap-2 flex-wrap'):
                for plat in PLATFORM_KEYS:
                    with ui.card().classes('w-52 p-2 bg-zinc-950 border border-zinc-800 text-xs'):
                        ui.label(plat.upper()).classes('font-bold mb-0.5')
                        ui.label("Token: •••••••••••••••• (hidden)").classes('font-mono text-zinc-400')
                        ui.label("Status: Placeholder / Not verified").classes('text-amber-400 text-[10px]')
                        with ui.row().classes('gap-1 mt-1'):
                            ui.button("Verify", on_click=lambda p=plat: asyncio.create_task(verify_social_token(p))).props('dense size=xs outline')
                            ui.button("Edit Placeholder", on_click=lambda p=plat: open_token_edit_modal(p)).props('dense size=xs')

            ui.separator().classes('my-3')
            ui.label("Recent Social Attempts (aggregated + PB-backed)").classes('font-semibold mb-1 text-sm')
            social_table_container = ui.column().classes('w-full')

        # NEW: Dedicated My Drafts view with search/filter
        with ui.tab_panel(tab_drafts):
            ui.label("My Drafts (from /api/v1/drafts + PB)").classes('font-bold mb-2')
            drafts_search = ui.input("Search drafts by title...", value="").classes('w-full mb-2')
            drafts_table_container = ui.column()
            # Note: in full refresh we can populate a global drafts_list and filter here
            ui.label("Click Refresh in header to load. Search filters the loaded drafts.").classes('text-xs text-zinc-500')

        # NEW: Dedicated My Social Posts / Kits view with search/filter for the 4 platforms
        with ui.tab_panel(tab_social_posts):
            ui.label("My Social Posts History (social_posts collection - X/TikTok/FB/Insta)").classes('font-bold mb-2')
            posts_search = ui.input("Filter by platform or text...", value="").classes('w-full mb-2')
            posts_table_container = ui.column()
            ui.label("Populated from PB social_posts via the metrics endpoint. Use 'Test Post' buttons above or real posting to add entries.").classes('text-xs text-zinc-500')

        # LATENCY + SPARKLINE
        with ui.tab_panel(tab_latency):
            ui.label("Request Latency History (from metrics store)").classes('text-sm mb-2')
            latency_chart = ui.echart({
                'tooltip': {'trigger': 'axis', 'formatter': '{b}<br/>{c} ms'},
                'xAxis': {'type': 'category', 'boundaryGap': False, 'axisLabel': {'fontSize': 9}},
                'yAxis': {'type': 'value', 'name': 'ms', 'nameTextStyle': {'fontSize': 9}},
                'series': [{
                    'type': 'line', 'smooth': 0.25, 'data': [], 
                    'areaStyle': {'opacity': 0.18, 'color': '#10b981'},
                    'lineStyle': {'width': 2, 'color': '#10b981'},
                    'itemStyle': {'color': '#10b981'}
                }],
                'grid': {'left': 40, 'right': 18, 'top': 18, 'bottom': 26},
                'title': {'text': 'API Latency (last samples)', 'left': 'center', 'textStyle': {'fontSize': 11, 'color': '#a1a1aa'}}
            }).classes('w-full h-80')

            ui.label("Mini Sparkline (last 30 samples)").classes('text-xs mt-4 mb-1 text-zinc-400')
            sparkline = ui.echart({
                'xAxis': {'type': 'category', 'show': False},
                'yAxis': {'type': 'value', 'show': False},
                'series': [{'type': 'line', 'data': [], 'smooth': True, 'symbol': 'none', 'lineStyle': {'width': 1.5}}],
                'grid': {'left': 0, 'right': 0, 'top': 4, 'bottom': 4}
            }).classes('w-full spark bg-zinc-950 border border-zinc-800')

        # LLM USAGE
        with ui.tab_panel(tab_llm):
            ui.label("Recent LLM Calls (model • tokens • duration)").classes('text-sm mb-2')
            llm_table_container = ui.column()

        # PUBLISHING
        with ui.tab_panel(tab_publish):
            ui.label("Publishing Job History (derived + real)").classes('text-sm mb-2')
            pub_table_container = ui.column().classes('w-full')

        # DATABASE & SCHEMA HEALTH — FIRST-CLASS CITIZEN (powered by new /metrics/pb-collections)
        with ui.tab_panel(tab_db):
            with ui.row().classes('justify-between items-center mb-2'):
                with ui.row().classes('items-center gap-2'):
                    ui.label("🗄️ PocketBase Collection Health + Schema Alignment").classes('text-emerald-400 text-sm font-semibold')
                    nice_badge("via /metrics/pb-collections", "green")
                ui.button("⟳ Refresh via API endpoint", on_click=lambda: asyncio.create_task(refresh_db_only())).props('outline dense')

            # Health table container (enhanced)
            db_table_container = ui.column().classes('w-full mb-3')

            # Progress / summary bar for overall schema health
            with ui.row().classes('items-center gap-3 mb-2 text-xs'):
                ui.label("Schema Health Score:").classes('text-zinc-400')
                health_progress = ui.linear_progress(value=0.75, show_value=False).classes('w-48')
                health_pct = ui.label("75%").classes('font-mono text-emerald-400')

            # Social posts specific callout (real-time monitoring tie-in)
            with ui.card().classes('bg-zinc-950 border border-zinc-800 p-2 mb-3 text-xs'):
                ui.label("📣 social_posts Collection (for platform monitoring)").classes('font-semibold mb-0.5')
                ui.markdown("Expected fields: platform, status, external_id, url, error, created, user_id, blog_title. Monitor auto-samples recent rows for last success/error per platform when collection is healthy.")
                ui.label("Create in PB Admin if missing (or run schema migration from subagent).").classes('text-amber-400')

            ui.label("Strongly-Typed Pydantic Schemas (enforced server-side via Gemini response_schema + Pydantic)").classes('text-xs text-zinc-400 mt-2 mb-1')
            with ui.expansion("View Full Schema Registry (from blog-api/app/models/schemas.py)", icon='schema').classes('w-full'):
                schema_info = ui.column().classes('text-xs p-2 bg-zinc-950')
                # populated dynamically

            with ui.card().classes('mt-2 p-2 bg-black/60 text-[10px] border border-zinc-800'):
                ui.markdown('''
**Monitor + Schema Subagent Coordination**:
- Always prefer the **new `/api/v1/metrics/pb-collections`** endpoint (added in this enhancement) for authoritative, server-side counts.
- Key collections monitored: `drafts`, `user_integrations`, `social_posts`, `publish_jobs`, `users`, `settings`.
- When adding new collections, update the default list in blog-api metrics router + extend monitor UI here.
- Align PB collection rules + fields with `SocialKitResponse`, `PublishJobOut`, `PublishRequest` etc.
                ''')

        # LOGS & EVENTS
        with ui.tab_panel(tab_logs):
            with ui.row().classes('gap-2 items-center mb-2'):
                ui.label("Live Event Stream + Structured Logs").classes('font-semibold')
                ui.button("Clear Logs", on_click=lambda: clear_logs()).props('dense outline size=xs')

            log_area = ui.log(max_lines=180).classes('w-full h-72 font-mono text-xs bg-black border border-zinc-800')
            ui.label("Raw recent events from /metrics/events are also shown in Overview.").classes('text-[10px] text-zinc-500 mt-1')

    # ========== FOOTER ==========
    with ui.footer().classes('bg-zinc-950 border-t border-zinc-800 px-6 py-2 text-xs text-zinc-500 flex justify-between items-center'):
        ui.label(f"blog-monitor v{MONITOR_VERSION} • NiceGUI + blog-api • Health endpoint: /health")
        ui.label("Access: monitor.mymexp.com | localhost:8088 • Token = PocketBase JWT")

    # ========== SETTINGS DIALOG (great auth UX) ==========
    with ui.dialog() as settings_dialog, ui.card().classes('w-[520px]'):
        ui.label("Monitor Settings & Authentication").classes('text-lg font-semibold mb-2')
        ui.label("Token is a valid PocketBase user JWT (from studio login or /auth-with-password).").classes('text-xs text-zinc-400 mb-3')

        settings_api = ui.input("Blog API Base (includes /api/v1)", value=API_BASE).classes('w-full')
        settings_pb = ui.input("PocketBase Base", value=PB_BASE).classes('w-full')
        settings_token = ui.input("API / PB Token (JWT)", value=AUTH_TOKEN, password=True, password_toggle_button=True).classes('w-full')

        with ui.row().classes('gap-2 mt-4'):
            def apply_settings():
                global API_BASE, PB_BASE, AUTH_TOKEN, config_persisted
                API_BASE = settings_api.value.strip()
                PB_BASE = settings_pb.value.strip()
                AUTH_TOKEN = settings_token.value.strip()
                config_persisted = True
                ui.notify("Settings applied — data will refresh", type="positive")
                settings_dialog.close()
                asyncio.create_task(refresh_all())

            ui.button("Apply & Refresh", on_click=apply_settings).props('color=emerald')

            async def save_to_browser():
                token = settings_token.value.strip()
                await ui.run_javascript(f'localStorage.setItem("blog_monitor_token", {repr(token)}); localStorage.setItem("blog_monitor_api", {repr(settings_api.value)}); localStorage.setItem("blog_monitor_pb", {repr(settings_pb.value)});')
                ui.notify("Saved to browser localStorage (persists across refreshes)", type="info")

            ui.button("💾 Save to browser localStorage", on_click=save_to_browser).props('outline')

            async def load_from_browser():
                global API_BASE, PB_BASE, AUTH_TOKEN
                try:
                    tok = await ui.run_javascript('return localStorage.getItem("blog_monitor_token") || "";', timeout=1.5)
                    api_b = await ui.run_javascript('return localStorage.getItem("blog_monitor_api") || "";', timeout=1)
                    pb_b = await ui.run_javascript('return localStorage.getItem("blog_monitor_pb") || "";', timeout=1)
                    if tok:
                        AUTH_TOKEN = tok
                        settings_token.value = tok
                    if api_b:
                        API_BASE = api_b
                        settings_api.value = api_b
                    if pb_b:
                        PB_BASE = pb_b
                        settings_pb.value = pb_b
                    ui.notify("Loaded from localStorage", type="info")
                    await refresh_all()
                except Exception as ex:
                    ui.notify(f"Load failed: {ex}", type="negative")

            ui.button("📥 Load from browser", on_click=load_from_browser).props('outline')

        ui.separator().classes('my-3')
        ui.label("Also reads BLOG_API_BASE / POCKETBASE_BASE / BLOG_API_TOKEN from .env at startup").classes('text-[10px] text-zinc-500')

    # ========== DETAIL MODAL (polish for errors, jobs, social details) ==========
    with ui.dialog() as detail_dialog, ui.card().classes('min-w-[380px] max-w-[620px]'):
        ui.label().bind_text_from(globals(), 'current_detail', lambda d: d.get("title", "Details")).classes('text-lg font-semibold mb-1')
        detail_content = ui.column().classes('text-xs bg-zinc-950 p-2 rounded max-h-[320px] overflow-auto font-mono')
        def render_detail():
            detail_content.clear()
            with detail_content:
                import json as _json
                data = current_detail.get("content", {})
                try:
                    ui.code(_json.dumps(data, indent=2, default=str)[:2800]).classes('text-[10px]')
                except Exception:
                    ui.label(str(data)[:500])
        # Render on open (simple; in practice bind or call on open)
        detail_dialog.on('show', lambda: render_detail())
        with ui.row().classes('mt-2'):
            ui.button("Close", on_click=detail_dialog.close).props('outline')
            ui.button("Copy to Log", on_click=lambda: (add_log(f"DETAIL: {current_detail.get('title')}", "info"), detail_dialog.close())).props('flat')

    # store ref
    detail_dialog_ref = detail_dialog

    # ========== REFRESH LOGIC + TIMER CONTROL ==========
    async def refresh_all():
        global last_refresh_ts, timer_ref
        start = time.time()

        # Update controls from UI
        global refresh_interval, auto_refresh_enabled
        try:
            refresh_interval = float(interval_input.value or 6)
            auto_refresh_enabled = bool(auto_switch.value)
        except Exception:
            pass

        # Parallel-ish fetches (some are independent) + v2 robust paths + loading
        loading["all"] = True
        try:
            results = await asyncio.gather(
                fetch_overview(),
                fetch_events(),
                fetch_latency(),
                fetch_llm_usage(),
                fetch_publishing_jobs(),
                fetch_engine_health(),
                fetch_pb_collections_via_api(),  # v2 preferred path for DB health (Schema & Collection Monitor)
                fetch_social_status(),           # NEW: real-time 4-platform monitoring
                fetch_pb_health_lite(),          # lightweight unauthenticated /health/pb (orchestration + basic drift)
                return_exceptions=True
            )
            ok = any(r is True for r in results if not isinstance(r, Exception) and r is not False)
            update_connection_status(ok)
        finally:
            loading["all"] = False

        # Update header status
        status_label.set_text(get_connection_badge_text())
        last_refresh_ts = time.time()
        last_updated_label.set_text(f"last: {datetime.now().strftime('%H:%M:%S')}")

        # === KPI CARDS (enhanced with progress for rates) ===
        if metrics_data:
            kpi_cards["totalGenerations"].set_text(str(metrics_data.get("totalGenerations", 0)))
            kpi_cards["avgLatencyMs"].set_text(f"{metrics_data.get('avgLatencyMs', 0)}ms")
            psr = metrics_data.get("publishStats", {}).get("successRate", 0)
            kpi_cards["publish_success_rate"].set_text(f"{psr}%")
            kpi_cards["llm_calls"].set_text(str(len(metrics_data.get("recentLatencySamples", []))))
            kpi_cards["totalRefinements"].set_text(str(metrics_data.get("totalRefinements", 0)))
            kpi_cards["storageUsedBytes"].set_text(f"{metrics_data.get('storageUsedBytes', 0) / 1024 / 1024:.1f}MB")
            # Could attach progress elsewhere; for now update summary badges
        else:
            add_log("No metrics_data from /metrics/overview", "warn")

        # === OVERVIEW: Events ===
        events_container.clear()
        with events_container:
            for ev in events_data[:18]:
                msg = ev.get('message', '')
                ui.label(f"[{ev.get('timestamp','')[:19]}] {msg}").classes('text-zinc-300 hover:text-white cursor-default')

        # === OVERVIEW: Publishing (simple list) ===
        pub_container.clear()
        with pub_container:
            for job in publishing_data[:8]:
                status = job.get('status', 'unknown')
                ui.label(f"[{job.get('created','')[:16]}] {job.get('target','?')} → {status}").classes('text-xs')

        # === ENGINE HEALTH TABLE ===
        engine_table_container.clear()
        with engine_table_container:
            if engine_health and "engines" in engine_health:
                rows = []
                for name, info in engine_health.get("engines", {}).items():
                    rows.append({
                        "engine": name.upper(),
                        "reachable": "✅ YES" if info.get("reachable") else "❌ NO",
                        "url": info.get("url", ""),
                        "model": info.get("default_model", info.get("model", "-")),
                        "detail": info.get("error", "OK") if not info.get("reachable") else "healthy"
                    })
                ui.table(columns=[
                    {"name": "engine", "label": "Engine", "field": "engine"},
                    {"name": "reachable", "label": "Reachable", "field": "reachable"},
                    {"name": "url", "label": "URL", "field": "url"},
                    {"name": "model", "label": "Default Model", "field": "model"},
                    {"name": "detail", "label": "Status / Error", "field": "detail"},
                ], rows=rows, row_key="engine").classes('w-full text-xs')
            else:
                ui.label("No engine data. The /health/engines endpoint on blog-api is the source of truth.").classes('text-xs text-zinc-400')

        # Update quick summary
        if engine_health and "engines" in engine_health:
            reachable = sum(1 for e in engine_health["engines"].values() if e.get("reachable"))
            engine_summary.set_text(f"Engines: {reachable}/{len(engine_health['engines'])} reachable")

        # === SOCIAL TABLE + PLATFORM STATUS (enhanced real-time) ===
        social_table_container.clear()
        with social_table_container:
            if social_attempts or social_platform_status:
                # Better table using NiceGUI elements + badges where possible
                rows = []
                for a in social_attempts[:12]:
                    rows.append({
                        "ts": a.get("ts", "")[:19],
                        "platform": a.get("platform", ""),
                        "status": a.get("status", ""),
                        "message": a.get("message", "")[:85]
                    })
                t = ui.table(columns=[
                    {"name": "ts", "label": "Time", "field": "ts"},
                    {"name": "platform", "label": "Platform", "field": "platform"},
                    {"name": "status", "label": "Status", "field": "status"},
                    {"name": "message", "label": "Result / Message", "field": "message"},
                ], rows=rows, row_key="ts").classes('w-full text-xs')
                # Add click handler for detail (NiceGUI supports via on_select in newer; simple note)
            else:
                ui.label("No social post attempts yet. Use the Test buttons in the platform cards or implement real posting.").classes('text-xs text-zinc-400')

        # Update summary with platform health snapshot
        healthy_platforms = sum(1 for p, rec in social_platform_status.items() if rec.get("status") == "success")
        social_summary.set_text(f"Social: {healthy_platforms}/4 healthy • {len(social_attempts)} attempts • real-time via social_posts")

        # === LATENCY CHART + SPARKLINE ===
        if latency_data:
            times = [datetime.fromtimestamp(d['timestamp']/1000).strftime("%H:%M:%S") for d in latency_data[-25:]]
            values = [d.get('duration_ms', 0) for d in latency_data[-25:]]
            latency_chart.options['xAxis']['data'] = times
            latency_chart.options['series'][0]['data'] = values
            latency_chart.update()

            # Sparkline (last ~30)
            s_times = list(range(len(values[-30:])))
            sparkline.options['xAxis']['data'] = s_times
            sparkline.options['series'][0]['data'] = values[-30:]
            sparkline.update()

        # === LLM TABLE ===
        llm_table_container.clear()
        with llm_table_container:
            if llm_data:
                ui.table(columns=[
                    {"name": "t", "label": "Time", "field": "t"},
                    {"name": "model", "label": "Model", "field": "model"},
                    {"name": "tokens", "label": "Tokens", "field": "tokens"},
                    {"name": "dur", "label": "Duration (ms)", "field": "dur"},
                ], rows=[{
                    "t": datetime.fromtimestamp(d.get("timestamp", 0)/1000).strftime("%H:%M"),
                    "model": d.get("model", "?"),
                    "tokens": d.get("tokens", 0),
                    "dur": d.get("duration_ms", 0)
                } for d in llm_data[-12:]], row_key="t").classes('w-full text-xs')
            else:
                ui.label("LLM usage will appear after generation calls.").classes('text-xs text-zinc-400')

        # === PUBLISHING TABLE ===
        pub_table_container.clear()
        with pub_table_container:
            if publishing_data:
                ui.table(columns=[
                    {"name": "id", "label": "Job", "field": "id"},
                    {"name": "target", "label": "Target", "field": "target"},
                    {"name": "status", "label": "Status", "field": "status"},
                    {"name": "msg", "label": "Message", "field": "msg"},
                ], rows=[{
                    "id": j.get("id", "")[:18],
                    "target": j.get("target", ""),
                    "status": j.get("status", ""),
                    "msg": j.get("message", "")[:70]
                } for j in publishing_data[:12]], row_key="id").classes('w-full text-xs')
            else:
                ui.label("Publishing jobs appear here after /publish calls or from events.").classes('text-xs text-zinc-400')

        # === DB / SCHEMA PANEL (first-class, polished with badges + progress) ===
        db_table_container.clear()
        with db_table_container:
            cols = db_health.get("collections", [])
            if cols:
                # Enhanced table + use nice badges in a follow-up column or note
                table_rows = []
                healthy = 0
                for c in cols:
                    st = c.get("status", "unknown")
                    if st == "healthy":
                        healthy += 1
                    table_rows.append({
                        "name": c["name"],
                        "count": c.get("totalItems", "?"),
                        "status": st,
                        "note": c.get("note", "")[:55]
                    })
                ui.table(columns=[
                    {"name": "name", "label": "Collection", "field": "name"},
                    {"name": "count", "label": "Records", "field": "count"},
                    {"name": "status", "label": "Health", "field": "status"},
                    {"name": "note", "label": "Note", "field": "note"},
                ], rows=table_rows, row_key="name").classes('w-full text-xs')

                # Compute simple health %
                total_c = len(cols)
                pct = (healthy / total_c) if total_c > 0 else 0.5
                try:
                    health_progress.set_value(pct)
                    health_pct.set_text(f"{int(pct*100)}% ({healthy}/{total_c} healthy)")
                except Exception:
                    pass  # refs may not exist in all render paths
            else:
                ui.label("Run refresh — now powered by /metrics/pb-collections endpoint for accurate server-side counts.").classes('text-xs text-zinc-400')

            src = db_health.get("source", "direct")
            if db_health.get("pb_reachable"):
                db_summary.set_text(f"DB: reachable ✓ ({src})")
            else:
                db_summary.set_text("DB: unreachable / token issue")

            # Lite health from /health/pb (Schema Monitor coordination — unauth pollable)
            if pb_lite_health and pb_lite_health.get("reachable") is not None:
                with ui.row().classes('gap-2 items-center text-[10px] mt-1'):
                    r = "✅" if pb_lite_health.get("reachable") else "❌"
                    ui.label(f"Lite /health/pb: {r} {pb_lite_health.get('pb_base','')}").classes('font-mono text-zinc-400')
                    miss = [c.get("name") for c in pb_lite_health.get("collections_checked", []) if c.get("status") == "missing"]
                    if miss:
                        ui.label(f"missing: {', '.join(miss[:3])}").classes('text-amber-400')

        # Schema registry (static + dynamic from schemas.py)
        schema_info.clear()
        with schema_info:
            schemas = [
                ("QuizResponse", "3 questions, 4 options each + explanations"),
                ("VideoStoryboardResponse", "3-5 cinematic scenes with voiceover + timing"),
                ("SeoResponse", "meta + slug + keywords + score + suggestions"),
                ("SocialKitResponse", "twitterThread + linkedin + insta + fb + tiktok + youtube"),
                ("PublishJobOut", "multi-target job status + results (used by publish_jobs collection)"),
                ("AudioResponse / CoverResponse", "media generation outputs"),
            ]
            for name, desc in schemas:
                with ui.row().classes('gap-2 items-center mb-0.5'):
                    make_status_badge("enforced")
                    ui.label(f"{name}: {desc}").classes('text-xs')
            ui.label("→ Extend with SocialPostResult / IntegrationToken models when user_integrations + social_posts land.").classes('text-[10px] mt-1 text-emerald-400')

        # === LOGS ===
        try:
            log_area.clear()
            for line in logs[-80:]:
                log_area.push(line)
        except Exception:
            pass

        add_log("Dashboard refreshed", "success")

        # Manage timer
        if timer_ref:
            timer_ref.active = auto_refresh_enabled
            if auto_refresh_enabled:
                timer_ref.interval = refresh_interval

    async def refresh_db_only():
        await fetch_pb_collections_via_api()  # v2: prefers the new robust endpoint
        await refresh_all()

    async def run_social_test(platform: str):
        await test_social_post(platform)
        await fetch_social_status()
        await refresh_all()

    async def verify_social_token(platform: str):
        """Simulate token verification (real impl would call platform API with stored token)."""
        add_log(f"Verifying token placeholder for {platform} (server-side only)", "info")
        ui.notify(f"Token verification for {platform} is a server-side operation. Check PB settings or implement /social/verify in blog-api.", type="info")
        # In future: call a real verify endpoint
        await fetch_social_status()
        await refresh_all()

    def open_token_edit_modal(platform: str):
        """Edit placeholder (tokens never leave server; this is UI affordance)."""
        with ui.dialog() as d, ui.card().classes('w-[380px]'):
            ui.label(f"Edit Token Placeholder — {platform.upper()}").classes('text-lg font-semibold')
            ui.label("This value is illustrative only. Real encrypted tokens live exclusively in PocketBase (settings/user_integrations).").classes('text-xs text-zinc-400 mb-2')
            tok_input = ui.input("New token (will not be sent here)", value="sk-..." + platform[:3], password=True).classes('w-full')
            with ui.row().classes('gap-2 mt-3'):
                def do_placeholder_save():
                    add_log(f"Token placeholder updated for {platform} (client UI only — apply in PB Admin)", "warn")
                    ui.notify("Placeholder saved locally in UI. Persist real token via PocketBase admin or future secure endpoint.", type="warning")
                    d.close()
                    asyncio.create_task(refresh_all())
                ui.button("Save Placeholder (UI only)", on_click=do_placeholder_save).props('color=amber')
                ui.button("Cancel", on_click=d.close).props('outline')
        d.open()

    async def show_social_detail(platform: str):
        rec = social_platform_status.get(platform, {})
        await show_detail(f"Social Platform: {platform}", {
            "platform": platform,
            "current_status": rec,
            "recent_attempts": [a for a in social_attempts if a.get("platform") == platform][:5],
            "recommendation": "Implement real posting + recording to social_posts collection in blog-api/routers/social.py"
        })

    def clear_logs():
        global logs
        logs = [f"[{datetime.now().strftime('%H:%M:%S')}] Logs cleared"]
        ui.notify("Logs cleared")

    # ========== TIMER + INITIAL ==========
    timer_ref = ui.timer(refresh_interval, lambda: asyncio.create_task(refresh_all()), active=auto_refresh_enabled)

    # Initial load + try auto-load token from browser if none in env
    await refresh_all()
    add_log("Initial data loaded from blog-api + PocketBase")

    # One-time attempt to hydrate token from localStorage (non-blocking)
    async def try_autoload_token():
        global AUTH_TOKEN
        try:
            tok = await ui.run_javascript('return localStorage.getItem("blog_monitor_token") || "";', timeout=1.2)
            if tok and not AUTH_TOKEN:
                AUTH_TOKEN = tok
                add_log("Auto-loaded token from browser localStorage", "success")
                await refresh_all()
        except Exception:
            pass
    asyncio.create_task(try_autoload_token())

    # Legacy connect kept for header (now mostly in dialog)
    def connect(new_token: str):
        global AUTH_TOKEN
        AUTH_TOKEN = new_token.strip()
        ui.notify("Token updated — refreshing...", type="info")
        asyncio.create_task(refresh_all())


# ========== MONITOR SELF HEALTH ENDPOINT (for deployment / orchestration) ==========
@app.get("/health")
async def monitor_self_health():
    """Lightweight health + info for uptime monitors, Caddy, Docker, etc."""
    uptime = (datetime.now(timezone.utc) - START_TIME).total_seconds()
    return {
        "status": "ok",
        "service": "blog-monitor",
        "version": MONITOR_VERSION,
        "uptime_seconds": round(uptime),
        "api_base": API_BASE,
        "pb_base": PB_BASE,
        "connection": connection_status,
        "last_refresh": last_refresh_ts,
        "consecutive_errors": consecutive_errors,
        "auto_refresh": auto_refresh_enabled,
        "features": ["engine-health", "social-platform-realtime", "pb-collections-endpoint", "pb-health-lite", "schema-drift-detector", "token-placeholders", "sidebar-links", "db-schema-firstclass", "nicegui-badges-progress-modals", "error-boundaries", "localStorage-persist", "schema-monitor-coordination"]
    }

# Run the app
if __name__ in {"__main__", "__mp_main__"}:
    ui.run(
        host="0.0.0.0",
        port=8088,
        title="Studio Monitor",
        reload=False,
    )
