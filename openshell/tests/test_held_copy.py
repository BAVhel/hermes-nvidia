"""A revert whose held folder is on another volume than the profile: a rename cannot take a file there, so it is
copied. The file leaves the profile only once its copy is whole; a file that cannot be read, or whose copy does
not come out as the file is, stays where it is, and its row says so."""
import contextlib
import errno
import hashlib
import os
import stat
import threading

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)

NT = os.name == "nt"
BODY = b"#!/bin/sh\n" + b"x" * 2706
NEW = "file:scripts/new.sh"
TOOL = "install:mcp-installs/tool"
UNREAD = "could not be read: make the file readable, then revert again"
UNCOPIED = "could not be copied whole: revert again"


def another_volume(monkeypatch, home, state, error=errno.EXDEV) -> dict:
    """A rename from the home into the held folder fails as one across volumes does; every other rename works.
    The answer's ``"crossed"`` counts those renames."""
    real, seen = H._replace, {"crossed": 0}
    held = os.path.normcase(os.path.realpath(state / "handback" / "held"))
    inside = os.path.normcase(os.path.realpath(home))

    def replace(src, dst):
        if (os.path.normcase(os.path.realpath(dst)).startswith(held)
                and os.path.normcase(os.path.realpath(src)).startswith(inside)):
            seen["crossed"] += 1
            raise OSError(error, os.strerror(error))
        return real(src, dst)

    monkeypatch.setattr(H, "_replace", replace)
    return seen


@contextlib.contextmanager
def unreadable(path):
    """This process cannot open the file at *path*: it has no permissions (POSIX), or a handle that shares
    nothing holds it (Windows)."""
    if NT:
        import _winapi

        handle = _winapi.CreateFile(str(path), 0x80000000, 0, 0, 3, 0, 0)  # read access, shared with nobody
        try:
            yield
        finally:
            _winapi.CloseHandle(handle)
        return
    mode = stat.S_IMODE(os.lstat(path).st_mode)
    os.chmod(path, 0)
    try:
        try:
            with open(path, "rb"):
                pytest.skip("this process reads a file without permissions (root)")
        except OSError:
            pass
        yield
    finally:
        os.chmod(path, mode)


def held(state) -> dict:
    """``{path below the held folder of one revert: size}`` of every file the reverts held, the index left out."""
    found = {}
    for folder in TH.held_dirs(state):
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.name != "held.json":
                found[path.relative_to(folder).as_posix()] = path.stat().st_size
    return found


def with_an_install(box):  # noqa: F811
    home, state, _ = box
    TH.put(home / "mcp-installs" / "mine" / "index.js", "console.log('mine')\n")
    return TH.taken(box)


def a_new_install(home) -> dict:
    files = {"index.js": b"console.log('tool')\n", "lib/a.js": b"exports.a = 1\n", "lib/b.js": b"exports.b = 2\n",
             "lib/deep/c.js": b"exports.c = 3\n"}
    for rel, data in files.items():
        TH.put(home / "mcp-installs" / "tool" / rel, data)
    return files


# -- a file ---------------------------------------------------------------------------------------------

def test_a_readable_file_keeps_every_byte_on_another_volume(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    TH.put(home / "scripts" / "new.sh", BODY)
    seen = another_volume(monkeypatch, home, state)
    done = H.revert(home, state, "all")
    assert seen["crossed"] == 1 and done["reverted"] == [NEW] and done["left"] == [] and done["skipped"] == []
    assert not (home / "scripts" / "new.sh").exists()
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "new.sh").read_bytes() == BODY
    assert held(state) == {"files/scripts/new.sh": len(BODY)}  # and no temp file beside it
    assert H.diff(home, state)["rows"] == []


def test_a_file_this_process_cannot_open_stays_in_the_profile(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    another_volume(monkeypatch, home, state)
    with unreadable(new):
        view = H.diff(home, state)
        done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [NEW]
    assert done["skipped"] == [{"id": NEW, "reason": UNREAD}]
    assert new.read_bytes() == BODY  # the file is where it was, whole
    assert held(state) == {}  # no empty copy, no part of one
    assert [row["id"] for row in H.diff(home, state)["rows"]] == [NEW]  # still a row: the revert can be run again
    assert SW.incomplete(view, done) == (
        "Couldn't revert 1 change: scripts/new.sh. The sandbox is stopped. The file could not be read: make it "
        "readable, then turn off again, or keep the changes (--keep).")
    again = H.revert(home, state, "all")  # the file can be read again
    assert again["reverted"] == [NEW] and again["left"] == [] and not new.exists()
    assert held(state) == {"files/scripts/new.sh": len(BODY)}


def test_a_file_whose_open_is_refused_stays_in_the_profile(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    TH.put(home / "scripts" / "other.sh", "echo other\n")
    another_volume(monkeypatch, home, state)
    real = os.open

    def refused(path, flags, *args, **kwargs):
        if os.path.basename(os.fspath(path)) == "new.sh":
            raise PermissionError(errno.EACCES, "Permission denied", os.fspath(path))
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(H.os, "open", refused)
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["file:scripts/other.sh"] and done["left"] == [NEW]  # the other rows go on
    assert done["skipped"] == [{"id": NEW, "reason": UNREAD}]
    assert new.read_bytes() == BODY
    assert held(state) == {"files/scripts/other.sh": len(b"echo other\n")}


def test_the_permissions_of_a_file_that_cannot_be_read_are_not_changed(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    another_volume(monkeypatch, home, state)
    with unreadable(new):
        mode = stat.S_IMODE(os.lstat(new).st_mode)
        H.revert(home, state, "all")
        assert stat.S_IMODE(os.lstat(new).st_mode) == mode


def test_a_file_that_changes_while_it_is_copied_stays_in_the_profile(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    seen = another_volume(monkeypatch, home, state)
    real, wrote = os.read, []

    def read(fd, count):
        if seen["crossed"] and not wrote:  # the first piece of the copy: a writer adds to the file now
            wrote.append(True)
            new.write_bytes(BODY + b"echo more\n")
        return real(fd, count)

    monkeypatch.setattr(H.os, "read", read)
    done = H.revert(home, state, "all")
    assert wrote and done["reverted"] == [] and done["left"] == [NEW]
    assert done["skipped"] == [{"id": NEW, "reason": UNCOPIED}]
    assert new.read_bytes() == BODY + b"echo more\n" and held(state) == {}
    again = H.revert(home, state, "all")
    assert again["reverted"] == [NEW] and not new.exists()
    assert held(state) == {"files/scripts/new.sh": len(BODY) + len(b"echo more\n")}


def test_a_copy_that_cannot_be_written_leaves_the_file_and_no_part_of_a_copy(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    seen = another_volume(monkeypatch, home, state)
    real = os.fsync

    def full(fd):  # no room is left once the file is being copied (the index of the held folder is written first)
        if seen["crossed"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd)

    monkeypatch.setattr(H.os, "fsync", full)
    done = H.revert(home, state, "all")
    monkeypatch.setattr(H.os, "fsync", real)
    assert done["reverted"] == [] and done["left"] == [NEW] and done["skipped"] == [{"id": NEW, "reason": UNCOPIED}]
    assert new.read_bytes() == BODY and held(state) == {}
    assert not [p for folder in TH.held_dirs(state) for p in folder.rglob(".handback-*")]


def test_a_rename_refused_for_another_cause_is_not_answered_with_a_copy(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", BODY)
    another_volume(monkeypatch, home, state, error=errno.EACCES)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [NEW]
    assert done["skipped"] == [{"id": NEW, "reason": "could not be changed (PermissionError)"}]
    assert new.read_bytes() == BODY and held(state) == {}


def test_a_large_file_is_copied_in_pieces(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    big, block, size = home / "scripts" / "big.bin", bytes(range(256)) * 4096, 64 * 1024 * 1024
    digest = hashlib.sha256()
    with open(big, "wb") as handle:
        for _ in range(size // len(block)):
            handle.write(block)
            digest.update(block)
    another_volume(monkeypatch, home, state)
    real_read, real_write, pieces, handed = os.read, H._write, [], []

    def read(fd, count):
        data = real_read(fd, count)
        pieces.append(len(data))
        return data

    def write(path, data, *args, **kwargs):
        handed.append(len(data))
        return real_write(path, data, *args, **kwargs)

    monkeypatch.setattr(H.os, "read", read)
    monkeypatch.setattr(H, "_write", write)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == ["file:scripts/big.bin"] and done["left"] == [] and not big.exists()
    # No part of the file that is read or written at once is anywhere near its size.
    assert max(pieces) <= size // 16 and max(handed, default=0) <= size // 16
    copy, copied = TH.held_dirs(state)[0] / "files" / "scripts" / "big.bin", hashlib.sha256()
    with open(copy, "rb") as handle:
        for piece in iter(lambda: handle.read(1 << 20), b""):
            copied.update(piece)
    assert copy.stat().st_size == size and copied.digest() == digest.digest()


# -- a folder -------------------------------------------------------------------------------------------

def test_a_folder_keeps_every_file_on_another_volume(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    files = a_new_install(home)
    another_volume(monkeypatch, home, state)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [TOOL] and done["left"] == [] and not (home / "mcp-installs" / "tool").exists()
    assert TH.tree_bytes(TH.held_dirs(state)[0] / "files" / "mcp-installs" / "tool") == files
    assert (home / "mcp-installs" / "mine" / "index.js").is_file()


def test_a_folder_with_a_file_that_cannot_be_read_stays_whole(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    files = a_new_install(home)
    another_volume(monkeypatch, home, state)
    # A move that copies tries a rename of its own first: that one crosses volumes too.
    monkeypatch.setattr(os, "rename", lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    with unreadable(home / "mcp-installs" / "tool" / "lib" / "b.js"):
        done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [TOOL]
    assert [item["id"] for item in done["skipped"]] == [TOOL]
    assert TH.tree_bytes(home / "mcp-installs" / "tool") == files  # every file is where it was
    assert held(state) == {}  # the files copied before the one that failed are not left behind
    assert not [p for folder in TH.held_dirs(state) for p in folder.rglob("tool")]
    monkeypatch.undo()
    another_volume(monkeypatch, home, state)
    again = H.revert(home, state, "all")
    assert again["reverted"] == [TOOL] and not (home / "mcp-installs" / "tool").exists()
    assert sorted(held(state)) == sorted(f"files/mcp-installs/tool/{rel}" for rel in files)


def test_a_file_that_comes_while_a_folder_is_copied_is_not_removed(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    files = a_new_install(home)
    seen = another_volume(monkeypatch, home, state)
    monkeypatch.setattr(os, "rename", lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    late, real = home / "mcp-installs" / "tool" / "lib" / "late.js", os.scandir

    def listing(path):
        if seen["crossed"] == 1 and isinstance(path, (str, os.PathLike)) and os.path.basename(path) == "deep":
            seen["crossed"] += 1  # ``lib`` was listed for the copy before this: a writer adds a file to it now
            late.write_bytes(b"exports.late = 1\n")
        return real(path)

    monkeypatch.setattr(H.os, "scandir", listing)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert late.exists() and late.read_bytes() == b"exports.late = 1\n"  # in no copy: still in the profile
    assert done["reverted"] == [] and done["left"] == [TOOL]
    assert TH.tree_bytes(home / "mcp-installs" / "tool") == {"lib/late.js": b"exports.late = 1\n"}
    assert TH.tree_bytes(TH.held_dirs(state)[0] / "files" / "mcp-installs" / "tool") == files  # what left is held


@pytest.mark.skipif(not NT, reason="Windows: a junction")
def test_a_junction_in_a_folder_is_held_as_a_junction_and_never_followed(box, monkeypatch):  # noqa: F811
    import _winapi

    home, state = with_an_install(box)
    outside = box[2]
    files = a_new_install(home)
    _winapi.CreateJunction(str(outside / "dir"), str(home / "mcp-installs" / "tool" / "lib" / "out"))
    another_volume(monkeypatch, home, state)
    monkeypatch.setattr(os, "rename", lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == [TOOL] and not (home / "mcp-installs" / "tool").exists()
    out = TH.held_dirs(state)[0] / "files" / "mcp-installs" / "tool" / "lib" / "out"
    assert os.lstat(out).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT  # a junction, not a copy of the folder
    assert os.readlink(out).endswith("dir")
    assert TH.tree_bytes(outside) == {"target.txt": b"outside\n", "dir/inner.md": b"outside text\n"}
    assert {rel for rel in held(state) if "/out/" not in rel} == {f"files/mcp-installs/tool/{rel}" for rel in files}


def test_a_link_in_a_folder_is_held_as_a_link_and_never_followed(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    outside = box[2]
    files = a_new_install(home)
    TH.symlink(outside / "dir", home / "mcp-installs" / "tool" / "lib" / "out", is_dir=True)
    another_volume(monkeypatch, home, state)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [TOOL] and not (home / "mcp-installs" / "tool").exists()
    copy = TH.held_dirs(state)[0] / "files" / "mcp-installs" / "tool"
    assert os.path.islink(copy / "lib" / "out") and os.readlink(copy / "lib" / "out").endswith("dir")
    assert TH.tree_bytes(outside) == {"target.txt": b"outside\n", "dir/inner.md": b"outside text\n"}
    assert {rel for rel in held(state) if "/out/" not in rel} == {f"files/mcp-installs/tool/{rel}" for rel in files}


def test_a_revert_told_to_stop_while_a_folder_is_copied_leaves_it_whole(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    files = a_new_install(home)
    seen = another_volume(monkeypatch, home, state)
    monkeypatch.setattr(os, "rename", lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    stop, real = threading.Event(), os.scandir

    def listing(path):
        if seen["crossed"]:  # the copy lists the folder: the caller stops waiting now
            stop.set()
        return real(path)

    monkeypatch.setattr(H.os, "scandir", listing)
    done = H.revert(home, state, "all", stop=stop)
    monkeypatch.undo()
    assert done["reverted"] == [] and done["left"] == [TOOL]
    assert done["skipped"] == [{"id": TOOL, "reason": H.NOT_REACHED}]
    assert TH.tree_bytes(home / "mcp-installs" / "tool") == files and held(state) == {}


def test_a_wide_and_deep_folder_is_copied_within_seconds(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    root = home / "mcp-installs" / "tool"
    for n in range(300):
        TH.put(root / "wide" / f"f{n:04d}.js", b"x\n")
    deep = root
    for n in range(30):
        deep = deep / "d"
    TH.put(deep / "leaf.js", b"leaf\n")
    another_volume(monkeypatch, home, state)
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(H.revert(home, state, "all")), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and answer["reverted"] == [TOOL] and not root.exists()
    assert len(held(state)) == 301
