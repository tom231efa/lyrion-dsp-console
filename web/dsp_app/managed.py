"""What differs when the LMS plug-in runs the panel: LMS passes the browser's requests on, and the panel ends with LMS."""

import asyncio
import hmac
import json
import os
import secrets
import signal
import socket
import sys

from aiohttp import web

from . import constants, lufs_schedule, storage

PARENT_CHECK_SEC = 2.0


def middleware(key: str):
    """Answers the plug-in only: everybody else would get past the password of LMS."""

    @web.middleware
    async def _guard(request: web.Request, handler) -> web.StreamResponse:
        if not hmac.compare_digest(request.headers.get("X-Panel-Key", "").encode(), key.encode()):
            raise web.HTTPForbidden()
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = web.Response(status=exc.status, text=exc.text, headers={k: v for k, v in exc.headers.items() if k == "Location"})
        # LMS drops the text of an answer that reports an error, so the status goes beside it.
        if response.status != 200 and not response.prepared:
            response.headers["X-Panel-Status"] = str(response.status)
            if response.status >= 400:
                response.set_status(200)
        return response

    return _guard


async def _follow_lms(parent: int) -> None:
    """Ends with LMS. Looks for new music on the same occasion, so that the panel does not wake up more often."""
    music = lufs_schedule.begin()
    while os.getppid() == parent:
        await music.measure_when_due()
        await asyncio.sleep(PARENT_CHECK_SEC)
    os.kill(os.getpid(), signal.SIGTERM)


def run(create_app) -> None:
    """Listens on a free port of this machine and tells the plug-in which."""
    parent, key = os.getppid(), secrets.token_hex(16)
    # Scans and imports start the programs of the package by name.
    os.environ["PATH"] = os.pathsep.join(p for p in (os.environ.get("HIFI_DSP_PATH"), os.environ.get("PATH")) if p)
    try:
        storage.follow_moved_folder()
    except (OSError, ValueError) as exc:  # the cards then show which files are missing
        print(f"The effects catalogue was not adapted to its new folder: {exc}", file=sys.stderr, flush=True)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    app = create_app([middleware(key)])

    async def _announce(app: web.Application) -> None:
        app["task"] = asyncio.create_task(_follow_lms(parent))
        note = {"port": listener.getsockname()[1], "pid": os.getpid(), "key": key}
        storage.atomic_write_text(constants.RUN_DIR / "panel.json", json.dumps(note), mode=0o600)

    app.on_startup.append(_announce)
    web.run_app(app, sock=listener, print=None)
