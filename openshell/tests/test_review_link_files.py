"""A link that leads out of the profile, in the place of something the profile had when its sandbox was switched
on: a revert removes the link and puts back what it can. Its row says restored only when everything is back, and
the answer names each file that is not. A folder or an install that cannot be held says why."""
import os
import shutil
import threading

import pytest

import test_handback as TH
import test_handback_wiring as TW
from openshell import launcher_cli as CLI
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)
from test_held_copy import TOOL, a_new_install, another_volume, unreadable, with_an_install
from test_pins import _serve_args, layout, serve, writes  # noqa: F401  (fixtures the switch fixtures build on)
from test_review_links import refused
from test_switch_flow import OUTER, FakeService, _on, _request, _routes, _serve, env  # noqa: F401

LARGE = b"#!/bin/sh\n" + b"# pad\n" * 1000
SMALL = b"#!/bin/sh\necho small\n"
ROW, KIT = "link:scripts/large.sh", "link:scripts/kit"
ONE = "Couldn't put back 1 file (no copy was kept): scripts/large.sh."
UNREAD = "could not be read: make the file readable, then revert again"
BLOCKED = ("Couldn't revert 1 change: {name}. The sandbox is stopped. The file could not be read: make it readable, "
           "then turn off again, or keep the changes (--keep).")


def recorded(home, state, monkeypatch) -> None:
    """The record of switch-on, taken with a copy limit of 4096 bytes a file: a larger file has no copy."""
    limit = H.COPY_MAX_FILE
    monkeypatch.setattr(H, "COPY_MAX_FILE", 4096)
    assert H.take_baseline(home, state)["taken"] is True
    monkeypatch.setattr(H, "COPY_MAX_FILE", limit)
    assert H.diff(home, state)["rows"] == []


def listed(home, state) -> list:
    return [(row["id"], row["kind"], row["can_restore"]) for row in H.diff(home, state)["rows"]]


def a_kit(home):
    """``scripts/kit``: a small script (a copy is kept of it) and a large one (no copy is kept)."""
    kit = home / "scripts" / "kit"
    TH.put(kit / "a.sh", SMALL)
    TH.put(kit / "big.sh", LARGE)
    return kit


# -- a link in the place of a file ------------------------------------------------------------------------

def test_a_link_in_the_place_of_a_file_without_a_copy_names_the_file(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    large = TH.put(home / "scripts" / "large.sh", LARGE)
    recorded(home, state, monkeypatch)
    large.unlink()
    TH.symlink(outside / "target.txt", large)
    assert listed(home, state) == [(ROW, "link_outside", False)]  # the list says it before the answer
    done = H.revert(home, state, "all")
    assert done["reverted"] == [ROW] and done["left"] == [] and done["skipped"] == []
    assert done["results"] == [{"id": ROW, "action": "removed", "restored": False}]  # the file is not back
    assert done["missing"] == ["scripts/large.sh"] and SW.not_put_back(done["missing"]) == ONE
    assert not os.path.lexists(large) and (outside / "target.txt").read_bytes() == b"outside\n"
    again = H.revert(home, state, "all")  # the file is a removed file without a copy: nothing to do, named again
    assert again["reverted"] == [] and again["left"] == [] and again["missing"] == ["scripts/large.sh"]


def test_a_link_in_the_place_of_a_file_that_has_a_copy_brings_the_file_back(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    small = TH.put(home / "scripts" / "small.sh", SMALL)
    recorded(home, state, monkeypatch)
    small.unlink()
    TH.symlink(outside / "target.txt", small)
    assert listed(home, state) == [("link:scripts/small.sh", "link_outside", True)]
    done = H.revert(home, state, "all")
    assert done["results"] == [{"id": "link:scripts/small.sh", "action": "removed", "restored": True}]
    assert "missing" not in done and done["left"] == []
    assert not os.path.islink(small) and small.read_bytes() == SMALL and H.diff(home, state)["rows"] == []


def test_a_link_the_session_made_where_the_profile_had_nothing_is_removed(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    recorded(home, state, monkeypatch)
    made = home / "scripts" / "made.sh"
    TH.symlink(outside / "target.txt", made)
    assert listed(home, state) == [("link:scripts/made.sh", "link_outside", True)]
    done = H.revert(home, state, "all")
    assert done["results"] == [{"id": "link:scripts/made.sh", "action": "removed", "restored": True}]
    assert "missing" not in done and not os.path.lexists(made) and H.diff(home, state)["rows"] == []


# -- a link in the place of a folder ----------------------------------------------------------------------

@pytest.mark.parametrize("kind", TH.DIR_LINKS)
def test_a_folder_link_in_the_place_of_a_folder_brings_back_the_copies(box, monkeypatch, kind):  # noqa: F811
    home, state, outside = box
    kit = a_kit(home)
    recorded(home, state, monkeypatch)
    shutil.rmtree(kit)
    TH._dir_link(kind, outside / "dir", kit)
    rows = TH.by_id(H.diff(home, state))
    assert (rows[KIT]["kind"], rows[KIT]["can_restore"]) == ("link_outside", False)
    done = H.revert(home, state, "all")
    assert KIT in done["reverted"] and done["left"] == []
    assert {"id": KIT, "action": "removed", "restored": False} in done["results"]
    assert done["missing"] == ["scripts/kit/big.sh"]
    assert SW.not_put_back(done["missing"]) == "Couldn't put back 1 file (no copy was kept): scripts/kit/big.sh."
    assert not os.path.islink(kit) and TH.tree_bytes(kit) == {"a.sh": SMALL}  # a real folder, with the copy back
    assert TH.tree_bytes(outside) == {"target.txt": b"outside\n", "dir/inner.md": b"outside text\n"}


def test_a_folder_and_a_link_of_the_profile_below_a_link_come_back_too(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    kit = home / "scripts" / "kit"
    TH.put(kit / "a.sh", SMALL)
    (kit / "empty").mkdir()
    TH.symlink("a.sh", kit / "latest.sh")
    recorded(home, state, monkeypatch)
    shutil.rmtree(kit)
    TH.symlink(outside / "dir", kit, is_dir=True)
    assert TH.by_id(H.diff(home, state))[KIT]["can_restore"] is True
    done = H.revert(home, state, "all")
    assert {"id": KIT, "action": "removed", "restored": True} in done["results"]
    assert done["left"] == [] and "missing" not in done and "relink" not in done
    assert (kit / "empty").is_dir() and os.readlink(kit / "latest.sh") == "a.sh"
    assert (kit / "latest.sh").read_bytes() == SMALL and H.diff(home, state)["rows"] == []


def test_a_link_below_that_cannot_be_made_is_named_once(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    kit = home / "scripts" / "kit"
    TH.put(kit / "a.sh", SMALL)
    TH.symlink("a.sh", kit / "latest.sh")
    recorded(home, state, monkeypatch)
    shutil.rmtree(kit)
    TH.symlink(outside / "dir", kit, is_dir=True)
    refused(monkeypatch, "latest.sh")
    done = H.revert(home, state, "all")
    assert {"id": KIT, "action": "removed", "restored": False} in done["results"] and done["left"] == []
    assert done["relink"] == [{"path": "scripts/kit/latest.sh", "target": "a.sh"}]  # once, for both of its rows
    assert "missing" not in done and (kit / "a.sh").read_bytes() == SMALL


def test_the_files_of_a_folder_the_agent_reads_are_named(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    notes = home / "skills" / "notes"
    for n in range(300):
        TH.put(notes / f"f{n:03d}.md", f"note {n}\n")
    recorded(home, state, monkeypatch)
    shutil.rmtree(notes)
    TH.symlink(outside / "dir", notes, is_dir=True)
    assert listed(home, state) == [("link:skills/notes", "link_outside", False)]
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(H.revert(home, state, "all")), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and answer["reverted"] == ["link:skills/notes"] and answer["left"] == []
    assert answer["missing"] == [f"skills/notes/f{n:03d}.md" for n in range(300)]
    assert SW.not_put_back(answer["missing"]) == (
        "Couldn't put back 300 files (no copy was kept): skills/notes/f000.md, skills/notes/f001.md, "
        "skills/notes/f002.md and 297 more.")
    assert notes.is_dir() and not os.path.islink(notes) and TH.tree_bytes(notes) == {}


def test_many_links_are_removed_within_seconds(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    recorded(home, state, monkeypatch)
    for n in range(400):
        TH.symlink(outside / "target.txt", home / "scripts" / f"l{n:03d}.sh")
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(H.revert(home, state, "all")), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and len(answer["reverted"]) == 400 and answer["left"] == []
    assert all(item["restored"] for item in answer["results"]) and "missing" not in answer
    assert sorted(path.name for path in (home / "scripts").iterdir()) == ["backup.sh"]


# -- what the user is told --------------------------------------------------------------------------------

def test_a_switch_off_names_the_file_that_is_not_back(env, monkeypatch, capsys):  # noqa: F811
    lay = env["layout"]
    TW._user_home(lay)
    large = TH.put(lay.home / "scripts" / "large.sh", LARGE)
    recorded(lay.home, lay.state_dir, monkeypatch)
    large.unlink()
    TH.symlink(TH.put(lay.home.parent / "elsewhere.txt", "outside\n"), large)
    routes = _routes(env, monkeypatch, [])
    status, payload, _ = TW._off(routes, "revert")
    assert status == 200 and payload["handback"]["reverted"] == [ROW]
    assert payload["handback"]["missing"] == ["scripts/large.sh"]
    assert payload["handback"]["problem"] == ONE  # the page
    capsys.readouterr()
    CLI._say_handed_back(lay, payload["handback"], "revert")
    assert f"hermes sandbox: {ONE}" in capsys.readouterr().err  # the command
    assert not os.path.lexists(large)


def test_the_sentence_for_files_that_are_not_back_stays_short():
    assert SW.not_put_back(["a", "b", "c"]) == "Couldn't put back 3 files (no copy was kept): a, b, c."
    assert SW.not_put_back(["a", "b", "c", "d"]) == "Couldn't put back 4 files (no copy was kept): a, b, c and 1 more."
    rels = ["scripts/" + "a" * 200_000] * 50_000
    said = {}
    worker = threading.Thread(target=lambda: said.update(text=SW.not_put_back(rels)), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and len(said["text"]) < 500
    assert said["text"].startswith("Couldn't put back 50000 files (no copy was kept): scripts/aaa")
    assert said["text"].endswith("... and 49997 more.")


# -- a folder that cannot be held says why ----------------------------------------------------------------

def test_an_install_with_a_file_that_cannot_be_read_says_so(box, monkeypatch):  # noqa: F811
    home, state = with_an_install(box)
    files = a_new_install(home)
    another_volume(monkeypatch, home, state)
    view = H.diff(home, state)
    with unreadable(home / "mcp-installs" / "tool" / "lib" / "b.js"):
        done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [TOOL]
    assert done["skipped"] == [{"id": TOOL, "reason": UNREAD}]
    assert SW.incomplete(view, done) == BLOCKED.format(name="mcp-installs/tool")
    assert TH.tree_bytes(home / "mcp-installs" / "tool") == files  # the install is whole


def test_a_folder_row_with_a_file_that_cannot_be_read_says_so(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    for n in range(60):
        TH.put(home / "scripts" / f"aaa_{n:03d}.txt", "x\n")
    monkeypatch.setattr(H, "MAX_ENTRIES", 40)
    another_volume(monkeypatch, home, state)
    view = H.diff(home, state)
    assert [row["id"] for row in view["rows"]] == ["folder:scripts"]
    with unreadable(home / "scripts" / "aaa_030.txt"):
        done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == ["folder:scripts"]
    assert done["skipped"] == [{"id": "folder:scripts", "reason": UNREAD}]
    assert SW.incomplete(view, done) == BLOCKED.format(name="scripts")
    assert (home / "scripts" / "aaa_030.txt").read_bytes() == b"x\n"
