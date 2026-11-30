"""The folders the sandbox writes while the launcher works in them. A program in the sandbox can put a link where
its requests folder is at any moment: the launcher reads that folder only while it holds it (Windows) or through
one descriptor of the folder itself, so nothing behind such a link is listed, read or removed. The same holds for
the folders a start empties, and a start says in the log which folder it found a link or a file in place of."""
import asyncio
import ctypes
import json
import logging
import os
import struct
import threading
import time

import pytest

from openshell.launcher import layout as L
from openshell.launcher import verdicts as V
from test_cards import _setup, harness  # noqa: F401  (fixture: a launcher's cards on fakes)
from test_folder_that_is_a_link import (FRESH, KINDS, REQUEST, _after_the_listing, _is_plain, _layout, _link, _runtime,
                                        _tree, _users_folder)
from test_request_reader import _ids, _request, _watch

WINDOWS = os.name == "nt"
windows_only = pytest.mark.skipif(not WINDOWS, reason="only Windows holds a folder open")
IN_USE, NOT_EMPTY = 32, 145  # what Windows answers: a sharing violation, a directory that is not empty


def _requests(tmp_path):
    folder = tmp_path / "box" / "requests"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def held():
    """Holds the requests folders a test names, and lets them go at its end."""
    folders = []

    def hold(folder) -> bool:
        folders.append(folder)
        return V.hold_requests(folder)

    yield hold
    for folder in folders:
        getattr(V, "release_requests", lambda gone: None)(folder)


def _swap(folder, target):
    """What a program in the sandbox does: its empty folder is removed and a link to *target* put where it was.
    None when both steps worked, else what the system answered to the removal."""
    try:
        os.rmdir(folder)
    except OSError as exc:
        return exc
    os.symlink(str(target), str(folder), target_is_directory=True)
    return None


def _move_and_link(folder, moved, target):
    """The same with a folder that holds something: it is renamed aside and a link to *target* takes its name."""
    try:
        os.rename(folder, moved)
    except OSError as exc:
        return exc
    os.symlink(str(target), str(folder), target_is_directory=True)
    return None


def _real_again(folder):
    """Takes the link at *folder* off and makes a folder there, as the program that swaps does for its next try."""
    try:
        os.rmdir(folder) if WINDOWS else os.unlink(folder)
        os.mkdir(folder)
    except OSError:
        pass


def _after_the_look(monkeypatch, folder, change):
    """Runs *change* right after the reader's look at *folder*, whichever look it takes: the look at the path, the
    hold, or the opening of the folder itself."""
    looked, hold, opened = L.is_plain_folder, getattr(L, "hold_folder", None), os.open

    def same(path) -> bool:
        return not isinstance(path, int) and os.path.normcase(os.fsdecode(path)) == os.path.normcase(str(folder))

    def is_plain_folder(path):
        answer = looked(path)
        if answer and same(path):
            change()
        return answer

    def hold_folder(path):
        taken = hold(path)
        if taken is not None and same(path):
            change()
        return taken

    def open_(path, flags, *args, **kwargs):
        fd = opened(path, flags, *args, **kwargs)
        if same(path) and flags & getattr(os, "O_DIRECTORY", 0):
            change()
        return fd

    monkeypatch.setattr(L, "is_plain_folder", is_plain_folder)
    monkeypatch.setattr(L, "hold_folder", hold_folder, raising=False)
    monkeypatch.setattr(os, "open", open_)


def _refused(error, code=IN_USE) -> bool:
    return isinstance(error, OSError) and getattr(error, "winerror", None) == code


# -- the gap between the look and the read ---------------------------------------------------------------

def test_a_link_put_where_the_folder_is_right_after_the_look_is_not_followed(tmp_path, monkeypatch):
    """A poll looks at the requests folder and then reads it. With a link put where the folder is between the two,
    nothing behind the link is listed, read or removed. Where the folder is held while it is read, the swap
    itself is refused."""
    theirs, before = _users_folder(tmp_path)
    folder = _requests(tmp_path)
    tried = []
    _after_the_look(monkeypatch, folder, lambda: tried or tried.append(_swap(folder, theirs)))
    assert V.read_requests(folder) == []
    assert len(tried) == 1, "the reader never looked at the folder"
    assert _tree(theirs) == before
    if WINDOWS:
        assert _refused(tried[0]) and _is_plain(folder)
    else:
        assert tried[0] is None and os.path.islink(folder)


def test_a_folder_swapped_after_the_listing_gives_up_no_file_of_the_same_name(tmp_path, monkeypatch):
    """The folder is listed, then renamed aside, and a link takes its name: toward a folder that holds files named
    like the entries that were listed. Those files stay; the request that was listed is the one that is taken."""
    theirs = tmp_path / "documents"
    theirs.mkdir()
    folder, moved, at = _requests(tmp_path), tmp_path / "box" / "requests-aside", time.time()
    for place, tool in ((theirs, "theirs"), (folder, "the sandbox's")):
        _request(place, "aaaa", at=at, tool=tool)
        _request(place, "bbbb", at=at - 600).rename(place / "old.tmp")
    before, tried = _tree(theirs), []
    _watch(monkeypatch, folder, listed=lambda: tried.append(_move_and_link(folder, moved, theirs)))
    got = V.read_requests(folder)
    assert [(request["id"], request["tool"]) for request in got] == [("aaaa", "the sandbox's")]
    assert _tree(theirs) == before
    if WINDOWS:
        assert _refused(tried[0]) and os.listdir(folder) == []
    else:
        assert tried == [None] and os.listdir(moved) == []


def test_requests_are_read_right_after_200_tries_to_swap_the_folder(tmp_path, held):
    """200 times the folder is removed and a link put in its place. A held folder refuses every try; elsewhere
    every try works and a poll that meets the link reads nothing. The poll after the last try takes the request."""
    theirs, before = _users_folder(tmp_path)
    folder = _requests(tmp_path)
    if WINDOWS:
        assert held(folder) is True
    answers = []
    for _ in range(200):
        answers.append(_swap(folder, theirs))
        if answers[-1] is None:
            assert V.read_requests(folder) == []
            _real_again(folder)
    _request(folder, "r1", at=time.time())
    assert _ids(V.read_requests(folder)) == ["r1"]
    assert _tree(theirs) == before
    assert all(_refused(answer) for answer in answers) if WINDOWS else answers == [None] * 200


def _can_link(tmp_path) -> bool:
    try:
        os.symlink(str(tmp_path), str(tmp_path / "can-link"), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        return False
    return True


def test_polls_beside_a_program_that_swaps_the_folder_leave_the_other_folder_whole(tmp_path):
    """One thread swaps the folder for a link and back without pause while at least 300 polls run."""
    if not _can_link(tmp_path):
        pytest.skip("this account cannot make a symbolic link")
    theirs, before = _users_folder(tmp_path)
    folder, stop, swaps = _requests(tmp_path), threading.Event(), []

    def swapper():
        while not stop.is_set():
            try:
                if _swap(folder, theirs) is None:
                    swaps.append(1)
                    _real_again(folder)
            except OSError:
                _real_again(folder)

    thread = threading.Thread(target=swapper, daemon=True)
    thread.start()
    taken, polls, until = [], 0, time.monotonic() + 5
    try:
        while (polls < 300 or len(swaps) < 50) and time.monotonic() < until:
            taken += V.read_requests(folder)
            polls += 1
    finally:
        stop.set()
        thread.join(10)
    assert taken == [] and _tree(theirs) == before
    assert swaps and polls >= 300


def test_two_hundred_polls_leave_nothing_open(tmp_path):
    descriptors = "/proc/self/fd"
    folder = _requests(tmp_path)
    opened = len(os.listdir(descriptors)) if os.path.isdir(descriptors) else 0
    for n in range(200):
        _request(folder, f"r{n}", at=time.time())
        assert _ids(V.read_requests(folder)) == [f"r{n}"]
    assert (len(os.listdir(descriptors)) if os.path.isdir(descriptors) else 0) == opened
    os.rmdir(folder)  # Windows removes no folder that a handle without shared deletion is open on


# -- the hold (Windows) ----------------------------------------------------------------------------------

@windows_only
def test_a_held_requests_folder_is_not_removed_or_renamed_and_is_used_as_before(tmp_path, held):
    folder = _requests(tmp_path)
    assert held(folder) is True
    for change in (lambda: os.rmdir(folder), lambda: os.rename(folder, tmp_path / "aside")):
        with pytest.raises(PermissionError) as refused:
            change()
        assert refused.value.winerror == IN_USE
    # What is inside is used as before by both sides: the hook writes a temp file and renames it into place, the
    # launcher reads the request and removes it, and a folder is made and removed.
    writing = folder / "r1.tmp"
    writing.write_text(json.dumps(REQUEST), encoding="utf-8")
    os.replace(writing, folder / "r1.json")
    assert _ids(V.read_requests(folder)) == ["r1"]
    (folder / "made").mkdir()
    (folder / "made" / "file").write_text("x", encoding="utf-8")
    (folder / "made" / "file").unlink()
    (folder / "made").rmdir()
    own = os.listdir(folder)
    assert len(own) == 1 and own[0].endswith(".tmp")  # the launcher's own file: it keeps the folder from being empty
    for change in (lambda: os.unlink(folder / own[0]), lambda: os.rename(folder / own[0], folder / "other")):
        with pytest.raises(PermissionError):
            change()
    V.release_requests(folder)
    assert os.listdir(folder) == []
    os.rmdir(folder)


def _kernel32():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    return k32


def _open_folder(k32, folder, access, sharing):
    """A handle of *folder* itself (the link, where it is one), as another program opens it."""
    handle = k32.CreateFileW(str(folder), access, sharing, None, 3, 0x02000000 | 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _set_junction(folder, target):
    """Makes the empty folder *folder* a junction to *target* where it stands, without removing it first."""
    from ctypes import wintypes

    k32 = _kernel32()
    handle = _open_folder(k32, folder, 0x40000000, 7)  # write access, every sharing
    try:
        name, shown = ("\\??\\" + str(target)).encode("utf-16-le"), str(target).encode("utf-16-le")
        names = struct.pack("<HHHH", 0, len(name), len(name) + 2, len(shown)) + name + b"\0\0" + shown + b"\0\0"
        data = struct.pack("<IHH", 0xA0000003, len(names), 0) + names  # the mount point tag, then both names
        buffer, done = ctypes.create_string_buffer(data, len(data)), wintypes.DWORD(0)
        if not k32.DeviceIoControl(handle, 0x000900A4, buffer, len(data), None, 0, ctypes.byref(done), None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)


@windows_only
def test_no_link_is_set_on_a_held_folder_where_it_stands(tmp_path, held):
    """An empty folder becomes a junction without being removed first, and no handle of the folder keeps that
    from happening. A folder that is held is never empty, and Windows sets no link on a folder that holds a file."""
    theirs, before = _users_folder(tmp_path)
    folder, free = _requests(tmp_path), tmp_path / "box" / "free"
    free.mkdir()
    _set_junction(free, theirs)
    assert not _is_plain(free) and sorted(os.listdir(free)) == sorted(os.listdir(theirs))
    os.rmdir(free)
    assert held(folder) is True
    with pytest.raises(OSError) as refused:
        _set_junction(folder, theirs)
    assert refused.value.winerror == NOT_EMPTY and _is_plain(folder)
    assert V.read_requests(folder) == [] and _tree(theirs) == before


def _said(caplog, part) -> list:
    return [record.getMessage() for record in caplog.records if part in record.getMessage()]


@windows_only
@pytest.mark.parametrize("kind", KINDS)
def test_a_link_where_the_folder_is_is_not_held_and_not_read(tmp_path, held, caplog, kind):
    theirs, before = _users_folder(tmp_path)
    folder = tmp_path / "box" / "requests"
    folder.parent.mkdir()
    _link(kind, theirs, folder)
    with caplog.at_level(logging.INFO, logger="openshell"):
        assert held(folder) is False
        assert [V.read_requests(folder) for _ in range(5)] == [[]] * 5
    assert _tree(theirs) == before and not _is_plain(folder)
    said = _said(caplog, "requests folder cannot be held")
    assert len(said) == 1 and theirs.name not in said[0]  # once for all six tries, and never where the link leads
    # The next start makes the folder a real one; the poll after it holds the folder and reads it.
    L.plain_folder(folder)
    _request(folder, "r1", at=time.time())
    assert _ids(V.read_requests(folder)) == ["r1"]
    with pytest.raises(PermissionError):
        os.rmdir(folder)
    assert _tree(theirs) == before


@windows_only
@pytest.mark.parametrize("why", ["the call fails", "another program has the folder open without sharing"])
def test_without_a_hold_nothing_is_read_and_the_next_poll_tries_again(tmp_path, held, monkeypatch, caplog, why):
    folder = _requests(tmp_path)
    _request(folder, "r1", at=time.time())
    (folder / "dead.tmp").write_text("{", encoding="utf-8")
    os.utime(folder / "dead.tmp", (time.time() - 600,) * 2)
    k32, other, real = _kernel32(), None, L.hold_folder
    if why == "the call fails":
        monkeypatch.setattr(L, "hold_folder", lambda path: None)
    else:
        other = _open_folder(k32, folder, 0x0001, 0)  # list access, no sharing
    try:
        with caplog.at_level(logging.INFO, logger="openshell"):
            assert held(folder) is False
            assert [V.read_requests(folder) for _ in range(5)] == [[]] * 5
        assert len(_said(caplog, "requests folder cannot be held")) == 1
    finally:
        monkeypatch.setattr(L, "hold_folder", real)
        if other is not None:
            k32.CloseHandle(other)
    assert sorted(os.listdir(folder)) == ["dead.tmp", "r1.json"]
    assert _ids(V.read_requests(folder)) == ["r1"]
    assert len(os.listdir(folder)) == 1  # the launcher's own file: the poll took the hold


@windows_only
def test_the_hold_is_let_go_only_after_a_read_that_is_under_way(tmp_path, held, monkeypatch):
    folder = _requests(tmp_path)
    _request(folder, "r1", at=time.time())
    assert held(folder) is True
    reading, go, got = threading.Event(), threading.Event(), []
    _watch(monkeypatch, folder, listed=lambda: (reading.set(), go.wait(10)))
    poll = threading.Thread(target=lambda: got.extend(V.read_requests(folder)), daemon=True)
    release = threading.Thread(target=V.release_requests, args=(folder,), daemon=True)
    poll.start()
    assert reading.wait(10)
    release.start()
    release.join(0.3)
    assert release.is_alive()
    with pytest.raises(OSError):
        os.rmdir(folder)
    go.set()
    poll.join(10)
    release.join(10)
    assert _ids(got) == ["r1"] and not release.is_alive()
    os.rmdir(folder)


# -- the launcher: from its start to its stop ------------------------------------------------------------

def test_the_launcher_makes_the_requests_folder_real_and_holds_it_until_it_stops(harness, tmp_path):  # noqa: F811
    """A start finds a link where the requests folder belongs: it is taken off, the folder is held from then on
    (also through what a restart of the sandbox does to the folder), and let go when the launcher stops."""
    theirs, before = _users_folder(tmp_path)
    layout = harness["layout"]
    folder = layout.box / "requests"
    folder.parent.mkdir(parents=True)
    _link("symbolic link", theirs, folder)

    async def main():
        cards, _conn = await _setup(harness)
        assert _is_plain(folder) and _tree(theirs) == before
        L.profile_grants(layout, _runtime(tmp_path), [])  # what every start of the sandbox does to its folders
        if WINDOWS:
            with pytest.raises(PermissionError):
                os.rmdir(folder)
        _request(folder, "r1", at=time.time())
        assert _ids(V.read_requests(folder)) == ["r1"]
        await cards.stop()
        os.rmdir(folder)

    asyncio.run(main())
    assert _tree(theirs) == before


@pytest.mark.parametrize("there", ["a file", "a link to nothing"])
def test_the_launcher_starts_with_no_folder_where_the_requests_folder_belongs(harness, tmp_path, there):  # noqa: F811
    folder = harness["layout"].box / "requests"
    folder.parent.mkdir(parents=True)
    if there == "a file":
        folder.write_text("x", encoding="utf-8")
    else:
        _link("symbolic link", tmp_path / "absent", folder)

    async def main():
        cards, _conn = await _setup(harness)
        assert _is_plain(folder)
        await cards.stop()

    asyncio.run(main())


# -- the folders a start empties -------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(FRESH))
def test_emptying_does_not_follow_a_link_put_where_the_folder_is_after_the_listing(tmp_path, monkeypatch, name):
    """A sandbox left from a launcher that ended can run while a start empties the folder. It renames the folder
    aside once it was listed and puts a link there, toward a folder with entries of the same names: those stay,
    and the start ends with a real, empty folder."""
    where, fresh = FRESH[name]
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder = where(layout)
    (folder / "letters").mkdir(parents=True)
    for entry in ("taxes.txt", "letters/first.txt"):
        (folder / entry).write_text("the sandbox's\n", encoding="utf-8")
    moved, tried = folder.with_name(name + "-aside"), []
    _after_the_listing(monkeypatch, folder, lambda: tried.append(_move_and_link(folder, moved, theirs)))
    assert fresh(layout) == folder
    assert _tree(theirs) == before
    assert _is_plain(folder) and os.listdir(folder) == []
    if WINDOWS:
        assert _refused(tried[0])
        os.rmdir(folder)  # let go once it is empty
    else:
        assert tried == [None] and os.listdir(moved) == []


@pytest.mark.parametrize("name", sorted(FRESH))
def test_a_folder_that_never_stays_a_folder_stops_the_emptying(tmp_path, monkeypatch, name):
    """A link is back where the folder belongs every time it was made real: the emptying gives up with an error,
    as it does for an entry it cannot remove, and nothing behind the link is touched."""
    where, fresh = FRESH[name]
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder, real, made = where(layout), L.plain_folder, []
    folder.parent.mkdir(parents=True)

    def then_a_link(path, *args, **kwargs):
        done = real(path, *args, **kwargs)
        made.append(_swap(folder, theirs))
        return done

    if not _can_link(tmp_path):
        pytest.skip("this account cannot make a symbolic link")
    monkeypatch.setattr(L, "plain_folder", then_a_link)
    with pytest.raises(OSError):
        fresh(layout)
    assert _tree(theirs) == before and 1 < len(made) <= 5 and made == [None] * len(made)


# -- what a start says ------------------------------------------------------------------------------------

def _folder_of(layout, role):
    return {"requests": L.box_dirs(layout)["requests"], "scratch": L.box_dirs(layout)["tmp"],
            "sign-in": L.shared_sign_in_dir(layout), "install state": L.install_state_dir(layout)}[role]


def _start_makes(layout, tmp_path, role):
    if role in ("requests", "scratch"):
        L.profile_grants(layout, _runtime(tmp_path), [])
    else:
        (L.fresh_shared_sign_in_dir if role == "sign-in" else L.fresh_install_state_dir)(layout)


@pytest.mark.parametrize("role", ["requests", "scratch", "sign-in", "install state"])
@pytest.mark.parametrize("there", ["symbolic link", "junction", "file"])
def test_a_start_says_which_folder_it_found_a_link_or_a_file_in_place_of(tmp_path, caplog, role, there):
    """One line with the folder's role. Where a link led is text the sandbox chose and is not in it."""
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder = _folder_of(layout, role)
    folder.parent.mkdir(parents=True)
    if there == "file":
        folder.write_text("x", encoding="utf-8")
    else:
        _link(there, theirs, folder)
    with caplog.at_level(logging.INFO, logger="openshell"):
        _start_makes(layout, tmp_path, role)
    found = "a file" if there == "file" else "a link"
    line = f"The sandbox's {role} folder was {found}; an empty folder is in its place."
    assert _said(caplog, "The sandbox's") == [line]
    assert _is_plain(folder) and os.listdir(folder) == [] and _tree(theirs) == before
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="openshell"):
        _start_makes(layout, tmp_path, role)  # every folder is in place: nothing is said
    assert _said(caplog, "The sandbox's") == []
