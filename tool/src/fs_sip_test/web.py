"""Loopback Web Console: authenticated commands, bounded sessions, safe event views."""

import asyncio
import hmac
import os
import secrets
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .models import Action, ErrorCode, Profile, SafeError, Scenario, parse_json
from .process import Session
from .storage import exclusive, no_symlinks, private_dir

STATIC = Path(__file__).parent / "static"


def local_token(root: Path) -> str:
    supplied = os.environ.get("FS_CONSOLE_TOKEN")
    if supplied:
        if not 32 <= len(supplied) <= 256 or not supplied.isascii() or supplied.isspace():
            raise SafeError(ErrorCode.INVALID_CONFIG)
        return supplied
    path = private_dir(root) / "console.token"
    no_symlinks(path)
    if path.exists():
        if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise SafeError(ErrorCode.PATH_REJECTED)
        value = path.read_text(encoding="ascii").strip()
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise SafeError(ErrorCode.INVALID_CONFIG)
        return value
    value = secrets.token_hex(32)
    with exclusive(path) as stream:
        stream.write(value.encode())
    return value


def create_app(
    data_root=Path(".local"), media_root=Path("media"), *, session_factory=Session, port=7010
):
    data_root = private_dir(data_root)
    token = local_token(data_root)
    sessions: dict[str, Session] = {}
    rates: deque[float] = deque()
    session_lock = asyncio.Lock()
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    origins = {f"http://{host}" for host in hosts} | {f"https://{host}" for host in hosts}

    @asynccontextmanager
    async def lifespan(app):
        async def monitor():
            while True:
                for session in list(sessions.values()):
                    try:
                        await run_in_threadpool(session.poll)
                    except Exception:
                        # Every session already maps runtime errors; never serialize exceptions.
                        await run_in_threadpool(session.stop, 1)
                await asyncio.sleep(0.2)

        task = asyncio.create_task(monitor())
        yield
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        for session in sessions.values():
            await run_in_threadpool(session.stop)

    app = FastAPI(
        title="FreeSWITCH SIP Lab",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.sessions = sessions

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        response = None
        origin = request.headers.get("origin")
        if request.headers.get("host", "") not in hosts or (origin and origin not in origins):
            response = JSONResponse({"error": "untrusted_origin"}, status_code=403)
        elif request.headers.get("sec-fetch-site") == "cross-site":
            response = JSONResponse({"error": "untrusted_origin"}, status_code=403)
        elif request.method not in ("GET", "HEAD", "POST", "DELETE"):
            response = JSONResponse({"error": "method_not_allowed"}, status_code=405)
        else:
            # Read with a hard streaming limit, including chunked requests.
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 262144:
                    response = JSONResponse({"error": "body_too_large"}, status_code=413)
                    break
            if response is None:
                request._body = bytes(body)
                response = await call_next(request)
        response.headers.update(
            {
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; "
                "style-src 'self'; "
                "connect-src 'self'; img-src 'self' data:; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            }
        )
        return response

    async def auth(request: Request):
        header = request.headers.get("authorization", "")
        if not hmac.compare_digest(header.encode(), ("Bearer " + token).encode()):
            raise HTTPException(401, detail="authentication_required")
        if request.method != "GET":
            now = time.monotonic()
            while rates and rates[0] < now - 60:
                rates.popleft()
            if len(rates) >= 120:
                raise HTTPException(429, detail="rate_limited")
            rates.append(now)

    @app.exception_handler(SafeError)
    async def safe_error(request, exc):
        return JSONResponse({"error": exc.code.value}, status_code=400)

    # Pydantic's default response includes input values: never expose it for our APIs.
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"error": "invalid_config"}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        return JSONResponse({"error": "internal_error"}, status_code=500)

    async def model(request, model_type):
        try:
            return model_type.model_validate(parse_json(await request.body()))
        except (ValueError, SafeError):
            raise SafeError(ErrorCode.INVALID_CONFIG) from None

    def get_session(identifier):
        if identifier not in sessions:
            raise HTTPException(404, detail="session_not_found")
        return sessions[identifier]

    async def start(profile, scenario=None):
        async with session_lock:
            return await start_locked(profile, scenario)

    async def start_locked(profile, scenario=None):
        # Keep final reports on disk, but evict old finished objects from the API registry.
        for key, session in list(sessions.items()):
            if len(sessions) >= 16 and session.exit_code is not None:
                del sessions[key]
        if sum(s.exit_code is None for s in sessions.values()) >= 8 or len(sessions) >= 16:
            raise SafeError(ErrorCode.CAPACITY)
        session = await run_in_threadpool(
            session_factory, profile, data_root / "runs", media_root, scenario
        )
        sessions[session.id] = session
        return {"id": session.id}

    @app.get("/api/status", dependencies=[Depends(auth)])
    async def status():
        return {
            "schema_version": 1,
            "sessions": [
                {"id": s.id, "states": s.states, "exit_code": s.exit_code}
                for s in sessions.values()
            ],
        }

    @app.post("/api/sessions", dependencies=[Depends(auth)])
    async def open_session(request: Request):
        return await start(await model(request, Profile))

    @app.post("/api/scenarios/check", dependencies=[Depends(auth)])
    async def check_scenario(request: Request):
        await model(request, Scenario)
        return {"valid": True}

    @app.post("/api/scenarios/run", dependencies=[Depends(auth)])
    async def run_scenario(request: Request):
        scenario = await model(request, Scenario)
        return await start(scenario.profile, scenario)

    @app.get("/api/sessions/{identifier}", dependencies=[Depends(auth)])
    async def snapshot(identifier: str, after: int = -1):
        if after < -1 or after > 4096:
            raise SafeError(ErrorCode.INVALID_CONFIG)
        return await run_in_threadpool(get_session(identifier).snapshot, after)

    @app.post("/api/sessions/{identifier}/actions", dependencies=[Depends(auth)])
    async def action(identifier: str, request: Request):
        command = await model(request, Action)
        if command.op in ("wait", "wait_state", "wait_media", "assert"):
            raise SafeError(ErrorCode.INVALID_CONFIG)
        await run_in_threadpool(get_session(identifier).command, command)
        return {"submitted": True}  # Deliberately does not claim protocol completion.

    @app.delete("/api/sessions/{identifier}", dependencies=[Depends(auth)])
    async def close_session(identifier: str):
        session = get_session(identifier)
        await run_in_threadpool(session.stop)
        return session.snapshot()

    @app.get("/api/sessions/{identifier}/report", dependencies=[Depends(auth)])
    async def report(identifier: str):
        return get_session(identifier).report()

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
