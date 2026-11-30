"""The channel between the in-sandbox hook (sandbox_hook.py) and the launcher, on the host side.

* **Requests** (sandbox -> host): the hook relays a refusal it saw in a tool result (or, for a failed
  program call that printed none, the hosts it named: ``strength: candidate``) as a small JSON file
  in ``<box>/requests`` (granted read & write to the sandbox). The launcher treats each one like any
  other relayed refusal: untrusted input, checked on the host by the same rules as the cards it raises
  from relayed tool results and OpenShell proposals, size- and rate-limited, deleted once read. A path
  in it counts only when it is written as a full path of this computer (``layout.names_local_path``).
* **Verdicts** (host -> sandbox): ``<state dir>/verdicts/verdicts.json``, written only by the launcher
  (atomically) into a folder granted read-only to the sandbox, so the hook can wait for an answer but
  never forge one. It answers each request (``requests[rid]``: which card targets it waits for, or why
  there is no card) and carries each card target's state (``targets[key]``: asking, applying, allowed,
  allowed_later, restarting, unconfirmed, denied, failed, stopped). ``allowed`` is written only once the
  policy revision carrying the rule reports loaded; ``unconfirmed``: answered and submitted, but not loaded
  when the driver's bounded wait ended.

Forging a verdict would only change what the model is told; what the sandbox may reach is enforced by
OpenShell from the launcher's policy either way.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import stat
import threading
import time
from itertools import islice
from pathlib import Path
from typing import Optional

log = logging.getLogger("openshell.verdicts")

VERDICTS_FILE = "verdicts.json"
FORMAT = 1
MAX_REQUEST_BYTES = 16 * 1024
MAX_REQUESTS_PER_POLL = 20
# The sandbox fills the requests folder as it likes: one poll looks at this many of its entries, and the rest wait
# for a later poll.
MAX_ENTRIES_PER_POLL = 1000
# A request file is opened without following a link and without waiting for the far end of a pipe, where the system
# has a flag for it: the sandbox can put either in the file's place after the listing.
_OPEN_FLAGS = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
               | getattr(os, "O_NOFOLLOW", 0))
DEFAULT_WAIT = 120.0           # a request that does not say how long its hook waits
MAX_WAIT = 600.0
REQUEST_TTL = 600.0          # request answers are kept this long (the hook waits at most a few minutes)
_RID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
FINAL = frozenset({"allowed", "allowed_later", "restarting", "unconfirmed", "denied", "failed", "stopped"})
# Final answers after which the agent must end its reply (a retry in it fails the same way); the launcher
# continues the chat once the change is in place.
END_REPLY = frozenset({"allowed_later", "restarting", "unconfirmed"})
# ``refused``: what OpenShell's records showed its proxy refusing a program while a terminal / execute_code call was
# open (host -> the refusal's time), written as the records come in. The hook reads it when such a call SUCCEEDED and
# named a host: it asks for a card, and holds the call, only when a host it named is here with a time inside the call.
# The newest REFUSED_MAX entries, each for REFUSED_TTL seconds. A host refused again is written again only when its
# time is REFUSED_STEP newer (a program retrying in a loop does not rewrite the file many times a second; the step
# is well under the hook's allowance for the start of its call, ``refusals.ZERO_WAIT_SKEW``).
REFUSED_MAX = 32
REFUSED_TTL = 120.0
REFUSED_STEP = 0.1


def net_key(host: str) -> str:
    return "net:" + str(host).lower()


def dir_key(path) -> str:
    return "dir:" + os.path.normcase(os.path.abspath(str(path)))


class Verdicts:
    """The verdict file, rewritten whole on every change (it stays small)."""

    def __init__(self, directory: Optional[Path], clock=time.time):
        self.dir = Path(directory) if directory is not None else None
        self._clock = clock
        self.launch = secrets.token_hex(6)
        self.requests: dict[str, dict] = {}
        self.targets: dict[str, dict] = {}
        self.refused: dict[str, float] = {}
        self.write_errors = 0

    @property
    def path(self) -> Optional[Path]:
        return self.dir / VERDICTS_FILE if self.dir is not None else None

    def reset(self) -> None:
        self.requests, self.targets, self.refused = {}, {}, {}
        self.launch = secrets.token_hex(6)
        self._write()

    def note_refused(self, times: dict) -> bool:
        """Refusals OpenShell's records show (host -> time, epoch seconds): kept for the hook, the file rewritten
        only when a host is new or was refused again at least ``REFUSED_STEP`` later. Returns whether anything
        changed."""
        changed = False
        for host, t in (times or {}).items():
            if not isinstance(host, str) or isinstance(t, bool) or not isinstance(t, (int, float)):
                continue
            known = self.refused.get(host)
            if known is None or t >= known + REFUSED_STEP:
                self.refused[host] = float(t)
                changed = True
        if changed:
            cutoff = self._clock() - REFUSED_TTL
            newest = sorted(self.refused.items(), key=lambda kv: kv[1], reverse=True)[:REFUSED_MAX]
            self.refused = {h: t for h, t in newest if t >= cutoff}
            self._write()
        return changed

    def target(self, key: str, **fields) -> dict:
        entry = self.targets.setdefault(key, {})
        entry.update({k: v for k, v in fields.items()})
        entry["t"] = self._clock()
        self._write()
        return entry

    def get(self, key: str) -> Optional[dict]:
        return self.targets.get(key)

    def drop(self, key: str) -> None:
        if self.targets.pop(key, None) is not None:
            self._write()

    def answer(self, rid: str, status: str, keys=(), detail: Optional[str] = None) -> None:
        """``card``: the hook waits for *keys*; ``refused``: there is no card (*detail* says why)."""
        prior = self.requests.get(rid) or {}
        self.requests[rid] = {"status": status, "keys": list(keys), "detail": detail, "t": self._clock(),
                              **({"stopped": True} if prior.get("stopped") else {})}
        cutoff = self._clock() - REQUEST_TTL
        self.requests = {k: v for k, v in self.requests.items() if v["t"] >= cutoff}
        self._write()

    def stop(self, rid: str) -> None:
        """The user stopped the turn the hook waits in: it stops waiting (the card stays open)."""
        entry = self.requests.setdefault(rid, {"status": "card", "keys": [], "detail": None, "t": self._clock()})
        entry["stopped"] = True
        self._write()

    def snapshot(self) -> dict:
        return {"format": FORMAT, "launch": self.launch, "updated": self._clock(), "requests": self.requests,
                "targets": self.targets, "refused": self.refused}

    def _write(self) -> None:
        if self.dir is None:
            return
        data = json.dumps(self.snapshot(), ensure_ascii=False, default=str)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f".{VERDICTS_FILE}.{os.getpid()}.tmp"
            tmp.write_text(data, encoding="utf-8")
            # The hook may hold the file open for a moment (Windows refuses to replace an open file).
            for attempt in range(40):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    time.sleep(0.025)
            self.write_errors += 1
        except OSError:
            self.write_errors += 1


def read_requests(directory: Optional[Path], now: Optional[float] = None) -> list[dict]:
    """Take (read and delete) the hook's request files, oldest first; malformed ones are dropped.

    The sandbox writes this folder while the launcher reads it, so an entry can change or go between the listing
    and the look at it. One poll looks at ``MAX_ENTRIES_PER_POLL`` entries at most, each once; the rest wait for a
    later poll, and oldest first holds among the entries looked at. Nothing the folder holds makes a poll raise.

    The launcher runs as the user, and a program in the sandbox can put a link where the folder is at any moment,
    so a poll never reads by a path it only looked at. Where the system has holds (``layout.FolderHold``) the
    folder is read while it is held: by the hold of ``hold_requests`` for a folder the launcher polls, else by one
    for this read. Elsewhere the folder is opened once without following a link, and the listing, every look,
    every read and every removal go through that descriptor. With a symbolic link, a junction or another reparse
    point where the folder is, with no folder, or without a hold, nothing is listed, read or removed: what a link
    names is not the sandbox's to hand to the launcher."""
    if directory is None:
        return []
    now = time.time() if now is None else now
    if os.name == "nt":
        return _read_held(directory, now)
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return []
    try:
        return _take(_Folder(directory, fd), now)
    finally:
        os.close(fd)


class _Folder:
    """The requests folder as one poll reads it: by its path while the launcher holds the folder, or, with *fd*,
    through that descriptor of the folder itself. Either way no name is looked up through a link that is put
    where the folder is after the poll began."""

    def __init__(self, path, fd: Optional[int] = None):
        self.path, self.fd = str(path), fd

    def _at(self, name: str) -> str:
        return os.path.join(self.path, name) if self.fd is None else name

    def listing(self):
        return os.scandir(self.path if self.fd is None else self.fd)

    def open(self, name: str) -> int:
        return os.open(self._at(name), _OPEN_FLAGS, dir_fd=self.fd)

    def unlink(self, name: str) -> None:
        os.unlink(self._at(name), dir_fd=self.fd)

    def rmdir(self, name: str) -> None:
        os.rmdir(self._at(name), dir_fd=self.fd)


class _Polled:
    """A requests folder the launcher polls: its hold, how many pollers asked for it, and whether the log says
    that it has none."""

    def __init__(self):
        self.lock = threading.Lock()  # one poll at a time, and no release while a poll reads
        self.hold = None
        self.pollers = 0
        self.said = False
        self.over = False


_polled: dict[str, _Polled] = {}
_polled_lock = threading.Lock()


def _key(directory) -> str:
    return os.path.normcase(os.path.abspath(str(directory)))


def hold_requests(directory: Optional[Path]) -> bool:
    """Hold the requests folder for as long as the launcher polls it (``layout.FolderHold``), so that a program in
    the sandbox cannot put a link where the folder is between two polls or inside one. The launcher takes the
    hold once the folder is a real one and before the sandbox's first process runs, and keeps it across the
    sandbox's restarts until ``release_requests``. Every poll reads under it; a poll that finds no hold tries to
    take one. Returns whether the folder is held. Where a poll reads through a descriptor of the folder nothing
    is held, and False is returned."""
    if directory is None or os.name != "nt":
        return False
    with _polled_lock:
        polled = _polled.setdefault(_key(directory), _Polled())
        polled.pollers += 1
    with polled.lock:
        return not polled.over and _held(directory, polled) is not None


def release_requests(directory: Optional[Path]) -> None:
    """The launcher stops polling the folder: its hold is let go, after a read that is under way has ended. A
    folder that was asked for more than once is let go with the last of its pollers."""
    if directory is None:
        return
    with _polled_lock:
        polled = _polled.get(_key(directory))
        if polled is not None:
            polled.pollers -= 1
            if polled.pollers > 0:
                return
            del _polled[_key(directory)]
    if polled is not None:
        with polled.lock:
            polled.over = True
            if polled.hold is not None:
                polled.hold.release()
                polled.hold = None


def _held(directory, polled: _Polled):
    """The hold of a polled folder: the one it has while that is a real folder, else a new one. None when the
    folder cannot be held: the log says so once, nothing in the folder is touched, and the next poll tries
    again."""
    from .layout import hold_folder

    if polled.hold is not None and not polled.hold.intact():
        polled.hold.release()
        polled.hold = None
    if polled.hold is None:
        polled.hold = hold_folder(directory)
        if polled.hold is None:
            if not polled.said:
                polled.said = True
                log.warning("The sandbox's requests folder cannot be held as a folder of its own; nothing in it is "
                            "read, and cards asked for from inside the sandbox wait.")
        elif polled.said:
            polled.said = False
            log.info("The sandbox's requests folder is held; its requests are read.")
    return polled.hold


def _read_held(directory, now: float) -> list[dict]:
    """One poll of a folder that is read while it is held."""
    from .layout import hold_folder

    with _polled_lock:
        polled = _polled.get(_key(directory))
    if polled is not None:
        with polled.lock:
            if not polled.over:
                hold = _held(directory, polled)
                return _take(_Folder(directory), now, hold.keeper) if hold is not None else []
    hold = hold_folder(directory)  # a read by a caller that does not poll: held for this read only
    if hold is None:
        return []
    try:
        return _take(_Folder(directory), now, hold.keeper)
    finally:
        hold.release()


def _take(folder: _Folder, now: float, keeper: Optional[str] = None) -> list[dict]:
    """The requests of one poll of *folder*. *keeper* is the launcher's own file in a held folder."""
    out = []
    taken = 0
    for modified, name, size in sorted(_plain_files(folder, keeper)):
        if name.endswith(".tmp"):
            if now - modified > 60:  # a writer that died mid-write
                _unlink(folder, name)
            continue
        if taken >= MAX_REQUESTS_PER_POLL:
            break
        taken += 1
        rid = name[:-5] if name.endswith(".json") else ""
        raw = b"" if size > MAX_REQUEST_BYTES else _read(folder, name)
        _unlink(folder, name)
        try:
            request = parse_request(rid, raw)
        except Exception:
            # The file is deleted and the requests taken before it are in ``out``: a request that cannot be parsed
            # is dropped like any other malformed one, and the poll goes on.
            request = None
        if request is not None:
            out.append(request)
    return out


def _plain_files(folder: _Folder, keeper: Optional[str] = None) -> list[tuple]:
    """(modified, name, size) of the plain files among the first ``MAX_ENTRIES_PER_POLL`` entries of *folder*,
    from one look at each that follows no link. An entry that is gone by the time it is looked at, or that cannot
    be looked at, is passed over. A link, a pipe or an empty folder is never a request and is removed with one
    call, so it does not use up the looks of every later poll; a folder that holds something stays. *keeper*,
    the launcher's own file in a held folder, is passed over without a look."""
    found = []
    try:
        with folder.listing() as listing:
            for entry in islice(listing, MAX_ENTRIES_PER_POLL):
                if entry.name == keeper:
                    continue
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(status.st_mode):
                    found.append((status.st_mtime, entry.name, status.st_size))
                else:
                    _discard(folder, entry.name, status.st_mode)
    except OSError:
        pass  # no folder, or a listing that ended early: the entries looked at so far are still taken
    return found


def _read(folder: _Folder, name: str) -> bytes:
    """The bytes of a request file; nothing when it is gone, is not a plain file when it is opened, or holds
    more than ``MAX_REQUEST_BYTES`` (the size the listing gave is the size at that moment only)."""
    try:
        fd = folder.open(name)
    except OSError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b""
        chunks, size = [], 0
        while size <= MAX_REQUEST_BYTES:
            chunk = os.read(fd, MAX_REQUEST_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return b""
    finally:
        os.close(fd)
    return b"".join(chunks) if size <= MAX_REQUEST_BYTES else b""


def parse_request(rid: str, raw: bytes) -> Optional[dict]:
    if not _RID_RE.match(rid or "") or not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):  # also a text nested deeper than the parser goes
        return None
    if not isinstance(data, dict) or data.get("kind") not in ("access", "network"):
        return None
    # ``candidate``: a failed program call that printed no refusal; its hosts are only where it may have gone
    out = {"id": rid, "kind": data["kind"], "session_id": _short(data.get("session_id"), 128),
           "tool": _short(data.get("tool"), 64), "strength": data.get("strength") if data.get("strength") in
           ("strong", "weak", "candidate") else "strong"}
    try:
        out["t"] = float(data.get("t") or 0.0)
    except (TypeError, ValueError, OverflowError):
        out["t"] = 0.0
    try:  # how long the hook waits (its budget under core's hook timeout)
        out["wait"] = min(max(float(data.get("wait")), 0.0), MAX_WAIT)
    except (TypeError, ValueError, OverflowError):
        out["wait"] = DEFAULT_WAIT
    if data.get("zero_wait") is True and out["strength"] == "candidate":
        # a call that SUCCEEDED: the launcher looks at OpenShell's records once and never waits for one to come
        out["zero_wait"] = True
        try:  # when the call ended (the hook's clock): its own time window is ``t`` .. ``until``
            out["until"] = float(data.get("until") or 0.0)
        except (TypeError, ValueError, OverflowError):
            out["until"] = 0.0
    if data["kind"] == "access":
        if data.get("succeeded") is True:
            # A call that did not fail: the launcher asks only for a path the host has (``Cards.raise_access``).
            out["succeeded"] = True
        from .layout import names_local_path

        paths = []
        for item in _first_four(data.get("paths")):
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) or len(item["path"]) > 1024:
                continue
            if not names_local_path(item["path"]):
                continue  # the sandbox wrote this: a path named any other way is never opened, and gets no card
            # ``assumed``: nothing showed what a failed call did to the path (``Cards.raise_access``).
            paths.append({"path": item["path"], "access": "read_write" if item.get("access") == "read_write" else "read",
                          "missing": bool(item.get("missing")),
                          **({"assumed": True} if item.get("assumed") is True else {})})
        if not paths:
            return None
        out["paths"] = paths
    else:
        hosts = []
        for item in _first_four(data.get("hosts")):
            if not isinstance(item, dict) or not isinstance(item.get("host"), str) or len(item["host"]) > 253:
                continue
            port = item.get("port")
            port = port if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536 else None
            # where the hook found it: named by the refusal itself, or only in the result's text (a candidate the
            # launcher checks against OpenShell's records before any card)
            source = item.get("source") if item.get("source") in ("refusal", "text") else None
            hosts.append({"host": item["host"], "port": port, "source": source})
        out["hosts"] = hosts
    return out


def _short(value, limit: int) -> Optional[str]:
    return value[:limit] if isinstance(value, str) and value else None


def _first_four(value) -> list:
    """The first four items of a list the sandbox wrote; nothing for any other value."""
    return value[:4] if isinstance(value, list) else []


def _unlink(folder: _Folder, name: str) -> None:
    try:
        folder.unlink(name)
    except OSError:
        pass


def _discard(folder: _Folder, name: str, mode: int) -> None:
    """Remove an entry that is no plain file with one call that follows no link: an empty folder goes, a folder
    that holds something stays."""
    try:
        if stat.S_ISDIR(mode):
            folder.rmdir(name)
        else:
            folder.unlink(name)
    except OSError:
        pass
