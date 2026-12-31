import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.api.exceptions import register_exception_handlers, unexpected_error
from app.api.routes import router
from app.core.config import BASE_DIR, get_settings
from app.core.logging import configure_logging
from app.observability.tracing import (
    generate_request_id,
    request_context,
    request_start_var,
)


configure_logging()
settings = get_settings()


app = FastAPI(title=settings.app_name, version="1.0.0")

register_exception_handlers(app)

app.include_router(router)
app.mount("/static/css", StaticFiles(directory=str(BASE_DIR / "static" / "css")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.middleware("http")
async def tracing_middleware(request: Request, call_next):
    # Caller-controlled IDs can contain credentials and reach every log record.
    request_id = generate_request_id()
    request_start_var.set(time.perf_counter())
    with request_context(request_id):
        try:
            response = await call_next(request)
        except Exception as exc:
            # Handle failures here before the ASGI server logs the raw traceback.
            response = unexpected_error(exc)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        response.headers["x-request-id"] = request_id
        return response


# Explicit CORS origins only: no wildcard, no reflected request origins.
# Production deployments must set CORS_ORIGINS to their frontend origin(s).
def configure_cors(application: FastAPI, origins: list[str]) -> None:
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Organization-ID"],
    )


configure_cors(app, settings.cors_origins)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"app_name": settings.app_name})
