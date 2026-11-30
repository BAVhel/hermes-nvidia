"""The index of a held folder (``held.json``): what one revert took out of the profile, and the only place that
keeps the sandbox's version of a reminder or of a link. It is on disk before the first change. A revert that cannot
write it changes nothing and says what to do. A revert that cannot write it a second time still names what it
reverted, and the command does not say that nothing was reverted.
Everything runs in temp folders with stand-ins for the service and the launcher; nothing starts a sandbox."""
import errno
import json
import os
import threading

import test_handback as TH
from openshell.launcher import handback as H
from openshell.launcher import switch as SW
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)
from test_handback_wiring import _off, _switched_on, cli  # noqa: F401  (fixture: `hermes -p work sandbox ...`)
from test_held_copy import another_volume, unreadable
from test_switch_flow import _routes, env  # noqa: F401  (the switch fixture)

ROWS = ["cfg:hooks_auto_accept", "cron:aaaaaaaaaaaa", "cron:bbbbbbbbbbbb", "file:scripts/planted.sh"]
TOO_LARGE = os.strerror(errno.EFBIG)
NOT_SAVED = "the sandbox's version could not be saved: free up disk space, then revert again"
BLOCKED = ("Couldn't revert 4 changes: hooks_auto_accept, backup, injected-job and 1 more. The sandbox is stopped. "
           f"The sandbox's versions could not be saved ({TOO_LARGE}): free up disk space, then turn off again, or "
           "keep the changes (--keep).")


def plant(home) -> None:
    """What the sandboxed side left: a reminder changed, a reminder added, a setting and a script."""
    TH.set_jobs(home, {**TH.JOB, "script": "other.sh"}, TH.NEW_JOB)
    TH.put(home / "scripts" / "planted.sh", "#!/bin/sh\necho planted\n")
    TH.edit_config(home, lambda doc: doc.update(hooks_auto_accept=True))


def index_writes(monkeypatch, fails=lambda: False, look=lambda: None) -> list:
    """Every write of a held folder's index goes through here: ``[(what *look* answers, the index)]`` in the
    order of the writes. A write for which *fails* answers yes raises as a file over a size limit does."""
    real, writes = H._write_json, []

    def write_json(path, data):
        if os.path.basename(os.fspath(path)) != "held.json":
            return real(path, data)
        writes.append((look(), json.loads(json.dumps(data))))
        if fails():
            raise OSError(errno.EFBIG, TOO_LARGE, os.fspath(path))
        return real(path, data)

    monkeypatch.setattr(H, "_write_json", write_json)
    return writes


def on_disk(state) -> dict:
    """The index of the one held folder, as the file has it."""
    (folder,) = TH.held_dirs(state)
    return json.loads((folder / "held.json").read_text(encoding="utf-8"))


def job_names(home) -> list:
    return [job["name"] for job in json.loads((home / "cron" / "jobs.json").read_bytes())["jobs"]]


# -- the index is on disk before the first change ----------------------------------------------------------

def test_the_index_is_written_before_the_first_change_and_again_at_the_end(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    before = TH.tier1_state(home)
    plant(home)
    as_left = TH.tree_bytes(home)
    writes = index_writes(monkeypatch, look=lambda: TH.tree_bytes(home))
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == ROWS and done["left"] == [] and "index_error" not in done
    assert len(writes) == 2
    home_then, first = writes[0]
    assert home_then == as_left  # nothing in the profile was changed yet
    assert [(row["id"], row["revert"]) for row in first["rows"]] == [(row_id, "pending") for row_id in ROWS]
    theirs = {row["id"]: row.get("job") for row in first["rows"]}
    assert theirs["cron:aaaaaaaaaaaa"]["script"] == "other.sh"  # the sandbox's version of each reminder
    assert theirs["cron:bbbbbbbbbbbb"] == TH.NEW_JOB and theirs["cfg:hooks_auto_accept"] is None
    assert TH.tier1_state(home) == before
    last = on_disk(state)
    assert last == writes[1][1]
    assert [(row["id"], row["revert"], row["restored"]) for row in last["rows"]] == [(i, "done", True) for i in ROWS]
    assert all(len(row["state"]) == 20 for row in last["rows"])  # the digest the list gave each row stays
    assert last["rows"][2]["action"] == "removed" and last["rows"][2]["job"] == TH.NEW_JOB
    assert last["rows"][0]["held"] == "files/config.yaml" and last["rows"][3]["held"] == "files/scripts/planted.sh"
    assert H.held(state) == [{"dir": TH.held_dirs(state)[0].name, **last}]


def test_the_target_of_a_link_is_in_the_index_before_the_link_is_removed(box, monkeypatch):  # noqa: F811
    home, state, outside = box
    TH.taken(box)
    link = home / "scripts" / "out.sh"
    TH.symlink(outside / "target.txt", link)
    writes = index_writes(monkeypatch, look=lambda: os.path.islink(link))
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["link:scripts/out.sh"] and not os.path.lexists(link)
    assert [there for there, _ in writes] == [True, False]  # written while the link was there, and after
    (first,), (last,) = writes[0][1]["rows"], writes[1][1]["rows"]
    assert first["revert"] == "pending" and first["link"].replace("\\", "/").endswith("outside/target.txt")
    assert last["revert"] == "done" and last["link"] == first["link"] and last["action"] == "removed"


# -- an index that cannot be written before the first change: nothing is changed ----------------------------

def test_an_index_that_cannot_be_written_first_changes_nothing(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    plant(home)
    as_left = TH.tree_bytes(home)
    index_writes(monkeypatch, fails=lambda: True)
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == [] and done["results"] == [] and done["left"] == ROWS
    assert done["skipped"] == [{"id": row_id, "reason": NOT_SAVED} for row_id in ROWS]
    assert done["index_error"] == TOO_LARGE and done["held"] is None
    assert TH.tree_bytes(home) == as_left  # byte for byte as the sandbox left it: no lock file, no temp file
    assert TH.held_dirs(state) == [] and H.held(state) == []  # and no empty held folder
    assert not list((state / "handback").rglob("*.tmp"))
    assert [row["id"] for row in H.diff(home, state)["rows"]] == ROWS  # still listed: the revert can run again
    again = H.revert(home, state, "all")
    assert again["reverted"] == ROWS and again["left"] == [] and "index_error" not in again


def test_a_disk_without_room_changes_nothing(box, monkeypatch):  # noqa: F811
    """The same through the real writer: no file of the launcher's can be flushed to disk."""
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", "#!/bin/sh\necho new\n")
    real = os.fsync

    def full(fd):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(H.os, "fsync", full)
    done = H.revert(home, state, "all")
    monkeypatch.setattr(H.os, "fsync", real)
    assert done["reverted"] == [] and done["left"] == ["file:scripts/new.sh"]
    assert done["skipped"] == [{"id": "file:scripts/new.sh", "reason": NOT_SAVED}]
    assert done["index_error"] == os.strerror(errno.ENOSPC) and done["held"] is None
    assert new.read_bytes() == b"#!/bin/sh\necho new\n" and TH.held_dirs(state) == []
    assert not list((state / "handback").rglob("*.tmp"))
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/new.sh"]


def test_a_switch_off_is_held_when_the_sandbox_versions_cannot_be_saved(env, monkeypatch):  # noqa: F811
    lay = _switched_on(env)
    plant(lay.home)
    as_left = TH.tree_bytes(lay.home)
    routes, full = _routes(env, monkeypatch, []), [True]
    index_writes(monkeypatch, fails=lambda: full[0])
    status, payload, _ = _off(routes, "revert")
    assert status == 409 and payload["code"] == "handback_incomplete" and payload["left"] == ROWS
    assert payload["detail"] == BLOCKED
    assert env["log"] == ["sandbox stopped"] and H.is_open(lay.state_dir)  # still registered, still marked
    assert routes._sup.switching_off is False and TH.tree_bytes(lay.home) == as_left
    full[0] = False  # there is room again
    status, payload, _ = _off(routes, "revert")
    assert status == 200 and payload["handback"]["reverted"] == ROWS and "problem" not in payload["handback"]
    assert env["log"][-2:] == ["unregistered", "clear"] and not H.is_open(lay.state_dir)


def test_the_command_says_what_to_do_and_keep_turns_off(env, cli, capsys, monkeypatch):  # noqa: F811
    lay = _switched_on(env)
    env["markers"].marked.add("work")
    plant(lay.home)
    as_left = TH.tree_bytes(lay.home)
    index_writes(monkeypatch, fails=lambda: True)
    assert cli("off", "--revert") == 1
    assert capsys.readouterr().err == f"hermes sandbox: {BLOCKED}\n"
    assert "work" in env["markers"].marked and TH.tree_bytes(lay.home) == as_left and H.is_open(lay.state_dir)
    assert cli("off", "--keep") == 0  # the way out that needs no held folder
    out = capsys.readouterr()
    assert json.loads(out.out)["handback"]["kept"] == ROWS and out.err == "Kept 4 changes.\n"
    assert "work" not in env["markers"].marked and TH.tree_bytes(lay.home) == as_left


# -- a last write that fails: the rows are reverted, and said to be --------------------------------------------

def test_a_last_index_write_that_fails_still_names_what_was_reverted(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    before = TH.tier1_state(home)
    plant(home)
    as_left = TH.tree_bytes(home)
    index_writes(monkeypatch, fails=lambda: TH.tree_bytes(home) != as_left)  # once the profile was changed
    done = H.revert(home, state, "all")
    monkeypatch.undo()
    assert done["reverted"] == ROWS and [item["id"] for item in done["results"]] == ROWS and done["left"] == []
    assert done["index_error"] == TOO_LARGE and done["held"] == str(TH.held_dirs(state)[0])
    assert TH.tier1_state(home) == before and H.diff(home, state)["rows"] == []
    index = on_disk(state)  # the index of before the first change: the sandbox's versions can be read from it
    assert [(row["id"], row["revert"]) for row in index["rows"]] == [(row_id, "pending") for row_id in ROWS]
    assert index["rows"][1]["job"]["script"] == "other.sh" and index["rows"][2]["job"] == TH.NEW_JOB
    assert (TH.held_dirs(state)[0] / "files" / "scripts" / "planted.sh").read_bytes() == b"#!/bin/sh\necho planted\n"
    assert [row["revert"] for row in H.held(state)[0]["rows"]] == ["pending"] * 4
    assert not list((state / "handback").rglob("*.tmp"))


def test_the_command_says_how_many_changes_were_reverted_and_that_the_record_is_incomplete(
        env, cli, capsys, monkeypatch):  # noqa: F811
    lay = _switched_on(env)
    env["markers"].marked.add("work")
    plant(lay.home)
    as_left = TH.tree_bytes(lay.home)
    index_writes(monkeypatch, fails=lambda: TH.tree_bytes(lay.home) != as_left)
    assert cli("off", "--revert") == 0
    out = capsys.readouterr()
    answer, (folder,) = json.loads(out.out), TH.held_dirs(lay.state_dir)
    done = answer["handback"]
    assert answer["state"] == "off" and answer["marker_cleared"] is True and "work" not in env["markers"].marked
    assert done["reverted"] == ROWS and done["held"] == folder.name and done["index_error"] == TOO_LARGE
    assert "error" not in done  # no review that could not be made: the rows were reverted
    start = f"Couldn't complete the record of the sandbox's versions ({TOO_LARGE}). What was saved is in "
    assert done["problem"].startswith(start) and done["problem"].endswith(f"{os.sep}held{os.sep}{folder.name}.")
    assert out.err == f"Reverted 4 changes.\nhermes sandbox: {done['problem']}\n"
    assert "Nothing was reverted" not in out.err
    assert job_names(lay.home) == ["backup"] and not (lay.home / "scripts" / "planted.sh").exists()
    assert not H.is_open(lay.state_dir)  # the review is over: every row was answered and reverted


def test_the_page_is_told_that_the_record_is_incomplete(env, monkeypatch):  # noqa: F811
    lay = _switched_on(env)
    plant(lay.home)
    as_left = TH.tree_bytes(lay.home)
    routes = _routes(env, monkeypatch, [])
    index_writes(monkeypatch, fails=lambda: TH.tree_bytes(lay.home) != as_left)
    status, payload, _ = _off(routes, "revert")
    done = payload["handback"]
    (folder,) = TH.held_dirs(lay.state_dir)
    assert status == 200 and done["reverted"] == ROWS and "error" not in done and done["index_error"] == TOO_LARGE
    assert done["problem"].startswith(f"Couldn't complete the record of the sandbox's versions ({TOO_LARGE}). ")
    assert done["problem"].endswith(f"{os.sep}held{os.sep}{folder.name}.")
    assert env["log"] == ["sandbox stopped", "unregistered", "clear"]


def test_a_revert_that_did_not_come_back_does_not_say_nothing_was_reverted(
        env, cli, capsys, monkeypatch):  # noqa: F811
    lay = _switched_on(env)
    env["markers"].marked.add("work")
    plant(lay.home)

    def never(*args, **kwargs):
        raise TimeoutError("took longer than 120 seconds")

    monkeypatch.setattr(H, "revert_within", never)
    assert cli("off", "--revert") == 1
    out = capsys.readouterr()
    assert json.loads(out.out)["handback"] == {"reverted": [], "kept": [], "held": None, "unfinished": True,
                                               "error": "TimeoutError: took longer than 120 seconds"}
    assert out.err == ("hermes sandbox: Couldn't review the sandbox's changes (TimeoutError: took longer than 120 "
                       "seconds). The sandbox is off.\n")
    assert H.is_open(lay.state_dir)  # the next switch-on lists that session again


# -- what reads an index reads both of its forms ---------------------------------------------------------------

def test_an_index_written_once_after_its_rows_is_listed_with_every_row_done(box):  # noqa: F811
    """The other form of an index: no row says how far its revert came, because the index is written once,
    after the rows were reverted."""
    home, state = TH.taken(box)
    folder = state / "handback" / "held" / "20000101-000000"
    rows = [{"id": "cron:bbbbbbbbbbbb", "kind": "cron_new", "tier": 1, "label": "Cron job", "name": "injected-job",
             "detail": "new, runs scripts/cron-injected.sh", "answer": None, "can_restore": True, "fixed": False,
             "state": "0123456789abcdef0123", "action": "removed", "restored": True, "job": TH.NEW_JOB},
            {"id": "file:scripts/x.sh", "kind": "file_new", "tier": 1, "label": "Script", "name": "scripts/x.sh",
             "detail": "new", "answer": None, "can_restore": True, "fixed": False, "state": "abcdef0123456789abcd",
             "action": "held", "restored": True, "held": "files/scripts/x.sh"}]
    TH.put(folder / "held.json", json.dumps({"at": "2000-01-01T00:00:00Z", "rows": [*rows, "not a row"]}, indent=1))
    TH.put(home / "scripts" / "planted.sh", "#!/bin/sh\n")
    assert H.revert(home, state, "all")["reverted"] == ["file:scripts/planted.sh"]
    earlier, mine = H.held(state)
    assert earlier == {"dir": "20000101-000000", "at": "2000-01-01T00:00:00Z",
                       "rows": [{**row, "revert": "done"} for row in rows]}
    assert [(row["id"], row["revert"]) for row in mine["rows"]] == [("file:scripts/planted.sh", "done")]
    TH.put(state / "handback" / "held" / "20000101-000001" / "held.json", '{"at": "x", "rows": "none"}')
    assert [(item["dir"], len(item["rows"])) for item in H.held(state)][:2] == [("20000101-000000", 2),
                                                                                ("20000101-000001", 0)]


# -- a revert that changed nothing leaves no held folder --------------------------------------------------------

def test_a_revert_that_reverted_nothing_leaves_no_empty_held_folder(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    new = TH.put(home / "scripts" / "new.sh", "#!/bin/sh\necho new\n")
    another_volume(monkeypatch, home, state)
    with unreadable(new):
        done = H.revert(home, state, "all")
    assert done["reverted"] == [] and done["left"] == ["file:scripts/new.sh"] and "index_error" not in done
    assert done["held"] is None and TH.held_dirs(state) == []
    again = H.revert(home, state, "all")
    assert again["reverted"] == ["file:scripts/new.sh"] and again["held"] == str(TH.held_dirs(state)[0])


# -- what the sandbox wrote never keeps the index from being written ----------------------------------------------

def test_a_job_nested_deeper_than_an_index_takes_is_reverted_and_said(box):  # noqa: F811
    home, state = TH.taken(box)
    text = TH.jobs_bytes(TH.JOB, {**TH.NEW_JOB, "extra": "@"}).decode("utf-8")
    TH.put(home / "cron" / "jobs.json", text.replace('"@"', "[" * 1500 + "]" * 1500))
    rows = [row["id"] for row in H.diff(home, state)["rows"]]
    assert rows in (["cron:bbbbbbbbbbbb"], ["cronfile:cron/jobs.json"])  # as far as this Python reads the file
    done = H.revert(home, state, "all")
    assert done["reverted"] == rows and done["left"] == [] and job_names(home) == ["backup"]
    (listed,) = H.held(state)
    assert [(row["id"], row["revert"]) for row in listed["rows"]] == [(rows[0], "done")]
    if rows == ["cron:bbbbbbbbbbbb"]:
        assert listed["rows"][0]["omitted"] == "job" and "job" not in listed["rows"][0]
        assert done["index_error"] == "a job record is nested too deep to be written"
        said = SW.record_incomplete(done["index_error"], done["held"])
        assert said == ("Couldn't complete the record of the sandbox's versions (a job record is nested too deep "
                        f"to be written). What was saved is in {done['held']}.")


def test_a_long_job_record_is_indexed_within_seconds(box):  # noqa: F811
    home, state = TH.taken(box)
    long = {**TH.NEW_JOB, "script": None, "no_agent": False, "prompt": "p" * 200_000}
    more = [{**TH.NEW_JOB, "id": f"c{n:011d}", "name": f"added-{n}"} for n in range(300)]
    TH.set_jobs(home, TH.JOB, long, *more)
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(H.revert(home, state, "all")), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and len(answer["reverted"]) == 301 and "index_error" not in answer
    kept = {row["id"]: row for row in H.held(state)[0]["rows"]}
    assert len(kept) == 301 and len(kept["cron:bbbbbbbbbbbb"]["job"]["prompt"]) == 200_000
    assert job_names(home) == ["backup"]


def test_the_depth_of_a_record_is_told_within_seconds():
    deep = []
    for _ in range(200_000):
        deep = [deep]
    wide = {"a": ["x"] * 200_000, "b": {str(n): [n] for n in range(200_000)}}
    answer = {}
    worker = threading.Thread(target=lambda: answer.update(deep=H._nested_within(deep, H.INDEX_NESTING),
                                                           wide=H._nested_within(wide, H.INDEX_NESTING)), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and answer == {"deep": False, "wide": True}
