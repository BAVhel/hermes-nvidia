"""The Local Models page's routes, answered on this computer.

Hermes's Local Models page asks its backend about the computer it runs on: the engine that is installed, the
models in the model store, the model server and the downloads that run. A sandbox sees none of them: its own
settings say that it starts no model server, and neither the engine nor the store nor the server's state file
is in its reach. A backend inside the sandbox therefore answers that nothing is set up while a local model is
loaded and answering. So the launcher answers these routes itself, in its own process, through the handlers
``hermes serve`` uses (``hermes_cli.web_routers.local_models``). The launcher's process home is the profile's,
and the engine, the store and the server belong to the Hermes data folder above it, so each handler answers
for this profile on this computer.

* The reads (``status``, ``hardware``, ``catalog``, ``jobs``, ``jobs/<id>``, ``search``, ``search/files``) are
  answered by Hermes's handlers. A handler that refuses answers with its own status and sentence. A handler
  that fails answers 500 with a fixed sentence, and the launcher's log gets one line.
* A route that changes something is refused with one sentence (409).
* Nothing under ``/api/local-models`` is forwarded into the sandbox: a path that is none of the page's routes
  answers 404 here.

Only a request with the launcher's outer token gets this far: ``proxy.Proxy`` answers 401 before any host route
runs, and the sandbox holds no such token.

``status`` and ``catalog`` read the profile's ``config.yaml`` through Hermes's own reader (the ``local_runtime``
section and the model entry), and the sandbox can write that file. Nothing in it starts, stops, downloads or
deletes anything here. What it costs is bounded: a file larger than ``MAX_CONFIG_BYTES`` is not handed to the
reader, a model id longer than ``MAX_MODEL_ID`` is not passed on to the page, and a sentence is cut to
``MAX_DETAIL`` characters.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Awaitable, Callable, Optional

from .proxy import HostHandler, Request

log = logging.getLogger("openshell.local_models_page")

PREFIX = "/api/local-models"
# The largest config.yaml a handler here lets Hermes's reader parse. The sandbox writes that file; a profile's
# own settings stay far below this size.
MAX_CONFIG_BYTES = 256 * 1024
# A model id is a file name in the model store, so a longer text names no model on this computer.
MAX_MODEL_ID = 255
MAX_DETAIL = 300  # characters of a refusal that reach the page
CHANGE_REFUSED = "Turn the sandbox off for this profile to change local models here."
CONFIG_TOO_LARGE = "Can't read this profile's config.yaml. It is larger than 256 KB."
FAILED = "Internal Server Error"
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_CHANGES = frozenset({"runtime/install", "download", "download/pause", "download/resume", "quickstart", "server",
                      "eject", "activate", "download-browsed", "sideload"})
_JOB_RE = re.compile(r"jobs/([^/]+)")
_MODEL_RE = re.compile(r"models/([^/]+)")


class LocalModelsRoutes:
    """The routes of ``/api/local-models`` for one launcher (*supervisor*: the profile it serves)."""

    def __init__(self, supervisor):
        self._sup = supervisor
        self._reads = {"status": self._status, "hardware": self._hardware, "catalog": self._catalog,
                       "jobs": self._jobs, "search": self._search, "search/files": self._search_files}

    def match(self, method: str, path: str) -> Optional[HostHandler]:
        """The handler for a request under ``/api/local-models``; None for any other path, and for a method
        that carries no request of the page's (``OPTIONS``, ``HEAD``)."""
        if not (path == PREFIX or path.startswith(PREFIX + "/")) or method not in _METHODS:
            return None
        sub = path[len(PREFIX):].strip("/")
        if method == "GET":
            handler = self._reads.get(sub)
            if handler is not None:
                return handler
            m = _JOB_RE.fullmatch(sub)
            if m:
                return lambda req, body: self._job(m.group(1))
        elif (method == "POST" and sub in _CHANGES) or (method == "DELETE" and _MODEL_RE.fullmatch(sub)):
            return _refuse(CHANGE_REFUSED)
        return _not_found

    # -- the reads -----------------------------------------------------------------------------
    async def _status(self, req: Request, body: bytes):
        """What is on this computer: the engine, the models in the store, the server and what it has loaded."""
        status, payload, extra = await self._with_config(lambda core: asyncio.to_thread(core.local_models_status))
        if status == 200 and isinstance(payload, dict):
            active = payload.get("active_model_id")
            if isinstance(active, str) and len(active) > MAX_MODEL_ID:
                payload = {**payload, "active_model_id": None}
        return status, payload, extra

    async def _hardware(self, req: Request, body: bytes):
        return await _answer(lambda: asyncio.to_thread(_core().local_models_hardware))

    async def _catalog(self, req: Request, body: bytes):
        return await self._with_config(lambda core: asyncio.to_thread(core.local_models_catalog))

    async def _jobs(self, req: Request, body: bytes):
        return await _answer(lambda: _core().local_models_jobs())

    async def _job(self, job_id: str):
        return await _answer(lambda: _core().local_models_job(job_id))

    async def _search(self, req: Request, body: bytes):
        query, limit = _one(req, "q"), _one(req, "limit")
        if query is None or not (limit is None or limit.isdigit()):
            return 422, {"detail": "Expected ?q=<text> and, with it, limit=<number>."}, {}
        return await _answer(lambda: _core().local_models_search(query, int(limit) if limit else 20))

    async def _search_files(self, req: Request, body: bytes):
        repo = _one(req, "repo")
        if repo is None:
            return 422, {"detail": "Expected ?repo=<name>."}, {}
        return await _answer(lambda: _core().local_models_search_files(repo))

    async def _with_config(self, call: Callable[[object], Awaitable]):
        """Run a handler that reads the profile's ``config.yaml``, which the sandbox can write: a file larger
        than ``MAX_CONFIG_BYTES`` is refused before Hermes's reader sees it."""
        if await asyncio.to_thread(_config_too_large, self._sup.layout.home):
            return _refused(CONFIG_TOO_LARGE)
        return await _answer(lambda: call(_core()))


def _core():
    """Hermes's own handlers of these routes."""
    from hermes_cli.web_routers import local_models

    return local_models


async def _answer(call: Callable[[], Awaitable]) -> tuple[int, object, dict]:
    """Run one of Hermes's handlers and answer as its route does: the handler's result, its own refusal with
    the sentence cut to ``MAX_DETAIL`` characters, and for any other failure 500 with a fixed sentence. Such a
    failure is one line in the log, cut to the same length: its text can come from a file the sandbox writes."""
    from fastapi import HTTPException
    from fastapi.encoders import jsonable_encoder

    try:
        return 200, jsonable_encoder(await call()), {}
    except HTTPException as exc:
        return exc.status_code, {"detail": _cut(exc.detail)}, {}
    except Exception as exc:
        log.warning("a Local Models route failed: %s: %s", type(exc).__name__, _cut(exc))
        return 500, {"detail": FAILED}, {}


def _cut(text) -> str:
    return (text if isinstance(text, str) else str(text))[:MAX_DETAIL]


def _one(req: Optional[Request], key: str) -> Optional[str]:
    """The first value of a query parameter; None when the request names none."""
    values = req.query_values(key) if req is not None else []
    return values[0] if values else None


def _config_too_large(home) -> bool:
    try:
        return os.stat(Path(home) / "config.yaml").st_size > MAX_CONFIG_BYTES
    except OSError:
        return False


def _refused(reason: str) -> tuple[int, dict, dict]:
    return 409, {"detail": reason, "sandboxed": True}, {}


def _refuse(reason: str) -> HostHandler:
    async def handler(req: Request, body: bytes):
        return _refused(reason)

    return handler


async def _not_found(req: Request, body: bytes):
    return 404, {"detail": "Not Found"}, {}
