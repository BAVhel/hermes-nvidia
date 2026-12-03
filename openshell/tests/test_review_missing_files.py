"""A file the profile had when its sandbox was switched on, that is not back after a revert because no copy of
it was kept: the answer names it, whichever row it belongs to (a file the sandbox removed, a file below a link out
of the profile, a file of a folder with more files than one listing takes)."""
import os
import shutil
import threading

import test_handback as TH
import test_handback_wiring as TW
from openshell import launcher_cli as CLI
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)
from test_pins import _serve_args, layout, serve, writes  # noqa: F401  (fixtures the switch fixtures build on)
from test_review_link_files import LARGE, SMALL, recorded
from test_switch_flow import OUTER, FakeService, _on, _request, _routes, _serve, env  # noqa: F401

ROW, FOLDER = "file:scripts/large.sh", "folder:scripts"
ONE = "Couldn't put back 1 file (no copy was kept): scripts/large.sh."
BACKUP = b"#!/bin/sh\necho backup\n"


def listed(home, state) -> list:
    return [(row["id"], row["kind"], row["can_restore"]) for row in H.diff(home, state)["rows"]]


def result_of(done: dict, row_id: str) -> dict:
    return {item["id"]: item for item in done["results"]}[row_id]


def more_files_than_one_listing_takes(home, monkeypatch) -> None:
    """Sixty new files in ``scripts`` and a listing that takes forty: the folder is one row."""
    for n in range(60):
        TH.put(home / "scripts" / f"aaa_{n:03d}.txt", "x\n")
    monkeypatch.setattr(H, "MAX_ENTRIES", 40)


# -- a file the sandbox removed ---------------------------------------------------------------------------

def test_a_removed_file_without_a_copy_is_named(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    large = TH.put(home / "scripts" / "large.sh", LARGE)
    recorded(home, state, monkeypatch)
    large.unlink()
    assert listed(home, state) == [(ROW, "file_removed", False)]
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == []  # a skip, and nothing of the sandbox's stays
    assert done["skipped"] == [{"id": ROW, "reason": "no copy to restore"}]
    assert done["missing"] == ["scripts/large.sh"] and SW.not_put_back(done["missing"]) == ONE
    assert not large.exists()


def test_a_removed_file_that_has_a_copy_comes_back_and_is_not_named(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    recorded(home, state, monkeypatch)
    (home / "scripts" / "backup.sh").unlink()
    assert listed(home, state) == [("file:scripts/backup.sh", "file_removed", True)]
    done = H.revert(home, state, "all")
    assert done["results"] == [{"id": "file:scripts/backup.sh", "action": "restored", "restored": True}]
    assert "missing" not in done and (home / "scripts" / "backup.sh").read_bytes() == BACKUP


def test_a_removed_file_whose_copy_is_gone_is_named(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    recorded(home, state, monkeypatch)
    (state / "handback" / "base" / "scripts" / "backup.sh").unlink()  # the copy the record names is not there
    (home / "scripts" / "backup.sh").unlink()
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == []
    assert done["skipped"] == [{"id": "file:scripts/backup.sh", "reason": "no copy to restore"}]
    assert done["missing"] == ["scripts/backup.sh"]


def test_a_file_that_two_rows_report_is_named_once(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    kit = home / "scripts" / "kit"
    TH.put(kit / "a.sh", SMALL)
    TH.put(kit / "big.sh", LARGE)
    recorded(home, state, monkeypatch)
    shutil.rmtree(kit)
    TH.symlink(outside / "dir", kit, is_dir=True)
    assert "file:scripts/kit/big.sh" in TH.by_id(H.diff(home, state))  # the link's row and a row of its own
    done = H.revert(home, state, "all")
    assert done["missing"] == ["scripts/kit/big.sh"]
    assert SW.not_put_back(done["missing"]) == "Couldn't put back 1 file (no copy was kept): scripts/kit/big.sh."


def test_many_removed_files_without_a_copy_are_named_within_seconds(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    for n in range(300):
        TH.put(home / "scripts" / "many" / f"s{n:03d}.sh", LARGE)
    recorded(home, state, monkeypatch)
    shutil.rmtree(home / "scripts" / "many")
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(H.revert(home, state, "all")), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and answer["reverted"] == [] and answer["left"] == []
    assert answer["missing"] == [f"scripts/many/s{n:03d}.sh" for n in range(300)]
    assert SW.not_put_back(answer["missing"]) == (
        "Couldn't put back 300 files (no copy was kept): scripts/many/s000.sh, scripts/many/s001.sh, "
        "scripts/many/s002.sh and 297 more.")


def test_a_switch_off_names_a_removed_file_without_a_copy(env, monkeypatch, capsys):  # noqa: F811
    lay = env["layout"]
    TW._user_home(lay)
    large = TH.put(lay.home / "scripts" / "large.sh", LARGE)
    recorded(lay.home, lay.state_dir, monkeypatch)
    large.unlink()
    routes = _routes(env, monkeypatch, [])
    status, payload, _ = TW._off(routes, "revert")
    assert status == 200 and payload["handback"]["reverted"] == []
    assert payload["handback"]["missing"] == ["scripts/large.sh"]
    assert payload["handback"]["problem"] == ONE  # the page
    capsys.readouterr()
    CLI._say_handed_back(lay, payload["handback"], "revert")
    assert f"hermes sandbox: {ONE}" in capsys.readouterr().err  # the command


# -- a folder with more files than one listing takes ------------------------------------------------------

def test_a_folder_row_is_not_restored_when_a_file_without_a_copy_is_gone(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    large = TH.put(home / "scripts" / "large.sh", LARGE)
    recorded(home, state, monkeypatch)
    large.unlink()
    TH.put(home / "scripts" / "backup.sh", "#!/bin/sh\necho changed in the sandbox\n")
    more_files_than_one_listing_takes(home, monkeypatch)
    assert FOLDER in TH.by_id(H.diff(home, state))
    done = H.revert(home, state, "all")
    assert FOLDER in done["reverted"] and done["left"] == []
    assert result_of(done, FOLDER) == {"id": FOLDER, "action": "held", "restored": False}
    assert done["missing"] == ["scripts/large.sh"] and SW.not_put_back(done["missing"]) == ONE
    # What can come back did: the copy is back, the new files are out.
    assert sorted(os.listdir(home / "scripts")) == ["backup.sh"]
    assert (home / "scripts" / "backup.sh").read_bytes() == BACKUP


def test_a_folder_row_is_not_restored_when_a_copy_cannot_be_put_back(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    recorded(home, state, monkeypatch)
    (state / "handback" / "base" / "scripts" / "backup.sh").unlink()  # the copy the record names is not there
    TH.put(home / "scripts" / "backup.sh", "#!/bin/sh\necho changed in the sandbox\n")
    more_files_than_one_listing_takes(home, monkeypatch)
    done = H.revert(home, state, "all")
    assert FOLDER in done["reverted"]
    assert result_of(done, FOLDER) == {"id": FOLDER, "action": "held", "restored": False}
    assert done["missing"] == ["scripts/backup.sh"]


def test_a_folder_row_whose_files_are_all_back_is_restored(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    large = TH.put(home / "scripts" / "large.sh", LARGE)  # no copy is kept of it, and the session leaves it alone
    recorded(home, state, monkeypatch)
    TH.put(home / "scripts" / "backup.sh", "#!/bin/sh\necho changed in the sandbox\n")
    more_files_than_one_listing_takes(home, monkeypatch)
    done = H.revert(home, state, "all")
    assert result_of(done, FOLDER) == {"id": FOLDER, "action": "restored", "restored": True}
    assert "missing" not in done and done["left"] == []
    assert sorted(os.listdir(home / "scripts")) == ["backup.sh", "large.sh"]
    assert (home / "scripts" / "backup.sh").read_bytes() == BACKUP and large.read_bytes() == LARGE
