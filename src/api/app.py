import os
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded

from src.api.controllers import (
    app_controller,
    auth_controller,
    web_session_controller,
)
from src.api.middleware.sentry_middleware import SentryMiddleware, SentryAsyncContextMiddleware
from src.api.rate_limit import ServiceCallerMiddleware, shared_limiter, shared_rate_limit_exceeded_handler
from src.application.services.app_config_service import app_config
from src.application.services.env_service import load_env
from src.infrastructure.logging_config import setup_colored_logging
from src.infrastructure.monitoring import initialize_sentry

setup_colored_logging()

load_env()

initialize_sentry(
    dsn=os.getenv("SENTRY_DSN"),
    environment=app_config.get_environment(),
    release=app_config.get_version(),
    debug=app_config.is_debug(),
    traces_sample_rate=0.1
)

def _custom_operation_id(route: APIRoute) -> str:
    """Generate operationIds as kebab-joined path segments after `/api/`.

    Example: `/api/app/app-info` -> `app-app-info`.
    """
    parts = route.path.strip("/").split("/")
    if parts and parts[0] == "api":
        parts = parts[1:]
    return "-".join(parts) if parts else "root"

_API_DESCRIPTION = f"""
Baselland (`portal.sbl.ch`) Schulnetz REST API & WebUI.

Authenticates via F5 BIG-IP APM (`POST /api/authenticate/login`), discovers the school sub-path (e.g. `https://portal.sbl.ch/seksi`), and serves:
- **Noten** (`grades`)
- **Prüfungen** (`exams`)
- **Stundenplan** (`schedule`)
- **Start / Übersicht** (`home`)

Pass `X-Schulnetz-Base-Url: https://portal.sbl.ch/seksi` (the `schulnetz_base_url` returned by login) on `/api/websession/scrape` requests.

**Environment:** {app_config.get_environment()}
""".strip()

def _enabled(name: str) -> bool:
    return os.getenv(name, "true").strip().lower() not in ("false", "0", "no", "off")


OPENAPI_ENABLED = _enabled("OPENAPI_ENABLED")
DOCS_ENABLED = OPENAPI_ENABLED and _enabled("DOCS_ENABLED")

app = FastAPI(
    title="SchulwareAPI",
    description=_API_DESCRIPTION,
    version=app_config.get_version(),
    openapi_url="/openapi.json" if OPENAPI_ENABLED else None,
    redoc_url=None,
    docs_url=None,  # custom docs route below wires up the favicon
    generate_unique_id_function=_custom_operation_id,
)

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
app.mount("/assets", StaticFiles(directory=_ASSETS_DIR), name="assets")

_TEST_UI_DIR = Path(__file__).resolve().parents[2] / "test-ui"
if _TEST_UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=_TEST_UI_DIR, html=True), name="test-ui")

if DOCS_ENABLED:
    @app.get("/", include_in_schema=False)
    def swagger_ui():
        return get_swagger_ui_html(
            openapi_url=app.openapi_url,
            title=f"{app.title} - Docs",
            swagger_favicon_url="/assets/icon.svg",
        )

app.add_middleware(SentryMiddleware)
app.add_middleware(SentryAsyncContextMiddleware)
app.add_middleware(ServiceCallerMiddleware)

app.state.limiter = shared_limiter
app.add_exception_handler(RateLimitExceeded, shared_rate_limit_exceeded_handler)

app.include_router(app_controller.router)
app.include_router(auth_controller.router)
app.include_router(web_session_controller.router)

def _flatten_any_of_nullable(obj):
    if isinstance(obj, dict):
        if "anyOf" in obj and isinstance(obj["anyOf"], list) and len(obj["anyOf"]) == 2:
            types = obj["anyOf"]
            null_type = next((t for t in types if t.get("type") == "null"), None)
            real_type = next((t for t in types if t.get("type") != "null"), None)
            if null_type and real_type is not None:
                obj.pop("anyOf")
                obj["nullable"] = True
                if "$ref" in real_type:
                    obj["$ref"] = real_type["$ref"]
                elif "type" in real_type:
                    obj["type"] = real_type["type"]
                    for k, v in real_type.items():
                        if k != "type":
                            obj[k] = v
                return obj
        for v in obj.values():
            _flatten_any_of_nullable(v)
    elif isinstance(obj, list):
        for item in obj:
            _flatten_any_of_nullable(item)
    return obj

def custom_openapi():
    data = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    _flatten_any_of_nullable(data)
    if (("components" in data) and ("schemas" in data["components"])
            and ("ValidationError" in data["components"]["schemas"])
            and ("properties" in data["components"]["schemas"]["ValidationError"])
                and ("loc" in data["components"]["schemas"]["ValidationError"]["properties"])
                and ("items" in data["components"]["schemas"]["ValidationError"]["properties"]["loc"])):
        data["components"]["schemas"]["ValidationError"]["properties"]["loc"]["items"] = {"type": "string"}
    return data

app.openapi = custom_openapi
