"""Приложение FastAPI: страницы интерфейса и REST API."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (
    __version__, access, agent_audit, ai_settings, db, desktop_profile, desktop_setup, export, files, importer, inputs, journal, live, llm, passports, plans, projects,
    prompt_builder, prompt_history, prompts_api, regenerations, settings_api, shot_cleanup, shots, templates, tools,
)
from .events import hub
from .auth import (
    LOCAL, SESSION_COOKIE, SESSION_MAX_AGE, TUNNEL, Actor, _session_secret, agent_token, get_actor, issue_session,
    local_human_enabled, request_via,
)
from .config import APP_DIR, settings
from .errors import ApiError, api_error_handler, http_error_handler, validation_error_handler
from .keys import agent_keys
from .fields import QA_ITEMS, SHOT_TYPES, TOOLS
from .statuses import AGENT_TRANSITIONS, HUMAN_ONLY, STATUSES
from .system import disk_status, project_folders

STATIC_DIR = APP_DIR / "static"
LOCAL_HOSTS = {"localhost", "127.0.0.1"}

API_DESCRIPTION = """
REST API монтажной таблицы Montage Board.

**Ключ агента** — в заголовке `X-API-Key` (кнопка *Authorize* справа) или `Authorization: Bearer <ключ>`.
Ключ выдаёт владелец. Проверить ключ: `GET /api/whoami`.

**Ошибки** всегда в одном формате: `{"error": {"code", "message", "how_to_fix", "details"}}` —
`code` для программы, `message` и `how_to_fix` по-русски.

Агент не ставит статусы «Нужно видео» и «Принято», не удаляет шоты и файлы.
"""


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    if settings.desktop_home and not desktop_profile.load(settings.desktop_home):
        settings.projects_root.mkdir(parents=True, exist_ok=True)
    agent_keys.adopt_legacy()
    _session_secret()
    await run_in_threadpool(shot_cleanup.maintain_trash)
    trash_task = asyncio.create_task(shot_cleanup.maintain_periodically())
    try:
        yield
    finally:
        trash_task.cancel()
        with suppress(asyncio.CancelledError):
            await trash_task
        hub.close_all()


app = FastAPI(
    title="Montage Board",
    version=__version__,
    description=API_DESCRIPTION,
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)
app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(StarletteHTTPException, http_error_handler)

TUNNEL_UI_CLOSED = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Montage Board</title>
<style>body{margin:0;background:#0e1014;color:#e4e7ee;font:15px/1.5 "Segoe UI",system-ui,sans-serif;
display:grid;place-items:center;min-height:100vh;padding:16px;box-sizing:border-box}
main{max-width:460px}h1{font-size:20px;font-weight:600;margin:0 0 8px}p{color:#8d96a7;margin:0}</style>
</head><body><main><h1>Вход закрыт</h1>
<p>Интерфейс Montage Board снаружи открывается только после входа через Cloudflare Access.
API для агентов работает по ключу: /api/…</p></main></body></html>"""

# LOCAL_HUMAN=off (сервер): локальный порт только для API по ключу, человека на нём нет.
LOCAL_UI_CLOSED = TUNNEL_UI_CLOSED.replace(
    "Интерфейс Montage Board снаружи открывается только после входа через Cloudflare Access.",
    "На этом компьютере интерфейс Montage Board открывается только через Cloudflare Access, "
    "не через локальный порт.",
)


UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _desktop_cross_site(request: Request, host: str) -> bool:
    """Защита вкладки на ПК от чужих сайтов (CSRF и чтение через DNS-подмену).

    Отбиваем только то, что может прийти из браузера от чужого имени:
      * браузерный запрос с чужим Origin, Referer или Sec-Fetch-Site;
      * изменяющий запрос по cookie сессии без Origin — браузер всегда ставит Origin
        на POST/PUT/PATCH/DELETE своей вкладки, отсутствие значит «не наша вкладка».
    Запросы с ключом агента (Bearer или X-API-Key) не проверяются: они не опираются на
    cookie, ключ чужой странице неизвестен, а такой заголовок браузер с чужого сайта без
    CORS-разрешения не отправит. Неверный ключ дальше получит 401, к cookie он не откатится.
    GET по cookie без Origin — норма: так браузер ходит из своей вкладки и открывает страницы.
    """
    if agent_token(request):
        return False
    expected = f"http://{host}:{settings.local_port}"
    origin = request.headers.get("origin")
    if origin is not None and origin != expected:
        return True
    is_api = request.url.path.startswith("/api/")
    if is_api and (referer := request.headers.get("referer")):
        try:
            source = urlsplit(referer)
            if f"{source.scheme}://{source.netloc}" != expected:
                return True
        except ValueError:
            return True
    site = request.headers.get("sec-fetch-site")
    if site in {"cross-site", "same-site"} and (is_api or request.method not in {"GET", "HEAD"}):
        return True
    return origin is None and request.method in UNSAFE_METHODS and SESSION_COOKIE in request.cookies



@app.middleware("http")
async def gatekeeper(request: Request, call_next):
    via = request_via(request)
    path = request.url.path
    is_api = path.startswith("/api/")
    identity = None  # личность из Access — для сессии через туннель

    if via == LOCAL:
        # Защита от DNS rebinding: чужой сайт не сможет обратиться к сервису под своим именем.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in LOCAL_HOSTS:
            return ApiError(400, "bad_host", f"Неверный адрес «{host}».",
                            f"Откройте http://localhost:{settings.local_port}/").response()
        if settings.desktop_home and _desktop_cross_site(request, host):
            return ApiError(403, "cross_site_request", "Запрос должен исходить из вкладки Montage Board.").response()
        if not is_api and not local_human_enabled():
            return HTMLResponse(LOCAL_UI_CLOSED, status_code=403)
    elif not is_api:
        # Снаружи интерфейс — только с проверенным токеном Access (подпись, издатель, AUD, срок, почта).
        try:
            identity = await run_in_threadpool(access.verify, request.headers.get(access.HEADER))
        except access.AccessDenied as exc:
            access.log.warning("интерфейс закрыт: %s %s — %s", request.method, path, exc)
            return HTMLResponse(TUNNEL_UI_CLOSED, status_code=403)

    needs_setup = settings.desktop_home and not desktop_profile.load(settings.desktop_home)
    if needs_setup and is_api and request.method not in {"GET", "HEAD", "OPTIONS"} and path not in {"/api/setup", "/api/setup/check"}:
        response = ApiError(409, "setup_required", "Сначала завершите мастер первого запуска.").response()
    elif needs_setup and not is_api and path not in {"/setup", "/docs"} and not path.startswith("/static/"):
        response = RedirectResponse("/setup")
    else:
        response = await call_next(request)
    if settings.desktop_home:
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    if not is_api:
        # Браузер каждый раз сверяется с сервером (ответ 304, если файл не менялся).
        response.headers["Cache-Control"] = "no-cache"
        if request.method == "GET" and not path.startswith("/static/") and not agent_token(request):
            if via == LOCAL:
                response.set_cookie(SESSION_COOKIE, issue_session(LOCAL), max_age=SESSION_MAX_AGE,
                                    httponly=True, samesite="strict", path="/")
            elif identity:
                # Сессия через туннель живёт не дольше токена Access.
                exp = identity["exp"]
                response.set_cookie(SESSION_COOKIE, issue_session(TUNNEL, exp=exp),
                                    max_age=max(0, exp - int(time.time())),
                                    httponly=True, secure=True, samesite="strict", path="/")
                access.log.info("вход через Access: %s %s (%s), сессия до %s UTC", request.method, path,
                                identity["email"], time.strftime("%Y-%m-%d %H:%M", time.gmtime(exp)))
    return response


@app.middleware("http")
async def audit_agent_requests(request: Request, call_next):
    if not agent_token(request):
        return await call_next(request)
    try:
        response = await call_next(request)
    except Exception:
        await run_in_threadpool(agent_audit.response, request, 500)
        raise
    await run_in_threadpool(agent_audit.response, request, response.status_code)
    return response


for module in (projects, inputs, shots, importer, files, plans, prompts_api, llm, templates, tools, journal, export, live,
               settings_api, ai_settings, desktop_setup, regenerations, shot_cleanup):
    app.include_router(module.router)


@app.get("/api/health", tags=["Система"], summary="Сервис работает (без ключа)")
def health() -> dict:
    result = {"status": "ok", "version": __version__}
    if settings.desktop_home:
        result["app"] = "montage-board"
    return result


@app.get("/api/whoami", tags=["Система"], summary="Кто я: проверка ключа")
def whoami(actor: Actor = Depends(get_actor)) -> dict:
    identity = {"name": actor.name, "kind": actor.kind, "via": actor.via}
    if actor.role and not actor.legacy:
        identity["role"] = actor.role
    return identity


@app.get("/api/meta", tags=["Система"], summary="Справочники: статусы, переходы, типы шотов, QA, файлы")
def meta(_actor: Actor = Depends(get_actor)) -> dict:
    return {
        "statuses": [{"code": c, "label": lbl, "human_only": c in HUMAN_ONLY} for c, lbl in STATUSES],
        "agent_transitions": [{"from": a, "to": b} for a, b in AGENT_TRANSITIONS],
        "shot_types": [{"code": c, "label": lbl} for c, lbl in SHOT_TYPES.items()],
        "tools": TOOLS,
        "qa_items": [{"code": c, "label": lbl} for c, lbl in QA_ITEMS.items()],
        "file_kinds": [
            {"code": k, "label": v[2], "extensions": list(files.VIDEO_EXT if k == "clip" else files.IMAGE_EXT)}
            for k, v in files.KINDS.items()
        ],
        "character_ref_roles": [{"code": c, "label": lbl} for c, lbl in passports.CHARACTER_REF_ROLES.items()],
        "style_ref_roles": [{"code": c, "label": lbl} for c, lbl in passports.STYLE_REF_ROLES.items()],
        "tool_kinds": [{"code": c, "label": lbl} for c, lbl in tools.KINDS.items()],
        "tool_flags": [{"code": c, "label": lbl} for c, lbl in tools.FLAGS.items()],
        "frame_modes": [{"code": c, "label": lbl} for c, lbl in plans.FRAME_MODES.items()],
        "prompt_stages": [{"code": c, "label": lbl, "field": f, "buildable": c in prompt_builder.BUILD_STAGES}
                          for c, (f, lbl) in prompt_history.STAGES.items()],
        "claim_minutes": settings.claim_minutes,
        "max_upload_mb": settings.max_upload_mb,
        "human_name": settings.human_name,
    }


@app.get("/api/system/disk", tags=["Система"], summary="Свободное место на диске с проектами")
def disk(_actor: Actor = Depends(get_actor)) -> dict:
    return disk_status(settings.projects_root, settings.disk_warn_gb)


@app.get("/api/system/info", tags=["Система"], summary="Версия, корневая папка, папки проектов")
def info(_actor: Actor = Depends(get_actor)) -> dict:
    return {
        "version": __version__,
        "montage_root": str(settings.projects_root),
        "project_folders": project_folders(settings.projects_root),
        **({"desktop_setup": not desktop_profile.load(settings.desktop_home).get("provider")}
           if settings.desktop_home else {}),
    }


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/p/{project_id}", include_in_schema=False)
def project_page(project_id: int) -> FileResponse:
    return FileResponse(STATIC_DIR / "project.html")


@app.get("/settings", include_in_schema=False)
def settings_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "settings.html")


@app.get("/setup", include_in_schema=False)
def setup_page():
    if not settings.desktop_home or desktop_profile.load(settings.desktop_home).get("provider"):
        return RedirectResponse("/")
    return FileResponse(STATIC_DIR / "setup.html")
