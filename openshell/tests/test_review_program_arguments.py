"""A folder that an argument of an MCP server names is part of the switch-off review (launcher/handback.py).

Many servers are started through a runner that is told where the program is: ``uv --directory <folder> run
server.py``, ``node <folder>``. Such a folder is no file a setting names and no ``cwd``. It is followed in two
cases: as the value of a folder flag (``PROGRAM_FOLDER_FLAGS``), and as the first argument of an interpreter
(``PROGRAM_INTERPRETERS``) that is no option. A folder that any other argument names is not followed: the folders
a filesystem server works in are the user's work. Everything runs in temp folders; nothing starts a server.
"""
import json
import os
from pathlib import Path

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from test_review_program_folders import (EDITED, HELPER, ROW, SERVER, TOO_MANY, box, notes, rows,  # noqa: F401
                                         taken, within)

NT = os.name == "nt"
CHANGED = "files it runs changed: "
FLAGS = ("--directory", "--project", "--cwd", "--prefix", "--dir", "-C")


def settings(home: Path, command: str, args: list, more: str = "") -> None:
    """The settings file with one MCP server, ``notes``, started by *command* with *args*."""
    args = [arg.as_posix() if isinstance(arg, Path) else arg for arg in args]
    TH.put(home / "config.yaml", "mcp_servers:\n  notes:\n"
                                 f"    command: {json.dumps(command)}\n    args: {json.dumps(args)}\n{more}"
                                 "display:\n  skin: light\n")


def project(folder: Path) -> tuple:
    """A server's folder: its program and the helper the program imports."""
    return TH.put(folder / "server.py", SERVER), TH.put(folder / "notes_helper.py", HELPER)


def recorded(state: Path) -> dict:
    """What the record holds for the server ``notes``: its folders, and ``cut`` when it names too much."""
    programs = json.loads((state / "handback" / "baseline.json").read_text(encoding="utf-8"))["programs"]
    return programs["entries"].get("mcp_servers.notes", {})


# -- a folder flag ----------------------------------------------------------------------------------

@pytest.mark.parametrize("where, joined", [("profile", False), ("granted", False), ("profile", True),
                                           ("granted", True)],
                         ids=["in the profile", "in a granted folder", "in the profile, --directory=",
                              "in a granted folder, --directory="])
def test_a_server_started_with_uv_directory_is_compared_in_that_folder_and_a_revert_turns_it_off(box, where, joined):
    home, state, outside = box
    folder = home / "mcp-servers" / "notes" if where == "profile" else outside
    entry, helper = project(folder)
    flag = [f"--directory={folder.as_posix()}"] if joined else ["--directory", folder]
    settings(home, "uv", [*flag, "run", "server.py"])
    taken(home, state, writable=[outside] if where == "granted" else [])
    assert rows(home, state) == {}
    TH.put(helper, EDITED)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == CHANGED + "notes_helper.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    assert done["turned_off"] == [{"id": ROW, "label": "MCP server", "name": "notes", "folder": str(folder)}]
    assert helper.read_text() == EDITED and entry.read_text() == SERVER  # the files stay for the user to look at
    assert H.diff(home, state)["rows"] == []


@pytest.mark.parametrize("flag", FLAGS)
def test_every_folder_flag_names_a_folder_that_is_compared(box, flag):
    home, state, _ = box
    assert flag in H.PROGRAM_FOLDER_FLAGS and len(H.PROGRAM_FOLDER_FLAGS) == len(FLAGS)
    folder = home / "servers" / "notes"
    entry, helper = project(folder)
    settings(home, "runner", ["--quiet", flag, folder, "start"])
    taken(home, state)
    assert recorded(state).get("folders") == [str(folder)]
    TH.put(folder / "lib" / "new_module.py", EDITED)
    assert rows(home, state)[ROW]["detail"] == CHANGED + "lib/new_module.py"


def test_a_relative_argument_is_taken_from_the_folder_the_flag_before_it_names(box):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    project(folder)
    TH.put(folder / "pkg" / "tool.py", "X = 1\n")
    TH.put(home / "server.py", "# another program of that name, at the top of the profile\n")
    settings(home, "uv", ["--directory", folder, "run", "server.py"])
    taken(home, state)
    assert recorded(state).get("folders") == [str(folder)]        # ``server.py`` is the one in that folder
    TH.put(home / "written-in-the-session.txt", "at the top of the profile, which no setting names\n")
    assert rows(home, state) == {}
    H.close(state)
    # A second flag is taken from the first, and a ``cwd`` is where the first one starts from.
    TH.put(folder / "src" / "main.py", SERVER)
    settings(home, "tool", ["--dir", "notes", "--project=pkg", "-C", "missing", "src/main.py"],
             f"    cwd: '{folder.parent.as_posix()}'\n")
    taken(home, state)
    assert recorded(state)["folders"] == [str(folder.parent), str(folder), str(folder / "pkg"),
                                          str(folder / "pkg" / "missing"), str(folder / "pkg" / "src")]
    TH.put(folder / "pkg" / "missing" / "appeared.py", EDITED)   # a folder that was not there and appears
    assert rows(home, state)[ROW]["detail"].startswith(CHANGED + "notes/pkg/missing/appeared.py")


def test_a_folder_flag_without_a_value_costs_nothing_and_raises_nothing(box):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = project(folder)
    for args in (["--directory"], ["--directory="], ["-C", ""], ["--project", None], ["--dir", ["a"]], ["--cwd", 7]):
        settings(home, "uv", args)
        taken(home, state, replace=True)
        assert recorded(state) == {} and rows(home, state) == {}  # no folder is followed for it
    settings(home, "uv", ["run", entry, "--directory"])
    taken(home, state, replace=True)
    assert recorded(state) == {"section": "mcp_servers", "name": "notes", "folders": [str(folder)]}
    TH.put(helper, EDITED)
    assert rows(home, state)[ROW]["detail"] == CHANGED + "notes_helper.py"


def test_arguments_taken_from_a_folder_the_sandbox_cannot_write_are_not_looked_for_in_the_profile(box):
    home, state, outside = box                                   # the folder outside is not granted
    project(outside)
    TH.put(home / "server.py", SERVER)                           # the same names at the top of the profile
    helper = TH.put(home / "notes_helper.py", HELPER)
    for command, args, more in (("uv", ["--directory", outside, "run", "server.py"], ""),
                                ("python", ["server.py"], f"    cwd: '{outside.as_posix()}'\n")):
        settings(home, command, args, more)
        taken(home, state, replace=True)
        assert recorded(state) == {}                             # the server runs from the folder outside
        TH.put(helper, EDITED)
        assert rows(home, state) == {}
        TH.put(helper, HELPER)


# -- the folder an interpreter is given ---------------------------------------------------------------

@pytest.mark.parametrize("command, options, changed", [
    ("python", [], "__main__.py"),
    ("node", [], "index.js"),
    ("py", ["-3"], "__main__.py"),
    ("/usr/local/bin/python3.12", ["-u"], "__main__.py"),
    ("C:\\Program Files\\nodejs\\NODE.EXE" if NT else "/opt/node/bin/Node", ["--no-warnings"], "index.js"),
    ("bun", [], "index.js"),
])
def test_the_folder_an_interpreter_is_given_to_run_is_compared(box, command, options, changed):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    TH.put(folder / "__main__.py", SERVER)
    TH.put(folder / "index.js", "require('./helper')\n")
    settings(home, command, [*options, folder, "--port", "8080"])
    taken(home, state)
    assert recorded(state).get("folders") == [str(folder)]
    TH.put(folder / changed, EDITED)
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == CHANGED + changed
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and notes(home)["enabled"] is False
    assert done["turned_off"][0]["folder"] == str(folder) and (folder / changed).read_text() == EDITED


# -- a folder that any other argument names -----------------------------------------------------------

@pytest.mark.parametrize("command, first", [("mcp-server-filesystem", []), ("npx", ["-y", "@scope/server-filesystem"]),
                                            ("python", ["server.py"])],
                         ids=["mcp-server-filesystem", "npx", "a later argument of an interpreter"])
def test_the_folders_a_filesystem_server_works_in_are_not_compared(box, command, first):
    home, state, work = box
    inside = home / "workspace"
    TH.put(work / "paper.md", "draft\n")
    TH.put(inside / "notes.md", "draft\n")
    settings(home, command, [*first, work, inside])
    taken(home, state, writable=[work])
    assert not {str(work), str(inside)} & set(recorded(state).get("folders", []))
    TH.put(work / "paper.md", "written in the session\n")
    TH.put(work / "tool.py", EDITED)
    TH.put(inside / "notes.md", "written in the session\n")
    assert rows(home, state) == {}
    assert H.revert(home, state, "all")["reverted"] == [] and "enabled" not in notes(home)


# -- settings made to be slow, and the cost of a larger folder ----------------------------------------

def test_settings_made_to_be_slow_with_64_folder_flags_are_answered_within_seconds(box):
    home, state, _ = box
    entry, helper = project(home / "mcp-servers" / "notes")
    more = (f"    cwd: '{'a/' * 100_000}'\n    env:\n      PYTHONPATH: '{('b' + os.pathsep) * 100_000}'\n")
    deep = "/".join(["d" * 40] * 40)                             # 1,639 characters: a text that is followed

    def look(args):
        settings(home, "uv", args, more)
        TH.put(helper, HELPER)
        taken(home, state, replace=True)
        TH.put(helper, EDITED)
        return rows(home, state)

    # The same folder 30 times: it is one folder, and the row is the right one.
    found, seconds = within(5, lambda: look(["run", entry, *[f"--directory={deep}"] * 30]))
    assert list(found) == [ROW] and found[ROW]["detail"] == CHANGED + "notes_helper.py"
    # 64 flags, each with a folder of its own: more than is followed, and the row says so.
    pairs = [text for n in range(64) for text in ("--directory", f"{n}/{deep}")]
    found, seconds = within(5, lambda: look(["run", entry, *pairs]))
    assert list(found) == [ROW] and found[ROW]["detail"] == TOO_MANY
    joined = [f"--directory={n}/{deep}" for n in range(64)]
    found, seconds = within(5, lambda: look(joined))
    assert list(found) == [ROW] and found[ROW]["detail"] == TOO_MANY


def test_a_project_with_5200_files_of_packages_beside_the_server_is_no_row_until_one_of_them_changes(box):
    home, state, folder = box
    entry, helper = project(folder)
    for n in range(52):                                          # the packages a project keeps beside its server
        package = folder / ".venv" / f"pkg{n:02d}"
        package.mkdir(parents=True)
        for m in range(100):
            (package / f"m{m:02d}.py").write_bytes(b"X = 1\n")
    settings(home, "uv", ["--directory", folder, "run", "server.py"])
    taken(home, state, writable=[folder])
    assert rows(home, state) == {}                               # nothing changed since the record: no row
    TH.put(folder / ".venv" / "pkg31" / "m07.py", "X = 2\n")
    found = rows(home, state)
    assert list(found) == [ROW] and found[ROW]["detail"] == CHANGED + ".venv/pkg31/m07.py"
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and notes(home)["enabled"] is False


def test_a_program_folder_at_the_limit_of_entries_is_compared_and_the_seconds_are_printed(box, capsys):
    home, state, _ = box
    folder = home / "mcp-servers" / "notes"
    entry, helper = project(folder)
    for n in range(198):
        package = folder / f"pkg{n:03d}"
        package.mkdir()
        for m in range(100):
            (package / f"m{m:02d}.py").write_bytes(b"X = 1\n")
    assert 198 * 101 + 2 == H.PROGRAM_FOLDER_ENTRIES             # with the program and its helper: the limit
    TH.put(home / "config.yaml", "display:\n  skin: light\n")
    without = H.take_baseline(home, state)["seconds"]            # the same home while no setting names the folder
    H.close(state)
    settings(home, "python", [entry])
    record = H.take_baseline(home, state)["seconds"]
    found, same = within(120, lambda: rows(home, state))
    assert found == {}
    TH.put(folder / "pkg123" / "m45.py", "X = 2\n")
    found, review = within(120, lambda: rows(home, state))
    assert list(found) == [ROW] and found[ROW]["detail"] == CHANGED + "pkg123/m45.py"
    with capsys.disabled():
        print(f"\nPROGRAM-FOLDERS|{H.PROGRAM_FOLDER_ENTRIES} entries in one program folder (19800 small files in "
              f"198 folders): take_baseline {record:.2f} s ({without:.2f} s while no setting names the folder), diff "
              f"{same:.2f} s with nothing changed, diff {review:.2f} s with one file changed", end="")
