"""The jobs file and Hermes's own lock in the switch-off review (launcher/handback.py).

Every Hermes command that loads, changes and saves ``cron/jobs.json`` holds a lock file beside it
(``cron/.jobs.lock``) for the whole of that. A revert holds the same lock from before it reads the jobs file until
after it wrote it, so a reminder another command saves while a revert runs stays, and so does the revert's own
change. A revert waits for the lock for a bounded time and then goes on without it. The lock here is taken through
Hermes's own ``cron.jobs`` on the home of the test. Everything runs in temp folders; nothing starts a sandbox.
"""
import json
import logging
import os
import threading
import time

import pytest

import cron.jobs as J
import test_handback as TH
from openshell.launcher import handback as H
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)

PLANTED = "cron:" + TH.NEW_JOB["id"]
ADDED = {**TH.JOB, "id": "cccccccccccc", "name": "added-on-this-computer", "script": None, "no_agent": False,
         "prompt": "Water the plants"}
HOLD = 0.4  # seconds a test holds a lock to see who waits: under the second after which Hermes on Windows tries again


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.realpath(os.fspath(a))) == os.path.normcase(os.path.realpath(os.fspath(b)))


def _ids(home) -> list:
    return [job["id"] for job in json.loads((home / "cron" / "jobs.json").read_bytes())["jobs"]]


def _hermes_on(home, monkeypatch) -> None:
    """Hermes's own cron store on *home*: its lock file is the one a revert of that home takes."""
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert _same_path(J._jobs_lock_file(), home / "cron" / ".jobs.lock")


@pytest.fixture()
def planted(box, monkeypatch):  # noqa: F811
    """A profile whose jobs file gained a job while the sandbox was on."""
    home, state = TH.taken(box)
    _hermes_on(home, monkeypatch)
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(TH.JOB, TH.NEW_JOB))
    return home, state


class HermesLock:
    """Hermes's lock of the jobs file, held in a thread of its own as another Hermes command holds it."""

    def __init__(self, on_take=None, on_release=None):
        self.on_take, self.on_release, self.error = on_take, on_release, None
        self.held, self.release = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            with J._jobs_lock():
                if self.on_take:
                    self.on_take()
                self.held.set()
                self.release.wait(30)
                if self.on_release:
                    self.on_release()
        except BaseException as exc:  # shown by the test that waits for the lock
            self.error = exc
        finally:
            self.held.set()

    def __enter__(self):
        self.thread.start()
        assert self.held.wait(20) and self.error is None, self.error
        return self

    def __exit__(self, *exc) -> None:
        self.release.set()
        self.thread.join(20)
        assert self.error is None, self.error


def _revert_in_a_thread(call, *args, **kwargs):
    got: dict = {}

    def run() -> None:
        try:
            got["result"] = call(*args, **kwargs)
        except BaseException as exc:  # shown by the test
            got["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return worker, got


def _log_lines(caplog) -> list:
    return [record.getMessage() for record in caplog.records if record.name == "openshell.handback"]


def test_a_revert_does_not_write_the_jobs_file_while_another_hermes_command_holds_the_lock(planted):
    home, state = planted
    jobs = home / "cron" / "jobs.json"
    before = jobs.read_bytes()
    with HermesLock():
        worker, got = _revert_in_a_thread(H.revert, home, state, "all")
        worker.join(HOLD)
        assert worker.is_alive(), "the revert did not wait for the lock another command holds"
        assert jobs.read_bytes() == before
    worker.join(20)
    assert not worker.is_alive() and "error" not in got, got
    assert _ids(home) == [TH.JOB["id"]]
    assert got["result"]["reverted"] == [PLANTED] and got["result"]["left"] == []


def test_another_hermes_command_waits_for_the_lock_while_a_revert_edits_the_jobs_file(planted, monkeypatch):
    home, state = planted
    jobs = home / "cron" / "jobs.json"
    writing, go_on, real, seen = threading.Event(), threading.Event(), H._replace, {}

    def held_up(src, dst):  # the revert's rename onto the jobs file waits for the test
        if _same_path(dst, jobs):
            writing.set()
            go_on.wait(20)
        return real(src, dst)

    def another_command() -> None:
        with J._jobs_lock():
            seen["jobs"] = _ids(home)

    monkeypatch.setattr(H, "_replace", held_up)
    worker, got = _revert_in_a_thread(H.revert, home, state, "all")
    assert writing.wait(20)
    other = threading.Thread(target=another_command, daemon=True)
    other.start()
    other.join(HOLD)
    waited = other.is_alive()
    go_on.set()
    worker.join(20)
    other.join(20)
    assert not worker.is_alive() and not other.is_alive() and "error" not in got, got
    assert waited, "another command had the lock while the revert was between its read and its write"
    assert seen["jobs"] == [TH.JOB["id"]]  # it read the file as the revert wrote it
    assert got["result"]["reverted"] == [PLANTED]


def test_a_job_another_command_saves_while_the_revert_waits_is_in_the_file_after_the_revert(planted):
    home, state = planted
    jobs = home / "cron" / "jobs.json"
    theirs: dict = {}

    def load() -> None:
        theirs.update(json.loads(jobs.read_bytes()))

    def save() -> None:  # as Hermes saves: the whole file, through a temp file and a rename
        theirs["jobs"].append(ADDED)
        tmp = jobs.with_name(".jobs.json.other.tmp")
        tmp.write_bytes(json.dumps(theirs, indent=2).encode())
        os.replace(tmp, jobs)

    with HermesLock(on_take=load, on_release=save):
        worker, got = _revert_in_a_thread(H.revert, home, state, "all")
        worker.join(HOLD)
    worker.join(20)
    assert not worker.is_alive() and "error" not in got, got
    # Both changes are in the file: the job the other command added, and the planted job is gone.
    assert _ids(home) == [TH.JOB["id"], ADDED["id"]]
    assert got["result"]["reverted"] == [PLANTED] and got["result"]["left"] == []


def test_a_lock_that_stays_held_holds_the_revert_for_its_bound_and_no_longer(planted, monkeypatch, caplog):
    home, state = planted
    monkeypatch.setattr(H, "JOBS_LOCK_WAIT", 0.3, raising=False)
    with HermesLock(), caplog.at_level(logging.WARNING, logger="openshell.handback"):
        started = time.monotonic()
        worker, got = _revert_in_a_thread(H.revert, home, state, "all")
        worker.join(20)
        took = time.monotonic() - started
        assert not worker.is_alive() and "error" not in got, got
    assert 0.3 <= took < 5, took
    assert _ids(home) == [TH.JOB["id"]]  # it went on without the lock
    assert got["result"]["reverted"] == [PLANTED] and got["result"]["left"] == []
    lines = _log_lines(caplog)
    assert len(lines) == 1 and "cron/.jobs.lock" in lines[0], lines


def test_a_revert_that_is_told_to_stop_while_it_waits_for_the_lock_changes_nothing(planted):
    home, state = planted
    jobs = home / "cron" / "jobs.json"
    before, stop = jobs.read_bytes(), threading.Event()
    with HermesLock():
        worker, got = _revert_in_a_thread(H.revert, home, state, "all", stop=stop)
        worker.join(HOLD)
        waiting = worker.is_alive()
        stop.set()
        worker.join(3)
        assert waiting and not worker.is_alive() and "error" not in got, got
        assert jobs.read_bytes() == before
    result = got["result"]
    assert result["reverted"] == [] and result["left"] == [PLANTED]
    assert result["skipped"] == [{"id": PLANTED, "reason": H.NOT_REACHED}]


@pytest.mark.parametrize("how", ["with the list", "from the copies"])
def test_the_whole_jobs_file_is_put_back_under_the_lock(box, monkeypatch, how):  # noqa: F811
    home, state = TH.taken(box)
    _hermes_on(home, monkeypatch)
    jobs = home / "cron" / "jobs.json"
    saved = jobs.read_bytes()
    TH.put(jobs, b"{ not a jobs file")
    assert [row["kind"] for row in H.diff(home, state)["rows"]] == ["cron_file"]
    call = (H.revert, home, state, "all") if how == "with the list" else (H.revert_from_copies, home, state)
    with HermesLock():
        worker, got = _revert_in_a_thread(*call)
        worker.join(HOLD)
        assert worker.is_alive(), "the revert did not wait for the lock another command holds"
        assert jobs.read_bytes() == b"{ not a jobs file"
    worker.join(20)
    assert not worker.is_alive() and "error" not in got, got
    assert jobs.read_bytes() == saved
    assert got["result"]["reverted"] == ["cronfile:cron/jobs.json"] and got["result"]["left"] == []


def test_the_lock_file_a_revert_makes_is_no_row_and_no_part_of_the_next_record(planted):
    home, state = planted
    lock = home / "cron" / ".jobs.lock"
    assert not lock.exists()
    assert H.revert(home, state, "all")["reverted"] == [PLANTED]
    assert lock.is_file() and lock.stat().st_size == 0  # made as Hermes makes it: empty, and left for the next command
    after = H.diff(home, state)
    assert after["rows"] == [] and after["tier2"]["files"] == 0 and after["incomplete"] == []
    # The next switch-on: the lock file is no entry of the record, and no copy of it is kept.
    assert H.close(state) == {"closed": True}
    assert H.take_baseline(home, state)["taken"] is True
    record = json.loads((state / "handback" / "baseline.json").read_text(encoding="utf-8"))
    assert [rel for rel in record["manifest"] if rel.casefold().endswith(".jobs.lock")] == []
    assert not (state / "handback" / "base" / "cron" / ".jobs.lock").exists()
    assert H.diff(home, state)["rows"] == []


def test_a_lock_file_nobody_holds_does_not_make_the_revert_wait(planted):
    home, state = planted
    with HermesLock():
        pass  # a command that ended left its lock file behind, free
    assert (home / "cron" / ".jobs.lock").is_file()
    started = time.monotonic()
    assert H.revert(home, state, "all")["reverted"] == [PLANTED]
    assert time.monotonic() - started < 3  # well under the bound of the wait
    with HermesLock():  # and the revert gave the lock back: the next command gets it
        assert _ids(home) == [TH.JOB["id"]]


def test_a_link_where_the_lock_file_belongs_is_not_opened_and_does_not_hold_the_revert(
        planted, box, caplog):  # noqa: F811
    home, state = planted
    target = box[2] / "target.txt"
    TH.symlink(target, home / "cron" / ".jobs.lock")
    with caplog.at_level(logging.WARNING, logger="openshell.handback"):
        result = H.revert(home, state, [PLANTED])
    assert result["reverted"] == [PLANTED] and _ids(home) == [TH.JOB["id"]]
    assert (home / "cron" / ".jobs.lock").is_symlink() and target.read_bytes() == b"outside\n"
    assert len(_log_lines(caplog)) == 1


def test_a_long_jobs_file_is_edited_under_the_lock_within_seconds(planted):
    """What the sandboxed side writes decides how long the lock is held: 600 planted jobs, 240,000 characters."""
    home, state = planted
    many = [{**TH.NEW_JOB, "id": f"planted-{n:04d}", "name": f"job {n}", "prompt": "x" * 64} for n in range(600)]
    data = TH.jobs_bytes(TH.JOB, *many)
    assert len(data) > 200_000
    TH.put(home / "cron" / "jobs.json", data)
    worker, got = _revert_in_a_thread(H.revert, home, state, "all")
    worker.join(5)
    assert not worker.is_alive() and "error" not in got, got
    assert len(got["result"]["reverted"]) == 600 and got["result"]["left"] == []
    assert _ids(home) == [TH.JOB["id"]]
    with HermesLock():  # the lock is free again
        pass
