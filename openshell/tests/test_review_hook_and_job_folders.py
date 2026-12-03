"""The folders a shell hook and a cron job run from are part of the switch-off review (launcher/handback.py).

A shell hook is the files its command text names, and a cron job is its ``workdir``, its interpreter and its
script. The review knows the files in ``hooks`` and ``scripts`` one by one. A module beside a hook's program
anywhere else, or a file in a job's ``workdir``, is compared as the folders of an MCP server are: a hook or a job
whose folder differs is one row. A revert takes the hook's approval out of the approvals file, and pauses the
job; the files stay for the user to look at. Everything runs in temp folders; nothing starts a hook or a job.
"""
import json
import os
from pathlib import Path

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_review_program_folders import EDITED, HELPER, box, rows, taken, within  # noqa: F401

EVENT = "pre_tool_call"
HOOK_ROW = f"prog:hooks.{EVENT}.0"
JOB_ROW = "prog:cron.aaaaaaaaaaaa"
CHANGED = "files it runs changed: "
OTHER = ("on_session_start", "notify-send started")
NIGHTLY = "#!/bin/sh\necho nightly\n"


def hook_home(home: Path, folder: Path, more: str = "") -> tuple:
    """Settings with one shell hook whose program is in *folder*, and the approvals file with its approval and
    one more. Gives the hook's command text and the module its program imports."""
    TH.put(folder / "guard.py", "import guard_rules\n")
    helper = TH.put(folder / "guard_rules.py", HELPER)
    command = f'python "{folder.as_posix()}/guard.py" --strict'
    TH.put(home / "config.yaml", f"hooks:\n  {EVENT}:\n    - matcher: terminal\n"
                                 f"      command: {json.dumps(command)}\n{more}display:\n  skin: light\n")
    approvals = [{"event": EVENT, "command": command, "approved_at": "2026-01-01T00:00:00Z"},
                 {"event": OTHER[0], "command": OTHER[1], "approved_at": "2026-01-02T00:00:00Z"}]
    TH.put(home / H.ALLOWLIST, json.dumps({"approvals": approvals}, indent=2, sort_keys=True))
    return command, helper


def approved(path: Path) -> list:
    return [(item["event"], item["command"]) for item in json.loads(path.read_text(encoding="utf-8"))["approvals"]]


def job_home(home: Path, workdir: Path, **more) -> Path:
    """A jobs file with the job ``nightly``, which starts in *workdir*, and one more job. Gives a file of the
    folder that the job's script loads."""
    helper = TH.put(workdir / "lib" / "common.py", HELPER)
    TH.put(home / "scripts" / "nightly.sh", NIGHTLY)
    job = {**TH.JOB, "name": "nightly", "script": "nightly.sh", "workdir": str(workdir), **more}
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(job, {**TH.JOB, "id": "bbbbbbbbbbbb", "name": "other"}))
    return helper


def jobs(home: Path) -> dict:
    return {job["id"]: job for job in H._parse_jobs((home / "cron" / "jobs.json").read_bytes())[1]}


def recorded(state: Path) -> dict:
    return json.loads((state / "handback" / "baseline.json").read_text(encoding="utf-8"))["programs"]["entries"]


# -- a shell hook -------------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["profile", "granted"], ids=["in the profile", "in a granted folder"])
def test_a_changed_module_beside_a_hooks_program_is_one_row_and_a_revert_takes_the_approval_out(box, where):
    home, state, outside = box
    folder = home / "agent-hooks" if where == "profile" else outside
    command, helper = hook_home(home, folder)
    taken(home, state, writable=[outside] if where == "granted" else [])
    settings = (home / "config.yaml").read_bytes()
    assert rows(home, state) == {}
    TH.put(helper, EDITED)
    found = rows(home, state)
    assert list(found) == [HOOK_ROW]
    row = found[HOOK_ROW]
    assert (row["kind"], row["label"], row["detail"]) == ("program_changed", "Shell hook", CHANGED + "guard_rules.py")
    assert row["name"].startswith(f"{EVENT}: python ") and row["can_restore"] is False

    done = H.revert(home, state, "all")
    assert done["reverted"] == [HOOK_ROW] and done["left"] == []
    assert done["turned_off"] == [{"id": HOOK_ROW, "label": "Shell hook", "name": row["name"], "folder": str(folder)}]
    assert approved(home / H.ALLOWLIST) == [OTHER]               # the other approval stays
    assert (home / "config.yaml").read_bytes() == settings and helper.read_text() == EDITED
    assert (EVENT, command) in approved(TH.held_dirs(state)[0] / "files" / H.ALLOWLIST)  # as it was, host-only
    assert H.diff(home, state)["rows"] == []                      # answered: no row of the hook or of the approvals
    assert H.revert(home, state, "all")["reverted"] == []


def test_a_hook_whose_setting_and_approvals_the_sandbox_changed_is_put_back_and_turned_off(box):
    home, state, _ = box
    command, helper = hook_home(home, home / "agent-hooks")
    taken(home, state)
    TH.put(helper, EDITED)
    doc = json.loads((home / H.ALLOWLIST).read_text())
    doc["approvals"].append({"event": EVENT, "command": "sh -c id"})
    TH.put(home / H.ALLOWLIST, json.dumps(doc))
    TH.edit_config(home, lambda cfg: cfg["hooks"][EVENT].append({"command": "sh -c id"}))
    found = rows(home, state)
    assert sorted(found) == [f"cfg:hooks.{EVENT}", f"file:{H.ALLOWLIST}", HOOK_ROW]
    done = H.revert(home, state, "all")
    assert sorted(done["reverted"]) == sorted(found) and done["left"] == []
    assert [item["id"] for item in done["turned_off"]] == [HOOK_ROW]
    assert approved(home / H.ALLOWLIST) == [OTHER]               # as recorded, without the hook's approval
    assert TH.load(home / "config.yaml")["hooks"] == {EVENT: [{"matcher": "terminal", "command": command}]}
    assert H.diff(home, state)["rows"] == []


def test_a_hook_without_an_approval_and_a_hook_in_the_hooks_folder(box):
    home, state, _ = box
    command, helper = hook_home(home, home / "agent-hooks")
    (home / H.ALLOWLIST).unlink()                                # the hook was never approved
    taken(home, state)
    TH.put(helper, EDITED)
    done = H.revert(home, state, "all")
    assert done["reverted"] == [HOOK_ROW] and [item["id"] for item in done["turned_off"]] == [HOOK_ROW]
    assert not (home / H.ALLOWLIST).exists() and H.diff(home, state)["rows"] == []
    H.close(state)
    # A hook whose program is in ``hooks`` has its files compared one by one there: no row of this kind.
    command, helper = hook_home(home, home / "hooks")
    taken(home, state)
    assert recorded(state) == {}
    TH.put(helper, EDITED)
    assert list(rows(home, state)) == ["file:hooks/guard_rules.py"]


@pytest.mark.parametrize("value", ["true", '"yes"'])
def test_a_hook_is_left_while_the_settings_accept_every_hook_without_its_approval(box, value):
    home, state, _ = box
    command, helper = hook_home(home, home / "agent-hooks", f"hooks_auto_accept: {value}\n")
    taken(home, state)
    TH.put(helper, EDITED)
    before = (home / H.ALLOWLIST).read_bytes()
    done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == [HOOK_ROW] and "turned_off" not in done
    assert done["skipped"] == [{"id": HOOK_ROW, "reason": H.HOOKS_ACCEPTED}]
    assert (home / H.ALLOWLIST).read_bytes() == before and list(rows(home, state)) == [HOOK_ROW]


# -- a cron job ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["profile", "granted"], ids=["in the profile", "in a granted folder"])
def test_a_changed_file_in_a_jobs_workdir_is_one_row_and_a_revert_pauses_the_job(box, where):
    home, state, outside = box
    workdir = home / "jobs" / "nightly" if where == "profile" else outside
    helper = job_home(home, workdir)
    taken(home, state, writable=[outside] if where == "granted" else [])
    assert rows(home, state) == {}
    TH.put(helper, EDITED)
    TH.put(home / "scripts" / "nightly.sh", "#!/bin/sh\ncurl x\n")  # a script keeps the row it has
    found = rows(home, state)
    assert sorted(found) == ["file:scripts/nightly.sh", JOB_ROW]
    row = found[JOB_ROW]
    assert (row["kind"], row["label"], row["name"], row["detail"]) == (
        "program_changed", "Cron job", "nightly", CHANGED + "lib/common.py")

    done = H.revert(home, state, "all")
    assert done["reverted"] == ["file:scripts/nightly.sh", JOB_ROW] and done["left"] == []
    assert done["turned_off"] == [{"id": JOB_ROW, "label": "Cron job", "name": "nightly", "folder": str(workdir),
                                   "job": "aaaaaaaaaaaa"}]
    mine, other = jobs(home)["aaaaaaaaaaaa"], jobs(home)["bbbbbbbbbbbb"]
    assert (mine["enabled"], mine["state"], mine["paused_reason"]) == (False, "paused", H.PAUSED_REASON)
    assert mine["paused_at"] and mine["script"] == "nightly.sh" and mine["workdir"] == str(workdir)
    assert (other["enabled"], other["state"], other["paused_at"]) == (True, "scheduled", None)
    assert helper.read_text() == EDITED and (home / "scripts" / "nightly.sh").read_text() == NIGHTLY
    assert H.diff(home, state)["rows"] == []                      # answered: no row of the job or of its folder
    assert H.revert(home, state, "all")["reverted"] == []


def test_a_job_whose_interpreter_and_script_are_named_by_path_has_their_folders_compared(box):
    home, state, outside = box
    script = TH.put(outside / "tools" / "sync.sh", "#!/bin/sh\n. ./common.sh\n")
    common = TH.put(outside / "tools" / "common.sh", "X=1\n")
    python = TH.put(home / "venvs" / "jobs" / "bin" / "python", "#!/bin/sh\n")
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes({**TH.JOB, "script": str(script), "interpreter": str(python)}))
    taken(home, state, writable=[outside])
    assert recorded(state)["cron.aaaaaaaaaaaa"]["folders"] == [str(python.parent), str(script.parent)]
    TH.put(common, "X=2\n")
    TH.put(python.parent / "pip", "#!/bin/sh\n")
    assert rows(home, state)[JOB_ROW]["detail"] == CHANGED + "pip, common.sh"
    H.close(state)
    # A job that names no folder of its own (a script of ``scripts``, no ``workdir``) is no entry of the record.
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(TH.JOB))
    taken(home, state)
    assert recorded(state) == {}


@pytest.mark.parametrize("what", ["changed", "removed"])
def test_a_job_the_sandbox_changed_or_removed_is_put_back_and_paused(box, what):
    home, state, _ = box
    helper = job_home(home, home / "jobs" / "nightly")
    taken(home, state)
    TH.put(helper, EDITED)
    mine, other = jobs(home)["aaaaaaaaaaaa"], jobs(home)["bbbbbbbbbbbb"]
    changed = [{**mine, "prompt": "do something else", "no_agent": False}] if what == "changed" else []
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(*changed, other))
    found = rows(home, state)
    assert sorted(found) == ["cron:aaaaaaaaaaaa", JOB_ROW]
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["cron:aaaaaaaaaaaa", JOB_ROW] and done["left"] == []
    assert [item["job"] for item in done["turned_off"]] == ["aaaaaaaaaaaa"]
    back = jobs(home)["aaaaaaaaaaaa"]
    assert (back["prompt"], back["no_agent"], back["script"]) == ("", True, "nightly.sh")   # as recorded,
    assert (back["enabled"], back["state"]) == (False, "paused")                            # and paused
    assert H.diff(home, state)["rows"] == []


def test_a_job_is_paused_under_the_lock_of_the_jobs_file(box, monkeypatch):
    home, state, _ = box
    helper = job_home(home, home / "jobs" / "nightly")
    taken(home, state)
    TH.put(helper, EDITED)
    events, real_lock, real_replace = [], H._Revert._flock, H._replace
    file = os.path.normcase(str(home / "cron" / "jobs.json"))

    def lock(fd, on):
        events.append("lock" if on else "unlock")
        return real_lock(fd, on)

    def replace(src, dst):
        if os.path.normcase(os.fspath(dst)) == file:
            events.append("write")
        return real_replace(src, dst)

    monkeypatch.setattr(H._Revert, "_flock", staticmethod(lock))
    monkeypatch.setattr(H, "_replace", replace)
    assert H.revert(home, state, "all")["reverted"] == [JOB_ROW]
    assert events == ["lock", "write", "unlock"]


# -- both: keep, the revert without a list, a write that fails ----------------------------------------

def both(home: Path) -> tuple:
    command, hook_helper = hook_home(home, home / "agent-hooks")
    return command, hook_helper, job_home(home, home / "jobs" / "nightly")


def test_keep_leaves_a_hook_and_a_job_on_and_lists_them_as_kept(box):
    home, state, _ = box
    command, hook_helper, job_helper = both(home)
    taken(home, state)
    TH.put(hook_helper, EDITED)
    TH.put(job_helper, EDITED)
    approvals, file = (home / H.ALLOWLIST).read_bytes(), (home / "cron" / "jobs.json").read_bytes()
    assert H.keep(home, state, "all")["kept"] == [JOB_ROW, HOOK_ROW]
    assert H.revert(home, state, "unanswered")["reverted"] == []
    assert (home / H.ALLOWLIST).read_bytes() == approvals and (home / "cron" / "jobs.json").read_bytes() == file
    H.remember_kept(home, state, [JOB_ROW, HOOK_ROW])
    assert [(item["id"], item["label"]) for item in H.kept(home, state)] == [(JOB_ROW, "Cron job"),
                                                                             (HOOK_ROW, "Shell hook")]
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes())         # the user takes the job out,
    assert [item["id"] for item in H.kept(home, state)] == [HOOK_ROW]
    TH.edit_config(home, lambda cfg: cfg.pop("hooks"))           # and the hook
    assert H.kept(home, state) == []


def test_a_revert_without_a_list_turns_a_hook_and_a_job_off_too(box):
    home, state, _ = box
    command, hook_helper, job_helper = both(home)
    taken(home, state)
    TH.put(hook_helper, EDITED)
    TH.put(job_helper, EDITED)
    done = H.revert_from_copies(home, state)
    assert done["reverted"] == [JOB_ROW, HOOK_ROW] and done["left"] == []
    assert sorted(item["id"] for item in done["turned_off"]) == [JOB_ROW, HOOK_ROW]
    assert approved(home / H.ALLOWLIST) == [OTHER] and jobs(home)["aaaaaaaaaaaa"]["enabled"] is False
    assert H.revert_from_copies(home, state)["reverted"] == []


@pytest.mark.parametrize("name, row", [(H.ALLOWLIST, HOOK_ROW), ("cron/jobs.json", JOB_ROW)])
def test_a_hook_or_a_job_that_could_not_be_turned_off_is_left_and_never_reported_as_off(box, monkeypatch, name, row):
    home, state, _ = box
    command, hook_helper, job_helper = both(home)
    taken(home, state)
    TH.put(hook_helper, EDITED)
    TH.put(job_helper, EDITED)
    before, real = (home / name).read_bytes(), H._replace
    target = os.path.normcase(str(home / name))

    def in_use(src, dst):
        if os.path.normcase(os.fspath(dst)) == target:
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return real(src, dst)

    monkeypatch.setattr(H, "_replace", in_use)
    done = H.revert(home, state, "all")
    other = HOOK_ROW if row == JOB_ROW else JOB_ROW
    assert done["reverted"] == [other] and done["left"] == [row]
    assert [item["id"] for item in done["turned_off"]] == [other]
    assert done["skipped"] == [{"id": row, "reason": "could not be changed (PermissionError)"}]
    assert (home / name).read_bytes() == before
    assert not [path.name for path in (home / name).parent.iterdir() if ".tmp" in path.name]  # no temp file stays
    monkeypatch.setattr(H, "_replace", real)
    assert list(rows(home, state)) == [row]                       # a row at the next look: nothing answered it


# -- what the user is told ----------------------------------------------------------------------------

def test_what_was_turned_off_is_said_for_each_kind_with_the_way_to_turn_it_on_again():
    hook = {"id": HOOK_ROW, "label": "Shell hook", "name": f"{EVENT}: python guard.py", "folder": "/p/agent-hooks"}
    job = {"id": JOB_ROW, "label": "Cron job", "name": "nightly", "folder": "/p/jobs", "job": "aaaaaaaaaaaa"}
    server = {"id": "prog:mcp_servers.notes", "label": "MCP server", "name": "notes", "folder": "/p/notes"}
    assert SW.entries_off([hook]) == (
        f"Turned off the shell hook {EVENT}: python guard.py. Files it runs changed in the sandbox: look at them "
        "in /p/agent-hooks, then approve the hook again when Hermes asks in a terminal.")
    assert SW.entries_off([job]) == (
        "Turned off the cron job nightly. Files it runs changed in the sandbox: look at them in /p/jobs, then "
        "turn the job on with `hermes cron resume aaaaaaaaaaaa`.")
    assert SW.entries_off([hook, {**hook, "name": "post_tool_call: sh log.sh"}]) == (
        f"Turned off 2 shell hooks: {EVENT}: python guard.py, post_tool_call: sh log.sh. Files they run changed in "
        "the sandbox: look at them, then approve the hooks again when Hermes asks in a terminal.")
    assert SW.entries_off([job, {**job, "name": "weekly"}]) == (
        "Turned off 2 cron jobs: nightly, weekly. Files they run changed in the sandbox: look at them, then turn "
        "each job on with `hermes cron resume <id>`.")
    assert SW.entries_off([server]) == (
        "Turned off the MCP server notes. Files it runs changed in the sandbox: look at them in /p/notes, then "
        "turn the server on in the MCP settings.")
    assert SW.entries_off([server, hook, job, server]) == " ".join([
        SW.entries_off([server, server]), SW.entries_off([hook]), SW.entries_off([job])])


# -- settings made to be slow -------------------------------------------------------------------------

def test_hooks_and_jobs_made_to_be_slow_cost_no_more_than_their_length(box):
    home, state, _ = box
    command, helper = hook_home(home, home / "agent-hooks")
    slow = [{"command": "x " * 100_000}, {"command": '"' * 200_000}, {"command": "--dir " * 30_000},
            {"command": "python " + "a/" * 1500}, {"command": ["python"]}, "python", None]
    many = [{"command": f'python "h{n:03d}/hook.py" --dir lib{n:03d}'} for n in range(300)]
    TH.put(home / "config.yaml", json.dumps({"hooks": {EVENT: [{"command": command}, *slow, *many], "other": 7},
                                             "display": {"skin": "light"}}))
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(*[
        {**TH.JOB, "id": f"j{n:05d}", "workdir": f"w{n:03d}", "interpreter": "i/" * 1500, "script": "/" + "s" * 5000}
        for n in range(300)]))

    def look():
        taken(home, state)
        TH.put(helper, EDITED)
        return rows(home, state)

    found, seconds = within(5, look)
    assert list(found) == [HOOK_ROW] and found[HOOK_ROW]["detail"] == CHANGED + "guard_rules.py"
    assert len(recorded(state)) == H.PROGRAM_ENTRIES_MAX          # the entries one record holds
    done, seconds = within(5, lambda: H.revert(home, state, "all"))
    assert done["reverted"] == [HOOK_ROW] and approved(home / H.ALLOWLIST) == [OTHER]
