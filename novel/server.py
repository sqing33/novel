"""Same-origin loopback application. Run a single worker per library."""

import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import expansion, jobs, library, media, quality_api, store


@asynccontextmanager
async def lifespan(app):
    store.init()
    # A second launch must not mistake another live worker's jobs for crashed ones.
    lease = sqlite3.connect(store.home() / "owner.sqlite", timeout=0)
    try:
        try:
            lease.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("此书库已在其他进程打开，请使用原服务。") from exc
        store.recover()
        yield
    finally:
        lease.close()


app = FastAPI(
    title="墨卷", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
)


@app.middleware("http")
async def local_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if (
        origin and origin != "http://" + request.headers.get("host", "")
    ) or request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "仅允许本机同源访问"}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation(request: Request, exc: RequestValidationError):
    first = exc.errors()[0]
    field = ".".join(str(i) for i in first["loc"])
    return JSONResponse({"detail": f"请检查字段 {field} 的值和格式"}, 422)


for router in (library.api, jobs.api, media.api, expansion.api, quality_api.api):
    app.include_router(router, prefix="/api")

static = Path(__file__).resolve().parents[1] / "web" / "dist"
if (static / "index.html").is_file():
    app.mount("/", StaticFiles(directory=static, html=True))
else:

    @app.get("/")
    def build_hint():
        return {
            "detail": "请先在项目根执行 pnpm --dir web install --frozen-lockfile 和 pnpm --dir web build，然后重启。"
        }
