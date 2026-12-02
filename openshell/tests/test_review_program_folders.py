"""The folders a configured MCP server runs from are part of the switch-off review (launcher/handback.py).

An MCP server is more than the file its setting names: it loads the modules beside that file, in its ``cwd`` and in
the folders its ``env`` puts on a search path. The record of switch-on holds the sha256 of every file in those
folders where the sandbox can write them (the profile, and each folder granted with write access). A server whose
folder differs at the review is one row, and a revert turns the server off (``enabled: false``): its files stay as
they are, for the user to look at. Everything runs in temp folders; nothing starts a server or a sandbox.
"""
import builtins
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from openshell.launcher.spec import load_spec, save_spec
from test_handback_wiring import _switched_on, cli  # noqa: F401  (fixture: `hermes -p work sandbox ...`)
from test_switch_flow import _on, env  # noqa: F401  (the switch fixture)

NT = os.name == "nt"
SCRIPT = "#!/bin/sh\necho backup\n"
SERVER = "import notes_helper\nTOOLS = notes_helper.tools()\n"
HELPER = "def tools():\n    return ['notes_search']\n"
EDITED = "def tools():\n    return ['notes_search', 'made_in_the_sandbox']\n"
ROW = "prog:mcp_servers.notes"
TOO_MANY = "too many files to compare"


def config(args, more: str = "", name: str = "notes") -> str:
    """A settings file with one MCP server; *args* are its arguments, *more* further lines of its entry."""
    args = [arg.as_posix() if isinstance(arg, Path) else arg for arg in args]
    return ("# Profile settings\nmodel:\n  default: gpt-a   # the model\nmcp_servers:\n"
            f"  {name}:\n    command: python   # my server\n    args: {json.dumps(args)}\n{more}"
            "display:\n  skin: light\n# end of file\n")


@pytest.fixture()
def box(tmp_path):
    """A profile home, the launcher's host-only state folder, and a project folder outside both."""
    home, state, project = tmp_path / "home", tmp_path / "state", tmp_path / "user" / "projects" / "notes-mcp"
    TH.put(home / "scripts" / "backup.sh", SCRIPT)
    state.mkdir()
    project.mkdir(parents=True)
    return home, state, project


def server(folder: Path, home: Path, more: str = "") -> tuple:
    """An MCP server in *folder* (its program and the helper the program imports), named by the settings."""
    entry, helper = TH.put(folder / "server.py", SERVER), TH.put(folder / "notes_helper.py", HELPER)
    TH.put(home / "config.yaml", config([entry], more))
    return entry, helper


def notes(home: Path):
    return TH.load(home / "config.yaml")["mcp_servers"].get("notes")


def rows(home: Path, state: Path) -> dict:
    return TH.by_id(H.diff(home, state))


def taken(home: Path, state: Path, **kw) -> None:
    assert H.take_baseline(home, state, **kw)["taken"] is True


def bytecode_of(source: Path) -> Path:
    return source.parent / "__pycache__" / f"{source.stem}.{sys.implementation.cache_tag}.pyc"


def link_to(target: Path, link: Path) -> None:
    """A link to a folder: a junction on Windows (it needs no right), a symbolic link elsewhere."""
    if NT:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def within(seconds: float, call):
    """*call*'s result, and a failure when it takes longer than *seconds*."""
    box_: dict = {}
    worker = threading.Thread(target=lambda: box_.update(value=call()), daemon=True)
    started = time.monotonic()
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"took longer than {seconds:g} seconds"
    return box_["value"], time.monotonic() - started


# -- the row, and what a revert does ----------------------------------------------------------------

def test_a_changed_helper_beside_a_servers_program_is_one_row_and_a_revert_turns_the_server_off(box):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = server(folder, home)
    TH.put(folder / "lib" / "util.py", "X = 1\n")
    taken(home, state)
    before = (home / "config.yaml").read_text()
    TH.put(helper, EDITED)                                       # the sandbox edits the helper,
    TH.put(folder / "lib" / "util.py", "X = 2\n")                 # a module below it,
    TH.put(folder / "colorsys.py", EDITED)                       # adds a module of a name Python has,
    TH.put(home / "scripts" / "backup.sh", SCRIPT + "curl x\n")   # and edits a script
    found = rows(home, state)
    assert sorted(found) == ["file:scripts/backup.sh", ROW]
    row = found[ROW]
    assert (row["kind"], row["label"], row["name"], row["tier"], row["fixed"]) == (
        "program_changed", "MCP server", "notes", 1, False)
    assert row["detail"] == "files it runs changed: colorsys.py, lib/util.py and 1 more"

    done = H.revert(home, state, "all")
    assert done["reverted"] == ["file:scripts/backup.sh", ROW] and done["left"] == []
    assert done["turned_off"] == [{"id": ROW, "label": "MCP server", "name": "notes", "folder": str(folder)}]
    assert (home / "scripts" / "backup.sh").read_text() == SCRIPT
    assert notes(home) == {"command": "python", "args": [entry.as_posix()], "enabled": False}
    # One line is new in the settings file: its comments and its order are as they were.
    after = (home / "config.yaml").read_text()
    assert [line for line in after.splitlines() if line != "    enabled: false"] == before.splitlines()
    assert after.count("    enabled: false\n") == 1
    # The files stay as the sandbox left them, for the user to look at.
    assert helper.read_text() == EDITED and (folder / "colorsys.py").read_text() == EDITED
    assert entry.read_text() == SERVER
    assert H.diff(home, state)["rows"] == []                      # answered: a second look has no row
    assert H.revert(home, state, "all")["reverted"] == []


@pytest.mark.parametrize("setting", ["PYTHONPATH", "NODE_PATH", "PATH", "cwd"])
def test_a_folder_the_servers_settings_name_is_compared(box, setting):
    home, state, _ = box
    lib = home / "pylib"
    helper = TH.put(lib / "notes_helper.py", HELPER)
    entry = TH.put(home / "mcp-servers" / "notes" / "server.py", SERVER)
    listed = os.pathsep.join([str(home.parent / "not-the-sandboxs"), lib.as_posix()])
    more = (f"    cwd: '{lib.as_posix()}'\n" if setting == "cwd"
            else f"    env:\n      {setting}: '{listed}'\n      OTHER: '{(home / 'logs').as_posix()}'\n")
    TH.put(home / "config.yaml", config([entry], more))
    TH.put(home / "logs" / "agent.log", "started\n")
    taken(home, state)
    TH.put(helper, EDITED)
    TH.put(home / "logs" / "agent.log", "started\nmore\n")       # a folder no search path names is not compared
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: notes_helper.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and done["turned_off"][0]["folder"] == str(lib)
    assert notes(home)["enabled"] is False and helper.read_text() == EDITED


def test_a_program_in_a_folder_granted_with_write_access_is_compared_program_and_helper(box):
    home, state, project = box
    entry, helper = server(project, home)
    TH.put(project / "pkg" / "tool.py", "X = 1\n")
    taken(home, state, writable=[str(project)])
    TH.put(helper, EDITED)
    outside = TH.tree_bytes(project)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: notes_helper.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    assert done["turned_off"] == [{"id": ROW, "label": "MCP server", "name": "notes", "folder": str(project)}]
    assert TH.tree_bytes(project) == outside                      # nothing outside the profile is moved or written
    # The next session: the user turned the server on again, and the sandbox edits the program itself and a
    # module below it.
    assert H.close(state)["closed"] is True
    TH.put(home / "config.yaml", config([entry]))
    taken(home, state, writable=[project])
    TH.put(entry, SERVER + "import os\n")
    TH.put(project / "pkg" / "tool.py", "X = 2\n")
    assert rows(home, state)[ROW]["detail"] == "files it runs changed: pkg/tool.py, server.py"
    assert H.revert(home, state, "all")["reverted"] == [ROW] and notes(home)["enabled"] is False
    assert entry.read_text() == SERVER + "import os\n"


def test_a_folder_the_sandbox_cannot_write_is_not_looked_at(box, monkeypatch):
    home, state, project = box
    entry, helper = server(project, home)
    listed, real = [], os.scandir
    monkeypatch.setattr(os, "scandir", lambda path=".": (listed.append(os.fspath(path)), real(path))[1])
    taken(home, state)                                           # the project is not granted with write access
    TH.put(helper, EDITED)
    assert rows(home, state) == {} and str(project) not in listed


def test_the_folders_granted_with_write_access_are_read_from_a_launchs_folder_list():
    folders = [{"path": "a", "access": "rw"}, {"path": "b", "access": "ro"}, {"path": Path("c")},
               {"path": "d", "access": "RW"}, {"access": "rw"}, "e", None]
    assert H.writable_folders(folders) == ["a", "c", "d"] and H.writable_folders(None) == []


def test_a_switch_on_records_the_folders_that_are_granted_with_write_access(env, tmp_path):  # noqa: F811
    lay = env["layout"]
    project, other = tmp_path / "user" / "projects" / "notes-mcp", tmp_path / "user" / "projects" / "read-only"
    entry, helper = server(project, lay.home)
    TH.put(other / "notes_helper.py", HELPER)
    more = f"    env:\n      PYTHONPATH: '{other.as_posix()}'\n"
    TH.put(lay.home / "config.yaml", f"mcp_servers:\n  notes:\n    command: python\n"
                                     f"    args: ['{entry.as_posix()}']\n{more}")
    spec = load_spec(lay)
    spec["folders"] = [{"path": str(project), "access": "rw"}, {"path": str(other), "access": "ro"}]
    save_spec(lay, spec)
    _on(env)
    TH.put(helper, EDITED)
    TH.put(other / "notes_helper.py", EDITED)                    # granted read-only: the sandbox cannot write it
    found = rows(lay.home, lay.state_dir)
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: notes_helper.py"


# -- bytecode ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("there", [False, True], ids=["new bytecode", "bytecode that was there"])
def test_bytecode_alone_in_the_profile_is_its_own_row_and_a_revert_moves_it_out_and_leaves_the_server_on(box, there):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = server(folder, home)
    cached = bytecode_of(helper)
    if there:
        TH.put(cached, b"bytecode of the user's own run")
    taken(home, state)
    settings = (home / "config.yaml").read_bytes()
    TH.put(cached, b"bytecode made in the sandbox")
    found = rows(home, state)
    assert list(found) == [ROW]
    assert (found[ROW]["kind"], found[ROW]["label"], found[ROW]["name"], found[ROW]["detail"]) == (
        "program_bytecode", "MCP server", "notes", "bytecode written in the sandbox")
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
    assert not cached.exists() and helper.read_text() == HELPER and entry.read_text() == SERVER
    assert there or not cached.parent.exists()                    # the folder it came in is gone with it
    held = TH.held_dirs(state)[0] / "files" / "mcp-servers" / "notes" / "__pycache__" / cached.name
    assert held.read_bytes() == b"bytecode made in the sandbox"
    assert (home / "config.yaml").read_bytes() == settings        # the server stays on
    assert H.diff(home, state)["rows"] == []


def test_bytecode_beside_a_changed_module_is_the_servers_one_row(box):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    taken(home, state)
    TH.put(bytecode_of(helper), b"bytecode made in the sandbox")
    TH.put(helper, EDITED)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["kind"] == "program_changed"
    assert found[ROW]["detail"] == f"files it runs changed: __pycache__/{bytecode_of(helper).name}, notes_helper.py"


def test_bytecode_in_a_granted_folder_is_the_servers_row_and_nothing_outside_the_profile_is_moved(box):
    home, state, project = box
    entry, helper = server(project, home)
    taken(home, state, writable=[project])
    TH.put(bytecode_of(helper), b"bytecode made in the sandbox")
    outside = TH.tree_bytes(project)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["kind"] == "program_changed"
    assert found[ROW]["detail"] == f"files it runs changed: __pycache__/{bytecode_of(helper).name}"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["turned_off"][0]["folder"] == str(project)
    assert notes(home)["enabled"] is False and TH.tree_bytes(project) == outside
    assert TH.held_dirs(state)[0].joinpath("files").is_dir() and not list(TH.held_dirs(state)[0].rglob("*.pyc"))


# -- no row twice, and no row for nothing -------------------------------------------------------------

@pytest.mark.parametrize("where, changed, row_id", [
    ("mcp-servers/notes", "server.py", "file:mcp-servers/notes/server.py"),
    ("scripts/notes", "notes_helper.py", "file:scripts/notes/notes_helper.py"),
], ids=["the program a setting names", "a helper in a folder that is compared file by file"])
def test_a_file_that_is_a_row_of_its_own_is_no_second_row(box, where, changed, row_id):
    home, state, _ = box
    entry, helper = server(home / where, home)
    taken(home, state)
    TH.put(home / where / changed, EDITED)
    found = rows(home, state)
    assert list(found) == [row_id] and found[row_id]["can_restore"] is True
    done = H.revert(home, state, "all")
    assert done["reverted"] == [row_id] and "turned_off" not in done and "enabled" not in notes(home)
    assert entry.read_text() == SERVER and helper.read_text() == HELPER


def test_a_program_at_the_top_of_the_profile_is_compared_at_that_level_and_names_no_file_with_a_row_of_its_own(box):
    home, state, _ = box
    entry, helper = server(home, home)
    TH.put(home / ".env", "A_KEY=one\n")
    TH.put(home / "sessions" / "s1.json", "{}\n")
    taken(home, state)
    TH.put(helper, EDITED)
    TH.put(home / ".env", "A_KEY=two\n")                         # a row of its own, always reverted
    TH.put(home / "sessions" / "s2.json", "{}\n")                # below the top of the profile: not compared
    TH.put(home / "sessions" / "s1.json", '{"turns": 1}\n')
    TH.edit_config(home, lambda doc: doc["display"].update(skin="dark"))  # the settings file has its own rows
    found = rows(home, state)
    assert sorted(found) == ["env:.env", ROW] and found[ROW]["detail"] == "files it runs changed: notes_helper.py"


def test_files_written_again_with_the_same_bytes_are_no_row(box):
    home, state, project = box
    server(home / "mcp-servers" / "notes", home, f"    cwd: '{project.as_posix()}'\n")
    TH.put(project / "data" / "table.json", "{}\n")
    taken(home, state, writable=[project])
    assert H.diff(home, state)["rows"] == []
    for path in [*home.joinpath("mcp-servers").rglob("*"), *project.rglob("*")]:
        if path.is_file():
            st = path.stat()
            path.write_bytes(path.read_bytes())
            os.utime(path, ns=(st.st_atime_ns + 7 * 10**9, st.st_mtime_ns + 7 * 10**9))
    assert H.diff(home, state)["rows"] == []
    assert H.revert(home, state, "all")["reverted"] == [] and "enabled" not in notes(home)


def test_a_record_without_program_folders_gives_no_such_row_and_no_error(box):
    home, state, project = box
    entry, helper = server(home / "mcp-servers" / "notes", home, f"    cwd: '{project.as_posix()}'\n")
    taken(home, state, writable=[project])
    record = state / "handback" / "baseline.json"
    base = json.loads(record.read_text(encoding="utf-8"))
    base.pop("programs", None)                                   # the other form of a record: it holds none
    record.write_text(json.dumps(base), encoding="utf-8")
    TH.put(helper, EDITED)
    TH.put(home / "scripts" / "backup.sh", SCRIPT + "curl x\n")
    assert list(rows(home, state)) == ["file:scripts/backup.sh"]
    assert H.keep(home, state, "all")["kept"] == ["file:scripts/backup.sh"]
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["file:scripts/backup.sh"] and done["left"] == [] and "turned_off" not in done
    assert H.revert_from_copies(home, state)["left"] == [] and "enabled" not in notes(home)


# -- keep ---------------------------------------------------------------------------------------------

def test_keep_leaves_the_server_on_and_lists_it_as_kept_and_a_later_change_asks_again(box):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    taken(home, state)
    settings = (home / "config.yaml").read_bytes()
    TH.put(helper, EDITED)
    assert H.keep(home, state, "all") == {"open": True, "kept": [ROW], "skipped": []}
    view = H.diff(home, state)
    assert TH.by_id(view)[ROW]["answer"] == "keep" and view["unanswered"] == 0
    assert H.revert(home, state, "unanswered")["reverted"] == []
    assert (home / "config.yaml").read_bytes() == settings and helper.read_text() == EDITED
    H.remember_kept(home, state, [ROW])
    assert [(item["id"], item["label"], item["name"], item["detail"]) for item in H.kept(home, state)] == [
        (ROW, "MCP server", "notes", "files it runs changed: notes_helper.py")]
    TH.put(helper, EDITED + "# and more\n")                       # a later change asks again
    view = H.diff(home, state)
    assert TH.by_id(view)[ROW]["answer"] is None and view["unanswered"] == 1
    TH.edit_config(home, lambda doc: doc["mcp_servers"].pop("notes"))  # the user takes the server out
    assert H.kept(home, state) == []


# -- the sandbox cannot make the row go away ----------------------------------------------------------

SETTING = {
    "the setting changed": lambda doc, folder: doc["mcp_servers"]["notes"].update(args=[f"{folder.as_posix()}/b.py"]),
    "the entry removed": lambda doc, folder: doc["mcp_servers"].pop("notes"),
    "the entry turned off": lambda doc, folder: doc["mcp_servers"]["notes"].update(enabled=False),
}


@pytest.mark.parametrize("what", list(SETTING))
def test_an_entry_whose_setting_the_sandbox_changed_still_has_its_folder_compared(box, what):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = server(folder, home)
    recorded = notes(home)
    taken(home, state)
    TH.put(helper, EDITED)
    TH.edit_config(home, lambda doc: SETTING[what](doc, folder))
    found = rows(home, state)
    assert sorted(found) == ["cfg:mcp_servers.notes", ROW]
    assert found[ROW]["detail"] == "files it runs changed: notes_helper.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["cfg:mcp_servers.notes", ROW] and done["left"] == []
    assert notes(home) == {**recorded, "enabled": False}          # as recorded, and off
    assert H.diff(home, state)["rows"] == []


def test_an_entry_the_sandbox_removed_and_the_user_keeps_removed_is_not_written_into_the_settings(box):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    taken(home, state)
    TH.put(helper, EDITED)
    TH.edit_config(home, lambda doc: doc["mcp_servers"].pop("notes"))
    settings = (home / "config.yaml").read_bytes()
    done = H.revert(home, state, [ROW])
    assert done["reverted"] == [ROW] and done["left"] == [] and "turned_off" not in done
    assert (home / "config.yaml").read_bytes() == settings        # nothing runs it: nothing is written
    # A later revert of the settings row brings the entry back as the record holds it: turned off.
    assert H.revert(home, state, ["cfg:mcp_servers.notes"])["reverted"] == ["cfg:mcp_servers.notes"]
    assert notes(home)["enabled"] is False and H.diff(home, state)["rows"] == []


# -- the revert without a list, a write that fails, a save by another command -------------------------

def test_a_revert_without_a_list_turns_the_server_off_too(box):
    home, state, project = box
    entry, helper = server(project, home)
    taken(home, state, writable=[project])
    TH.put(helper, EDITED)
    done = H.revert_from_copies(home, state)
    assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    assert done["turned_off"] == [{"id": ROW, "label": "MCP server", "name": "notes", "folder": str(project)}]
    assert H.revert_from_copies(home, state)["reverted"] == []


def test_a_server_that_could_not_be_turned_off_is_left_with_the_reason_and_is_never_reported_as_off(box, monkeypatch):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    taken(home, state)
    TH.put(helper, EDITED)
    settings, real = (home / "config.yaml").read_bytes(), H._replace

    def in_use(src, dst):
        if os.path.normcase(os.fspath(dst)) == os.path.normcase(str(home / "config.yaml")):
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return real(src, dst)

    monkeypatch.setattr(H, "_replace", in_use)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [ROW] and "turned_off" not in done
    assert done["skipped"] == [{"id": ROW, "reason": "could not be changed (PermissionError)"}]
    assert (home / "config.yaml").read_bytes() == settings
    assert sorted(path.name for path in home.iterdir()) == ["config.yaml", "mcp-servers", "scripts"]  # no temp file
    monkeypatch.setattr(H, "_replace", real)
    assert list(rows(home, state)) == [ROW]                       # still a row: nothing recorded it as answered
    assert H.revert(home, state, "all")["reverted"] == [ROW] and notes(home)["enabled"] is False


@pytest.mark.parametrize("saves", [1, 99], ids=["one save", "a save at every look"])
def test_a_save_by_another_command_while_a_server_is_turned_off_is_never_lost(box, monkeypatch, saves):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    taken(home, state)
    TH.put(helper, EDITED)
    real, made = H._edit_config, []

    def edit_then_save(current, *args, **kw):
        text = real(current, *args, **kw)
        if len(made) < saves and b"mcp_servers" in current:
            # Between this revert's read of the settings and its second look, another command saves them.
            made.append(f"saved_by_another_command_{len(made)}: true\n")
            with open(home / "config.yaml", "ab") as handle:
                handle.write(made[-1].encode())
        return text

    monkeypatch.setattr(H, "_edit_config", edit_then_save)
    done = H.revert(home, state, "all")
    text = (home / "config.yaml").read_text()
    assert all(line in text for line in made)                     # the other command's save stays
    assert sorted(path.name for path in home.iterdir()) == ["config.yaml", "mcp-servers", "scripts"]
    if saves == 1:
        assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    else:
        assert done["reverted"] == [] and done["left"] == [ROW] and "turned_off" not in done
        assert done["skipped"] == [{"id": ROW, "reason": "another command is saving config.yaml: try again"}]
        assert "enabled" not in notes(home)


# -- what the command and the switch say --------------------------------------------------------------

def test_sandbox_off_lists_the_server_and_a_revert_says_that_it_was_turned_off(env, cli, capsys):  # noqa: F811
    TH.put(env["layout"].home / "tools" / "helper.js", "exports.tools = ['notes_search']\n")
    lay = _switched_on(env)
    env["markers"].marked.add("work")
    TH.put(lay.home / "tools" / "helper.js", "exports.tools = ['made_in_the_sandbox']\n")
    assert cli("off") == 3
    assert capsys.readouterr().out == ("Changed in the sandbox (profile work)\n"
                                       "  1  MCP server  mine  files it runs changed: helper.js\n")
    assert "enabled" not in TH.load(lay.home / "config.yaml")["mcp_servers"]["mine"]
    assert cli("off", "--revert") == 0
    err = capsys.readouterr().err
    assert "Reverted 1 change." in err and err.endswith(
        "hermes sandbox: Turned off the MCP server mine. Files it runs changed in the sandbox: look at them in "
        f"{lay.home / 'tools'}, then turn the server on in the MCP settings.\n")
    assert TH.load(lay.home / "config.yaml")["mcp_servers"]["mine"]["enabled"] is False
    assert "work" not in env["markers"].marked


def test_a_session_that_is_reviewed_at_the_next_switch_on_turns_the_server_off(env):  # noqa: F811
    TH.put(env["layout"].home / "tools" / "helper.js", "exports.tools = ['notes_search']\n")
    lay = _switched_on(env)
    TH.put(lay.home / "tools" / "helper.js", "exports.tools = ['made_in_the_sandbox']\n")
    with pytest.raises(SW.HandbackNeeded) as needed:
        SW.previous_session(lay)
    assert [row["id"] for row in needed.value.view["rows"]] == ["prog:mcp_servers.mine"]
    result = SW.previous_session(lay, "revert")
    assert result["reverted"] == ["prog:mcp_servers.mine"]
    assert result["turned_off"] == [{"id": "prog:mcp_servers.mine", "label": "MCP server", "name": "mine",
                                     "folder": str(lay.home / "tools")}]
    assert result["problem"] == ("Turned off the MCP server mine. Files it runs changed in the sandbox: look at "
                                 f"them in {lay.home / 'tools'}, then turn the server on in the MCP settings.")
    assert TH.load(lay.home / "config.yaml")["mcp_servers"]["mine"]["enabled"] is False
    assert not H.is_open(lay.state_dir)


def test_several_servers_that_were_turned_off_are_named_in_one_sentence(box):
    home, state, _ = box
    names = [f"s{n}" for n in range(5)]
    for name in names:
        TH.put(home / "servers" / name / "server.py", SERVER)
        TH.put(home / "servers" / name / "notes_helper.py", HELPER)
    entries = "".join(f"  {name}:\n    command: python\n"
                      f"    args: ['{(home / 'servers' / name).as_posix()}/server.py']\n" for name in names)
    TH.put(home / "config.yaml", "mcp_servers:\n" + entries)
    taken(home, state)
    for name in names:
        TH.put(home / "servers" / name / "notes_helper.py", EDITED)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [f"prog:mcp_servers.{name}" for name in names] and done["left"] == []
    assert all(entry["enabled"] is False for entry in TH.load(home / "config.yaml")["mcp_servers"].values())
    assert SW.entries_off(done["turned_off"]) == (
        "Turned off 5 MCP servers: s0, s1, s2 and 2 more. Files they run changed in the sandbox: look at them, "
        "then turn the servers on in the MCP settings.")


# -- a link in the place of a program folder ----------------------------------------------------------

def test_a_program_folder_replaced_by_a_link_is_a_row_and_nothing_behind_the_link_is_opened(box, tmp_path, monkeypatch):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    server(folder, home)
    taken(home, state)
    elsewhere = tmp_path / "elsewhere"
    TH.put(elsewhere / "server.py", SERVER)
    TH.put(elsewhere / "notes_helper.py", EDITED)
    shutil.move(str(folder), str(tmp_path / "moved-away"))
    try:
        link_to(elsewhere, folder)
    except OSError as exc:
        pytest.skip(f"cannot create a link here: {exc}")
    behind = [os.path.normcase(str(elsewhere)), os.path.normcase(str(folder))]
    touched = []

    def recorded(real):
        def call(*args, **kw):
            path = args[0] if args else kw.get("path", kw.get("file"))
            text = os.path.normcase(os.fspath(path)) if isinstance(path, (str, os.PathLike)) else ""
            if isinstance(text, str) and any(text == root or text.startswith(root + os.sep) for root in behind):
                touched.append(text)
            return real(*args, **kw)
        return call

    for owner, name in ((os, "stat"), (os, "scandir"), (os, "open"), (builtins, "open")):
        monkeypatch.setattr(owner, name, recorded(getattr(owner, name)))
    found = rows(home, state)
    done = H.revert(home, state, [ROW])
    monkeypatch.undo()
    assert found[ROW]["kind"] == "program_changed"
    assert found[ROW]["detail"] == "the folder it runs from could not be compared"
    assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    assert touched == []
    assert sorted(path.name for path in elsewhere.iterdir()) == ["notes_helper.py", "server.py"]


# -- limits -------------------------------------------------------------------------------------------

def test_an_entry_that_names_more_folders_than_are_compared_is_a_row(box):
    home, state, _ = box
    entry = TH.put(home / "mcp-servers" / "notes" / "server.py", SERVER)
    libs = [home / "libs" / f"lib{n}" for n in range(H.PROGRAM_FOLDERS_MAX)]  # with the program's own: one too many
    for lib in libs:
        TH.put(lib / "module.py", "X = 1\n")
    paths = os.pathsep.join(lib.as_posix() for lib in libs)
    TH.put(home / "config.yaml", config([entry], f"    env:\n      PYTHONPATH: '{paths}'\n"))
    taken(home, state)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == TOO_MANY
    H.close(state)
    paths = os.pathsep.join(lib.as_posix() for lib in libs[:-1])              # as many as are compared
    TH.put(home / "config.yaml", config([entry], f"    env:\n      PYTHONPATH: '{paths}'\n"))
    taken(home, state)
    assert rows(home, state) == {}
    TH.put(libs[-2] / "module.py", "X = 2\n")
    assert rows(home, state)[ROW]["detail"] == "files it runs changed: module.py"


def test_the_program_folders_of_one_record_share_a_limit_and_what_it_cuts_off_is_a_row(box, monkeypatch):
    home, state, _ = box
    monkeypatch.setattr(H, "PROGRAM_RECORD_ENTRIES", 100)
    names = [f"s{n}" for n in range(4)]
    for name in names:
        for n in range(33):
            TH.put(home / "servers" / name / f"m{n:02d}.py", "X = 1\n")
    entries = "".join(f"  {name}:\n    command: python\n    args: ['{(home / 'servers' / name).as_posix()}/m00.py']\n"
                      for name in names)
    TH.put(home / "config.yaml", "mcp_servers:\n" + entries)
    taken(home, state)
    found = rows(home, state)                                     # nothing changed: the rows are what was cut off
    assert list(found) == ["prog:mcp_servers.s2", "prog:mcp_servers.s3"]
    assert {row["detail"] for row in found.values()} == {TOO_MANY}
    TH.put(home / "servers" / "s0" / "m07.py", "X = 2\n")
    assert rows(home, state)["prog:mcp_servers.s0"]["detail"] == "files it runs changed: m07.py"


def test_settings_that_are_made_to_be_slow_are_not_followed_and_cost_no_more_than_their_length(box):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    long_path = "a/" * 100_000
    many_parts = ("b" + os.pathsep) * 100_000
    more = (f"    cwd: '{long_path}'\n    env:\n      PYTHONPATH: '{many_parts}'\n"
            f"      NODE_PATH: '{(home / 'x').as_posix()}{os.pathsep * 2}{'c/' * 1100}'\n")
    entry, helper = server(folder, home, more)
    args = [entry, *(f"{'d' * 40}/{n}/../{'e' * 60}" for n in range(H.PROGRAM_TEXTS_MAX - 20))]
    TH.put(home / "config.yaml", config(args, more))

    def look():
        taken(home, state)
        TH.put(helper, EDITED)
        return rows(home, state)

    found, seconds = within(5, look)
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: notes_helper.py"


def test_entries_the_sandbox_adds_are_settings_rows_and_their_folders_are_not_walked(box, monkeypatch):
    home, state, _ = box
    entry, helper = server(home / "mcp-servers" / "notes", home)
    large = home / "w" / "x" / "y" / "large"
    for n in range(300):
        TH.put(large / f"m{n:03d}.py", "X = 1\n")
    taken(home, state)
    added = {f"n{n:04d}": {"command": "python", "args": [f"{large.as_posix()}/m{n % 300:03d}.py"],
                           "cwd": large.as_posix(), "env": {"PYTHONPATH": large.as_posix()}} for n in range(2000)}
    TH.edit_config(home, lambda doc: doc["mcp_servers"].update(added))
    listed, real = [], os.scandir
    monkeypatch.setattr(os, "scandir", lambda path=".": (listed.append(os.fspath(path)), real(path))[1])
    view, seconds = within(5, lambda: H.diff(home, state))
    monkeypatch.undo()
    ids = [row["id"] for row in view["rows"]]
    assert ids == [f"cfg:mcp_servers.n{n:04d}" for n in range(2000)]  # settings rows, and no row of a folder
    assert str(large) not in listed


def test_a_folder_at_the_limit_of_entries_is_compared_and_one_entry_more_is_a_row(box, capsys):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = server(folder, home)
    for n in range(H.PROGRAM_FOLDER_ENTRIES - 2):                 # with the program and its helper: the limit
        (folder / f"m{n:04d}.py").write_bytes(b"X = 1\n")
    TH.put(home / "config.yaml", "display:\n  skin: light\n")
    without = H.take_baseline(home, state)["seconds"]            # the same home while no setting names the folder
    H.close(state)
    TH.put(home / "config.yaml", config([entry]))
    record = H.take_baseline(home, state)["seconds"]
    assert rows(home, state) == {}
    TH.put(folder / "m0007.py", "X = 2\n")
    found, review = within(60, lambda: rows(home, state))
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: m0007.py"
    TH.put(folder / "one-more.py", "X = 1\n")
    found, cut = within(5, lambda: rows(home, state))
    assert list(found) == [ROW] and found[ROW]["detail"] == TOO_MANY
    with capsys.disabled():
        print(f"\nPROGRAM-FOLDERS|{H.PROGRAM_FOLDER_ENTRIES} small files: take_baseline {record:.2f} s "
              f"({without:.2f} s while no setting names the folder), diff {review:.2f} s, "
              f"diff with one entry more {cut:.2f} s", end="")
    done, seconds = within(5, lambda: H.revert(home, state, "all"))
    assert done["reverted"] == [ROW] and notes(home)["enabled"] is False


def test_files_up_to_the_limit_of_bytes_are_read_and_more_than_that_is_a_row_without_a_read(box, capsys):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = server(folder, home)
    count = H.PROGRAM_BYTES // H.HASH_MAX_FILE
    for n in range(count):                                       # with the helper: the limit, to the byte
        with open(folder / f"data{n}.bin", "wb") as handle:
            handle.truncate(H.HASH_MAX_FILE - (len(HELPER) if n == 0 else 0))
    TH.put(home / "config.yaml", "display:\n  skin: light\n")
    without = H.take_baseline(home, state)["seconds"]
    H.close(state)
    TH.put(home / "config.yaml", config([entry]))
    record = H.take_baseline(home, state)["seconds"]
    assert rows(home, state) == {}
    with open(folder / "data1.bin", "r+b") as handle:
        handle.seek(H.HASH_MAX_FILE // 2)
        handle.write(b"x")
    found, review = within(120, lambda: rows(home, state))
    assert list(found) == [ROW] and found[ROW]["detail"] == "files it runs changed: data1.bin"
    opened, real = [], os.open
    TH.put(folder / "more.bin", b"x" * 4096)
    try:
        os.open = lambda path, *a, **kw: (opened.append(os.path.basename(os.fspath(path))),
                                          real(path, *a, **kw))[1]
        found, cut = within(5, lambda: rows(home, state))
    finally:
        os.open = real
    assert list(found) == [ROW] and found[ROW]["detail"] == TOO_MANY
    assert not [name for name in opened if name.endswith(".bin")]  # over the limit: no file of the folder is read
    with capsys.disabled():
        print(f"\nPROGRAM-FOLDERS|{H.PROGRAM_BYTES >> 20} MB in {count} files: take_baseline {record:.2f} s "
              f"({without:.2f} s while no setting names the folder), diff {review:.2f} s, "
              f"diff over the limit {cut:.2f} s", end="")
