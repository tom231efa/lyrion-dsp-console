"""Uploads in parts. LMS reads a whole request before it goes on serving the players, so no request may be large."""

import asyncio
from collections import OrderedDict
import re
import time

from aiohttp import web

from .i18n import tr

MAX_PART_BYTES = 2 * 1024 * 1024
MAX_BYTES = 128 * 1024 * 1024
MAX_UPLOADS = 2
IDLE_SEC = 120.0
_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_PENDING: OrderedDict[str, tuple[bytearray, float]] = OrderedDict()


def _expire(now: float) -> None:
    for uid in [u for u, (_, seen) in _PENDING.items() if now - seen > IDLE_SEC]:
        del _PENDING[uid]


def take(uid: str) -> bytearray | None:
    """The complete upload; it is forgotten here."""
    entry = _PENDING.pop(uid, None)
    return entry[0] if entry else None


async def api_upload_part(request: web.Request) -> web.Response:
    from .api import check_same_origin

    if not check_same_origin(request):
        return web.json_response({"ok": False, "message": tr("Cross-site upload request rejected")}, status=403)
    uid, offset = request.query.get("id", ""), request.query.get("offset", "")
    if not _ID.match(uid) or not re.fullmatch(r"[0-9]{1,10}", offset):
        return web.json_response({"ok": False, "message": tr("Invalid upload chunk")}, status=400)
    if (request.content_length or 0) > MAX_PART_BYTES:
        return web.json_response({"ok": False, "message": tr("Upload chunk is too large")}, status=413)
    part = await request.content.read(MAX_PART_BYTES + 1)
    while len(part) <= MAX_PART_BYTES and not request.content.at_eof():
        part += await request.content.read(MAX_PART_BYTES + 1 - len(part))
    if len(part) > MAX_PART_BYTES:
        return web.json_response({"ok": False, "message": tr("Upload chunk is too large")}, status=413)

    now = time.monotonic()
    _expire(now)
    data = _PENDING[uid][0] if uid in _PENDING else bytearray()
    if int(offset) != len(data):
        return web.json_response({"ok": False, "message": tr("Upload interrupted; try again")}, status=409)
    if len(data) + len(part) > MAX_BYTES:
        _PENDING.pop(uid, None)
        return web.json_response({"ok": False, "message": tr("Uploaded file exceeds the {size} MiB limit", size=MAX_BYTES >> 20)}, status=413)
    data += part
    _PENDING[uid] = (data, now)
    _PENDING.move_to_end(uid)
    asyncio.get_running_loop().call_later(IDLE_SEC + 1, lambda: _expire(time.monotonic()))  # in case nothing follows
    while len(_PENDING) > MAX_UPLOADS:
        _PENDING.popitem(last=False)
    return web.json_response({"ok": True, "received": len(data)})
