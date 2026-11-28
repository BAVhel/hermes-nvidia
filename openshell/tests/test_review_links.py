"""A link the profile had when its sandbox was switched on comes back at a revert, with the target it had,
whatever the session left in its place. A link the session made is removed."""
import errno
import json
import os
import stat
import threading

import pytest

import test_handback as TH
import test_handback_wiring as TW
from openshell import launcher_cli as CLI
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)
from test_pins import _serve_args, layout, serve, writes  # noqa: F401  (fixtures the switch fixtures build on)
from test_switch_flow import OUTER, FakeService, _on, _request, _routes, _serve, env  # noqa: F401

NT = os.name == "nt"
BACKUP = b"#!/bin/sh\necho backup\n"
FILE, LINK = "file:scripts/daily.sh", "link:scripts/daily.sh"
NAMED = [{"path": "scripts/daily.sh", "target": "backup.sh"}]
SENTENCE = "Couldn't put back 1 link: scripts/daily.sh -> backup.sh. Create it again."


def remove(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)  # Windows: a link to a folder


def repoint(link, target, is_dir: bool = False) -> None:
    """What the sandboxed side does to a link: the link goes, and another one takes its name."""
    remove(link)
    TH.symlink(target, link, is_dir)


def with_a_link(box):  # noqa: F811
    """The profile has ``scripts/daily.sh``, a relative link to its own ``scripts/backup.sh``, at switch-on."""
    home, state, outside = box
    daily = home / "scripts" / "daily.sh"
    TH.symlink("backup.sh", daily)
    assert H.take_baseline(home, state)["taken"] is True
    assert H.diff(home, state)["rows"] == []
    return home, state, outside, daily


def kinds(home, state) -> list:
    return [(row["id"], row["kind"]) for row in H.diff(home, state)["rows"]]


def refused(monkeypatch, name: str = "") -> None:
    """A symbolic link whose path ends with *name* cannot be made (the right for it is missing)."""
    real = os.symlink

    def symlink(target, path, *args, **kwargs):
        if os.fspath(path).endswith(name):
            raise OSError(errno.EPERM, "A required privilege is not held by the client")
        return real(target, path, *args, **kwargs)

    monkeypatch.setattr(H.os, "symlink", symlink)


# -- the three cases of a link that leads out of the profile ---------------------------------------------

def test_a_link_pointed_out_of_the_profile_comes_back_with_its_target(box):  # noqa: F811
    home, state, outside, daily = with_a_link(box)
    repoint(daily, outside / "target.txt")
    assert kinds(home, state) == [(LINK, "link_outside")]
    done = H.revert(home, state, "all")
    assert done["reverted"] == [LINK] and done["left"] == [] and done["skipped"] == [] and "relink" not in done
    assert done["results"] == [{"id": LINK, "action": "restored", "restored": True}]
    assert os.readlink(daily) == "backup.sh"  # the recorded text: a relative target stays relative
    assert daily.read_bytes() == BACKUP  # the reminder's script is reached through it again
    assert (outside / "target.txt").read_bytes() == b"outside\n"
    assert H.diff(home, state)["rows"] == []
    again = H.revert(home, state, "all")  # a second revert does nothing
    assert again["reverted"] == [] and again["held"] is None and os.readlink(daily) == "backup.sh"


def test_an_ordinary_file_replaced_by_a_link_out_of_the_profile_comes_back(box):  # noqa: F811
    home, state, outside = box
    daily = TH.put(home / "scripts" / "daily.sh", "#!/bin/sh\necho daily\n")
    TH.taken(box)
    daily.unlink()
    TH.symlink(outside / "target.txt", daily)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [LINK] and done["left"] == [] and "relink" not in done
    assert not os.path.islink(daily) and daily.read_bytes() == b"#!/bin/sh\necho daily\n"


def test_a_link_the_session_made_is_removed(box):  # noqa: F811
    home, state, outside = box
    TH.taken(box)
    out, inside = home / "scripts" / "daily.sh", home / "scripts" / "also.sh"
    TH.symlink(outside / "target.txt", out)
    TH.symlink("backup.sh", inside)
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["file:scripts/also.sh", LINK] and done["left"] == [] and "relink" not in done
    assert not os.path.lexists(out) and not os.path.lexists(inside)
    assert (home / "scripts" / "backup.sh").read_bytes() == BACKUP


# -- what else the session can leave in the place of a link ------------------------------------------------

def test_a_link_pointed_elsewhere_inside_the_profile_comes_back(box):  # noqa: F811
    home, state, _, daily = with_a_link(box)
    repoint(daily, os.path.join("..", "hooks", "notify", "handler.py"))
    rows = TH.by_id(H.diff(home, state))
    assert [(row["kind"], row["can_restore"]) for row in rows.values()] == [("file_changed", True)] and FILE in rows
    done = H.revert(home, state, "all")
    assert done["reverted"] == [FILE] and done["left"] == [] and done["skipped"] == [] and "unreverted" not in done
    assert done["results"] == [{"id": FILE, "action": "restored", "restored": True}]
    assert os.readlink(daily) == "backup.sh" and daily.read_bytes() == BACKUP
    assert H.diff(home, state)["rows"] == []


def test_a_file_in_the_place_of_a_link_is_held_and_the_link_comes_back(box):  # noqa: F811
    home, state, _, daily = with_a_link(box)
    daily.unlink()
    TH.put(daily, "#!/bin/sh\necho planted\n")
    assert kinds(home, state) == [(FILE, "file_changed")]
    done = H.revert(home, state, "all")
    assert done["reverted"] == [FILE] and done["left"] == [] and "unreverted" not in done
    assert os.readlink(daily) == "backup.sh" and daily.read_bytes() == BACKUP
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "daily.sh").read_bytes() == b"#!/bin/sh\necho planted\n"
    assert (home / "scripts" / "backup.sh").read_bytes() == BACKUP and H.diff(home, state)["rows"] == []


def test_a_folder_in_the_place_of_a_link_is_held_and_the_link_comes_back(box):  # noqa: F811
    home, state, _, daily = with_a_link(box)
    daily.unlink()
    TH.put(daily / "run.sh", "echo planted\n")
    assert FILE in TH.by_id(H.diff(home, state))
    done = H.revert(home, state, "all")
    assert FILE in done["reverted"] and done["left"] == [] and "unreverted" not in done
    assert os.readlink(daily) == "backup.sh" and daily.read_bytes() == BACKUP
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "daily.sh" / "run.sh").read_bytes() == b"echo planted\n"
    assert H.diff(home, state)["rows"] == []


def test_a_link_that_is_gone_comes_back(box):  # noqa: F811
    home, state, _, daily = with_a_link(box)
    daily.unlink()
    rows = TH.by_id(H.diff(home, state))
    assert [(row["kind"], row["can_restore"]) for row in rows.values()] == [("file_removed", True)] and FILE in rows
    done = H.revert(home, state, "all")
    assert done["reverted"] == [FILE] and done["left"] == [] and done["skipped"] == []
    assert os.readlink(daily) == "backup.sh" and daily.read_bytes() == BACKUP and H.diff(home, state)["rows"] == []


def test_a_link_of_the_users_own_that_leads_out_of_the_profile_comes_back_as_recorded(box):  # noqa: F811
    home, state, outside = box
    ext = home / "scripts" / "ext.sh"
    TH.symlink(outside / "target.txt", ext)
    recorded = os.readlink(ext)
    TH.taken(box)
    assert H.diff(home, state)["rows"] == []  # the user's own link is no row
    repoint(ext, outside / "dir" / "inner.md")
    assert kinds(home, state) == [("link:scripts/ext.sh", "link_outside")]
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["link:scripts/ext.sh"] and done["left"] == [] and "relink" not in done
    assert os.readlink(ext) == recorded and ext.read_bytes() == b"outside\n"
    assert H.diff(home, state)["rows"] == []


# -- links to folders, and the two kinds Windows has ------------------------------------------------------

def a_folder_link(box, kind):  # noqa: F811
    """``scripts/lib`` leads to the profile's ``tools`` folder at switch-on; the session points it out."""
    home, state, outside = box
    lib = home / "scripts" / "lib"
    TH._dir_link(kind, home / "tools", lib)
    recorded = os.readlink(lib)
    TH.taken(box)
    assert H.diff(home, state)["rows"] == []
    return home, state, outside, lib, recorded


def is_junction(path) -> bool:
    return getattr(os.lstat(path), "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


@pytest.mark.parametrize("kind", TH.DIR_LINKS)
def test_a_folder_link_comes_back_as_the_kind_of_link_it_was(box, kind):  # noqa: F811
    home, state, outside, lib, recorded = a_folder_link(box, kind)
    remove(lib)
    TH._dir_link(kind, outside / "dir", lib)
    assert kinds(home, state) == [("link:scripts/lib", "link_outside")]
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["link:scripts/lib"] and done["left"] == [] and "relink" not in done
    assert os.readlink(lib) == recorded and (lib / "server.js").read_bytes() == b"console.log('mine')\n"
    if NT:
        assert is_junction(lib) == (kind == "junction")
    assert TH.tree_bytes(outside) == {"target.txt": b"outside\n", "dir/inner.md": b"outside text\n"}
    assert H.diff(home, state)["rows"] == []


@pytest.mark.skipif(not NT, reason="Windows: a junction where a symbolic link is refused")
def test_a_folder_link_is_made_as_a_junction_where_a_symbolic_link_is_refused(box, monkeypatch):  # noqa: F811
    home, state, outside, lib, recorded = a_folder_link(box, "symlink")
    remove(lib)
    TH._dir_link("junction", outside / "dir", lib)
    refused(monkeypatch)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == ["link:scripts/lib"] and "relink" not in done
    assert is_junction(lib) and (lib / "server.js").read_bytes() == b"console.log('mine')\n"
    assert os.readlink(lib) == recorded and H.diff(home, state)["rows"] == []


@pytest.mark.parametrize("kind", TH.DIR_LINKS)
def test_a_record_that_does_not_say_what_kind_a_link_is_makes_it_again(box, kind):  # noqa: F811
    home, state, outside, lib, recorded = a_folder_link(box, kind)
    record = state / "handback" / "baseline.json"
    base = json.loads(record.read_text(encoding="utf-8"))
    for entry in base["manifest"].values():  # the record as it is without the two fields of a link
        assert ("junction" in entry and "folder" in entry) == (entry["type"] == "link")
        entry.pop("junction", None)
        entry.pop("folder", None)
    record.write_text(json.dumps(base, indent=1, sort_keys=True), encoding="utf-8")
    assert H.diff(home, state)["rows"] == []
    remove(lib)
    TH._dir_link(kind, outside / "dir", lib)
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["link:scripts/lib"] and done["left"] == [] and "relink" not in done
    assert os.readlink(lib) == recorded and (lib / "server.js").read_bytes() == b"console.log('mine')\n"
    assert H.diff(home, state)["rows"] == []


# -- a link that cannot be made ---------------------------------------------------------------------------

def test_a_link_that_cannot_be_made_is_named_with_its_target(box, monkeypatch):  # noqa: F811
    home, state, outside, daily = with_a_link(box)
    repoint(daily, outside / "target.txt")
    refused(monkeypatch)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == [LINK] and done["left"] == [] and done["skipped"] == []
    assert done["results"] == [{"id": LINK, "action": "removed", "restored": False}]
    assert done["relink"] == NAMED and SW.link_again(done["relink"]) == SENTENCE
    assert not os.path.lexists(daily)  # what the sandbox put there is out of the profile all the same
    assert kinds(home, state) == [(FILE, "file_removed")]  # still listed: a revert that can make the link does
    again = H.revert(home, state, "all")
    assert again["reverted"] == [FILE] and "relink" not in again and os.readlink(daily) == "backup.sh"


def test_a_link_that_is_gone_and_cannot_be_made_is_skipped_and_named(box, monkeypatch):  # noqa: F811
    home, state, _, daily = with_a_link(box)
    daily.unlink()
    refused(monkeypatch)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [] and done["relink"] == NAMED
    assert done["skipped"] == [{"id": FILE, "reason": "the link could not be put back"}]


def test_a_switch_off_says_which_link_could_not_be_made(env, monkeypatch, capsys):  # noqa: F811
    lay = env["layout"]
    TW._user_home(lay)
    TH.put(lay.home / "scripts" / "backup.sh", BACKUP)
    daily = lay.home / "scripts" / "daily.sh"
    TH.symlink("backup.sh", daily)
    assert H.take_baseline(lay.home, lay.state_dir)["taken"] is True
    repoint(daily, TH.put(lay.home.parent / "elsewhere.txt", "outside\n"))
    routes = _routes(env, monkeypatch, [])
    refused(monkeypatch, "daily.sh")
    status, payload, _ = TW._off(routes, "revert")
    assert status == 200 and payload["handback"]["reverted"] == [LINK]
    assert payload["handback"]["relink"] == NAMED and payload["handback"]["problem"] == SENTENCE  # the page
    capsys.readouterr()
    CLI._say_handed_back(lay, payload["handback"], "revert")
    assert f"hermes sandbox: {SENTENCE}" in capsys.readouterr().err  # the command
    assert not os.path.lexists(daily)


def test_the_sentence_for_links_that_could_not_be_made_stays_short():
    items = [{"path": "scripts/" + "a" * 200_000, "target": "b" * 200_000} for _ in range(4)] * 12_500
    said = {}
    worker = threading.Thread(target=lambda: said.update(text=SW.link_again(items)), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and len(said["text"]) < 1000
    assert said["text"].startswith("Couldn't put back 50000 links: scripts/aaa")
    assert said["text"].endswith(" and 49997 more. Create them again.")
    assert SW.link_again(NAMED * 2) == ("Couldn't put back 2 links: scripts/daily.sh -> backup.sh, "
                                        "scripts/daily.sh -> backup.sh. Create them again.")
