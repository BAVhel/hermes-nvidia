"""A link at the top of the profile folder under the name of a credential store.

Hermes on this computer writes its credential stores by name: ``hermes mcp login`` into ``mcp-tokens``, a
sign-in into ``auth.json``. The sandbox writes the top of the profile folder, so it can leave a link under such a
name toward a folder it reads, and what Hermes writes next lands there. A start therefore takes out a link that
leads into the home or into a folder the sandbox is granted, and leaves one that leads anywhere else (the user's
own arrangement). While a sandbox is on, a link that was not there at the start is taken out wherever it leads.
The link goes into the launcher's quarantine folder as itself; nothing behind it is listed, read or changed.

Every link here is made inside the test's temp folder. The tests drive the real layout, held-folder, driver,
supervisor and review code.
"""
import asyncio
import errno
import os
import stat
from pathlib import Path

import pytest

import test_copy_folder_name_is_a_link as C
import test_copy_folders_hidden as T
import test_openshell_driver as LD
import test_private_entry_while_on as PW
from openshell.launcher import handback as H
from openshell.launcher import held
from openshell.launcher import layout as L
from openshell.launcher import openshell_driver as OD
from openshell.launcher import openshell_windows as W
from openshell.launcher import supervisor as S
from openshell.launcher.driver import LaunchRequest

LINKS = ["symlink", "junction"]
NAME = "mcp-tokens"
MANY = 20_000


def _world(tmp_path: Path, files: int = 1) -> tuple:
    """A profile, a runtime in a folder of its own, a folder the sandbox is granted (with what is in it) and a
    folder that is out of its reach."""
    layout = LD._layout(tmp_path)
    runtime = LD._runtime(tmp_path / "runtime")
    granted, before = C._granted(tmp_path, files)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "token.json").write_text('{"mine": true}', encoding="utf-8")
    return layout, runtime, granted, before, elsewhere, [{"path": str(granted), "access": "rw"}]


def _supervisor(layout, runtime, folders, monkeypatch):
    """A running supervisor whose start is a stand-in that lists the home as a real start does."""
    sup = PW.Supervisor(layout, runtime, PW.load_spec(layout), PW.QuietDriver(), outer_port=1)
    starts = []

    async def start_locked():
        sup.state = "starting"
        sup._grants = L.profile_grants(layout, runtime, list(folders))
        sup._listed_private = L.listed_names(layout.home, sup._grants.denied)
        starts.append(1)
        sup.state = "running"

    sup._start_locked = start_locked
    monkeypatch.setattr(S, "PRIVATE_LOOK", 0.0)
    return sup, starts


def _quarantined(layout, name: str = NAME) -> list:
    return list((layout.state_dir / "quarantine").glob(f"*/{name}"))


def _is_the_link(kept: Path, toward: Path) -> bool:
    return L.stands_for_another(os.lstat(kept)) and os.path.samefile(kept, toward)


# -- while a sandbox is on ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", LINKS)
def test_a_link_that_appears_under_a_listed_name_is_taken_out_at_the_next_look(tmp_path, monkeypatch, kind):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    sup, starts = _supervisor(layout, runtime, folders, monkeypatch)
    name = layout.home / NAME
    assert not os.path.lexists(name)  # absent at the start, and on the start's list all the same

    async def main():
        await sup.start()
        assert os.path.normcase(NAME) in sup._listed_private and await sup.hide_new_private() == []
        C._plant(kind, name, granted)
        assert await sup.hide_new_private() == []  # taken out at this look; nothing was mounted on the name
        assert not os.path.lexists(name)
        # A link toward a folder out of the sandbox's reach was not there at the start either: it goes too.
        C._plant(kind, layout.home / "vault", elsewhere)
        assert await sup.hide_new_private() == [] and not os.path.lexists(layout.home / "vault")

    asyncio.run(main())
    assert sup.driver.stops == 0 and starts == [1] and sup.state == "running"  # no restart
    (kept,) = _quarantined(layout)
    assert _is_the_link(kept, granted) and C._bytes_of(granted) == before
    assert _is_the_link(_quarantined(layout, "vault")[0], elsewhere) and os.listdir(elsewhere) == ["token.json"]


@pytest.mark.parametrize("kind", LINKS)
def test_a_link_that_stood_at_the_start_and_leads_out_of_reach_stays_through_every_look(tmp_path, monkeypatch, kind):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    name = layout.home / NAME
    C._plant(kind, name, elsewhere)
    text = os.readlink(name)
    sup, starts = _supervisor(layout, runtime, folders, monkeypatch)

    async def main():
        await sup.start()
        for _ in range(3):
            assert await sup.hide_new_private() == []
        assert os.readlink(name) == text
        # The same name, another link: this one was not there at the start.
        (os.rmdir if stat.S_ISDIR(os.lstat(name).st_mode) else os.unlink)(name)
        C._plant(kind, name, granted)
        assert await sup.hide_new_private() == [] and not os.path.lexists(name)

    asyncio.run(main())
    assert sup.driver.stops == 0 and _is_the_link(_quarantined(layout)[0], granted)
    assert C._bytes_of(granted) == before and os.listdir(elsewhere) == ["token.json"]


# -- at a start --------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", LINKS)
def test_a_link_into_a_granted_folder_at_the_start_is_taken_out_and_the_start_goes_on(tmp_path, kind):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    name = layout.home / NAME
    C._plant(kind, name, granted)
    grants = L.profile_grants(layout, runtime, folders)
    assert not os.path.lexists(name) and name in grants.denied
    denied = [os.path.normcase(p) for p in W.build_windows_policy(grants, {"egress": "deny", "allow": []}, [])[1]]
    assert os.path.normcase(W.native(name)) in denied
    if os.name != "nt":
        request = LaunchRequest(sandbox_id="x", argv=[], cwd=tmp_path, env={}, grants=grants, network={},
                                log_path=tmp_path / "l", config_dir=layout.state_dir, home=layout.home,
                                folders=folders)
        held.hold(layout.home, [p.name for p in grants.denied if p.parent == layout.home], T._take_out(layout))
        plan = OD.plan_mounts(request, OD.ensure_masks(layout.state_dir))
        assert str(name) in plan.unmasked_absent and str(name) not in {m["target"] for m in plan.mounts}
        T._stop(layout)
    (kept,) = _quarantined(layout)
    assert _is_the_link(kept, granted) and C._bytes_of(granted) == before


@pytest.mark.parametrize("kind", LINKS)
@pytest.mark.parametrize("where", ["inside the home", "a folder that is not there yet", "the sandbox's scratch"])
def test_a_link_into_any_place_the_sandbox_reads_is_taken_out(tmp_path, kind, where):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    toward = {"inside the home": layout.home / "workspace" / "notes",
              "a folder that is not there yet": granted / "later" / "tokens",
              "the sandbox's scratch": layout.box / "tmp" / "x"}[where]
    toward.mkdir(parents=True)
    name = layout.home / NAME
    C._plant(kind, name, toward)
    if where == "a folder that is not there yet":
        os.rmdir(toward)
        os.rmdir(toward.parent)  # nothing is behind the link, two folders deep
    L.profile_grants(layout, runtime, folders)
    assert not os.path.lexists(name) and len(_quarantined(layout)) == 1
    assert {n: b for n, b in C._bytes_of(granted).items()} == before


@pytest.mark.parametrize("kind", LINKS)
def test_a_link_that_leads_out_of_the_sandboxs_reach_stays_at_the_start(tmp_path, kind):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    name = layout.home / NAME
    C._plant(kind, name, elsewhere)
    text = os.readlink(name)
    grants = L.profile_grants(layout, runtime, folders)
    assert os.readlink(name) == text and name in grants.denied
    assert not (layout.state_dir / "quarantine").exists() and os.listdir(elsewhere) == ["token.json"]
    assert L.clear_new_links(layout, L.listed_names(layout.home, grants.denied)) == []
    assert os.readlink(name) == text


def test_a_real_folder_and_a_real_file_under_listed_names_are_untouched(tmp_path, monkeypatch):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    (layout.home / NAME).mkdir()
    (layout.home / NAME / "server.json").write_text('{"token": "t"}', encoding="utf-8")
    (layout.home / "honcho.json").write_text('{"apiKey": "h"}', encoding="utf-8")
    sup, starts = _supervisor(layout, runtime, folders, monkeypatch)

    async def main():
        await sup.start()
        assert await sup.hide_new_private() == [] and await sup.hide_new_private() == []

    asyncio.run(main())
    assert (layout.home / NAME / "server.json").read_text(encoding="utf-8") == '{"token": "t"}'
    assert (layout.home / "honcho.json").read_text(encoding="utf-8") == '{"apiKey": "h"}'
    assert sup.driver.stops == 0 and not (layout.state_dir / "quarantine").exists()


def test_the_users_own_link_at_the_sign_in_store_stays(tmp_path, monkeypatch):
    """The user keeps ``auth.json`` elsewhere and links it: the start and every look leave the link as it is."""
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    own = tmp_path / "dotfiles" / "auth.json"
    own.parent.mkdir()
    own.write_text('{"mine": true}', encoding="utf-8")
    (layout.home / "auth.json").unlink()
    try:
        os.symlink(own, layout.home / "auth.json")
    except OSError as exc:
        pytest.skip(f"this account cannot make a symbolic link ({exc})")
    text = os.readlink(layout.home / "auth.json")
    sup, starts = _supervisor(layout, runtime, folders, monkeypatch)

    async def main():
        await sup.start()
        assert await sup.hide_new_private() == [] and await sup.hide_new_private() == []

    asyncio.run(main())
    assert os.readlink(layout.home / "auth.json") == text and own.read_text(encoding="utf-8") == '{"mine": true}'
    assert sup.driver.stops == 0 and not (layout.state_dir / "quarantine").exists()


@T.posix
def test_the_launchers_own_links_are_never_taken_out(tmp_path, monkeypatch):
    """With the real driver: the links ``hold`` leaves under the held names are told by its record and their
    text, also the one the guard puts back; a link of another kind under such a name is taken out."""
    sup, api, rec, layout = LD._supervisor(tmp_path, monkeypatch)
    monkeypatch.setattr(S, "PRIVATE_LOOK", 0.0)
    names = (".env", ".op.env", "auth.json", "auth.json.corrupt")

    async def scenario():
        await sup.start()
        try:
            for _ in range(2):
                assert await sup.hide_new_private() == []
            assert all(held.is_link(layout.home / n) for n in names)
            (layout.home / ".op.env").unlink()
            (layout.home / ".op.env").write_text("PLANTED=1\n", encoding="utf-8")
            assert await sup.guard() == [".op.env"]  # the guard's own link, made a moment ago
            assert await sup.hide_new_private() == [] and held.is_link(layout.home / ".op.env")
            (layout.home / ".op.env").unlink()
            os.symlink(tmp_path, layout.home / ".op.env")  # not the launcher's: it leads somewhere else
            assert await sup.hide_new_private() == [] and not os.path.lexists(layout.home / ".op.env")
            assert await sup.guard() == [".op.env"] and held.is_link(layout.home / ".op.env")
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert len([c for c in api.calls if c[0] == "create"]) == 1  # never a restart for it
    assert T._top(layout.home)[".env"] == "file" and held.DIRNAME not in T._top(layout.home)


def test_the_review_has_no_row_for_a_link_the_start_took_out(tmp_path):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    L.profile_grants(layout, runtime, folders)
    C._plant(C.LINK, layout.home / NAME, granted)
    H.take_baseline(layout.home, layout.state_dir)
    L.profile_grants(layout, runtime, folders)  # the start
    assert not os.path.lexists(layout.home / NAME)
    view = H.diff(layout.home, layout.state_dir)
    assert view["open"] and view["rows"] == [], [row["id"] for row in view["rows"]]


def test_a_start_is_refused_while_a_link_into_reach_cannot_be_moved_out(tmp_path, monkeypatch):
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    C._plant(C.LINK, layout.home / NAME, granted)

    def refuse(state_dir, path):
        raise OSError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(held, "take_out_entry", refuse)
    with pytest.raises(L.LayoutError, match="mcp-tokens in the profile folder is a link into a folder the sandbox"):
        L.profile_grants(layout, runtime, folders)
    assert L.stands_for_another(os.lstat(layout.home / NAME)) and C._bytes_of(granted) == before


@pytest.mark.skipif(os.name != "nt", reason="a link toward another computer is a Windows path")
def test_a_link_toward_another_computer_is_taken_out_and_never_opened(tmp_path, monkeypatch):
    """Where such a link leads cannot be told without opening it, and opening it signs in to the computer it
    names. It is taken out as a link. The recorder fails the test before any path below the link is asked for."""
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path)
    name = layout.home / NAME
    try:
        os.symlink(r"\\127.0.0.1\no-such-share\tokens", name, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"this account cannot make a symbolic link ({exc})")
    asked = []
    real_stat = os.stat

    def recorded(path, *args, **kwargs):
        if not isinstance(path, int) and os.path.normcase(os.fspath(path)).startswith(os.path.normcase(str(name))):
            asked.append(os.fspath(path))
            raise OSError(errno.EACCES, "not opened in a test", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", recorded)
    L.profile_grants(layout, runtime, folders)
    monkeypatch.undo()
    assert asked == [] and not os.path.lexists(name)
    (kept,) = _quarantined(layout)
    assert os.readlink(kept).endswith(r"no-such-share\tokens")


# -- cost --------------------------------------------------------------------------------------------

def test_a_link_toward_20000_entries_costs_a_start_and_a_look_nothing(tmp_path, monkeypatch):
    """The start and the look read the link's text and rename the link. The folder it leads to is not listed,
    whatever is in it: each is done within five seconds, and no listing names the folder or the link."""
    layout, runtime, granted, before, elsewhere, folders = _world(tmp_path, MANY)
    name = layout.home / NAME
    listed = []
    for call in ("scandir", "listdir"):
        real = getattr(os, call)
        monkeypatch.setattr(os, call, lambda path=".", real=real: listed.append(path) or real(path))
    C._plant(C.LINK, name, granted)
    (grants,) = T._within(T.SECONDS, lambda: L.profile_grants(layout, runtime, folders))
    assert not os.path.lexists(name)
    C._plant(C.LINK, name, granted)
    names = L.listed_names(layout.home, grants.denied)
    assert T._within(T.SECONDS, lambda: L.clear_new_links(layout, names)) == [[os.path.normcase(NAME)]]
    seen = {os.path.normcase(os.fspath(path)) for path in listed if not isinstance(path, int)}
    assert not {os.path.normcase(str(granted)), os.path.normcase(str(name))} & seen
    monkeypatch.undo()
    assert not os.path.lexists(name) and len(_quarantined(layout)) + len(_quarantined(layout, NAME + ".1")) == 2
    assert len(os.listdir(granted)) == MANY and C._bytes_of(granted) == before
