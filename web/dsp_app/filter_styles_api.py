"""Filter styles that are files, for the page: those that the engine takes, and their response as it has it. The log says what is
wrong with the others."""

import asyncio
from collections import OrderedDict
import contextlib
import json
from pathlib import Path
import sys

from aiohttp import web

from . import constants, storage
from .filter_styles import about, file_of, in_own_words, is_style, left_out, listed, title
from .i18n import tr

_RATES = {f * n for f in (8000, 11025, 12000, 16000, 44100, 48000) for n in (1, 2, 4, 8, 16)} | {24000, 32000, 64000}
_ANSWERS: OrderedDict[tuple, dict] = OrderedDict()  # by file as it was, rate and ratio
_AT_ONCE = asyncio.Semaphore(2)
_LOGGED: set[str] = set()


def _version(path: str) -> str:
    try:
        st = Path(path).stat()
    except OSError:
        return ""
    return f"{st.st_size:x}-{st.st_ctime_ns:x}-{st.st_ino:x}"


def _log(path: str, why: object) -> None:
    line = f"[dsp_panel] filter file {path}: {why}"
    if line not in _LOGGED:
        _LOGGED.add(line)
        with contextlib.suppress(OSError):  # the disk may be full
            print(line, file=sys.stderr, flush=True)


def _failed(path: str, why: object, later: bool) -> dict:
    _log(path, why)
    return {"ok": False, "later": later}


async def _ask_engine(window: str, path: str, rate: int, ratio: int) -> dict:
    """{"ok": true, "step_hz", "db", ...}, or {"ok": false, "later"}: whether it may be different the next time."""
    key = (path, _version(path), rate, ratio)
    if key in _ANSWERS:
        _ANSWERS.move_to_end(key)
        return _ANSWERS[key]
    cmd = [str(constants.HYPER_SINC_BIN), "--in-rate", str(rate), "--ratio", str(ratio), "--window", window, "--style-file", path, "--style-response"]
    async with _AT_ONCE:
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as exc:
            return _failed(path, exc, True)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=15)
        except BaseException as exc:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            if isinstance(exc, asyncio.TimeoutError):
                return _failed(path, "no answer in time", True)
            raise
    try:
        answer = {**json.loads(out), "ok": True} if proc.returncode == 0 else None
    except ValueError:
        answer = None
    if answer is None:
        stopped = proc.returncode < 0
        answer = _failed(path, err.decode("utf-8", "replace").strip()[:240] or f"exit code {proc.returncode}", stopped)
        if stopped:
            return answer
    _ANSWERS[key] = answer
    while len(_ANSWERS) > 64:
        _ANSWERS.popitem(last=False)
    return answer


async def offered() -> list[dict]:
    """The styles in the order of the menu, without those of the user's own that the engine does not take."""
    async def entry(window: str, path: str, own: bool) -> dict | None:
        if own and (await _ask_engine(window, path, 44100, 4)).get("later") is False:
            return None
        texts = about(path)
        at_1x = texts.get("at-1x", "")
        return {
            "id": window,
            "name": in_own_words(texts, "name") or window.removeprefix("style:"),
            "short": title(window),
            "group": "" if own else in_own_words(texts, "group"),
            "own": own,
            "at_1x": int(at_1x) if at_1x.isascii() and at_1x.isdigit() else None,
            "version": _version(path),
        }

    for path in await asyncio.to_thread(left_out):
        _log(path, "its name is not allowed, it cannot be read, or it is larger than 256 KiB")
    return [s for s in await asyncio.gather(*(entry(*item) for item in await asyncio.to_thread(listed))) if s]


async def api_style_response(request: web.Request) -> web.Response:
    from .api import check_same_origin

    def refused(message: str, status: int = 400) -> web.Response:
        return web.json_response({"ok": False, "message": message}, status=status)

    if not check_same_origin(request):
        return refused(tr("Cross-site preview request rejected"), 403)
    if (request.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
        return refused(tr("Content-Type must be application/json"), 415)
    raw = await request.content.read(4097)
    if len(raw) > 4096:
        return refused(tr("Request body is too large"), 413)
    try:
        body = storage.loads_strict_unique_json(raw.decode("utf-8"))
    except Exception:
        return refused(tr("Invalid JSON request body"))
    if not isinstance(body, dict):
        return refused(tr("Request body must be a JSON object"))
    window, rate, ratio = body.get("style"), body.get("rate"), body.get("ratio")
    if set(body) != {"style", "rate", "ratio"} or not is_style(window) or type(rate) is not int or rate not in _RATES or type(ratio) is not int or ratio not in (1, 2, 4, 8, 16):
        return refused(tr("Invalid request for a filter style"))
    path = await asyncio.to_thread(file_of, window)
    if not path:
        return refused(tr("There is no file for this filter style"), 404)
    answer = await _ask_engine(window, path, rate, ratio)
    return web.json_response(answer, status=200 if answer["ok"] else 503 if answer["later"] else 422, headers={"Cache-Control": "no-store"})
