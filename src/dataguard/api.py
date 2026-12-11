"""Loopback HTTP service for local integrations."""

import argparse

from .lineage import SnapshotError
from .runtime import Configuration, add_snapshot_arguments
from .tsql import MAX_SQL_CHARS


def create_app(configuration: Configuration):
    from fastapi import FastAPI, HTTPException, Request
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import ClientDisconnect

    app = FastAPI(title="DataGuard Preflight", version="0.1.0")

    @app.post("/v1/preflight", response_model=None)
    async def check(request: Request):
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "text/plain":
            raise HTTPException(415, "Send UTF-8 SQL as text/plain")
        raw = bytearray()
        try:
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_SQL_CHARS * 4:
                    raise HTTPException(413, "SQL exceeds the size limit")
                raw.extend(chunk)
            sql = raw.decode("utf-8")
        except (ClientDisconnect, UnicodeError) as error:
            raise HTTPException(400, "Request must contain UTF-8 SQL") from error
        if len(sql) > MAX_SQL_CHARS:
            raise HTTPException(413, "SQL exceeds the size limit")
        try:
            return await run_in_threadpool(configuration.check, sql)
        except SnapshotError as error:
            raise HTTPException(503, str(error)) from error

    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="dataguard-api")
    add_snapshot_arguments(parser)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        import uvicorn
        app = create_app(Configuration(args.snapshot, args.database, args.max_age_hours))
    except ImportError:
        parser.exit(1, "Install the API extra with pip install 'dataguard-preflight[api]'\n")
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False)
