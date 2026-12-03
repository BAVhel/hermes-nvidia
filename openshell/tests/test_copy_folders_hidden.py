"""The places Hermes writes copies of a profile's credential files to are hidden from a sandbox from its start,
whether or not they exist then.

``hermes backup --quick``, ``/snapshot`` and the snapshot an update takes copy ``.env`` and ``auth.json`` into
``state-snapshots`` in the profile folder; an update's archive and the copies of ``config.yaml`` go to
``backups``, a backend migration's copies to ``backend_migration``, and a sign-in store that cannot be parsed is
kept as ``auth.json.corrupt``. A sandbox that started before such a folder existed could read the copy written
into it afterwards. These tests drive the real layout, held-folder, driver, supervisor and review code over a
real folder, and the snapshot is taken by Hermes's own function.

The Windows driver hides by path, so its deny list is what counts there. The Linux driver hides by mounts and
needs a link for the files it holds: those tests are skipped on Windows.
"""
import asyncio
import os
import shutil
import stat
import threading
from pathlib import Path

import pytest

import test_openshell_driver as LD
from openshell.launcher import handback as H
from openshell.launcher import held
from openshell.launcher import layout as L
from openshell.launcher import openshell_driver as OD
from openshell.launcher import openshell_windows as W
from openshell.launcher import supervisor as S
from openshell.launcher.driver import LaunchRequest

posix = pytest.mark.skipif(os.name == "nt", reason="making a link needs a privilege on Windows; the driver that "
                                                   "hides by mounts runs Linux sandboxes only")
FOLDERS = ("state-snapshots", "backups", "backend_migration")
CORRUPT = "auth.json.corrupt"
MANY = 20_000
SECONDS = 5.0


def _take_out(layout):
    return lambda path: held.quarantine(layout.state_dir, path)


def _top(home: Path) -> dict:
    """Every entry at the top of the home: name -> 'link' | 'dir' | 'file'."""
    return {p.name: "link" if p.is_symlink() else "dir" if p.is_dir() else "file" for p in home.iterdir()}


def _request(layout, tmp_path):
    grants = L.profile_grants(layout, LD._runtime(tmp_path), [])
    return LaunchRequest(sandbox_id="x", argv=[], cwd=tmp_path, env={}, grants=grants, network={},
                         log_path=tmp_path / "l", config_dir=layout.state_dir, home=layout.home, folders=[])


def _start(layout, tmp_path) -> OD.MountPlan:
    """What a start of the Linux driver does to the home, without a gateway: hold, then plan the mounts."""
    request = _request(layout, tmp_path)
    names = [Path(p).name for p in request.grants.denied if Path(p).parent == layout.home]
    held.hold(layout.home, names, _take_out(layout))
    return OD.plan_mounts(request, OD.ensure_masks(layout.state_dir))


def _stop(layout) -> None:
    held.release(layout.home, _take_out(layout))


def _snapshot(home: Path) -> Path:
    """Hermes's own quick snapshot of *home* (``hermes backup --quick``, ``/snapshot``, the snapshot an update
    takes): the folder it wrote."""
    from hermes_cli.backup import create_quick_snapshot

    snap_id = create_quick_snapshot(hermes_home=home)
    assert snap_id, "the snapshot was not taken"
    return home / "state-snapshots" / snap_id


def _denied(layout, tmp_path) -> list:
    """The deny list a Windows start hands the sandbox for this home."""
    grants = L.profile_grants(layout, LD._runtime(tmp_path), [])
    return [os.path.normcase(path) for path in W.build_windows_policy(grants, {"egress": "deny", "allow": []}, [])[1]]


def _covers(denied, path) -> bool:
    """Whether *path* is on the deny list or lies in a folder that is."""
    key = os.path.normcase(W.native(path))
    return any(key == entry or key.startswith((entry + "\\", entry + "/")) for entry in denied)


def _targets(spec: dict) -> dict:
    return {m["target"]: m for m in spec["template"]["driver_config"]["docker"]["mounts"]}


def _within(seconds: float, work) -> list:
    """Run *work* in a thread and give what it returned; fail when it has not ended after *seconds*."""
    out: list = []
    thread = threading.Thread(target=lambda: out.append(work()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"not done within {seconds} seconds"
    assert out, "the work raised"
    return out


# -- the list of a start -----------------------------------------------------------------------------

def test_a_start_lists_the_copy_places_whatever_hermes_lists(tmp_path, monkeypatch):
    """The launcher names these places itself: an installed Hermes whose own list lacks one hides it all the
    same. Listing them makes nothing in the profile."""
    from hermes_cli import profiles

    layout = LD._layout(tmp_path)
    before = _top(layout.home)
    monkeypatch.setattr(profiles, "PROFILE_CREDENTIAL_PATHS", frozenset({".env", "auth.json"}))
    listed = set(L.credential_paths(layout.home))
    assert {layout.home / name for name in (*FOLDERS, CORRUPT)} <= listed
    assert {*FOLDERS, CORRUPT} <= L.listed_names(layout.home, listed)
    assert _top(layout.home) == before


def test_the_windows_deny_list_covers_a_snapshot_folder_that_is_absent_at_the_start(tmp_path):
    """A deny is a rule on the path, so it holds for a folder that appears later and for what is written into
    it. The start makes nothing in the profile for it."""
    layout = LD._layout(tmp_path)
    denied = _denied(layout, tmp_path)
    for name in FOLDERS:
        assert os.path.normcase(W.native(layout.home / name)) in denied, name
    assert not set(FOLDERS) & set(_top(layout.home))
    copy = _snapshot(layout.home) / ".env"  # taken on this computer while the sandbox is on
    assert LD.SECRET in copy.read_text(encoding="utf-8")
    assert _covers(denied, copy) and _covers(denied, copy.parent)
    assert _covers(_denied(layout, tmp_path), copy)  # and the next start lists the folder again


def test_the_windows_deny_list_names_the_kept_copy_of_a_broken_sign_in_store_before_it_exists(tmp_path):
    layout = LD._layout(tmp_path)
    assert not (layout.home / CORRUPT).exists()
    assert os.path.normcase(W.native(layout.home / CORRUPT)) in _denied(layout, tmp_path)


def test_a_home_whose_files_are_not_held_gets_no_folder(tmp_path):
    """Windows, and Linux while no sandbox runs: nothing is made, noted or found."""
    layout = LD._layout(tmp_path)
    request = _request(layout, tmp_path)
    before = _top(layout.home)
    assert held.cover(layout.home / "state-snapshots") is False and held.uncovered(layout.home) == []
    plan = OD.plan_mounts(request, OD.ensure_masks(layout.state_dir))
    assert plan.made == [] and str(layout.home / "state-snapshots") in plan.unmasked_absent
    assert L.new_private_entries(layout.home, L.listed_names(layout.home, request.grants.denied)) == []
    assert _top(layout.home) == before


# -- the Linux driver's plan -------------------------------------------------------------------------

@posix
def test_the_plan_hides_a_snapshot_folder_that_is_absent_at_the_start(tmp_path):
    layout = LD._layout(tmp_path)
    folder = layout.home / "state-snapshots"
    assert not folder.exists()
    plan = _start(layout, tmp_path)
    mount = {m["target"]: m for m in plan.mounts}[str(folder)]
    assert mount["read_only"] is True and list(Path(mount["source"]).iterdir()) == []
    assert layout.state_dir in Path(mount["source"]).parents
    assert str(folder) in plan.masked and str(folder) in plan.made and str(folder) not in plan.unmasked_absent
    # What the launcher made for it: one empty folder of the owner's, a real one.
    st = os.lstat(folder)
    assert stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700 and list(folder.iterdir()) == []
    # The snapshot is taken on this computer while the sandbox is on: it is written, below the mount.
    copy = _snapshot(layout.home) / ".env"
    assert LD.SECRET in copy.read_text(encoding="utf-8") and folder in copy.parents
    assert list(Path(mount["source"]).iterdir()) == []
    # The sandbox stops: the snapshot stays where Hermes looks for it.
    _stop(layout)
    assert LD.SECRET in copy.read_text(encoding="utf-8") and not (layout.state_dir / "quarantine").exists()
    # A start that finds the folder hides it as before and makes nothing.
    plan = _start(layout, tmp_path)
    assert str(folder) in plan.masked and plan.made == []
    assert {m["target"]: m for m in plan.mounts}[str(folder)]["read_only"] is True
    _stop(layout)
    assert copy.is_file()


@posix
def test_every_copy_folder_is_made_for_the_mount_and_stays_an_empty_folder(tmp_path):
    layout = LD._layout(tmp_path)
    _request(layout, tmp_path)  # the folders every start makes for its read-only grants are there from here on
    before = _top(layout.home)
    plan = _start(layout, tmp_path)
    targets = {m["target"]: m for m in plan.mounts}
    for name in FOLDERS:
        assert targets[str(layout.home / name)]["read_only"] is True, name
    assert sorted(plan.made) == sorted(str(layout.home / name) for name in FOLDERS)
    _stop(layout)
    assert _top(layout.home) == {**before, **{name: "dir" for name in FOLDERS}}
    assert all(list((layout.home / name).iterdir()) == [] for name in FOLDERS)


@posix
def test_a_link_under_the_name_is_not_followed(tmp_path):
    layout = LD._layout(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept.txt").write_text("mine", encoding="utf-8")
    os.symlink(elsewhere, layout.home / "state-snapshots")
    held.hold(layout.home, [], _take_out(layout))
    assert held.cover(layout.home / "state-snapshots") is False and held.uncovered(layout.home) == []
    assert held.cover(layout.home / "workspace") is False and not (layout.home / "workspace").exists()
    _stop(layout)
    assert (layout.home / "state-snapshots").is_symlink() and os.listdir(elsewhere) == ["kept.txt"]


# -- the review at switch-off ------------------------------------------------------------------------

@posix
def test_the_review_has_no_row_for_a_folder_the_start_made_or_for_the_snapshot_in_it(tmp_path):
    """The folder is made before the sandbox exists and is mounted over for as long as it runs, so what is in
    it at switch-off was written on this computer: it is no change of the sandbox's."""
    layout = LD._layout(tmp_path)
    H.take_baseline(layout.home, layout.state_dir)
    _start(layout, tmp_path)
    assert H.diff(layout.home, layout.state_dir)["rows"] == []  # the list the page shows while the sandbox is on
    copy = _snapshot(layout.home) / ".env"
    _stop(layout)
    view = H.diff(layout.home, layout.state_dir)
    assert view["open"] and view["rows"] == [], [row["id"] for row in view["rows"]]
    assert LD.SECRET in copy.read_text(encoding="utf-8")


# -- the driver and the supervisor -------------------------------------------------------------------

@posix
def test_a_snapshot_taken_while_the_sandbox_is_on_is_mounted_over_and_stays_after_the_stop(tmp_path, monkeypatch):
    sup, api, rec, layout = LD._supervisor(tmp_path, monkeypatch)
    folder = layout.home / "state-snapshots"
    assert not folder.exists()
    found = {}

    async def scenario():
        await sup.start()
        try:
            (spec,) = [c[2] for c in api.calls if c[0] == "create"]
            for name in FOLDERS:
                assert _targets(spec)[str(layout.home / name)]["read_only"] is True, name
            assert str(folder) in sup.policy()["enforced"]["credential_masks"]
            found["copy"] = _snapshot(layout.home) / ".env"
            assert LD.SECRET in found["copy"].read_text(encoding="utf-8")
            assert await sup.hide_new_private() == []  # hidden already: no restart is needed for it
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert all(_top(layout.home)[name] == "dir" for name in FOLDERS)
    assert LD.SECRET in found["copy"].read_text(encoding="utf-8")
    assert not list((layout.state_dir / "quarantine").glob("*/state-snapshots"))


@posix
def test_a_snapshot_folder_removed_and_made_again_restarts_the_sandbox(tmp_path, monkeypatch):
    """A mount goes with the folder it is on. The folder that the next snapshot makes is found by the look
    that finds new copies, once, and the start that follows mounts over it."""
    sup, api, rec, layout = LD._supervisor(tmp_path, monkeypatch)
    monkeypatch.setattr(S, "PRIVATE_LOOK", 0.0)
    folder = layout.home / "state-snapshots"

    async def scenario():
        await sup.start()
        try:
            assert await sup.hide_new_private() == []
            shutil.rmtree(folder)  # by hand, on this computer
            assert await sup.hide_new_private() == []  # nothing is there to read
            copy = _snapshot(layout.home) / ".env"
            assert LD.SECRET in copy.read_text(encoding="utf-8")
            assert await sup.hide_new_private() == ["state-snapshots"]
            assert await sup.hide_new_private() == []
            creates = [c[2] for c in api.calls if c[0] == "create"]
            assert len(creates) == 2 and _targets(creates[-1])[str(folder)]["read_only"] is True
            assert sup.state == "running"
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert _top(layout.home)["state-snapshots"] == "dir"


# -- the kept copy of a sign-in store that cannot be parsed ---------------------------------------------

@posix
def test_the_kept_copy_of_a_broken_sign_in_store_is_written_into_the_held_folder(tmp_path):
    layout = LD._layout(tmp_path)
    plan = _start(layout, tmp_path)
    name = layout.home / CORRUPT
    assert held.is_link(name) and not name.exists() and str(name) in plan.held
    assert str(name) not in {m["target"] for m in plan.mounts} and str(name) not in plan.unmasked_absent
    # Hermes on this computer finds a store it cannot parse and keeps a copy (hermes_cli.auth: copy2 to the
    # store's name with ".corrupt" after it).
    store = layout.home / "auth.json"
    store.write_text('{"providers": {"nous": {"refresh_token": "' + LD.SECRET + '"', encoding="utf-8")
    shutil.copy2(store, store.with_suffix(".json.corrupt"))
    assert held.is_link(name), "the copy stands under a name the sandbox can open"
    assert LD.SECRET in (held.folder(layout.home) / CORRUPT).read_text(encoding="utf-8")
    assert held.guard(layout.home, _take_out(layout)) == []
    _stop(layout)
    assert _top(layout.home)[CORRUPT] == "file" and LD.SECRET in name.read_text(encoding="utf-8")


@posix
def test_a_held_folder_without_the_link_for_the_kept_copy_is_released_as_before(tmp_path):
    """The two forms a held folder has: with the launcher's link for the kept copy of a broken sign-in store,
    and without it. Both are settled, and the next start makes the form with the link."""
    layout = LD._layout(tmp_path)
    _request(layout, tmp_path)  # the folders every start makes for its read-only grants are there from here on
    before = _top(layout.home)
    env = (layout.home / ".env").read_bytes()
    linked = held.hold(layout.home, [".env", "auth.json"], _take_out(layout))
    (layout.home / CORRUPT).unlink(missing_ok=True)
    folder = held.folder(layout.home)
    record = [n for n in linked if n != CORRUPT]
    (folder / ".linked.json").write_text(str(record).replace("'", '"'), encoding="utf-8")
    assert sorted(p.name for p in folder.iterdir()) == [".env", ".linked.json", "auth.json"]
    assert held.guard(layout.home, _take_out(layout)) == [] and CORRUPT not in _top(layout.home)
    assert held.release(layout.home, _take_out(layout))["restored"] == [".env", "auth.json"]
    assert _top(layout.home) == before and (layout.home / ".env").read_bytes() == env
    _start(layout, tmp_path)
    assert held.is_link(layout.home / CORRUPT)
    _stop(layout)
    assert CORRUPT not in _top(layout.home) and (layout.home / ".env").read_bytes() == env


# -- cost --------------------------------------------------------------------------------------------

def test_a_snapshot_folder_with_20000_entries_costs_a_start_no_time(tmp_path):
    """What a start, a look while the sandbox is on and a stop do with a snapshot folder of 20,000 entries,
    each within five seconds and with the right answer: the folder is hidden as a whole, by one deny or one
    mount, and nothing in it is listed, opened or removed."""
    layout = LD._layout(tmp_path)
    home = layout.home
    folder = home / "state-snapshots"
    folder.mkdir()
    for n in range(MANY):
        os.close(os.open(folder / f"20261130-{n:06d}", os.O_CREAT | os.O_WRONLY))
    (denied,) = _within(SECONDS, lambda: _denied(layout, tmp_path))
    assert _covers(denied, folder / "20261130-000000" / ".env")
    assert len([entry for entry in denied if _covers([os.path.normcase(W.native(folder))], entry)]) == 1
    listed = L.listed_names(home, L.credential_paths(home))
    if os.name != "nt":
        (plan,) = _within(SECONDS, lambda: _start(layout, tmp_path))
        assert str(folder) in plan.masked and str(folder) not in plan.made
        assert len([m for m in plan.mounts if m["target"].startswith(str(folder))]) == 1
    assert _within(SECONDS, lambda: L.new_private_entries(home, listed)) == [[]]
    _within(SECONDS, lambda: held.release(home, _take_out(layout)))
    assert len(os.listdir(folder)) == MANY
