"""Launch demo-app with SelectorEventLoop on Windows (required by psycopg 3 async)."""

from __future__ import annotations

import asyncio
import os
import sys

import uvicorn


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    config = uvicorn.Config("app:app", host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()
