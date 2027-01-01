import asyncio
import logging
import traceback
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import AUTH_STATE_HEADER
from .bootstrap import init_db
from .config import get_settings, validate_runtime_secrets
from .jobs.sheet_sync import run_attendance_sync_worker
from .platform.delivery.errors import DeliveryError
from .routes import router
from .services import UnknownPersonError
from .schemas import Envelope, ErrorBody

# Headers the SPA must be able to read off a platform response. `X-Sigma-Auth-State`
# drives the temp-password flow; `ETag` is the `If-Match` token a client echoes back;
# `Idempotency-Replayed` tells a retry it was a replay; `Retry-After` paces a 503.
# `Content-Disposition` carries the filename a W6 document download or export arrives
# under, and `X-Sigma-Manifest-SHA256` the digest of an export's `manifest.json` —
# verifying the manifest against a line inside the file it would have to trust proves
# nothing on its own (W6 §8). There is no CORSMiddleware in this app; this tuple,
# applied below, is the whole mechanism.
_EXPOSED_PLATFORM_HEADERS = (
    AUTH_STATE_HEADER,
    "ETag",
    "Idempotency-Replayed",
    "Retry-After",
    "Content-Disposition",
    "X-Sigma-Manifest-SHA256",
)

# Use uvicorn's logger so scheduler + sync messages appear in the normal server output.
logger = logging.getLogger("uvicorn.error")


API_DESCRIPTION = """\
The internal API behind the **Sigma Dashboard** — attendance, daily reports &
performance, goals, and project condition for the Viper-tracked team.

### Conventions
- **Base path:** every endpoint lives under `/api/v1`.
- **Envelope:** every response is `{ "data": <payload|null>, "meta": {…}, "error": <null|{code,message,details}> }`.
  On success `error` is `null`; on failure `data` is `null` and the HTTP status is non-2xx.
- **Time:** datetimes are ISO-8601 with offset; dates are `YYYY-MM-DD` (the shift day, Asia/Tashkent).

### Authentication
Two schemes (see the **Authorize** button):
- **AdminBearer** — `POST /auth/login` returns an `access_token`; send it as
  `Authorization: Bearer <token>` on every read/admin endpoint. Tokens expire (default 8h).
- **ViperToken** — the ingest agent writes via `/viper/*` using the shared `X-Viper-Token`
  header (a bearer of the same secret also works). If X-Viper-Token is present,
  it alone decides, even when wrong; the bearer is used only when the header is absent.

### Errors
`401` missing/invalid credentials · `403` wrong subject · `404` not found ·
`422` validation (details in `error.details.errors`). All errors use the envelope above.
"""

OPENAPI_TAGS = [
    {"name": "Auth", "description": "Log in, inspect the current user, and change your own password."},
    {"name": "Users", "description": "Admin-only account management — create, edit, reset, disable, and delete users."},
    {"name": "Dashboard", "description": "Aggregated home view for a shift day."},
    {"name": "Attendance", "description": "Tonight's shift, history grid, weekly lateness summary, and chase state."},
    {"name": "Reports", "description": "Daily reports and the performance roll-up."},
    {"name": "Performance", "description": "Strict WHAT/HOW/WHY evaluation — leaderboard, composite grade, weekly evaluations, and feedback."},
    {"name": "Goals", "description": "Active goals and at-risk goals."},
    {"name": "Projects", "description": "Per-topic project condition — admin create/edit/archive/delete, task checklist, and log timeline."},
    {"name": "Viper ingest", "description": "Write API used by the Viper agent (authenticated with `X-Viper-Token`)."},
    {"name": "Google Sheets", "description": "Preview, import, and sync the HR attendance spreadsheet."},
    {"name": "HQ", "description": "Read-only Sigma workforce control plane — projects, tasks, workers, sessions, swarms, heartbeats, and blockers aggregated from SigmaControl/SigmaLink."},
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    validate_runtime_secrets(get_settings())
    init_db()
    settings = get_settings()
    task: asyncio.Task | None = None
    if settings.sheet_sync_enabled and settings.google_credentials_path:
        task = asyncio.create_task(run_attendance_sync_worker(settings))
        logger.info(
            "attendance sheet auto-sync scheduled every %d min",
            max(1, settings.sheet_sync_interval_minutes),  # report the floored cadence the loop actually uses
        )
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


# Pydantic's error dicts also carry "input" (the submitted value — for a `missing`
# error, the whole body), "ctx" (which can embed that value too) and "url". A 422 for a
# malformed login would otherwise echo the password straight back, so the handler keeps
# only the keys that describe *what* is wrong, never *what was sent*.
_VALIDATION_ERROR_KEYS = ("type", "loc", "msg")


def safe_validation_errors(exc: RequestValidationError) -> list[dict]:
    """Validation errors with every echo of the submitted payload stripped."""
    return [
        {key: error[key] for key in _VALIDATION_ERROR_KEYS if key in error}
        for error in exc.errors()
    ]


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict | None = None,
    headers: dict | None = None,
) -> JSONResponse:
    envelope = Envelope(
        data=None,
        meta={},
        error=ErrorBody(code=code, message=message, details=details or {}),
    )
    return JSONResponse(status_code=status_code, content=jsonable_encoder(envelope), headers=headers)


# The only thing an unexpected platform failure ever says. Exception text can carry a DSN,
# a credential or a row's contents, and Starlette's default 500 body is plaintext, which
# would also break the envelope contract the SPA parses.
PLATFORM_INTERNAL_ERROR = "Something went wrong. Try again."
PLATFORM_LOG_PREFIX = "/api/v1/platform"


def _log_route(request: Request) -> str:
    """The matched route *template* (never the concrete path, which carries row ids).

    FastAPI records the matched APIRoute in `scope["route"]` before it solves dependencies,
    so it is set for the failures this handler sees; when it is not, fall back to the fixed
    prefix rather than echoing the request path.
    """
    path = getattr(request.scope.get("route"), "path", None)
    return path if isinstance(path, str) else PLATFORM_LOG_PREFIX


def _safe_frames(exc: BaseException) -> str:
    """The traceback as `file:line:function` only.

    `logger.exception` / `exc_info` would write the exception's own message and its whole
    `__cause__`/`__context__` chain into the log — a DSN, a bound SQL parameter or a row's
    contents. The frame list says where the failure happened without reproducing any value,
    and only this exception's own traceback is walked, never the chain.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    return " < ".join(f"{frame.filename}:{frame.lineno}:{frame.name}" for frame in frames) or "no frames"


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        summary="Internal ops dashboard API for the Viper-tracked team.",
        description=API_DESCRIPTION,
        openapi_tags=OPENAPI_TAGS,
        contact={"name": "Sigma Dashboard (internal)"},
        license_info={"name": "Proprietary — internal use only"},
        lifespan=lifespan,
        swagger_ui_parameters={"defaultModelsExpandDepth": 2, "displayRequestDuration": True},
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
        # Keep the exception's own headers: the temp-password gate carries
        # `X-Sigma-Auth-State: password-change-required` on its 403, and WWW-Authenticate
        # rides along the same way. Without this they are dropped by the envelope handler.
        return error_response(exc.status_code, "HTTP_ERROR", str(exc.detail), headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(
            422, "VALIDATION_ERROR", "Request validation failed", {"errors": safe_validation_errors(exc)}
        )

    @app.exception_handler(UnknownPersonError)
    async def unknown_person_handler(_: Request, exc: UnknownPersonError) -> JSONResponse:
        return error_response(422, "UNKNOWN_PERSON", str(exc))

    @app.exception_handler(DeliveryError)
    async def delivery_error_handler(_: Request, exc: DeliveryError) -> JSONResponse:
        # Delivery refusals carry a *stable* code through `error.code` and a structured
        # `error.details` (current_version, offending fields). The generic HTTPException
        # handler above would flatten every one of them to `HTTP_ERROR`, which is right
        # for 401/403/404 and wrong for a conflict the actor can already see.
        return error_response(exc.status_code, exc.code, exc.message, exc.details, headers=exc.headers)

    app.include_router(router)

    from .assistant import router as assistant_router
    app.include_router(assistant_router)

    from .hq.router import router as hq_router
    app.include_router(hq_router)

    from .hq.actions import router as hq_actions_router
    app.include_router(hq_actions_router)

    from .platform.routes import router as platform_auth_router
    app.include_router(platform_auth_router)

    from .platform.read_routes import router as platform_read_router
    app.include_router(platform_read_router)

    from .platform.delivery.routes import router as delivery_router
    app.include_router(delivery_router)

    from .platform.delivery.tasks import router as delivery_tasks_router
    app.include_router(delivery_tasks_router)

    from .platform.delivery.reviews import router as delivery_reviews_router
    app.include_router(delivery_reviews_router)

    from .platform.delivery.icon_routes import router as delivery_icon_router
    app.include_router(delivery_icon_router)

    from .platform.documents.routes import router as delivery_documents_router
    app.include_router(delivery_documents_router)

    @app.middleware("http")
    async def _no_store_platform(request, call_next):
        # Every /api/v1/platform response — auth *and* the per-area reads, successes and
        # errors alike (401/403/404/422/429/500) — must never be cached: Back after logout
        # must not replay an authenticated response, and a shared cache must not serve one
        # user's area data to the next. The read router's prefix covers the auth router's.
        is_platform = request.url.path.startswith(platform_read_router.prefix)
        try:
            response = await call_next(request)
        except Exception as exc:
            # An exception escaping call_next would otherwise reach Starlette's
            # ServerErrorMiddleware, which answers with a plaintext "Internal Server Error"
            # outside this middleware — so no envelope and no cache headers. Convert it
            # here instead, for platform routes only: the client gets one fixed message and
            # the log gets class name + frames, no exception text and no exc_info. Non-platform
            # routes keep the old behaviour.
            if not is_platform:
                raise
            logger.error(
                "unhandled error on %s %s: %s at %s",
                request.method,
                _log_route(request),
                type(exc).__name__,
                _safe_frames(exc),
            )
            response = error_response(500, "INTERNAL_ERROR", PLATFORM_INTERNAL_ERROR)
        if is_platform:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            # Browser JS can only read these headers cross-origin if they are exposed.
            response.headers["Access-Control-Expose-Headers"] = ", ".join(_EXPOSED_PLATFORM_HEADERS)
        return response

    dist = Path(settings.frontend_dist_path)
    if dist.exists():
        assets = dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")

    return app


app = create_app()
