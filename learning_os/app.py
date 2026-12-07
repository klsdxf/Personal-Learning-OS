"""One browser origin with separate teaching and companion data stores."""

from contextlib import asynccontextmanager
from pathlib import Path
import os

from fastapi import APIRouter, FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException

from companion import api as companion
from teaching import api as teaching
from teaching.db import tx


@asynccontextmanager
async def lifespan(app):
    if (
        os.getenv("LEARNING_OS_COMBINED") != "1"
        or os.getenv("COMPANION_MODE") == "demo"
    ):
        raise RuntimeError(
            "Combined deployment requires LEARNING_OS_COMBINED=1 and live teaching data"
        )
    async with teaching.app.router.lifespan_context(teaching.app):
        yield


app = FastAPI(
    title="Personal Learning OS",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def session_owner(request: Request):
    origin = request.headers.get("origin")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and origin != f"{request.url.scheme}://{request.url.netloc}"
    ):
        raise HTTPException(403, "INVALID_ORIGIN")
    with tx() as db:
        return teaching.identity(db, request)


app.add_exception_handler(HTTPException, companion.errors)
app.dependency_overrides[companion.identity] = session_owner
routes = APIRouter()
routes.routes.extend(
    route
    for route in companion.app.routes
    if isinstance(route, APIRoute) and route.path.startswith(companion.PREFIX + "/")
)
app.include_router(routes)


@app.middleware("http")
async def private_pages(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/companion", "/api/v1/companion/")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/companion", include_in_schema=False)
def companion_home(request: Request):
    return RedirectResponse(
        "/companion/" + ("?" + request.url.query if request.url.query else "")
    )


app.add_api_route(
    "/companion/callback", companion.callback, methods=["GET"], include_in_schema=False
)
app.mount(
    "/companion",
    StaticFiles(directory=Path(companion.__file__).with_name("web"), html=True),
    name="companion_web",
)
app.mount("/", teaching.app, name="teaching")
