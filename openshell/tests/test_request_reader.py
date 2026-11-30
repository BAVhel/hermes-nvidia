"""The launcher's reader of the hook's request files (``verdicts.read_requests``) and what the sandbox can do to
the folder while it is read: an entry that goes between the listing and the look at it, a folder filled past what
one poll looks at, things that are no files, and file contents that cannot be parsed."""
import asyncio
import json
import os
import threading
import time
from itertools import islice

import pytest

from openshell.launcher import cards as C
from openshell.launcher import verdicts as V
from test_cards import _setup, harness  # noqa: F401  (fixture: a launcher's cards on fakes)

T0 = 1_700_000_000.0


def _folder(tmp_path):
    folder = tmp_path / "requests"
    folder.mkdir()
    return folder


def _request(folder, rid, at, **fields):
    """A whole request file as the hook leaves it, last written at *at*."""
    path = folder / f"{rid}.json"
    path.write_text(json.dumps({"kind": "network", "t": 1.0, "hosts": [{"host": "example.com", "port": 443}],
                                **fields}), encoding="utf-8")
    os.utime(path, (at, at))
    return path


def _ids(requests):
    return [request["id"] for request in requests]


def _within(seconds, call):
    """What *call* returns when it ends within *seconds*; the test fails when it takes longer."""
    done = {}

    def run():
        try:
            done["result"] = call()
        except BaseException as exc:  # handed to the test
            done["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"no answer within {seconds} seconds"
    if "error" in done:
        raise done["error"]
    return done["result"]


class _Entry:
    """One entry of a listing: the real one, with every look at it counted."""

    def __init__(self, real, seen, looked):
        self._real, self._seen, self._looked = real, seen, looked
        self.name, self.path = real.name, real.path

    def stat(self, *, follow_symlinks=True):
        self._seen["looks"].append(self.name)
        try:
            return self._real.stat(follow_symlinks=follow_symlinks)
        finally:
            self._looked(self.name)

    def is_file(self, *, follow_symlinks=True):
        return self._real.is_file(follow_symlinks=follow_symlinks)

    def is_dir(self, *, follow_symlinks=True):
        return self._real.is_dir(follow_symlinks=follow_symlinks)

    def is_symlink(self):
        return self._real.is_symlink()


class _Listing:
    """What ``os.scandir`` gives for the requests folder, with the entries handed out and the closes counted. With
    *listed*, the whole listing is read first and *listed* runs before the first entry is handed out: the moment
    in which the sandbox's writer gets its turn."""

    def __init__(self, real, seen, looked, listed):
        self._real, self._seen, self._looked = real, seen, looked
        self._entries = real
        if listed is not None:
            self._entries = iter(list(real))
            listed()

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self._entries)
        self._seen["handed"] += 1
        return _Entry(entry, self._seen, self._looked)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._seen["closed"] += 1
        self._real.close()


def _names(path, folder) -> bool:
    """Whether *path*, as ``os.scandir`` was handed it, is *folder*: its name, or a descriptor of it."""
    if isinstance(path, int):
        try:
            return os.path.samestat(os.fstat(path), os.stat(folder))
        except OSError:
            return False
    return os.path.normcase(os.fsdecode(path)) == os.path.normcase(str(folder))


def _watch(monkeypatch, folder, listed=None, looked=None):
    """Counts what the reader does with the listing of *folder*. *listed* runs once, after the first listing was
    read and before the reader looks at an entry; ``looked[name]`` runs once, after the first look at that entry."""
    seen = {"opened": 0, "closed": 0, "handed": 0, "looks": []}
    after_listing, after_look, real = [listed], dict(looked or {}), os.scandir

    def step(name):
        change = after_look.pop(name, None)
        if change is not None:
            change()

    def scandir(path="."):
        if not _names(path, folder):
            return real(path)
        seen["opened"] += 1
        return _Listing(real(path), seen, step, after_listing.pop() if after_listing else None)

    monkeypatch.setattr(V.os, "scandir", scandir)
    return seen


def test_a_request_renamed_while_the_folder_is_read_is_taken_at_the_next_poll(tmp_path, monkeypatch):
    """The hook writes ``<id>.tmp`` and renames it to ``<id>.json``. A poll that listed the temp file before the
    rename returns the request that was whole, and the renamed one comes with the next poll."""
    folder = _folder(tmp_path)
    _request(folder, "aaaa", at=T0)
    writing = _request(folder, "bbbb", at=T0 + 1).rename(folder / "bbbb.tmp")
    _watch(monkeypatch, folder, listed=lambda: os.replace(writing, folder / "bbbb.json"))
    assert _ids(V.read_requests(folder, now=T0 + 2)) == ["aaaa"]
    assert os.listdir(folder) == ["bbbb.json"]
    assert _ids(V.read_requests(folder, now=T0 + 2)) == ["bbbb"]
    assert os.listdir(folder) == []


@pytest.mark.parametrize("name, at", [("r2.json", T0 + 1), ("r2.tmp", T0 + 1), ("r2.tmp", T0 - 3600)],
                         ids=["a request", "a temp file", "a temp file of a writer that died"])
def test_an_entry_that_goes_after_the_listing_is_passed_over(tmp_path, monkeypatch, name, at):
    folder = _folder(tmp_path)
    _request(folder, "r1", at=T0)
    going = _request(folder, "r2", at=at)
    if going.name != name:
        going = going.rename(folder / name)
    _request(folder, "r3", at=T0 + 2)
    _watch(monkeypatch, folder, listed=going.unlink)
    assert _ids(V.read_requests(folder, now=T0 + 3)) == ["r1", "r3"]
    assert os.listdir(folder) == []


def test_a_file_removed_between_the_look_and_the_read_is_dropped(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _request(folder, "r1", at=T0)
    going = _request(folder, "r2", at=T0 + 1)
    _request(folder, "r3", at=T0 + 2)
    _watch(monkeypatch, folder, looked={"r2.json": going.unlink})
    assert _ids(V.read_requests(folder, now=T0 + 3)) == ["r1", "r3"]
    assert os.listdir(folder) == []


def test_a_file_that_grows_after_the_look_is_not_read_past_the_size_limit(tmp_path, monkeypatch):
    """The size the listing gave was within the limit. What is read is bounded by the limit itself: the file that
    grew past it is dropped like any other that is too large."""
    folder = _folder(tmp_path)
    _request(folder, "r1", at=T0)
    grown = _request(folder, "r2", at=T0 + 1)
    whole = grown.read_bytes()
    _watch(monkeypatch, folder, looked={"r2.json": lambda: grown.write_bytes(whole + b" " * V.MAX_REQUEST_BYTES)})
    assert _ids(V.read_requests(folder, now=T0 + 2)) == ["r1"]
    assert os.listdir(folder) == []


def _link(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("this account cannot make a symbolic link")


@pytest.mark.parametrize("to", ["a request outside the folder", "itself"])
def test_a_link_among_the_requests_is_removed_and_never_followed(tmp_path, to):
    folder = _folder(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = _request(outside, "r2", at=T0 + 1)
    link = folder / "r2.json"
    _link(link if to == "itself" else target, link)
    _request(folder, "r1", at=T0)
    assert _ids(_within(5, lambda: V.read_requests(folder, now=T0 + 2))) == ["r1"]
    assert os.listdir(folder) == [] and target.is_file()


def test_a_folder_among_the_requests_is_removed_when_it_is_empty(tmp_path):
    folder = _folder(tmp_path)
    (folder / "empty.json").mkdir()
    (folder / "full.json").mkdir()
    (folder / "full.json" / "kept").write_text("x", encoding="utf-8")
    _request(folder, "r1", at=T0)
    assert _ids(V.read_requests(folder, now=T0 + 1)) == ["r1"]
    assert os.listdir(folder) == ["full.json"] and os.listdir(folder / "full.json") == ["kept"]


def _release(pipe):
    """Lets go a reader that waits for the far end of *pipe*."""
    try:
        os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
    except OSError:
        pass


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this system has no named pipe in a folder")
def test_a_file_swapped_for_a_pipe_does_not_hold_the_poll(tmp_path, monkeypatch):
    """Opening a pipe that nobody writes to waits without end. The sandbox can put one in a request's place after
    the look: the poll still answers, with the other requests."""
    folder = _folder(tmp_path)
    _request(folder, "r1", at=T0)
    swapped = _request(folder, "r2", at=T0 + 1)
    _request(folder, "r3", at=T0 + 2)

    def swap():
        swapped.unlink()
        os.mkfifo(swapped)

    _watch(monkeypatch, folder, looked={"r2.json": swap})
    try:
        got = _within(5, lambda: V.read_requests(folder, now=T0 + 3))
    finally:
        _release(swapped)
    assert _ids(got) == ["r1", "r3"]
    assert os.listdir(folder) == []


def _nested(opening: bytes) -> bytes:
    return (opening * V.MAX_REQUEST_BYTES)[:V.MAX_REQUEST_BYTES]


def _numbered(**fields) -> bytes:
    """A request whose named fields are whole numbers of 400 digits."""
    text = json.dumps({"kind": "network", **{name: 0 for name in fields}, **{k: v for k, v in fields.items() if v}})
    for name in fields:
        text = text.replace(f'"{name}": 0', f'"{name}": 1' + "0" * 400)
    return text.encode("utf-8")


# What the sandbox wrote into one request file, and what the launcher makes of it: nothing (None), or a request
# with these fields.
UNREADABLE = {
    "lists nested to the size limit": (_nested(b"["), None),
    "mappings nested to the size limit": (_nested(b'{"a":'), None),
    "paths that are a mapping": (json.dumps({"kind": "access", "paths": {"path": "x"}}).encode("utf-8"), None),
    "paths that are a number": (json.dumps({"kind": "access", "paths": 7}).encode("utf-8"), None),
    "hosts that are a mapping": (json.dumps({"kind": "network", "hosts": {"host": "x"}}).encode("utf-8"),
                                 {"hosts": []}),
    "a time of 400 digits": (_numbered(t=None), {"t": 0.0}),
    "a wait of 400 digits": (_numbered(wait=None), {"wait": V.DEFAULT_WAIT}),
    "an end of 400 digits": (_numbered(until=None, zero_wait=True, strength="candidate"),
                             {"until": 0.0, "zero_wait": True}),
}


@pytest.mark.parametrize("case", sorted(UNREADABLE))
def test_a_request_that_cannot_be_parsed_costs_no_other_request(tmp_path, case):
    """A request file is deleted when it is read. One that cannot be parsed is dropped, or read with the field left
    at its default, and the requests the same poll took before and after it are returned."""
    raw, expected = UNREADABLE[case]
    assert len(raw) <= V.MAX_REQUEST_BYTES
    folder = _folder(tmp_path)
    _request(folder, "r1", at=T0)
    (folder / "r2.json").write_bytes(raw)
    os.utime(folder / "r2.json", (T0 + 1, T0 + 1))
    _request(folder, "r3", at=T0 + 2)
    got = _within(5, lambda: V.read_requests(folder, now=T0 + 3))
    assert _ids(got) == (["r1", "r3"] if expected is None else ["r1", "r2", "r3"])
    assert os.listdir(folder) == []
    alone = _within(5, lambda: V.parse_request("r2", raw))
    if expected is None:
        assert alone is None
    else:
        assert {name: alone[name] for name in expected} == expected == {name: got[1][name] for name in expected}


def test_entries_past_what_one_poll_looks_at_are_taken_by_later_polls(tmp_path, monkeypatch):
    """Twelve requests and a reader that looks at five entries a poll: each entry is looked at once, each poll
    returns what it looked at oldest first, and three polls return every request once."""
    monkeypatch.setattr(V, "MAX_ENTRIES_PER_POLL", 5, raising=False)
    folder = _folder(tmp_path)
    for n in range(12):
        _request(folder, f"r{n:02d}", at=T0 + n)
    seen = _watch(monkeypatch, folder)
    taken, polls = [], 0
    while os.listdir(folder) and polls < 12:
        polls += 1
        before = len(seen["looks"])
        got = _ids(V.read_requests(folder, now=T0 + 60))
        looked = seen["looks"][before:]
        assert 0 < len(looked) <= 5 and len(set(looked)) == len(looked)
        assert got == sorted(name[:-5] for name in looked)
        taken += got
    assert sorted(taken) == [f"r{n:02d}" for n in range(12)] and polls == 3
    assert seen["opened"] == seen["closed"] == 3


def test_a_poll_that_raises_does_not_end_the_request_loop(harness, monkeypatch):  # noqa: F811
    """The loop that polls the folder goes on after a poll that raised: the request is delivered by a later poll."""
    calls, delivered = [], []

    def raising_once(directory):
        calls.append(directory)
        if len(calls) == 2:  # the first call is the one that clears the folder when the launcher starts
            raise OSError("the folder could not be listed")
        return V.read_requests(directory)

    monkeypatch.setattr(C, "read_requests", raising_once)

    async def main():
        cards, _conn = await _setup(harness, request_poll=0.01)

        async def record(request):
            delivered.append(request["id"])

        cards.on_request = record
        _request(cards._requests_dir, "aaaa", at=time.time())
        for _ in range(500):
            if delivered:
                break
            await asyncio.sleep(0.01)
        await cards.stop()

    asyncio.run(main())
    assert delivered == ["aaaa"] and len(calls) >= 3


def test_one_poll_of_a_full_folder_looks_at_a_bounded_part_of_it(tmp_path, monkeypatch):
    """The sandbox fills the folder with 20,000 files. One poll answers within 5 seconds, looks at no more entries
    than the limit and closes the listing; the requests among the entries it looked at come back oldest first. With
    the limit lifted the reader itself still answers in time, and finds the one request behind every other file."""
    folder = _folder(tmp_path)
    count = 20_000
    for n in range(count):
        os.close(os.open(folder / f"h{n:05d}.json", os.O_CREAT | os.O_WRONLY))
    with os.scandir(folder) as listing:
        first = [entry.name[:-5] for entry in islice(listing, 2)]
    with os.scandir(folder) as listing:
        for entry in listing:
            last = entry.name[:-5]
    _request(folder, first[1], at=T0)
    _request(folder, first[0], at=T0 + 1)
    seen = _watch(monkeypatch, folder)
    got = _within(5, lambda: V.read_requests(folder))
    assert _ids(got) == [first[1], first[0]]
    assert seen["handed"] <= V.MAX_ENTRIES_PER_POLL and len(seen["looks"]) <= V.MAX_ENTRIES_PER_POLL
    assert seen["opened"] == seen["closed"] == 1
    assert len(os.listdir(folder)) == count - V.MAX_REQUESTS_PER_POLL

    monkeypatch.setattr(V, "MAX_ENTRIES_PER_POLL", 10 ** 9)
    _request(folder, last, at=T0 - 10)
    seen["looks"].clear()
    got = _within(5, lambda: V.read_requests(folder))
    assert _ids(got) == [last]
    assert len(seen["looks"]) == count - V.MAX_REQUESTS_PER_POLL
    assert len(os.listdir(folder)) == count - 2 * V.MAX_REQUESTS_PER_POLL
