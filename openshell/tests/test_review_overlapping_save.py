"""A save by another Hermes command while a revert runs (launcher/handback.py).

Other Hermes commands read and save ``config.yaml`` and ``cron/jobs.json`` at any time. A revert reads the file,
makes its edit, and looks at the file a second time right before it replaces it. After a save by another command
the edit is made again from the new bytes, so that save stays, and the held folder gets the bytes that were
replaced. A file that changes at every look is left as it is, with a reason. A row for a whole file is put back
with one rename, so the file is never absent. Everything runs in temp folders; nothing starts a sandbox.
"""
import json
import os
import threading
import time

import pytest

import hermes_yaml
import test_handback as TH
from openshell.launcher import handback as H
from test_handback import box  # noqa: F401  (fixture: a profile home, the state folder, a folder outside)

PLANTED = "cfg:mcp_servers.planted"
ADDED = {**TH.JOB, "id": "cccccccccccc", "name": "added-on-this-computer", "script": None, "no_agent": False,
         "prompt": "Water the plants"}
NOT_A_FILE_HERMES_READS = b"{ not a file Hermes reads"
WHOLE = {"config.yaml": ("config_file", "cfgfile:config.yaml"),
         "cron/jobs.json": ("cron_file", "cronfile:cron/jobs.json")}


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.realpath(os.fspath(a))) == os.path.normcase(os.path.realpath(os.fspath(b)))


def _plant(home) -> None:
    TH.edit_config(home, lambda doc: doc["mcp_servers"].update(planted={"command": "calc"}))


def _replace_file(path, data: bytes, how: str = "through a temp file and a rename") -> bytes:
    """Another command writes the whole file: through a temp file and a rename, as Hermes does, or in place."""
    if how == "in place":
        path.write_bytes(data)
    else:
        tmp = path.with_name(f".{path.name}.other.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return data


def _save_setting(config, key: str, value, how: str = "through a temp file and a rename") -> bytes:
    """Another Hermes command saves one setting under ``display``: read, change, write."""
    doc = TH.load(config)
    doc.setdefault("display", {})[key] = value
    return _replace_file(config, hermes_yaml.safe_dump(doc, sort_keys=False).encode(), how)


def _save_job(jobs, job: dict) -> bytes:
    doc = json.loads(jobs.read_bytes())
    doc["jobs"].append(job)
    return _replace_file(jobs, json.dumps(doc, indent=2).encode())


def _held_copies(state, rel: str = "config.yaml") -> list:
    return [path.read_bytes() for path in sorted((state / "handback" / "held").glob(f"*/files/{rel}"))]


def _temp_files(home) -> list:
    return sorted(path.name for path in home.rglob(".handback-*"))


def _jobs_by_id(home) -> dict:
    return {job["id"]: job for job in json.loads((home / "cron" / "jobs.json").read_bytes())["jobs"]}


@pytest.mark.parametrize("how", ["through a temp file and a rename", "in place"])
def test_a_setting_another_command_saves_between_the_reverts_read_and_its_write_stays(
        box, monkeypatch, how):  # noqa: F811
    home, state = TH.taken(box)
    config = home / "config.yaml"
    _plant(home)
    real, saved = H._edit_config, []

    def edit_then_a_save(*args, **kwargs):
        text = real(*args, **kwargs)
        if not saved:  # the revert has read the file and made its edit; another command saves a language
            saved.append(_save_setting(config, "language", "de", how))
        return text

    monkeypatch.setattr(H, "_edit_config", edit_then_a_save)
    result = H.revert(home, state, "all")
    doc = TH.load(config)
    assert saved and doc["display"]["language"] == "de"  # the other command's save is in the file
    assert "planted" not in doc["mcp_servers"] and doc["mcp_servers"]["mine"]["command"] == "node"
    assert result["reverted"] == [PLANTED] and result["left"] == [] and result["skipped"] == []
    assert _held_copies(state) == [saved[0]]  # the held folder has the bytes that were replaced
    assert _temp_files(home) == []
    assert H.diff(home, state)["rows"] == []


def test_a_settings_file_another_command_saves_at_every_look_is_left_with_a_reason(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    config = home / "config.yaml"
    _plant(home)
    real, saves = H._edit_config, []

    def edit_then_a_save(*args, **kwargs):
        text = real(*args, **kwargs)
        saves.append(_save_setting(config, "language", f"l{len(saves)}"))
        return text

    monkeypatch.setattr(H, "_edit_config", edit_then_a_save)
    result = H.revert(home, state, "all")
    assert result["reverted"] == [] and result["left"] == [PLANTED]
    assert config.read_bytes() == saves[-1]  # the file is the other command's last save, whole
    assert result["skipped"] == [{"id": PLANTED, "reason": "another command is saving config.yaml: try again"}]
    assert len(saves) == H._SAVE_TRIES
    assert _held_copies(state) == [] and _temp_files(home) == []  # nothing was replaced: no copy, no temp file
    monkeypatch.setattr(H, "_edit_config", real)  # the other command is done: the same revert goes through
    again = H.revert(home, state, "all")
    assert again["reverted"] == [PLANTED] and again["left"] == []
    assert TH.load(config)["display"]["language"] == f"l{len(saves) - 1}"


def test_a_settings_file_that_cannot_be_read_when_the_revert_comes_to_it_is_left_whole(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    config = home / "config.yaml"
    _plant(home)
    before, real_read, real_keys = config.read_bytes(), H._read, H._Revert.config_keys

    def held_by_another_program(path, st, want_bytes):
        if _same_path(path, config):
            raise PermissionError(13, "The process cannot access the file", os.fspath(path))
        return real_read(path, st, want_bytes)

    def keys_of_a_file_in_use(self, rows):  # the list was made; from here on the file cannot be read
        monkeypatch.setattr(H, "_read", held_by_another_program)
        return real_keys(self, rows)

    monkeypatch.setattr(H._Revert, "config_keys", keys_of_a_file_in_use)
    result = H.revert(home, state, "all")
    assert config.read_bytes() == before  # every other setting of the file is still there
    assert result["reverted"] == [] and result["left"] == [PLANTED]
    assert result["skipped"] == [{"id": PLANTED, "reason": "config.yaml cannot be edited"}]
    assert _held_copies(state) == [] and _temp_files(home) == []


@pytest.mark.parametrize("rel", sorted(WHOLE))
def test_a_whole_file_is_put_back_with_one_rename_and_is_never_absent(box, monkeypatch, rel):  # noqa: F811
    home, state = TH.taken(box)
    path = home / rel
    saved = path.read_bytes()
    TH.put(path, NOT_A_FILE_HERMES_READS)
    assert [row["kind"] for row in H.diff(home, state)["rows"]] == [WHOLE[rel][0]]
    looks, missing, real_replace, real_write = [], [], H._replace, H._write

    def look(step: str) -> None:  # another Hermes command opens the file
        looks.append(step)
        try:
            path.read_bytes()
        except FileNotFoundError:
            missing.append(step)

    def replace(src, dst):
        look(f"before rename {len(looks)}")
        real_replace(src, dst)
        look(f"after rename {len(looks)}")

    def write(target, data, *args, **kwargs):
        look(f"before write {len(looks)}")
        real_write(target, data, *args, **kwargs)
        look(f"after write {len(looks)}")

    monkeypatch.setattr(H, "_replace", replace)
    monkeypatch.setattr(H, "_write", write)
    result = H.revert(home, state, "all")
    assert looks and missing == [], missing
    assert path.read_bytes() == saved
    assert result["reverted"] == [WHOLE[rel][1]] and result["left"] == [] and result["skipped"] == []
    assert _held_copies(state, rel) == [NOT_A_FILE_HERMES_READS]  # the sandbox's version, whole
    assert _temp_files(home) == []
    assert H.diff(home, state)["rows"] == []


def test_a_save_while_a_whole_file_is_put_back_is_in_the_held_folder(box, monkeypatch):  # noqa: F811
    """The row asks for the whole file as it was at switch-on, so the other command's save cannot stay in the
    file. It is what the held folder keeps: the bytes that were replaced."""
    home, state = TH.taken(box)
    config = home / "config.yaml"
    saved = config.read_bytes()
    TH.put(config, NOT_A_FILE_HERMES_READS)
    held_root, real, theirs = state / "handback" / "held", H._write, []

    def write_then_a_save(target, data, *args, **kwargs):
        real(target, data, *args, **kwargs)
        target = os.path.normcase(os.fspath(target))
        if not theirs and target.startswith(os.path.normcase(str(held_root))) and target.endswith("config.yaml"):
            # The sandbox's version is in the held folder; another command writes the settings file.
            theirs.append(_replace_file(config, b"display:\n  language: de\n"))

    monkeypatch.setattr(H, "_write", write_then_a_save)
    result = H.revert(home, state, "all")
    assert theirs, "no copy was made before the file was replaced"
    assert config.read_bytes() == saved and result["reverted"] == ["cfgfile:config.yaml"] and result["left"] == []
    assert _held_copies(state) == [theirs[0]]
    assert _temp_files(home) == []


def test_a_whole_file_whose_saved_copy_is_damaged_stays_in_the_profile(box):  # noqa: F811
    home, state = TH.taken(box)
    config, copy = home / "config.yaml", state / "handback" / "base" / "config.yaml"
    copy.write_bytes(copy.read_bytes() + b"# not what was recorded\n")
    TH.put(config, NOT_A_FILE_HERMES_READS)
    result = H.revert(home, state, "all")
    assert config.read_bytes() == NOT_A_FILE_HERMES_READS  # the profile is not left without a settings file
    assert result["reverted"] == [] and result["left"] == [] and result.get("unreverted") == ["cfgfile:config.yaml"]
    assert result["skipped"] == [{"id": "cfgfile:config.yaml",
                                  "reason": "no copy to restore: left as the sandbox changed it"}]


def test_a_jobs_file_that_was_not_there_at_switch_on_is_moved_out(box):  # noqa: F811
    home, state, _ = box
    jobs = home / "cron" / "jobs.json"
    jobs.unlink()
    assert H.take_baseline(home, state)["taken"] is True
    TH.put(jobs, NOT_A_FILE_HERMES_READS)
    result = H.revert(home, state, "all")
    assert not jobs.exists() and result["reverted"] == ["cronfile:cron/jobs.json"] and result["left"] == []
    assert _held_copies(state, "cron/jobs.json") == [NOT_A_FILE_HERMES_READS]


def test_a_job_saved_without_the_lock_between_the_reverts_read_and_its_write_stays(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    jobs = home / "cron" / "jobs.json"
    TH.put(jobs, TH.jobs_bytes({**TH.JOB, "script": "other.sh"}, TH.NEW_JOB))
    real, saved = H._Revert._put_back, []

    def put_back_then_a_save(job, old):
        real(job, old)
        if not saved:  # the revert has read the file and is making its edit; a writer without the lock adds a job
            saved.append(_save_job(jobs, ADDED))

    monkeypatch.setattr(H._Revert, "_put_back", staticmethod(put_back_then_a_save))
    result = H.revert(home, state, "all")
    there = _jobs_by_id(home)
    assert saved and list(there) == [TH.JOB["id"], ADDED["id"]]  # the added job stays, the planted job is gone
    assert there[TH.JOB["id"]]["script"] == "backup.sh"
    assert result["reverted"] == ["cron:" + TH.JOB["id"], "cron:" + TH.NEW_JOB["id"]] and result["left"] == []
    assert _temp_files(home) == []


def test_a_jobs_file_that_is_saved_at_every_look_is_left_with_a_reason(box, monkeypatch):  # noqa: F811
    home, state = TH.taken(box)
    jobs = home / "cron" / "jobs.json"
    TH.put(jobs, TH.jobs_bytes({**TH.JOB, "script": "other.sh"}, TH.NEW_JOB))
    real, saves = H._Revert._put_back, []

    def put_back_then_a_save(job, old):
        real(job, old)
        saves.append(_save_job(jobs, {**ADDED, "id": f"added-{len(saves)}"}))

    monkeypatch.setattr(H._Revert, "_put_back", staticmethod(put_back_then_a_save))
    result = H.revert(home, state, "all")
    rows = ["cron:" + TH.JOB["id"], "cron:" + TH.NEW_JOB["id"]]
    assert result["reverted"] == [] and result["left"] == rows
    assert jobs.read_bytes() == saves[-1]
    reason = "another command is saving cron/jobs.json: try again"
    assert result["skipped"] == [{"id": row, "reason": reason} for row in rows]
    assert len(saves) == H._SAVE_TRIES and _temp_files(home) == []


def test_a_long_settings_file_that_changes_at_every_look_is_answered_within_seconds(box, monkeypatch):  # noqa: F811
    """What the sandboxed side writes decides what each look costs: 1,500 planted servers, 200,000 characters,
    and another save after every edit."""
    home, state = TH.taken(box)
    config = home / "config.yaml"
    planted = {f"planted-{n:04d}": {"command": "calc", "args": ["x" * 96]} for n in range(1500)}
    TH.edit_config(home, lambda doc: doc["mcp_servers"].update(planted))
    assert len(config.read_bytes()) > 200_000
    real, saves, got = H._edit_config, [], {}

    def edit_then_a_save(*args, **kwargs):
        text = real(*args, **kwargs)
        with open(config, "ab") as handle:  # another command's save, at no cost to the test
            handle.write(f"saved_{len(saves)}: {len(saves)}\n".encode())
        saves.append(time.monotonic())
        return text

    def run() -> None:
        try:
            got["result"] = H.revert(home, state, "all")
        except BaseException as exc:  # shown below
            got["error"] = exc

    monkeypatch.setattr(H, "_edit_config", edit_then_a_save)
    started = time.monotonic()
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and "error" not in got, (got, [f"{at - started:.2f}" for at in saves])
    result = got["result"]
    assert result["reverted"] == [] and len(result["left"]) == 1500
    assert {item["reason"] for item in result["skipped"]} == {"another command is saving config.yaml: try again"}
    assert len(TH.load(config)["mcp_servers"]) == 1501 and _temp_files(home) == []
