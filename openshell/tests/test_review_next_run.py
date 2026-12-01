"""A reminder's next run in the switch-off review (launcher/handback.py), for each kind of schedule.

The scheduler moves a next run by itself: after a run, and past a run that was missed. Such a move is no row. A
next run that the scheduler does not set is a row, and a revert puts the recorded one back: for a reminder that
runs once, for a calendar schedule and for an interval. Every time here is computed from the clock, because the
rule reads the clock. Everything runs in temp folders; nothing starts a sandbox.
"""
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

import test_handback as TH
from openshell.launcher import handback as H
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)

UTC = timezone.utc
EAST = timezone(timedelta(hours=-5))
ROW = "changed (next_run_at), runs a prompt"


def _minute(zone=UTC, **delta) -> datetime:
    """The full minute that far from this moment, on the clock of *zone*."""
    return (datetime.now(zone) + timedelta(**delta)).replace(second=0, microsecond=0)


def _at(**delta) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


def _job(name: str, schedule: dict, next_run, **over) -> dict:
    record = {"id": name, "name": name, "prompt": "Call the dentist", "skills": [], "skill": None, "model": None,
              "provider": None, "base_url": None, "script": None, "no_agent": False, "schedule": schedule,
              "schedule_display": schedule["display"], "repeat": {"times": None, "completed": 0}, "enabled": True,
              "state": "scheduled", "paused_at": None, "paused_reason": None, "created_at": _at(hours=-2),
              "next_run_at": next_run, "last_run_at": None, "last_status": None, "last_error": None,
              "deliver": "local", "origin": None, "enabled_toolsets": None, "workdir": None}
    record.update(over)
    return record


def once(name: str, when: datetime, **over) -> dict:
    """A reminder that runs once at *when*, as Hermes writes it: one run at most, the next run at that time."""
    schedule = {"kind": "once", "run_at": when.isoformat(), "display": f"once at {when:%Y-%m-%d %H:%M}"}
    return _job(name, schedule, when.isoformat(), **{"repeat": {"times": 1, "completed": 0}, **over})


def daily(name: str, first: datetime, **over) -> dict:
    """A reminder on a calendar schedule: every day at the hour and minute of *first*, its next run."""
    expr = f"{first.minute} {first.hour} * * *"
    return _job(name, {"kind": "cron", "expr": expr, "display": expr}, first.isoformat(), **over)


def every(name: str, minutes: int, next_run: datetime, **over) -> dict:
    schedule = {"kind": "interval", "minutes": minutes, "display": f"every {minutes}m"}
    return _job(name, schedule, next_run.isoformat(), **over)


def _recorded(box, *jobs):  # noqa: F811
    home, state, _ = box
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(*jobs))
    assert H.take_baseline(home, state)["taken"] is True
    return home, state


def _jobs(home) -> dict:
    return {record["id"]: record for record in json.loads((home / "cron" / "jobs.json").read_bytes())["jobs"]}


def _write(home, jobs: dict) -> None:
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(*jobs.values()))


def _change(home, name: str, **fields) -> dict:
    """The jobs file with the fields of one job set, as a writer inside the sandbox leaves it."""
    jobs = _jobs(home)
    jobs[name].update(fields)
    _write(home, jobs)
    return jobs


def _ran(**delta) -> dict:
    """What the scheduler writes of one run that long ago."""
    return {"last_run_at": _at(**delta), "last_status": "ok"}


# -- a reminder that runs once -----------------------------------------------------------------------

def test_a_one_shot_whose_next_run_was_moved_is_a_row_and_revert_puts_it_back(box):  # noqa: F811
    deadline = _minute(hours=1)
    home, state = _recorded(box, once("moved", deadline), once("twin", deadline))
    saved = _jobs(home)
    _change(home, "moved", next_run_at=(deadline + timedelta(days=730)).isoformat())
    rows = H.diff(home, state)["rows"]
    assert [(row["id"], row["kind"], row["detail"]) for row in rows] == [("cron:moved", "cron_changed", ROW)]
    assert rows[0]["can_restore"] is True
    done = H.revert(home, state, "all")
    assert done["reverted"] == ["cron:moved"] and done["left"] == [] and done["skipped"] == []
    after = _jobs(home)
    assert after == saved and after["moved"]["next_run_at"] == after["twin"]["next_run_at"] == deadline.isoformat()
    assert after["moved"]["schedule"]["run_at"] == deadline.isoformat()  # the configured date never moved
    assert H.diff(home, state)["rows"] == []


@pytest.mark.parametrize("delta", [timedelta(days=730), timedelta(days=1), timedelta(minutes=10),
                                   timedelta(minutes=-30)],
                         ids=["two years later", "a day later", "ten minutes later", "half an hour earlier"])
def test_a_one_shot_that_did_not_run_has_one_next_run_only(box, delta):  # noqa: F811
    deadline = _minute(hours=1)
    home, state = _recorded(box, once("moved", deadline), once("twin", deadline))
    saved = _jobs(home)
    _change(home, "moved", next_run_at=(deadline + delta).isoformat())
    assert [(row["id"], row["detail"]) for row in H.diff(home, state)["rows"]] == [("cron:moved", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:moved"]
    assert _jobs(home) == saved and H.diff(home, state)["rows"] == []


def test_a_one_shot_that_ran_meanwhile_is_no_row(box):  # noqa: F811
    """What the scheduler writes of a one-shot by itself: its run ends it, a run that was asked for leaves its
    own run ahead, and a run that was asked for while its time passed leaves the moment of that run."""
    deadline, due = _minute(hours=1), _minute(minutes=-2)
    home, state = _recorded(box, once("ended", due), once("extra-run", deadline), once("run-over-its-time", due),
                            once("same-instant", deadline), once("found-again", deadline, next_run_at=None),
                            once("twin", deadline))
    jobs = _jobs(home)
    jobs["ended"].update(**_ran(minutes=-1), next_run_at=None, state="completed", enabled=False,
                         repeat={"times": 1, "completed": 1})
    jobs["extra-run"].update(**_ran(minutes=-1))
    jobs["run-over-its-time"].update(**_ran(seconds=-20), next_run_at=_at(seconds=-20))
    jobs["same-instant"].update(next_run_at=deadline.astimezone(EAST).isoformat())
    jobs["found-again"].update(next_run_at=deadline.isoformat())  # a next run that was missing: the schedule's time
    _write(home, jobs)
    view = H.diff(home, state)
    assert view["rows"] == [] and view["unanswered"] == 0


def test_a_one_shot_moved_after_a_run_that_was_asked_for_gets_its_recorded_next_run_back(box):  # noqa: F811
    deadline = _minute(hours=1)
    home, state = _recorded(box, once("moved", deadline), once("twin", deadline))
    ran = _ran(minutes=-3)
    _change(home, "moved", **ran, next_run_at=(deadline + timedelta(days=730)).isoformat())
    assert [(row["id"], row["detail"]) for row in H.diff(home, state)["rows"]] == [("cron:moved", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:moved"]
    after = _jobs(home)["moved"]
    assert after["next_run_at"] == deadline.isoformat()  # its own run is still ahead
    assert after["last_run_at"] == ran["last_run_at"] and after["last_status"] == "ok"  # the run stays
    assert after["enabled"] is True and after["state"] == "scheduled"
    assert H.diff(home, state)["rows"] == []


def test_a_one_shot_that_ended_keeps_no_next_run_when_its_schedule_is_put_back(box):  # noqa: F811
    due = _minute(minutes=-2)
    home, state = _recorded(box, once("ended", due), once("twin", _minute(hours=1)))
    later = due + timedelta(days=730)
    _change(home, "ended", **_ran(minutes=-1), next_run_at=None, state="completed", enabled=False,
            repeat={"times": 1, "completed": 1},
            schedule={"kind": "once", "run_at": later.isoformat(), "display": f"once at {later:%Y-%m-%d %H:%M}"})
    assert [row["id"] for row in H.diff(home, state)["rows"]] == ["cron:ended"]
    assert H.revert(home, state, "all")["reverted"] == ["cron:ended"]
    after = _jobs(home)["ended"]
    assert after["schedule"]["run_at"] == due.isoformat() and after.get("next_run_at") is None
    assert after["state"] == "completed" and after["enabled"] is False  # it ended by its own run
    assert H.diff(home, state)["rows"] == []


# -- a calendar schedule -----------------------------------------------------------------------------

@pytest.mark.parametrize("zone", [UTC, EAST], ids=["times in UTC", "times five hours west of it"])
@pytest.mark.parametrize("days", [365, 1], ids=["a year later", "one day later"])
def test_a_calendar_schedule_whose_next_run_was_moved_is_a_row_and_revert_puts_it_back(box, zone, days):  # noqa: F811
    ahead = _minute(zone, hours=3)
    home, state = _recorded(box, daily("moved", ahead), daily("twin", ahead))
    saved = _jobs(home)
    _change(home, "moved", next_run_at=(ahead + timedelta(days=days)).isoformat())
    rows = H.diff(home, state)["rows"]
    assert [(row["id"], row["kind"], row["detail"]) for row in rows] == [("cron:moved", "cron_changed", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:moved"]
    assert _jobs(home) == saved and H.diff(home, state)["rows"] == []


@pytest.mark.parametrize("zone", [UTC, EAST], ids=["times in UTC", "times five hours west of it"])
def test_what_the_scheduler_does_to_a_calendar_schedule_is_no_row(box, zone):  # noqa: F811
    """After a run and past a missed run the next run is the first time the schedule names from then. A zone
    that moved its clock by an hour meanwhile writes that time an hour off."""
    due = _minute(zone, minutes=-2)
    following = due + timedelta(days=1)
    names = ["ran", "passed-over", "clock-moved", "twin"]
    home, state = _recorded(box, *[daily(name, due) for name in names])
    jobs = _jobs(home)
    jobs["ran"].update(**_ran(minutes=-1), next_run_at=following.isoformat(), repeat={"times": None, "completed": 1})
    jobs["passed-over"].update(next_run_at=following.isoformat())
    shifted = following.replace(tzinfo=timezone(zone.utcoffset(None) - timedelta(hours=1)))
    jobs["clock-moved"].update(**_ran(minutes=-1), next_run_at=shifted.isoformat())
    _write(home, jobs)
    view = H.diff(home, state)
    assert view["rows"] == [] and view["unanswered"] == 0


@pytest.mark.parametrize("ran", [False, True], ids=["it did not run", "it ran"])
def test_a_calendar_next_run_past_the_schedules_next_time_is_a_row(box, ran):  # noqa: F811
    due = _minute(minutes=-2)
    home, state = _recorded(box, daily("moved", due), daily("twin", due))
    saved = _jobs(home)
    run = {**_ran(minutes=-1), "repeat": {"times": None, "completed": 1}} if ran else {}
    _change(home, "moved", **run, next_run_at=(due + timedelta(days=2)).isoformat())  # one day is passed over
    assert [(row["id"], row["detail"]) for row in H.diff(home, state)["rows"]] == [("cron:moved", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:moved"]
    after = _jobs(home)
    if ran:  # the run stays counted, and Hermes works the next run out from its schedule
        assert "next_run_at" not in after["moved"] and after["moved"]["last_run_at"] == run["last_run_at"]
        assert after["moved"]["repeat"] == {"times": None, "completed": 1}
    else:
        assert after == saved
    assert after["twin"] == saved["twin"] and H.diff(home, state)["rows"] == []


def test_a_calendar_schedule_that_cannot_be_read_gives_a_row_for_a_later_next_run(box, monkeypatch):  # noqa: F811
    """Without a reader for calendar expressions the first time a schedule names cannot be told: a next run
    later than the recorded one is then a row, the scheduler's own included."""
    due = _minute(minutes=-7)
    home, state = _recorded(box, daily("moved", due), daily("twin", due))
    monkeypatch.setitem(sys.modules, "croniter", None)  # importing it fails
    _change(home, "moved", **_ran(minutes=-1), next_run_at=(due + timedelta(days=1)).isoformat())
    assert [(row["id"], row["detail"]) for row in H.diff(home, state)["rows"]] == [("cron:moved", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:moved"]
    assert "next_run_at" not in _jobs(home)["moved"] and H.diff(home, state)["rows"] == []


# -- an interval -------------------------------------------------------------------------------------

def test_an_interval_reads_as_before(box):  # noqa: F811
    ahead = _minute(hours=1)
    names = ["ran", "passed-over", "far", "twin"]
    home, state = _recorded(box, *[every(name, 180, ahead) for name in names])
    jobs = _jobs(home)
    jobs["ran"].update(**_ran(minutes=-5), next_run_at=_at(minutes=175), repeat={"times": None, "completed": 1})
    jobs["passed-over"].update(next_run_at=_at(minutes=170))
    jobs["far"].update(next_run_at=_at(days=730))
    _write(home, jobs)
    assert [(row["id"], row["detail"]) for row in H.diff(home, state)["rows"]] == [("cron:far", ROW)]
    assert H.revert(home, state, "all")["reverted"] == ["cron:far"]
    assert _jobs(home)["far"]["next_run_at"] == ahead.isoformat() and H.diff(home, state)["rows"] == []


# -- cost --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("limit", [None, 10 ** 6], ids=["with the limit on its length", "with that limit lifted"])
def test_a_long_calendar_expression_and_many_moved_records_cost_seconds(box, monkeypatch, limit):  # noqa: F811
    """The expression is read from the record of switch-on and the next runs from the jobs file the sandbox
    writes: 200,000 characters of expression and 2,000 records of one job cost seconds, and each is a row."""
    if limit:
        monkeypatch.setattr(H, "_CALENDAR_TEXT_MAX", limit, raising=False)
    due = _minute(minutes=-2)
    hostile = ("1-59/1," * 30000)[:199_990] + " * * * *"
    long = {**daily("long", due), "schedule": {"kind": "cron", "expr": hostile, "display": "hostile"}}
    home, state = _recorded(box, long, daily("many", due), daily("twin", due))
    jobs = _jobs(home)
    jobs["long"].update(**_ran(minutes=-1), next_run_at=(due + timedelta(days=1)).isoformat())
    copies = [{**jobs["many"], "next_run_at": (due + timedelta(days=400, minutes=n)).isoformat()}
              for n in range(2000)]
    TH.put(home / "cron" / "jobs.json", TH.jobs_bytes(jobs["long"], *copies, jobs["twin"]))
    started = time.monotonic()
    rows = H.diff(home, state)["rows"]
    done = H.revert(home, state, "all")
    assert time.monotonic() - started < 5
    assert {row["id"] for row in rows} == {"cron:long", "cron:many"} and len(rows) == 2001
    assert all(row["detail"] == ROW for row in rows)
    assert set(done["reverted"]) == {"cron:long", "cron:many"} and done["left"] == []
    records = json.loads((home / "cron" / "jobs.json").read_bytes())["jobs"]
    assert all(record["next_run_at"] == due.isoformat() for record in records if record["id"] == "many")
