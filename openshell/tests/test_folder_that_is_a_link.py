"""Folders the sandbox writes, with a link where the folder is. The launcher runs as the user: it reads the hook's
requests (``verdicts.read_requests``), empties the sandbox's own sign-in and install-state folders at every start
(``layout.fresh_shared_sign_in_dir``, ``layout.fresh_install_state_dir``) and grants the scratch folders
(``layout.profile_grants``) without following a symbolic link or a junction at the folder itself. Also the
listing of the copies of ``config.yaml`` (``config_keys.config_copies``) beside an entry that cannot be looked at."""
import json
import os
import shutil
import stat
import threading
import time

import pytest

import hermes_yaml
from openshell.launcher import config_keys as K
from openshell.launcher import layout as L
from openshell.launcher import verdicts as V

KEY = "made-up-" + "k" * 24 + "-1"
KINDS = ["symbolic link", "junction"]
REQUEST = {"kind": "network", "t": 1.0, "hosts": [{"host": "example.com", "port": 443}]}


def _link(kind, target, at):
    """Makes *at* a link of *kind* to the folder *target*; the test is skipped where this computer cannot."""
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("only Windows has junctions")
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
        return
    try:
        os.symlink(str(target), str(at), target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("this account cannot make a symbolic link")


def _is_plain(path) -> bool:
    """Whether *path* itself is a folder: no symbolic link, no junction."""
    status = os.lstat(path)
    reparse = getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISDIR(status.st_mode) and not reparse


def _tree(folder) -> dict:
    """Every entry below *folder*: the bytes of a file, None for a folder."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(folder.rglob("*"))}


def _users_folder(tmp_path):
    """A folder of the user's that no sandbox is granted, and what it holds: files, a request file as the hook
    writes one, a temp file ten minutes old, an empty folder and a folder with a file."""
    theirs = tmp_path / "documents"
    (theirs / "letters").mkdir(parents=True)
    (theirs / "empty-folder").mkdir()
    for name in ("taxes.txt", "notes.json", "old.tmp", "letters/first.txt"):
        (theirs / name).write_text("the user's own\n", encoding="utf-8")
    (theirs / "request.json").write_text(json.dumps(REQUEST), encoding="utf-8")
    old = time.time() - 600
    os.utime(theirs / "old.tmp", (old, old))
    return theirs, _tree(theirs)


def _layout(tmp_path) -> L.ProfileLayout:
    home = tmp_path / "root" / "profiles" / "work"
    home.mkdir(parents=True)
    return L.ProfileLayout(name="work", home=home, root=tmp_path / "root")


def _runtime(tmp_path) -> L.Runtime:
    for name in ("code", "env", "base", "store"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return L.Runtime(python=tmp_path / "env" / "python.exe", code_dir=tmp_path / "code", env_dir=tmp_path / "env",
                     base_python=tmp_path / "base", store=tmp_path / "store")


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


# -- the requests folder -------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
def test_a_requests_folder_that_is_a_link_is_not_read(tmp_path, kind):
    """Reading the requests takes (reads and deletes) files. With a link where the requests folder is, those
    would be the files of the folder the link names: nothing is listed, read or removed, and the link stays."""
    theirs, before = _users_folder(tmp_path)
    requests = tmp_path / "box" / "requests"
    requests.parent.mkdir()
    _link(kind, theirs, requests)
    assert V.read_requests(requests) == []
    assert _tree(theirs) == before
    assert os.path.lexists(requests) and not _is_plain(requests)


@pytest.mark.parametrize("there", ["nothing", "a file", "a link to nothing"])
def test_requests_are_read_once_the_folder_is_a_real_one(tmp_path, there):
    requests = tmp_path / "box" / "requests"
    requests.parent.mkdir()
    if there == "a file":
        requests.write_text(json.dumps(REQUEST), encoding="utf-8")
    elif there == "a link to nothing":
        _link("symbolic link", tmp_path / "absent", requests)
    assert V.read_requests(requests) == []
    if there != "nothing":
        os.unlink(requests)
    requests.mkdir()
    (requests / "r1.json").write_text(json.dumps(REQUEST), encoding="utf-8")
    assert [request["id"] for request in V.read_requests(requests)] == ["r1"]
    assert os.listdir(requests) == []


# -- the folders a start empties -----------------------------------------------------------------------

FRESH = {"shared": (L.shared_sign_in_dir, L.fresh_shared_sign_in_dir),
         "install-state": (L.install_state_dir, L.fresh_install_state_dir)}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", sorted(FRESH))
def test_emptying_a_folder_that_is_a_link_leaves_what_the_link_names(tmp_path, kind, name):
    """A start empties the folder. With a link where the folder is, the link is taken off and a real, empty folder
    stands in its place; the folder the link named keeps every file and folder."""
    where, fresh = FRESH[name]
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder = where(layout)
    folder.parent.mkdir(parents=True)
    _link(kind, theirs, folder)
    assert fresh(layout) == folder
    assert _tree(theirs) == before
    assert _is_plain(folder) and os.listdir(folder) == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_link_that_cannot_be_taken_off_stops_the_emptying(tmp_path, monkeypatch, kind):
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder = L.shared_sign_in_dir(layout)
    folder.parent.mkdir(parents=True)
    _link(kind, theirs, folder)

    def held(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    for name in ("unlink", "remove", "rmdir"):
        monkeypatch.setattr(os, name, held)
    with pytest.raises(OSError):
        L.fresh_shared_sign_in_dir(layout)
    monkeypatch.undo()
    assert _tree(theirs) == before and not _is_plain(folder)


def test_every_entry_is_removed_as_what_it_is(tmp_path):
    """A file, a folder with a folder in it, and links to a folder, to a file and to nothing: each is removed
    itself, and what a link names stays whole."""
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    folder = L.fresh_shared_sign_in_dir(layout)
    (folder / "nous_auth.lock").write_text(" ", encoding="utf-8")
    (folder / "deeper" / "still").mkdir(parents=True)
    (folder / "deeper" / "still" / "file").write_text("x", encoding="utf-8")
    made = []
    for name, target, to_folder in (("to-a-folder", theirs, True), ("to-a-file", theirs / "taxes.txt", False),
                                    ("to-nothing", tmp_path / "absent", False)):
        try:
            os.symlink(str(target), str(folder / name), target_is_directory=to_folder)
            made.append(name)
        except (OSError, NotImplementedError, AttributeError):
            pass  # this account cannot make a symbolic link
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(theirs), str(folder / "junction"))
        made.append("junction")
    assert L.fresh_shared_sign_in_dir(layout) == folder and os.listdir(folder) == []
    assert _tree(theirs) == before, made


class _Listed:
    """A listing that was read in full, with what ``os.scandir`` gives: it can be closed."""

    def __init__(self, entries):
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        pass


def _names(path, folder) -> bool:
    """Whether *path*, as ``os.scandir`` was handed it, is *folder*: its name, or a descriptor of it."""
    if isinstance(path, int):
        try:
            return os.path.samestat(os.fstat(path), os.stat(folder))
        except OSError:
            return False
    return os.path.normcase(os.fsdecode(path)) == os.path.normcase(str(folder))


def _after_the_listing(monkeypatch, folder, change):
    """Runs *change* once, after the next listing of *folder* was read and before anything is done with it."""
    real, waiting = os.scandir, [change]

    def scandir(path="."):
        if not waiting or not _names(path, folder):
            return real(path)
        with real(path) as listing:
            entries = list(listing)
        waiting.pop()()
        return _Listed(entries)

    monkeypatch.setattr(os, "scandir", scandir)


@pytest.mark.parametrize("gone", ["a file", "a folder"])
def test_an_entry_that_goes_before_it_is_removed_is_passed_over(tmp_path, monkeypatch, gone):
    layout = _layout(tmp_path)
    folder = L.fresh_shared_sign_in_dir(layout)
    going = folder / "going"
    if gone == "a folder":
        going.mkdir()
        (going / "inner").write_text("x", encoding="utf-8")
    else:
        going.write_text("x", encoding="utf-8")
    (folder / "nous_auth.lock").write_text(" ", encoding="utf-8")
    (folder / "kept" / "deeper").mkdir(parents=True)
    _after_the_listing(monkeypatch, folder, lambda: shutil.rmtree(going) if gone == "a folder" else going.unlink())
    assert L.fresh_shared_sign_in_dir(layout) == folder
    assert os.listdir(folder) == []


def test_a_full_folder_is_emptied_in_step_with_what_it_holds(tmp_path):
    """The sandbox fills its sign-in folder as it likes and a start removes all of it: 3,000 files and a chain of
    40 folders are gone within 5 seconds."""
    layout = _layout(tmp_path)
    folder = L.fresh_shared_sign_in_dir(layout)
    for n in range(3000):
        os.close(os.open(folder / f"f{n:04d}", os.O_CREAT | os.O_WRONLY))
    (folder / "/".join("d" * 40)).mkdir(parents=True)
    assert _within(5, lambda: L.fresh_shared_sign_in_dir(layout)) == folder
    assert os.listdir(folder) == []


# -- the scratch folders a start grants ----------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", ["requests", "tmp", "userprofile"])
def test_a_scratch_folder_that_is_a_link_is_granted_as_a_real_folder(tmp_path, kind, name):
    """A start grants the sandbox read and write on its scratch folders. A link where one of them is, is taken
    off and a real folder made, so the grant never names a folder of the user's."""
    layout = _layout(tmp_path)
    theirs, before = _users_folder(tmp_path)
    box = L.box_dirs(layout)
    box[name].parent.mkdir(parents=True)
    _link(kind, theirs, box[name])
    grants = L.profile_grants(layout, _runtime(tmp_path), [])
    assert set(box.values()) <= set(grants.readwrite)
    assert all(_is_plain(path) for path in box.values()) and os.listdir(box[name]) == []
    assert _tree(theirs) == before


# -- copies of config.yaml beside an entry that cannot be looked at -------------------------------------

@pytest.mark.parametrize("links", [1, 2000])
def test_a_copy_of_the_config_is_found_beside_entries_that_cannot_be_looked_at(tmp_path, links):
    """A link that leads back to itself cannot be looked at. The copy of ``config.yaml`` beside it is still named
    and the key in it is still found; 2,000 such links are passed over within 5 seconds."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(hermes_yaml.safe_dump({"model": {"provider": "custom"}}), encoding="utf-8")
    (home / "config.yaml.bak").write_text(hermes_yaml.safe_dump({"model": {"api_key": KEY}}), encoding="utf-8")
    try:
        for n in range(links):
            os.symlink(f"loop{n:04d}", str(home / f"loop{n:04d}"))
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("this account cannot make a symbolic link")
    assert _within(5, lambda: K.config_copies(home)) == ["config.yaml.bak"]
    found = K.keys_in_copies(home)
    assert [(item["file"], item["paths"]) for item in found] == [("config.yaml.bak", ["model.api_key"])]
