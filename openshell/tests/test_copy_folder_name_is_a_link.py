"""What stands under the name of a folder Hermes writes copies of the credential files into, when it is no folder.

The sandbox writes the top of the profile folder. A link it leaves there named ``state-snapshots`` (or ``backups``,
``backend_migration``), toward a folder it can read, makes Hermes on this computer write its next snapshot,
``.env`` included, into that folder. So a start takes such an entry out, as itself, before the folder is made
and mounted over (Linux) or the deny list is used (Windows), and the look that runs while a sandbox is on does
the same. These tests plant a symbolic link, a junction (Windows) and a plain file, each link toward a folder
of the test that holds a file, and drive the real layout, held-folder, driver, supervisor and review code.
"""
import asyncio
import errno
import os
import shutil
import stat
from pathlib import Path

import pytest

import test_copy_folders_hidden as T
import test_openshell_driver as LD
import test_private_entry_while_on as PW
from openshell.launcher import handback as H
from openshell.launcher import held
from openshell.launcher import layout as L
from openshell.launcher import openshell_driver as OD
from openshell.launcher import openshell_windows as W
from openshell.launcher import supervisor as S
from openshell.launcher.driver import DriverUnavailable

WINDOWS = os.name == "nt"
KINDS = ["symlink", "junction", "file"]
LINK = "junction" if WINDOWS else "symlink"
NAME = "state-snapshots"
MANY = 20_000


def _granted(tmp_path: Path, files: int = 1) -> tuple:
    """A folder of the user's that the sandbox reads, with what is in it: the folder and ``{name: bytes}``."""
    folder = tmp_path / "granted"
    folder.mkdir()
    (folder / "notes.txt").write_bytes(b"the user's own notes\n")
    for n in range(files - 1):
        os.close(os.open(folder / f"item-{n:06d}", os.O_CREAT | os.O_WRONLY))
    return folder, _bytes_of(folder)


def _bytes_of(folder: Path) -> dict:
    return {name: (folder / name).read_bytes() for name in sorted(os.listdir(folder))}


def _plant(kind: str, at: Path, toward: Path) -> None:
    """Put what a sandbox could leave under the name *at*: a link of *kind* toward *toward*, or a plain file."""
    if kind == "file":
        at.write_text("planted", encoding="utf-8")
    elif kind == "junction":
        if not WINDOWS:
            pytest.skip("only Windows has junctions")
        import _winapi

        _winapi.CreateJunction(str(toward), str(at))
    else:
        try:
            os.symlink(toward, at, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"this account cannot make a symbolic link ({exc})")


def _kept(layout) -> Path:
    """The one entry of that name in the launcher's quarantine folder."""
    (kept,) = list((layout.state_dir / "quarantine").glob(f"*/{NAME}"))
    return kept


def _is_the_entry(kind: str, kept: Path, toward: Path) -> bool:
    """Whether *kept* is the planted entry itself: the link with its target, or the file with its text."""
    st = os.lstat(kept)
    if kind == "file":
        return stat.S_ISREG(st.st_mode) and kept.read_text(encoding="utf-8") == "planted"
    return L.stands_for_another(st) and os.path.samefile(kept, toward)


# -- at a start --------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
def test_a_start_takes_out_what_is_no_folder_under_a_copy_name(tmp_path, kind):
    layout = LD._layout(tmp_path)
    granted, before = _granted(tmp_path)
    name = layout.home / NAME
    _plant(kind, name, granted)
    if WINDOWS:
        denied = T._denied(layout, tmp_path)
        assert not os.path.lexists(name) and os.path.normcase(W.native(name)) in denied
    else:
        plan = T._start(layout, tmp_path)
        st = os.lstat(name)
        assert stat.S_ISDIR(st.st_mode) and list(name.iterdir()) == [] and str(name) in plan.made
        mount = {m["target"]: m for m in plan.mounts}[str(name)]
        assert mount["read_only"] is True and list(Path(mount["source"]).iterdir()) == []
        assert not [m["target"] for m in plan.mounts if os.path.islink(m["target"])], "a mount on a link"
        assert not held.is_link(name) and NAME not in os.listdir(held.folder(layout.home))
    assert _is_the_entry(kind, _kept(layout), granted)
    assert _bytes_of(granted) == before
    # The next snapshot Hermes takes on this computer is written into the profile's own folder.
    copy = T._snapshot(layout.home) / ".env"
    assert LD.SECRET in copy.read_text(encoding="utf-8") and not L.in_the_way(name)
    assert _bytes_of(granted) == before
    if not WINDOWS:
        T._stop(layout)


@pytest.mark.parametrize("name", ["backups", "backend_migration"])
def test_the_other_copy_folder_names_are_cleared_the_same_way(tmp_path, name):
    layout = LD._layout(tmp_path)
    granted, before = _granted(tmp_path)
    _plant(LINK, layout.home / name, granted)
    assert L.clear_copy_names(layout) == [name] and L.clear_copy_names(layout) == []
    assert not os.path.lexists(layout.home / name) and _bytes_of(granted) == before
    (kept,) = list((layout.state_dir / "quarantine").glob(f"*/{name}"))
    assert L.stands_for_another(os.lstat(kept)) and os.path.samefile(kept, granted)


def test_a_folder_under_the_name_is_left_alone(tmp_path):
    """A real folder is what belongs there, with or without something in it: nothing is taken out."""
    layout = LD._layout(tmp_path)
    (layout.home / NAME / "20261130-000000").mkdir(parents=True)
    (layout.home / "backups").mkdir()
    assert L.clear_copy_names(layout) == [] and not L.in_the_way(layout.home / NAME)
    L.profile_grants(layout, LD._runtime(tmp_path), [])
    assert (layout.home / NAME / "20261130-000000").is_dir() and (layout.home / "backups").is_dir()
    assert not (layout.state_dir / "quarantine").exists()


def test_the_review_has_no_row_for_an_entry_the_start_took_out(tmp_path):
    """The entry was there at switch-on and the launcher moved it: that is no change of the sandbox's."""
    layout = LD._layout(tmp_path)
    L.profile_grants(layout, LD._runtime(tmp_path), [])
    _plant("file", layout.home / NAME, tmp_path)
    H.take_baseline(layout.home, layout.state_dir)
    L.profile_grants(layout, LD._runtime(tmp_path), [])  # the start
    assert not os.path.lexists(layout.home / NAME)
    view = H.diff(layout.home, layout.state_dir)
    assert view["open"] and view["rows"] == [], [row["id"] for row in view["rows"]]


# -- while a sandbox is on ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
def test_the_look_takes_out_an_entry_that_appears_and_names_it_once(tmp_path, monkeypatch, kind):
    sup, home, starts = PW._supervisor(tmp_path, monkeypatch)
    granted, before = _granted(tmp_path)

    async def main():
        await sup.start()
        assert await sup.hide_new_private() == []
        _plant(kind, home / NAME, granted)
        assert await sup.hide_new_private() == [NAME]
        assert not os.path.lexists(home / NAME)
        assert await sup.hide_new_private() == []

    asyncio.run(main())
    assert sup.driver.stops == 1 and sup.state == "running" and len(starts) == 2  # one restart
    assert _is_the_entry(kind, _kept(sup.layout), granted) and _bytes_of(granted) == before


@T.posix
def test_a_link_put_where_a_removed_folder_was_is_taken_out_and_the_folder_is_mounted_over_again(tmp_path, monkeypatch):
    """The Linux driver's mount is on the folder; the name is free for a link only after the folder was removed
    on this computer. The look takes the link out and the restart makes the folder and mounts over it."""
    sup, api, rec, layout = LD._supervisor(tmp_path, monkeypatch)
    monkeypatch.setattr(S, "PRIVATE_LOOK", 0.0)
    granted, before = _granted(tmp_path)
    name = layout.home / NAME

    async def scenario():
        await sup.start()
        try:
            shutil.rmtree(name)
            os.symlink(granted, name)
            assert await sup.hide_new_private() == [NAME]
            assert await sup.hide_new_private() == []
            creates = [c[2] for c in api.calls if c[0] == "create"]
            assert len(creates) == 2 and T._targets(creates[-1])[str(name)]["read_only"] is True
            assert stat.S_ISDIR(os.lstat(name).st_mode) and sup.state == "running"
            copy = T._snapshot(layout.home) / ".env"
            assert LD.SECRET in copy.read_text(encoding="utf-8") and name in copy.parents
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert _is_the_entry("symlink", _kept(layout), granted) and _bytes_of(granted) == before


# -- the mount plan by itself ------------------------------------------------------------------------

@T.posix
def test_the_plan_takes_out_an_entry_that_appears_after_the_list_was_made(tmp_path, monkeypatch):
    layout = LD._layout(tmp_path)
    granted, before = _granted(tmp_path)
    request = T._request(layout, tmp_path)
    name = layout.home / NAME
    os.symlink(granted, name)
    held.hold(layout.home, [Path(p).name for p in request.grants.denied if Path(p).parent == layout.home],
              T._take_out(layout))
    plan = OD.plan_mounts(request, OD.ensure_masks(layout.state_dir))
    assert stat.S_ISDIR(os.lstat(name).st_mode) and str(name) in plan.made and str(name) in plan.masked
    assert not [m["target"] for m in plan.mounts if os.path.islink(m["target"])]
    assert _is_the_entry("symlink", _kept(layout), granted) and _bytes_of(granted) == before
    # When it cannot be taken out, the start is refused: no sandbox runs with a mount on a link.
    T._stop(layout)
    shutil.rmtree(name)
    os.symlink(granted, name)
    held.hold(layout.home, [], T._take_out(layout))

    def refuse(state_dir, path):
        raise OSError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(held, "take_out_entry", refuse)
    with pytest.raises(DriverUnavailable, match="is not a folder and could not be moved out"):
        OD.plan_mounts(request, OD.ensure_masks(layout.state_dir))
    assert os.path.islink(name) and _bytes_of(granted) == before
    T._stop(layout)


@T.posix
def test_a_file_under_a_copy_folder_name_is_never_held(tmp_path):
    """The launcher's own links stand under file names only, so a link under one of these names is never its."""
    layout = LD._layout(tmp_path)
    (layout.home / "backups").write_text("planted", encoding="utf-8")
    linked = held.hold(layout.home, ["backups", ".env"], T._take_out(layout))
    assert "backups" not in linked and ".env" in linked
    assert T._top(layout.home)["backups"] == "file" and "backups" not in os.listdir(held.folder(layout.home))
    T._stop(layout)


# -- a quarantine folder on another volume -----------------------------------------------------------

def _no_rename_into_quarantine(monkeypatch) -> None:
    real = os.rename

    def rename(src, dst, *args, **kwargs):
        if "quarantine" in Path(dst).parts:
            raise OSError(errno.EXDEV, "Invalid cross-device link", str(src))
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)


def test_a_link_is_taken_off_as_the_link_when_the_quarantine_folder_is_on_another_volume(tmp_path, monkeypatch):
    layout = LD._layout(tmp_path)
    granted, before = _granted(tmp_path)
    _plant(LINK, layout.home / NAME, granted)
    _no_rename_into_quarantine(monkeypatch)
    assert L.clear_copy_names(layout) == [NAME]
    assert not os.path.lexists(layout.home / NAME) and _bytes_of(granted) == before
    (note,) = list((layout.state_dir / "quarantine").glob(f"*/{NAME}.link.txt"))
    assert "granted" in note.read_text(encoding="utf-8")  # where the link led, as text


def test_a_start_is_refused_while_a_file_under_the_name_cannot_be_moved_out(tmp_path, monkeypatch):
    layout = LD._layout(tmp_path)
    _plant("file", layout.home / NAME, tmp_path)
    _no_rename_into_quarantine(monkeypatch)
    assert L.clear_copy_names(layout) == [NAME]  # named, and still there
    with pytest.raises(L.LayoutError, match="state-snapshots in the profile folder is not a folder"):
        L.profile_grants(layout, LD._runtime(tmp_path), [])
    assert (layout.home / NAME).read_text(encoding="utf-8") == "planted"


# -- cost --------------------------------------------------------------------------------------------

def test_a_link_toward_a_folder_of_20000_entries_costs_nothing_and_the_folder_is_never_listed(tmp_path, monkeypatch):
    """The start and the look rename the link. What it leads to is not listed, opened or changed, so its size
    is no cost: each is done within five seconds, and no listing names the folder or the link."""
    layout = LD._layout(tmp_path)
    granted, before = _granted(tmp_path, MANY)
    listed = []
    for call in ("scandir", "listdir"):
        real = getattr(os, call)
        monkeypatch.setattr(os, call, lambda path=".", real=real: listed.append(path) or real(path))
    _plant(LINK, layout.home / NAME, granted)
    if WINDOWS:
        T._within(T.SECONDS, lambda: T._denied(layout, tmp_path))
    else:
        T._within(T.SECONDS, lambda: T._start(layout, tmp_path))
        T._stop(layout)
        os.rmdir(layout.home / NAME)  # the empty folder the start made
    _plant(LINK, layout.home / NAME, granted)
    assert T._within(T.SECONDS, lambda: L.clear_copy_names(layout)) == [[NAME]]
    seen = {os.path.normcase(os.fspath(path)) for path in listed if not isinstance(path, int)}
    assert not {os.path.normcase(str(granted)), os.path.normcase(str(layout.home / NAME))} & seen
    monkeypatch.undo()
    assert len(os.listdir(granted)) == MANY and _bytes_of(granted) == before
