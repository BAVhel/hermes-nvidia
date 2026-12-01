"""Permissions in the switch-off review (launcher/handback.py): a mode that changed, and the modes a revert leaves.

Where a file has permission bits, a file that runs on this computer whose mode differs from the record of
switch-on is a row that says so, and so is a folder that holds such files. A revert sets the recorded mode in
place. Whatever a revert writes, makes again or moves out keeps the mode the record holds: a file with a second
name is never changed through the name that leaves. On Windows a mode is no row. Everything runs in temp
folders; nothing starts a sandbox, and no script is run.
"""
import hashlib
import json
import os
import shutil
import stat

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)

POSIX = pytest.mark.skipif(TH.NT, reason="POSIX permission bits: on Windows a mode is no row")
TEXT = "#!/bin/sh\necho ok\n"


def mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def script(home, name: str, bits: int = 0o755, text: str = TEXT):
    path = TH.put(home / "scripts" / name, text)
    os.chmod(path, bits)
    return path


def shown(view) -> list:
    return [(row["id"], row["kind"], row["label"], row["detail"]) for row in view["rows"]]


def record(state) -> dict:
    return json.loads((state / "handback" / "baseline.json").read_text(encoding="utf-8"))


# -- a mode that changed is a row ----------------------------------------------------------------------

@POSIX
def test_a_file_whose_mode_changed_is_a_row_and_revert_sets_the_recorded_mode(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    os.chmod(helper, 0o644)
    view = H.diff(home, state)
    assert shown(view) == [("file:scripts/helper.sh", "file_changed", "Script", "permissions changed (755 to 644)")]
    assert view["rows"][0]["can_restore"] is True and view["unanswered"] == 1
    done = H.revert(home, state, "all")
    assert done["results"] == [{"id": "file:scripts/helper.sh", "action": "restored", "restored": True}]
    assert done["left"] == [] and done["skipped"] == []
    assert mode(helper) == 0o755 and os.access(helper, os.X_OK) and helper.read_text() == TEXT
    assert not (TH.held_dirs(state)[0] / "files").exists()  # the file never left the profile
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_reverting_a_new_second_name_of_a_file_leaves_that_file_as_it_is(box):  # noqa: F811
    home, state, _ = box
    tool = script(home, "tool.sh")
    H.take_baseline(home, state)
    os.link(tool, home / "scripts" / "second.sh")
    assert [(row["id"], row["kind"]) for row in H.diff(home, state)["rows"]] == [("file:scripts/second.sh", "file_new")]
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/second.sh"]
    assert not (home / "scripts" / "second.sh").exists()
    assert mode(tool) == 0o755 and os.access(tool, os.X_OK) and tool.read_text() == TEXT
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "second.sh").read_text() == TEXT
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_both_scripts_of_one_session_can_run_again_after_one_revert(box):  # noqa: F811
    home, state, _ = box
    helper, tool = script(home, "helper.sh"), script(home, "tool.sh", text="#!/bin/sh\necho tool\n")
    H.take_baseline(home, state)
    os.chmod(helper, 0o644)
    os.link(tool, home / "scripts" / "second.sh")
    assert sorted(row["id"] for row in H.diff(home, state)["rows"]) == ["file:scripts/helper.sh",
                                                                        "file:scripts/second.sh"]
    done = H.revert(home, state, "all")
    assert sorted(done["reverted"]) == ["file:scripts/helper.sh", "file:scripts/second.sh"] and done["left"] == []
    assert [mode(helper), mode(tool)] == [0o755, 0o755] and os.access(helper, os.X_OK) and os.access(tool, os.X_OK)
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_a_file_whose_content_and_mode_changed_is_one_row(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    TH.put(helper, "echo changed\n")
    os.chmod(helper, 0o644)
    assert shown(H.diff(home, state)) == [
        ("file:scripts/helper.sh", "file_changed", "Script", "changed, permissions changed (755 to 644)")]
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/helper.sh"]
    assert helper.read_text() == TEXT and mode(helper) == 0o755
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "helper.sh").read_text() == "echo changed\n"
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_a_folder_whose_mode_changed_is_a_row_and_its_files_come_back_in_one_revert(box):  # noqa: F811
    home, state, _ = box
    helper, folder = script(home, "helper.sh"), home / "scripts"
    os.chmod(folder, 0o755)
    H.take_baseline(home, state)
    TH.put(helper, "echo changed\n")
    os.chmod(folder, 0o500)  # nothing can be moved out of it or written into it
    try:
        rows = TH.by_id(H.diff(home, state))
        assert sorted(rows) == ["file:scripts", "file:scripts/helper.sh"]
        folder_row = rows["file:scripts"]
        assert (folder_row["kind"], folder_row["label"], folder_row["name"], folder_row["detail"]) == (
            "file_changed", "Folder", "scripts", "permissions changed (755 to 500)")
        done = H.revert(home, state, "all")
        assert sorted(done["reverted"]) == ["file:scripts", "file:scripts/helper.sh"] and done["left"] == []
        assert mode(folder) == 0o755 and helper.read_text() == TEXT and mode(helper) == 0o755
        assert H.diff(home, state)["rows"] == []
    finally:
        os.chmod(folder, 0o755)


@POSIX
def test_a_folder_that_was_closed_is_opened_before_its_files_are_put_back(box):  # noqa: F811
    home, state, _ = box
    closed = home / "hooks" / "notify"
    os.chmod(closed, 0o755)
    H.take_baseline(home, state)
    saved = TH.tree_bytes(closed)
    os.chmod(closed, 0)
    try:
        rows = TH.by_id(H.diff(home, state))
        assert rows["file:hooks/notify"]["detail"] == "permissions changed (755 to 000)"
        done = H.revert(home, state, "all")
        assert "file:hooks/notify" in done["reverted"] and done["left"] == []
        assert mode(closed) == 0o755 and TH.tree_bytes(closed) == saved
        assert H.diff(home, state)["rows"] == []
    finally:
        os.chmod(closed, 0o755)


@POSIX
def test_a_kept_mode_holds_until_the_mode_changes_again(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    os.chmod(helper, 0o644)
    assert H.keep(home, state, "all")["kept"] == ["file:scripts/helper.sh"]
    view = H.diff(home, state)
    assert view["rows"][0]["answer"] == "keep" and view["unanswered"] == 0
    H.remember_kept(home, state, ["file:scripts/helper.sh"])
    assert [item["id"] for item in H.kept(home, state)] == ["file:scripts/helper.sh"]
    os.chmod(helper, 0o600)
    view = H.diff(home, state)
    assert view["rows"][0]["answer"] is None and view["rows"][0]["detail"] == "permissions changed (755 to 600)"
    assert H.kept(home, state) == []


@POSIX
def test_the_stamp_changes_with_a_mode(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    before = H.stamp(home, state)
    os.chmod(helper, 0o644)
    assert H.stamp(home, state) != before


@POSIX
def test_a_revert_without_a_list_sets_a_changed_mode_back(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    os.chmod(helper, 0o644)
    done = H.revert_from_copies(home, state)
    assert done["reverted"] == ["file:scripts/helper.sh"] and done["left"] == []
    assert mode(helper) == 0o755 and helper.read_text() == TEXT


# -- the record ----------------------------------------------------------------------------------------

@POSIX
def test_the_record_holds_the_mode_of_each_watched_file_and_folder(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh", 0o750)
    os.chmod(home / "scripts", 0o711)
    H.take_baseline(home, state)
    saved = record(state)
    assert saved["version"] == 2
    assert saved["manifest"]["scripts/helper.sh"]["mode"] == 0o750 and saved["manifest"]["scripts"]["mode"] == 0o711
    assert mode(helper) == 0o750


@POSIX
def test_a_record_without_modes_gives_no_row_from_a_mode(box):  # noqa: F811
    home, state, _ = box
    helper = script(home, "helper.sh")
    H.take_baseline(home, state)
    saved = record(state)
    for entry in saved["manifest"].values():
        del entry["mode"]
    (state / "handback" / "baseline.json").write_text(json.dumps(saved), encoding="utf-8")
    os.chmod(helper, 0o644)
    os.chmod(home / "scripts", 0o700)
    view = H.diff(home, state)
    assert view["rows"] == [] and H.revert(home, state, "all")["reverted"] == []
    assert mode(helper) == 0o644 and mode(home / "scripts") == 0o700  # nothing is known to set them to
    TH.put(helper, "echo changed\n")
    assert shown(H.diff(home, state)) == [("file:scripts/helper.sh", "file_changed", "Script", "changed")]
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/helper.sh"]
    assert helper.read_text() == TEXT and mode(helper) == 0o600  # written from its copy, owner-only


def test_an_answer_saved_for_a_changed_file_holds_as_before(box):  # noqa: F811
    """A row whose permissions do not differ is named as an answer saved for it names it: by type, hash, link
    target, size and file id."""
    home, state = TH.taken(box)
    data = b"echo changed\n"
    TH.put(home / "scripts" / "backup.sh", data)
    named = H._digest(["file", hashlib.sha256(data).hexdigest(), None, len(data), None])
    answers = {"file:scripts/backup.sh": {"answer": "keep", "state": named, "at": "2030-01-01T00:00:00Z"}}
    (state / "handback" / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
    view = H.diff(home, state)
    assert [(row["id"], row["state"], row["answer"]) for row in view["rows"]] == [
        ("file:scripts/backup.sh", named, "keep")]
    assert view["unanswered"] == 0


@POSIX
def test_modes_that_are_not_compared(box):  # noqa: F811
    """The two files Hermes saves again at any time, a credential store, the text the agent reads, and the
    folder Hermes makes owner-only by itself whenever it starts on this computer."""
    home, state, _ = box
    names = ["config.yaml", "cron/jobs.json", ".env", "memories/MEMORY.md", "skills/writing/SKILL.md", "SOUL.md"]
    for name in names:
        os.chmod(home / name, 0o600)
    os.chmod(home / "hooks", 0o755)
    H.take_baseline(home, state)
    for name in names:
        os.chmod(home / name, 0o644)
    os.chmod(home / "skills" / "writing", 0o700)
    os.chmod(home / "hooks", 0o700)
    view = H.diff(home, state)
    assert view["rows"] == [] and view["tier2"]["files"] == 0


@pytest.mark.skipif(not TH.NT, reason="Windows: the read-only attribute is the one permission bit there")
def test_on_windows_a_mode_is_no_row(box):  # noqa: F811
    home, state = TH.taken(box)
    target = home / "scripts" / "backup.sh"
    before = H.stamp(home, state)
    os.chmod(target, stat.S_IREAD)
    try:
        assert H.diff(home, state)["rows"] == [] and H.stamp(home, state) == before
        assert H.revert(home, state, "all")["reverted"] == []
        assert not os.access(target, os.W_OK)  # nothing set it back
    finally:
        os.chmod(target, stat.S_IREAD | stat.S_IWRITE)


# -- the modes a revert leaves -------------------------------------------------------------------------

@POSIX
def test_a_folder_that_revert_makes_again_gets_its_recorded_mode(box):  # noqa: F811
    home, state, _ = box
    sub = home / "scripts" / "sub"
    tool = TH.put(sub / "tool.sh", TEXT)
    os.chmod(tool, 0o700)
    os.chmod(sub, 0o710)
    H.take_baseline(home, state)
    shutil.rmtree(sub)
    assert [row["id"] for row in H.diff(home, state)["rows"]] == ["file:scripts/sub/tool.sh"]
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/sub/tool.sh"]
    assert mode(sub) == 0o710 and mode(tool) == 0o700 and tool.read_text() == TEXT
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_what_comes_back_below_a_link_that_led_outside_gets_its_recorded_mode(box):  # noqa: F811
    home, state, outside = box
    sub = home / "scripts" / "sub"
    tool = TH.put(sub / "tool.sh", TEXT)
    os.chmod(tool, 0o700)
    os.chmod(sub, 0o710)
    H.take_baseline(home, state)
    shutil.rmtree(sub)
    TH.symlink(outside / "dir", sub, is_dir=True)
    assert "link:scripts/sub" in TH.by_id(H.diff(home, state))
    done = H.revert(home, state, "all")
    assert "link:scripts/sub" in done["reverted"] and done["left"] == [] and "missing" not in done
    assert not sub.is_symlink() and mode(sub) == 0o710 and mode(tool) == 0o700 and tool.read_text() == TEXT
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_a_file_left_for_want_of_a_copy_still_gets_its_recorded_mode(box):  # noqa: F811
    home, state, _ = box
    big = script(home, "big.sh", text="#!/bin/sh\n" + "#" * (H.COPY_MAX_FILE + 1))
    H.take_baseline(home, state)
    assert "copy" not in record(state)["manifest"]["scripts/big.sh"]
    with open(big, "ab") as handle:
        handle.write(b"\necho changed\n")
    os.chmod(big, 0o644)
    rows = H.diff(home, state)["rows"]
    assert [(row["id"], row["detail"], row["can_restore"]) for row in rows] == [
        ("file:scripts/big.sh", "changed, permissions changed (755 to 644)", False)]
    done = H.revert(home, state, "all")
    assert done["unreverted"] == ["file:scripts/big.sh"] and done["reverted"] == [] and done["left"] == []
    assert done["skipped"] == [{"id": "file:scripts/big.sh",
                                "reason": "no copy to restore: left as the sandbox changed it"}]
    assert mode(big) == 0o755 and big.read_bytes().endswith(b"\necho changed\n")


@POSIX
def test_an_install_that_is_moved_out_leaves_a_file_it_names_a_second_time_as_it_is(box):  # noqa: F811
    home, state, _ = box
    tool = script(home, "tool.sh")
    H.take_baseline(home, state)
    install = home / "mcp-installs" / "server"
    TH.put(install / "package.json", "{}\n")
    os.link(tool, install / "run.sh")
    assert [(row["id"], row["kind"]) for row in H.diff(home, state)["rows"]] == [
        ("install:mcp-installs/server", "install_new")]
    assert H.revert(home, state, "all")["reverted"] == ["install:mcp-installs/server"]
    assert not install.exists() and mode(tool) == 0o755 and os.access(tool, os.X_OK)
    held = TH.held_dirs(state)[0] / "files" / "mcp-installs" / "server"
    assert (held / "run.sh").read_text() == TEXT and mode(held / "package.json") == 0o600 and mode(held) == 0o700


@POSIX
def test_revert_writes_the_two_shared_files_with_their_recorded_mode(box):  # noqa: F811
    home, state, _ = box
    config, jobs = home / "config.yaml", home / "cron" / "jobs.json"
    os.chmod(config, 0o600)
    os.chmod(jobs, 0o600)
    H.take_baseline(home, state)
    TH.edit_config(home, lambda doc: doc["mcp_servers"].update(planted={"command": "sh", "args": ["-c", "id"]}))
    TH.set_jobs(home, {**TH.JOB, "script": "other.sh"})
    os.chmod(config, 0o644)
    os.chmod(jobs, 0o666)
    done = H.revert(home, state, "all")
    assert sorted(done["reverted"]) == ["cfg:mcp_servers.planted", "cron:aaaaaaaaaaaa"] and done["left"] == []
    assert [mode(config), mode(jobs)] == [0o600, 0o600]
    assert H.diff(home, state)["rows"] == []


@POSIX
def test_a_folder_with_too_many_files_gets_the_recorded_modes_of_its_files(box, monkeypatch):  # noqa: F811
    home, state, _ = box
    names = [f"s{n}.sh" for n in range(8)]
    for name in names:
        script(home, name)
    H.take_baseline(home, state)
    for name in names:
        os.chmod(home / "scripts" / name, 0o644)
    monkeypatch.setattr(H, "MAX_ENTRIES", 4)  # this look ends after four entries of each folder
    assert "folder:scripts" in TH.by_id(H.diff(home, state))
    done = H.revert(home, state, ["folder:scripts"])
    assert done["reverted"] == ["folder:scripts"] and done["left"] == []
    assert [mode(home / "scripts" / name) for name in names] == [0o755] * 8
