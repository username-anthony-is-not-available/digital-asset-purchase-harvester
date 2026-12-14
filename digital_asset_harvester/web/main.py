import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..telemetry.prometheus import record_http_request, render_prometheus
from .api import _save_tasks
from .api import router as api_router
from .api import tasks
from .auth import (
    AUTH_COOKIE_NAME,
    AUTH_TOKEN,
    AUTH_TOKEN_GENERATED,
    SESSION_TTL_SECONDS,
    create_session_token,
    verify_auth_token,
    verify_session_token,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Cleanup stale and old tasks on startup."""
    import asyncio

    from . import api

    api.main_loop = asyncio.get_running_loop()
    if AUTH_TOKEN_GENERATED:
        print(
            "DAP_WEB_AUTH_TOKEN is unset. A temporary web access token was generated; "
            f"enter this token in the browser login page: {AUTH_TOKEN}"
        )

    modified = False
    now = datetime.now()
    cutoff = now - timedelta(hours=24)

    tasks_to_delete = []

    for task_id, task in tasks.items():
        # 1. Handle stale processing tasks
        if task.get("status") == "processing":
            task["status"] = "failed"
            task["error"] = "Task interrupted by server restart"
            modified = True

        # 2. Identify old tasks for pruning
        created_at_str = task.get("created_at")
        if created_at_str:
            try:
                created_at = datetime.fromisoformat(created_at_str)
                if created_at < cutoff:
                    tasks_to_delete.append(task_id)
            except (ValueError, TypeError):
                # If timestamp is invalid, we could either keep it or prune it.
                # Pruning invalid timestamps is safer for maintenance.
                tasks_to_delete.append(task_id)

    # 3. Perform pruning
    for task_id in tasks_to_delete:
        del tasks[task_id]
        modified = True

    if modified:
        _save_tasks()
    yield


app = FastAPI(lifespan=lifespan)

app.mount("/static", StaticFiles(directory="digital_asset_harvester/web/static"), name="static")
templates = Jinja2Templates(directory="digital_asset_harvester/web/templates")

app.include_router(api_router, prefix="/api")


def _safe_redirect_path(candidate: Optional[str]) -> str:
    """Only allow local relative paths after successful login."""
    if not candidate or candidate.startswith("//") or "\\" in candidate or "\r" in candidate or "\n" in candidate:
        return "/"
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return "/"
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


@app.middleware("http")
async def require_authentication(request: Request, call_next):
    """Require a signed session before serving user data or accepting API actions."""
    path = request.url.path
    if path in {"/login", "/auth/login"} or path.startswith("/static/"):
        return await call_next(request)

    auth_scheme, _, auth_credential = request.headers.get("authorization", "").partition(" ")
    has_valid_bearer_token = auth_scheme.lower() == "bearer" and verify_auth_token(auth_credential.strip())
    if verify_session_token(request.cookies.get(AUTH_COOKIE_NAME)) or has_valid_bearer_token:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    if path.startswith("/api/"):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required"},
            headers={"Cache-Control": "no-store"},
        )

    next_path = request.url.path
    if request.url.query:
        next_path += f"?{request.url.query}"
    response = RedirectResponse(
        url=f"/login?next={quote(next_path, safe='')}",
        status_code=303,
        headers={"Cache-Control": "no-store"},
    )
    return response


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    next_path = _safe_redirect_path(request.query_params.get("next"))
    return templates.TemplateResponse(request, "login.html", {"next": next_path})


@app.post("/auth/login")
async def login(request: Request, token: str = Form(...), next_path: str = Form("/", alias="next")):
    if not verify_auth_token(token):
        safe_next = _safe_redirect_path(next_path)
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": safe_next, "error": "Invalid access token."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )

    response = RedirectResponse(url=_safe_redirect_path(next_path), status_code=303)
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=create_session_token(),
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/auth/logout")
async def logout(request: Request):
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(
        key=AUTH_COOKIE_NAME,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def prometheus_middleware(request: Request, call_next):
    """Record API request counts and response times for Prometheus.

    The ``/metrics`` endpoint itself is not recorded: a Prometheus scrape
    every 15s would otherwise dominate the request counts.
    """
    start = time.perf_counter()
    response = await call_next(request)
    if request.url.path != "/metrics":
        record_http_request(
            request.method,
            request.url.path,
            response.status_code,
            time.perf_counter() - start,
        )
    return response


@app.get("/")
async def root(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.get("/status/{task_id}")
async def status_page(request: Request, task_id: str):
    return templates.TemplateResponse(request, "status.html", {"task_id": task_id})


@app.get("/metrics")
async def metrics_page(request: Request):
    """Serve the metrics dashboard, or Prometheus exposition text.

    Prometheus scrapes request ``text/plain``; browsers get the HTML
    dashboard. The scrape endpoint is ``GET /metrics`` with an
    ``Accept: text/plain`` header (e.g. ``curl -H 'Accept: text/plain'
    localhost:8000/metrics``).
    """
    if "text/plain" in request.headers.get("accept", ""):
        return PlainTextResponse(render_prometheus(), media_type="text/plain; version=0.0.4")
    return templates.TemplateResponse(request, "metrics.html")


def run():
    """Run the Web UI server."""
    import uvicorn

    uvicorn.run("digital_asset_harvester.web.main:app", host="127.0.0.1", port=8000, reload=True)
