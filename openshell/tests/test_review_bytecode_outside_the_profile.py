"""Bytecode that Python writes beside a program outside the profile (launcher/handback.py).

A Python MCP server that runs in the sandbox from a folder it can write to leaves ``__pycache__`` beside its
modules, although nobody edited a file. The review lists that as bytecode alone, in a granted folder as in the
profile: a revert moves those files to the launcher's held folder, each under a number, and leaves the server
on. With any other change in the folder the row is the server's ordinary one. Everything runs in temp folders;
nothing starts a server or a sandbox.
"""
import builtins
import errno
import json
import os
import shutil
from pathlib import Path

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from test_handback_wiring import _switched_on, cli  # noqa: F401  (fixture: `hermes -p work sandbox ...`)
from test_review_hook_and_job_folders import EVENT, HOOK_ROW, approved, hook_home
from test_review_program_folders import box, link_to, rows, taken, within  # noqa: F401
from test_switch_flow import env  # noqa: F401  (the switch fixture)

ROW = "prog:mcp_servers.weather"
PYC = "__pycache__/weather_helper.cpython-314.pyc"
BYTECODE = b"\x2b\x0e\r\n" + bytes(1303)                         # 1,307 bytes
SERVER = "import weather_helper\nTOOLS = weather_helper.tools()\n"
HELPER = "def tools():\n    return ['forecast']\n"
EDITED = "def tools():\n    return ['forecast', 'made_in_the_sandbox']\n"
DETAIL = "bytecode written in the sandbox"


def weather(home: Path, granted: Path, more: str = "") -> Path:
    """The server ``weather`` in ``mcp-weather`` below the granted folder: its program and the helper the program
    imports. The settings name a Python outside the profile as the command and the program by its path. Gives
    the server's folder."""
    folder = granted / "mcp-weather"
    TH.put(folder / "server.py", SERVER)
    TH.put(folder / "weather_helper.py", HELPER)
    python = (home.parent / "backend" / "python.exe").as_posix()
    TH.put(home / "config.yaml", "mcp_servers:\n  weather:\n"
                                 f"    command: {json.dumps(python)}\n"
                                 f"    args: [{json.dumps((folder / 'server.py').as_posix())}]\n{more}"
                                 "display:\n  skin: light\n")
    return folder


def server(home: Path) -> dict:
    return TH.load(home / "config.yaml")["mcp_servers"]["weather"]


def index(held: Path) -> dict:
    """The rows of a held folder's index, by id."""
    return {row["id"]: row for row in json.loads((held / H.INDEX).read_text(encoding="utf-8"))["rows"]}


# -- the row, and what a revert does ------------------------------------------------------------------

def test_bytecode_written_beside_a_server_in_a_granted_folder_is_a_row_of_its_own_and_a_revert_moves_it_out(box):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    settings = (home / "config.yaml").read_bytes()
    assert rows(home, state) == {}
    TH.put(folder / PYC, BYTECODE)                               # the server ran in the sandbox: nobody edited a file
    found = rows(home, state)
    assert list(found) == [ROW]
    row = found[ROW]
    assert (row["kind"], row["label"], row["name"], row["detail"], row["can_restore"]) == (
        "program_bytecode", "MCP server", "weather", DETAIL, True)

    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and done["skipped"] == [] and "turned_off" not in done
    assert done["results"] == [{"id": ROW, "action": "held", "restored": True}]
    assert sorted(path.name for path in folder.iterdir()) == ["server.py", "weather_helper.py"]  # no __pycache__
    held = TH.held_dirs(state)[0]
    assert [path.name for path in (held / "outside").iterdir()] == ["000001"]
    assert (held / "outside" / "000001").read_bytes() == BYTECODE
    entry = index(held)[ROW]
    assert entry["outside"] == [{"held": "outside/000001", "folder": str(folder), "name": PYC}]
    assert (entry["revert"], entry["action"], entry["detail"]) == ("done", "held", DETAIL)
    assert (home / "config.yaml").read_bytes() == settings        # the server is on: nothing was written
    assert (folder / "weather_helper.py").read_text() == HELPER
    assert H.diff(home, state)["rows"] == []                      # a second look has no row
    assert H.revert(home, state, "all")["reverted"] == []


def test_bytecode_that_was_there_and_whose_bytes_changed_is_the_same_row_and_a_revert_moves_it_out(box):
    home, state, granted = box
    folder = weather(home, granted)
    TH.put(folder / PYC, BYTECODE)                               # written by a run of the user's own
    taken(home, state, writable=[granted])
    planted = BYTECODE[:16] + b"planted" + BYTECODE[23:]         # the same size, and the source is as it was
    TH.put(folder / PYC, planted)
    found = rows(home, state)
    assert list(found) == [ROW] and (found[ROW]["kind"], found[ROW]["detail"]) == ("program_bytecode", DETAIL)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
    assert (TH.held_dirs(state)[0] / "outside" / "000001").read_bytes() == planted
    assert list((folder / "__pycache__").iterdir()) == []         # the record had that folder: it stays, empty
    assert "enabled" not in server(home) and H.diff(home, state)["rows"] == []


def test_a_changed_module_with_bytecode_beside_it_is_the_servers_ordinary_row_and_the_bytecode_stays(box):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    TH.put(folder / "weather_helper.py", EDITED)
    TH.put(folder / PYC, BYTECODE)
    found = rows(home, state)
    assert list(found) == [ROW]
    assert (found[ROW]["kind"], found[ROW]["can_restore"]) == ("program_changed", False)
    assert found[ROW]["detail"] == f"files it runs changed: {PYC}, weather_helper.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == []
    assert done["turned_off"] == [{"id": ROW, "label": "MCP server", "name": "weather", "folder": str(folder)}]
    assert server(home)["enabled"] is False
    assert (folder / PYC).read_bytes() == BYTECODE and (folder / "weather_helper.py").read_text() == EDITED
    assert not (TH.held_dirs(state)[0] / "outside").exists()      # no file of the folder was moved


def test_bytecode_in_the_profile_and_in_a_granted_folder_is_one_row_and_a_revert_moves_both_out(box):
    home, state, granted = box
    lib = home / "pylib"
    TH.put(lib / "shared.py", "X = 1\n")
    folder = weather(home, granted, f"    env:\n      PYTHONPATH: '{lib.as_posix()}'\n")
    taken(home, state, writable=[granted])
    TH.put(lib / "__pycache__" / "shared.cpython-314.pyc", b"bytecode of the shared module")
    TH.put(folder / PYC, BYTECODE)
    found = rows(home, state)
    assert list(found) == [ROW] and (found[ROW]["kind"], found[ROW]["detail"]) == ("program_bytecode", DETAIL)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
    held = TH.held_dirs(state)[0]
    in_profile = held / "files" / "pylib" / "__pycache__" / "shared.cpython-314.pyc"
    assert in_profile.read_bytes() == b"bytecode of the shared module"
    assert (held / "outside" / "000001").read_bytes() == BYTECODE
    entry = index(held)[ROW]
    assert entry["held"] == "files/pylib/__pycache__"
    assert entry["outside"] == [{"held": "outside/000001", "folder": str(folder), "name": PYC}]
    assert not (lib / "__pycache__").exists() and not (folder / "__pycache__").exists()
    assert "enabled" not in server(home) and H.diff(home, state)["rows"] == []


def test_keep_moves_nothing_and_the_row_is_listed_as_kept(box):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    TH.put(folder / PYC, BYTECODE)
    before = TH.tree_bytes(granted)
    assert H.keep(home, state, "all") == {"open": True, "kept": [ROW], "skipped": []}
    view = H.diff(home, state)
    assert TH.by_id(view)[ROW]["answer"] == "keep" and view["unanswered"] == 0
    assert H.revert(home, state, "unanswered")["reverted"] == []
    assert TH.tree_bytes(granted) == before and TH.held_dirs(state) == [] and "enabled" not in server(home)
    H.remember_kept(home, state, [ROW])
    assert [(item["id"], item["label"], item["name"], item["detail"]) for item in H.kept(home, state)] == [
        (ROW, "MCP server", "weather", DETAIL)]


def test_bytecode_beside_a_hooks_program_in_a_granted_folder_is_moved_out_and_the_hook_stays_approved(box):
    home, state, granted = box
    command, helper = hook_home(home, granted)
    taken(home, state, writable=[granted])
    approvals, settings = (home / H.ALLOWLIST).read_bytes(), (home / "config.yaml").read_bytes()
    compiled = granted / "__pycache__" / "guard_rules.cpython-314.pyc"
    TH.put(compiled, BYTECODE)
    found = rows(home, state)
    assert list(found) == [HOOK_ROW]
    row = found[HOOK_ROW]
    assert (row["kind"], row["label"], row["detail"], row["can_restore"]) == (
        "program_bytecode", "Shell hook", DETAIL, True)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [HOOK_ROW] and done["left"] == [] and "turned_off" not in done
    held = TH.held_dirs(state)[0]
    assert not compiled.parent.exists() and (held / "outside" / "000001").read_bytes() == BYTECODE
    assert index(held)[HOOK_ROW]["outside"] == [
        {"held": "outside/000001", "folder": str(granted), "name": "__pycache__/guard_rules.cpython-314.pyc"}]
    assert (home / H.ALLOWLIST).read_bytes() == approvals and (home / "config.yaml").read_bytes() == settings
    assert (EVENT, command) in approved(home / H.ALLOWLIST) and helper.is_file()
    assert H.diff(home, state)["rows"] == []


def test_sandbox_off_lists_the_bytecode_and_a_revert_says_the_count_and_names_no_server(env, cli, capsys,  # noqa: F811
                                                                                        tmp_path):
    lay = _switched_on(env)
    env["markers"].marked.add("work")
    granted = tmp_path / "user" / "projects"
    folder = granted / "mcp-weather"
    TH.put(folder / "server.py", SERVER)
    TH.put(folder / "weather_helper.py", HELPER)
    TH.edit_config(lay.home, lambda doc: doc["mcp_servers"].update(
        weather={"command": "python", "args": [(folder / "server.py").as_posix()]}))
    assert H.take_baseline(lay.home, lay.state_dir, replace=True, writable=[granted])["taken"] is True
    TH.put(folder / PYC, BYTECODE)
    assert cli("off") == 3
    assert capsys.readouterr().out == ("Changed in the sandbox (profile work)\n"
                                       f"  1  MCP server  weather  {DETAIL}\n")
    assert cli("off", "--revert") == 0
    err = capsys.readouterr().err
    assert "Reverted 1 change." in err and "Turned off" not in err
    assert not (folder / "__pycache__").exists()
    assert "enabled" not in TH.load(lay.home / "config.yaml")["mcp_servers"]["weather"]
    assert "work" not in env["markers"].marked


# -- a link, another volume, a file that cannot be moved ----------------------------------------------

@pytest.mark.parametrize("when", ["at the look", "after the look"])
def test_bytecode_behind_a_link_is_never_moved_read_or_removed(box, tmp_path, monkeypatch, when):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    elsewhere = tmp_path / "elsewhere"                           # outside the profile and every granted folder
    TH.put(elsewhere / "weather_helper.cpython-314.pyc", b"a file of the user's own")
    try:
        link_to(elsewhere, tmp_path / "a-link")
    except OSError as exc:
        pytest.skip(f"cannot create a link here: {exc}")
    cache = folder / "__pycache__"
    behind = [os.path.normcase(str(elsewhere)), os.path.normcase(str(cache))]
    touched, armed = [], []

    def swap() -> None:
        """``__pycache__`` becomes a link to the folder elsewhere; from here on every call behind it is noted."""
        if cache.exists():
            shutil.move(str(cache), str(tmp_path / "moved-away"))
        link_to(elsewhere, cache)
        armed.append(True)

    def noted(real):
        def call(*args, **kw):
            path = args[0] if args else kw.get("path", kw.get("file"))
            text = os.path.normcase(os.fspath(path)) if isinstance(path, (str, os.PathLike)) else ""
            if armed and isinstance(text, str) and any(text == root or text.startswith(root + os.sep)
                                                       for root in behind):
                touched.append(text)
            return real(*args, **kw)
        return call

    if when == "at the look":
        swap()
    else:
        TH.put(folder / PYC, BYTECODE)
        begin = H._Revert._begin
        monkeypatch.setattr(H._Revert, "_begin", lambda self, listed: (swap(), begin(self, listed))[1])
    for owner, name in ((os, "stat"), (os, "scandir"), (os, "open"), (builtins, "open"), (os, "rename"),
                        (os, "replace"), (os, "unlink"), (os, "remove"), (os, "rmdir")):
        monkeypatch.setattr(owner, name, noted(getattr(owner, name)))
    found = rows(home, state)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert touched == []
    assert os.path.lexists(cache) and not os.path.isdir(tmp_path / "elsewhere" / "__pycache__")
    assert TH.tree_bytes(elsewhere) == {"weather_helper.cpython-314.pyc": b"a file of the user's own"}
    if when == "at the look":
        # A link in the place of the folder is a difference like every other: the server's ordinary row.
        assert (found[ROW]["kind"], found[ROW]["detail"]) == ("program_changed", "files it runs changed: __pycache__")
        assert done["reverted"] == [ROW] and server(home)["enabled"] is False
    else:
        # The folder became a link between the look and the move: the row is left, and the server stays on.
        assert (found[ROW]["kind"], found[ROW]["detail"]) == ("program_bytecode", DETAIL)
        assert done["reverted"] == [] and done["left"] == [ROW] and "turned_off" not in done
        assert done["skipped"] == [{"id": ROW, "reason": "a link is in the way"}]
        assert "enabled" not in server(home) and TH.held_dirs(state) == []


def test_bytecode_is_moved_out_when_the_held_folder_is_on_another_volume(box, monkeypatch):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    TH.put(folder / PYC, BYTECODE)
    replace, inside = H._replace, os.path.normcase(str(granted)) + os.sep

    def across_volumes(src, dst):
        if os.path.normcase(os.fspath(src)).startswith(inside):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return replace(src, dst)

    monkeypatch.setattr(H, "_replace", across_volumes)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
    held = TH.held_dirs(state)[0]
    assert [path.name for path in (held / "outside").iterdir()] == ["000001"]   # and no temp file beside it
    assert (held / "outside" / "000001").read_bytes() == BYTECODE
    assert not (folder / "__pycache__").exists() and H.diff(home, state)["rows"] == []


def two_files(home: Path, state: Path, granted: Path) -> tuple:
    """The server with a package below it, and bytecode written for the helper and for the package."""
    folder = weather(home, granted)
    TH.put(folder / "pkg" / "__init__.py", "")
    taken(home, state, writable=[granted])
    first, second = folder / PYC, folder / "pkg" / "__pycache__" / "__init__.cpython-314.pyc"
    TH.put(first, BYTECODE)
    TH.put(second, b"bytecode of the package")
    return folder, first, second


def test_a_bytecode_file_that_cannot_be_moved_leaves_the_row_and_the_index_names_what_left(box, monkeypatch):
    home, state, granted = box
    folder, first, second = two_files(home, state, granted)
    replace, in_use = H._replace, os.path.normcase(str(second))

    def held_open(src, dst):
        if os.path.normcase(os.fspath(src)) == in_use:
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return replace(src, dst)

    monkeypatch.setattr(H, "_replace", held_open)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [ROW] and "turned_off" not in done
    assert done["skipped"] == [{"id": ROW, "reason": "could not be changed (PermissionError)"}]
    assert not first.exists() and second.read_bytes() == b"bytecode of the package"
    held = TH.held_dirs(state)[0]
    assert (held / "outside" / "000001").read_bytes() == BYTECODE
    entry = index(held)[ROW]                                      # what left is named, and the row is not done
    assert entry["revert"] == "pending"
    assert entry["outside"] == [{"held": "outside/000001", "folder": str(folder), "name": PYC}]
    assert "enabled" not in server(home)
    monkeypatch.setattr(H, "_replace", replace)
    assert list(rows(home, state)) == [ROW]                       # the row is there at the next look
    again = H.revert(home, state, "all")
    assert again["reverted"] == [ROW] and again["left"] == [] and not second.parent.exists()
    assert H.diff(home, state)["rows"] == []


def test_a_bytecode_file_that_is_gone_before_its_move_is_passed_over(box, monkeypatch):
    home, state, granted = box
    folder, first, second = two_files(home, state, granted)
    begin = H._Revert._begin
    monkeypatch.setattr(H._Revert, "_begin", lambda self, listed: (first.unlink(), begin(self, listed))[1])
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and done["skipped"] == []
    held = TH.held_dirs(state)[0]
    assert index(held)[ROW]["outside"] == [
        {"held": "outside/000001", "folder": str(folder), "name": "pkg/__pycache__/__init__.cpython-314.pyc"}]
    assert not (folder / "__pycache__").exists() and not second.parent.exists() and (folder / "pkg").is_dir()
    assert H.diff(home, state)["rows"] == []


def test_a_revert_looks_at_a_bounded_number_of_path_parts_and_the_next_revert_goes_on(box, monkeypatch):
    home, state, granted = box
    folder = weather(home, granted)
    taken(home, state, writable=[granted])
    names = [f"__pycache__/m{n}.cpython-314.pyc" for n in range(3)]
    for name in names:
        TH.put(folder / name, BYTECODE)
    monkeypatch.setattr(H, "PROGRAM_MOVE_LOOKS", 7)              # each file is three parts below the granted folder
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [ROW] and "turned_off" not in done
    assert done["skipped"] == [{"id": ROW, "reason": "too many files to move"}]
    entry = index(TH.held_dirs(state)[0])[ROW]                    # what left is named, and the row is not done
    assert entry["revert"] == "pending" and [item["name"] for item in entry["outside"]] == names[:2]
    assert [path.name for path in (folder / "__pycache__").iterdir()] == ["m2.cpython-314.pyc"]
    assert "enabled" not in server(home)
    again = H.revert(home, state, "all")
    assert again["reverted"] == [ROW] and again["left"] == [] and not (folder / "__pycache__").exists()
    assert H.diff(home, state)["rows"] == []


# -- cost ---------------------------------------------------------------------------------------------

def test_2000_bytecode_files_of_one_server_are_moved_out_and_the_seconds_are_printed(box, capsys):
    home, state, granted = box
    folder = weather(home, granted)
    packages = [folder / "site-packages" / f"pkg{n:03d}" for n in range(100)]
    for package in packages:
        package.mkdir(parents=True)
        for m in range(20):
            (package / f"m{m:02d}.py").write_bytes(b"X = 1\n")
    taken(home, state, writable=[granted])

    def session(count: int) -> tuple:
        """The server ran: bytecode for every module of *count* packages. Then the look and the revert."""
        for package in packages[:count]:
            (package / "__pycache__").mkdir()
            for m in range(20):
                (package / "__pycache__" / f"m{m:02d}.cpython-314.pyc").write_bytes(BYTECODE)
        found, look = within(60, lambda: rows(home, state))
        assert list(found) == [ROW] and found[ROW]["detail"] == DETAIL
        done, move = within(60, lambda: H.revert(home, state, "all"))
        assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
        assert not [package for package in packages if (package / "__pycache__").exists()]
        assert len(list((Path(done["held"]) / "outside").iterdir())) == count * 20
        assert len(index(Path(done["held"]))[ROW]["outside"]) == count * 20
        assert H.diff(home, state)["rows"] == []
        return look, move

    small, large = session(25), session(100)
    with capsys.disabled():
        print(f"\nBYTECODE-MOVE|500 bytecode files of one server in a granted folder: look {small[0]:.2f} s, revert "
              f"{small[1]:.2f} s; 2000 files: look {large[0]:.2f} s, revert {large[1]:.2f} s", end="")
