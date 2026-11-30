"""A switch-off from a terminal clears the profile's marker only once the launcher it stopped has gone.

``hermes sandbox off`` with no launcher to hand the work to stops the launcher's login service itself. A service
manager can end a process a moment after it was told to, and a launcher that is still alive when its profile's
marker goes marks the profile again in order to end its sandbox. Ended in the middle of that, it leaves the
profile marked although nothing runs. So the switch-off waits until no launcher of the profile is alive before
it hands the home back and clears the marker, and it looks at the marker once more before it answers.

A launcher proves that it is alive by the lock it holds from its first look until its process ends
(``login_service.LauncherLock``); the launcher's state file is not needed for it. A launcher of a build that takes
no lock is waited for on the service manager's word, and the marker is looked at again after one look of such a
launcher. A launcher that does not go keeps the profile marked and its home as it was.

The launcher is the plugin's own watcher (``launcher_cli._end_when_cut_off``) in a thread of its own. Its process
is "ended" as the system ends one: its thread runs nothing more, the lock it held is free and the service manager
has no process of it. One test ends a real process that holds the lock. The service manager and core's marker are
the switch tests' stand-ins; nothing starts a sandbox and no test asks this computer's service manager.
"""
import argparse
import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_handback as TH
from openshell import launcher_cli as CLI
from openshell.launcher import handback as H
from openshell.launcher import layout as L
from openshell.launcher import login_service as LS
from openshell.launcher import supervisor as S
from openshell.launcher import switch as SW
from test_handback_wiring import _user_home
from test_switch_flow import FakeMarkers, FakeService, env  # noqa: F401  (the switch fixture)
from test_switch_service import Recorder

MAIN = threading.main_thread()  # the test's own thread: the terminal's command runs in it
STEPS = ["mark", "end_sandbox", "unregister"]  # where a launcher that ends a sandbox nobody owns can be ended
STILL_RUNNING = ("The sandbox couldn't be stopped (its launcher is still running). It stays switched on. "
                 "Run `hermes -p work sandbox off` again.")
PLANTED = "scripts/planted.sh"


class Markers(FakeMarkers):
    """Core's marker. It notes whether a launcher was alive each time the terminal cleared the marker."""

    def __init__(self, log, world):
        super().__init__(log)
        self.world, self.looks, self.kept = world, 0, False

    def run_elsewhere(self, profile, *, root=None):
        if threading.current_thread() is not MAIN:
            self.looks += 1
        return super().run_elsewhere(profile, root=root)

    def mark_profile_run_elsewhere(self, profile, plugin, *, root=None):
        self.world.gate()
        super().mark_profile_run_elsewhere(profile, plugin, root=root)
        self.world.marked_again.set()
        self.world.reached("mark")

    def clear_profile_run_elsewhere(self, profile, plugin, *, root=None):
        if threading.current_thread() is not MAIN:
            self.world.gate()
            return super().clear_profile_run_elsewhere(profile, plugin, root=root)
        self.world.cleared_with_a_launcher_alive.append(self.world.alive())
        if self.kept:  # the marker's file cannot be removed
            self.log.append("clear")
            return False
        had = super().clear_profile_run_elsewhere(profile, plugin, root=root)
        self.world.unmarked.set()
        return had


class Manager(FakeService):
    """The service manager. A stop returns at once and says whether the service was running; the launcher's
    process is ended ``World.after`` seconds later, as Task Scheduler ends a task a moment after it was told to.
    ``World.tracks`` False: from the stop on the manager says "stopped" although the process is still there."""

    def __init__(self, defn, log, world):
        super().__init__(defn, log)
        self.world, self.registered, self.told = world, True, False

    def stop(self):
        self.log.append("stop")
        running = self.world.alive()
        if running:
            self.told = True
            self.world.end_later()
        return running

    def uninstall(self):
        super().uninstall()
        self.world.reached("unregister")

    def state(self):
        if not self.registered:
            return "absent"
        return "running" if self.world.alive() and (self.world.tracks or not self.told) else "stopped"


class World:
    """One profile that is switched on and marked, its service manager, and at most one launcher."""

    def __init__(self, layout, log, runtime):
        self.layout, self.log, self.runtime = layout, log, runtime
        self.markers = Markers(log, self)
        self.service = Manager(LS.define(layout, runtime, {}), log, self)
        self.after, self.tracks = 0.3, True  # when the service manager ends the launcher, and whether it knows
        self.dies_at = self.holds_at = None  # the step at which the launcher is ended, or stays until it is
        self.sup = self.loop = self.task = self.thread = self.timer = None
        self.launcher = False
        self.dead, self.released, self.held = threading.Event(), threading.Event(), threading.Event()
        self.unmarked, self.marked_again = threading.Event(), threading.Event()
        self.cleared_with_a_launcher_alive: list = []
        self._once = threading.Lock()

    def alive(self) -> bool:
        return self.launcher and not self.dead.is_set()

    # -- what the launcher's own threads meet --------------------------------------------------------------
    def gate(self) -> None:
        """A process that was ended runs nothing more: its thread waits here until the test is over."""
        if self.dead.is_set() and threading.current_thread() is not MAIN:
            self.released.wait()

    def reached(self, step: str) -> None:
        if threading.current_thread() is MAIN:
            return
        if step == self.holds_at:  # the launcher is busy at this step, alive, until the service manager ends it
            self.held.set()
            self.dead.wait(30)
        if step == self.dies_at:
            self.end()
        self.gate()

    # -- the launcher -----------------------------------------------------------------------------------
    def start_launcher(self) -> None:
        """The plugin's own watcher over a supervisor of the test's: it looks, and it ends a sandbox nobody owns."""
        async def stop() -> None:
            self.log.append("sandbox stopped")

        self.sup = SimpleNamespace(switching_off=False, abandon_start=False, runtime=self.runtime, stop=stop,
                                   driver=SimpleNamespace(sandbox_gone=lambda: (self.reached("end_sandbox"), True)[1]))
        self.launcher = True
        ready = threading.Event()

        async def main() -> None:
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.ensure_future(CLI._end_when_cut_off(self.layout, self.sup, lambda: None))
            ready.set()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

        self.thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
        self.thread.start()
        assert ready.wait(10)
        looks = self.markers.looks
        until = time.monotonic() + 10
        while self.markers.looks < looks + 3 and time.monotonic() < until:  # it runs: it has looked a few times
            time.sleep(0.005)
        assert self.markers.looks >= looks + 3

    def start_a_launcher_without_a_lock(self) -> None:
        """A launcher of a build that takes no lock. When its profile's marker goes it marks the profile, as the
        first step of ending its sandbox, and is ended by the service manager before it clears the marker."""
        self.launcher = True

        def run() -> None:
            self.unmarked.wait()
            if not self.dead.is_set():
                SW.mark(self.layout)
                self.end()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def end_later(self) -> None:
        if self.timer is None and self.after is not None:
            self.timer = threading.Timer(self.after, self.end)
            self.timer.daemon = True
            self.timer.start()

    def end(self) -> None:
        """The launcher's process ends: nothing of it runs on, and the system gives back the lock it held."""
        with self._once:
            if self.dead.is_set() or not self.launcher:
                return
            lock = getattr(self.sup, "launcher_lock", None)
            done = threading.Event()

            def on_the_loop() -> None:
                self.task.cancel()
                if lock is not None:
                    lock.release()
                done.set()

            try:
                if self.loop is None:
                    raise RuntimeError("no loop")
                self.loop.call_soon_threadsafe(on_the_loop)
                done.wait(10)
            except RuntimeError:  # the launcher has no loop, or its loop is over
                if lock is not None:
                    lock.release()
            self.dead.set()

    def over(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
        self.end()
        self.unmarked.set()
        self.released.set()
        if self.thread is not None:
            self.thread.join(20)


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    made = World(env["layout"], env["log"], env["runtime"])
    LS.write_definition(made.service.defn)
    made.markers.marked.add("work")
    monkeypatch.setattr(SW, "marker_api", lambda: made.markers)
    monkeypatch.setattr(SW, "manager_for", lambda defn: made.service)
    monkeypatch.setattr(S, "WATCH_INTERVAL", 0.01)
    # The gateway has no sandbox of the profile: the driver is asked, and it has nothing to delete.
    monkeypatch.setattr("openshell.launcher_cli.make_driver",
                        lambda spec: SimpleNamespace(drop_leftover=lambda name: False))
    yield made
    made.over()


def _off(world, answer=None, **how):
    return SW.turn_off_here(world.layout, handback_answer=answer, runtime=world.runtime,
                            manager=lambda defn: world.service, **how)


def _marked(world) -> bool:
    return "work" in world.markers.marked


# -- the launcher outlives the stop, as in a switch-off whose service manager ends it a moment later ----------------

@pytest.mark.parametrize("tracks", [True, False], ids=["the manager knows", "the manager says stopped at once"])
@pytest.mark.parametrize("step", STEPS)
def test_a_launcher_that_outlives_the_stop_is_waited_for_and_the_profile_ends_unmarked(world, step, tracks):
    """The launcher is alive for a moment after the stop returned. It is ended at *step* of ending its sandbox
    when it gets that far, else 0.3 seconds after the stop."""
    world.dies_at, world.tracks = step, tracks
    world.start_launcher()
    began = time.monotonic()
    result = _off(world)
    assert world.dead.wait(10)  # the service manager has ended the launcher, wherever it was
    assert result["stopped"] == "service" and result["state"] == "off" and result["marker_cleared"] is True
    assert not _marked(world), "the profile is marked although its switch-off answered off"
    assert world.cleared_with_a_launcher_alive == [False]  # the marker went only once the launcher had gone
    assert not world.marked_again.is_set() and "sandbox stopped" not in world.log
    assert not LS.switched_on(world.layout) and world.service.state() == "absent"
    assert time.monotonic() - began < 10.0


@pytest.mark.parametrize("step", STEPS)
def test_a_launcher_that_is_ending_its_sandbox_is_waited_for_and_what_it_left_is_finished(world, step):
    """The profile's marker was lost, and the launcher is at *step* of ending its sandbox when the terminal's
    switch-off comes. The service manager ends the launcher 0.2 seconds after the stop."""
    world.holds_at, world.after = step, 0.2
    world.start_launcher()
    world.markers.marked.discard("work")  # the marker's file was removed
    assert world.held.wait(10) and _marked(world)  # the launcher marked the profile and is at its step
    result = _off(world)
    assert world.dead.is_set() and result["state"] == "off"
    assert not _marked(world) and world.cleared_with_a_launcher_alive == [False]
    assert result["marker_cleared"] is True  # the dead launcher's marker, cleared by the terminal
    assert not LS.switched_on(world.layout) and world.service.state() == "absent"
    assert world.log.count("mark") == 1 and world.log[-1] == "clear"


def test_a_launcher_that_does_not_go_keeps_the_profile_marked_and_the_home_as_it_was(world, monkeypatch, capsys):
    monkeypatch.setattr(SW, "LAUNCHER_GONE_WAIT", 0.3, raising=False)
    world.after = None  # the service manager never ends it
    _user_home(world.layout)
    assert H.take_baseline(world.layout.home, world.layout.state_dir)["taken"] is True
    TH.put(world.layout.home / PLANTED, "x\n")
    world.start_launcher()
    began = time.monotonic()
    with pytest.raises(SW.SwitchError) as refused:
        _off(world, "revert")
    assert 0.3 <= time.monotonic() - began < 10.0
    assert str(refused.value) == STILL_RUNNING and refused.value.status == 502
    assert _marked(world) and LS.switched_on(world.layout) and world.service.registered
    assert world.log == ["stop"] and world.cleared_with_a_launcher_alive == []  # not removed, not cleared
    assert (world.layout.home / PLANTED).exists() and H.is_open(world.layout.state_dir)  # nothing was reverted
    # The command says so and fails.
    monkeypatch.setattr(L, "current_profile", lambda: world.layout)
    real = SW.turn_off_here
    monkeypatch.setattr(SW, "turn_off_here", lambda layout, **kw: real(
        layout, runtime=world.runtime, manager=lambda defn: world.service, **kw))
    parser = argparse.ArgumentParser(prog="hermes sandbox")
    CLI._setup(parser)
    capsys.readouterr()
    assert CLI._dispatch(parser.parse_args(["off", "--revert"])) == 1
    said = capsys.readouterr()
    assert said.err == f"hermes sandbox: {STILL_RUNNING}\n" and said.out == ""
    assert _marked(world) and (world.layout.home / PLANTED).exists()
    # Once the launcher has gone, the same command finishes the job.
    world.end()
    assert CLI._dispatch(parser.parse_args(["off", "--revert"])) == 0
    assert not _marked(world) and not (world.layout.home / PLANTED).exists()


# -- a launcher of a build that takes no lock ------------------------------------------------------------------------

@pytest.mark.parametrize("tracks", [True, False], ids=["the manager knows", "the manager says stopped at once"])
def test_a_launcher_without_a_lock_does_not_leave_the_profile_marked(world, monkeypatch, tracks):
    """With the service manager's word the launcher is waited for. Where the manager says "stopped" while the
    process is still there, the launcher marks the profile again right after the marker went: the switch-off
    looks once more after one look of such a launcher and clears a marker that a dead launcher left."""
    monkeypatch.setattr(S, "WATCH_INTERVAL", 0.15)  # that launcher's looks: the switch-off waits two of them
    world.tracks, world.after = tracks, 0.25
    world.start_a_launcher_without_a_lock()
    result = _off(world)
    assert world.dead.wait(10)
    assert result["state"] == "off" and result["marker_cleared"] is True
    assert not _marked(world), "the profile is marked although its switch-off answered off"
    if tracks:
        assert world.cleared_with_a_launcher_alive == [False] and not world.marked_again.is_set()
    else:  # it was alive at the first clear and marked again: the second clear is the one that holds
        assert world.cleared_with_a_launcher_alive == [True, False] and world.marked_again.is_set()


# -- no launcher: nothing is waited for -----------------------------------------------------------------------------

def test_a_switch_off_without_a_launcher_waits_for_nothing(world):
    pauses: list = []
    result = _off(world, sleep=pauses.append)
    assert pauses == [] and world.log == ["stop", "uninstall", "clear"]
    assert result == {"stopped": "service", "marker_cleared": True, "state": "off", "handback": None}
    assert not _marked(world) and world.cleared_with_a_launcher_alive == [False]


def test_a_marker_that_cannot_be_cleared_is_not_answered_as_off(world):
    world.markers.kept = True
    with pytest.raises(SW.SwitchError) as refused:
        _off(world)
    assert str(refused.value) == ("The sandbox is off, but the profile stays marked. "
                                  "Run `hermes -p work sandbox off` again.")
    assert refused.value.status == 409 and _marked(world)
    world.markers.kept = False  # the same command clears it once it can
    assert _off(world)["marker_cleared"] is True and not _marked(world)


# -- the lock -------------------------------------------------------------------------------------------------------

def test_a_launcher_holds_its_lock_from_its_first_look_until_its_process_ends(world):
    world.start_launcher()
    other = LS.LauncherLock(world.layout)
    assert other.take() is False and world.sup.launcher_lock.held
    world.loop.call_soon_threadsafe(world.task.cancel)  # the launcher is told to stop: its process is still there
    world.thread.join(10)
    assert not world.thread.is_alive() and other.take() is False
    world.end()  # the process ends, and the system gives the lock back
    assert other.take() is True
    other.release()


def test_the_terminal_gives_the_lock_back_and_leaves_the_file(world):
    assert _off(world)["state"] == "off"
    lock = LS.LauncherLock(world.layout)
    assert lock.take() is True and lock.take() is True  # free again, and a second try by its holder changes nothing
    assert lock.path == world.layout.state_dir / "launcher.lock" and lock.path.stat().st_size == 0
    other = LS.LauncherLock(world.layout)
    assert other.take() is False
    lock.release()
    assert other.take() is True and not lock.held
    other.release()
    assert lock.path.read_bytes() == b""  # it holds nothing, and it stays


def test_a_profile_without_a_state_folder_has_no_lock_and_none_is_made(tmp_path):
    layout = SimpleNamespace(state_dir=tmp_path / "root" / "openshell" / "work")
    assert LS.LauncherLock(layout).take() is None
    assert not (tmp_path / "root").exists()


def test_the_system_gives_the_lock_back_when_the_process_that_holds_it_is_ended(world):
    """A process of its own takes the lock through the plugin's own class and is ended, not asked to stop."""
    child = ("import importlib.util, os, sys, types\n"
             "from pathlib import Path\n"
             "spec = importlib.util.spec_from_file_location('login_service_alone', sys.argv[1])\n"
             "module = importlib.util.module_from_spec(spec)\n"
             "sys.modules[spec.name] = module\n"
             "spec.loader.exec_module(module)\n"
             "lock = module.LauncherLock(types.SimpleNamespace(state_dir=Path(sys.argv[2])))\n"
             "print('held' if lock.take() is True else 'not held', os.getpid(), flush=True)\n"
             "sys.stdin.read()\n")
    quiet = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    process = subprocess.Popen([sys.executable, "-B", "-c", child, LS.__file__, str(world.layout.state_dir)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, **quiet)
    mine = LS.LauncherLock(world.layout)
    try:
        said = process.stdout.readline().split()
        assert said[:1] == ["held"], said
        assert mine.take() is False
        # The process that holds the lock, by its own number: a Windows venv starts the interpreter as a child.
        os.kill(int(said[1]), getattr(signal, "SIGKILL", signal.SIGTERM))
        until = time.monotonic() + 5.0
        while mine.take() is not True and time.monotonic() < until:
            time.sleep(0.02)
        assert mine.held, "the lock of a process that was ended is still held"
    finally:
        mine.release()
        process.stdin.close()
        process.stdout.close()
        process.wait(20)


# -- a launcher marks only while it holds the lock ------------------------------------------------------------------

def test_a_launcher_that_starts_while_a_terminal_switches_off_marks_nothing(world, monkeypatch, capsys):
    """The service manager starts the launcher for a profile whose marker is gone while a switch-off from a
    terminal holds the lock: the launcher leaves the profile to that command."""
    world.markers.marked.discard("work")
    terminal = LS.LauncherLock(world.layout)
    assert terminal.take() is True
    ended: list = []
    assert SW.end_cut_off(world.layout, lambda: ended.append("sandbox") or True, runtime=world.runtime) == "left"
    assert world.log == [] and ended == [] and not _marked(world) and LS.switched_on(world.layout)
    # The launcher's own start says so, and starts nothing.
    monkeypatch.setattr(L, "current_profile", lambda: world.layout)
    monkeypatch.setattr(CLI, "make_driver", lambda spec: SimpleNamespace(
        preflight=dict, capabilities=dict, drop_leftover=lambda name: ended.append(name) or True))
    args = SimpleNamespace(folder=None, port=None, wxc_exec=None, busybox=None, openshell_gateway=None,
                           openshell_image=None, egress=None, rotate_token=False, service=True)
    capsys.readouterr()
    assert CLI._cmd_serve(args) == 0
    out = capsys.readouterr().out
    assert "hermes sandbox: profile 'work' is not marked as run elsewhere; not starting." in out
    assert "hermes sandbox: another command is switching profile 'work' off; nothing was changed here." in out
    assert world.log == [] and ended == [] and not _marked(world)
    terminal.release()  # that command is over: the launcher that starts next ends what is left
    assert SW.end_cut_off(world.layout, lambda: ended.append("sandbox") or True, runtime=world.runtime) == "review"
    assert world.log == ["mark", "uninstall", "clear"] and ended == ["sandbox"] and not _marked(world)
    after = LS.LauncherLock(world.layout)
    assert after.take() is True  # and it gave its lock back when it was done
    after.release()


def test_of_two_launchers_only_the_one_that_holds_the_lock_ends_the_sandbox(world):
    """Two launchers of one profile find its marker gone. The second leaves the sandbox to the first, which is
    in the middle of ending it."""
    world.markers.marked.discard("work")
    at_work, go_on, answers = threading.Event(), threading.Event(), {}

    def slow_end() -> bool:
        at_work.set()
        return go_on.wait(20)

    first = threading.Thread(target=lambda: answers.update(first=SW.end_cut_off(
        world.layout, slow_end, runtime=world.runtime)), daemon=True)
    first.start()
    try:
        assert at_work.wait(10) and world.log == ["mark"]
        second: list = []
        assert SW.end_cut_off(world.layout, lambda: second.append("ended") or True, runtime=world.runtime) == "left"
        assert second == [] and world.log == ["mark"] and _marked(world)  # nothing was cleared under the first
    finally:
        go_on.set()
        first.join(20)
    assert answers == {"first": "review"} and world.log == ["mark", "uninstall", "clear"] and not _marked(world)


# -- what a stop says ------------------------------------------------------------------------------------------------

def test_a_stop_says_whether_the_service_manager_ends_a_running_service_in_its_own_time(tmp_path):
    root = tmp_path / "root"
    layout = L.ProfileLayout(name="work", home=root / "profiles" / "work", root=root)
    defn = LS.define(layout, SimpleNamespace(python=Path("py.exe"), code_dir=tmp_path), {})
    running = Recorder({("schtasks", "/Query"): (0, '"\\\\Hermes\\\\x","N/A","Running"\r\n')})
    assert LS.WindowsTask(defn, running).stop() is True  # Task Scheduler ends the task after the command returned
    assert [call[1] for call in running.calls] == ["/Query", "/End"]
    ready = Recorder({("schtasks", "/Query"): (0, '"\\\\Hermes\\\\x","N/A","Ready"\r\n')})
    assert LS.WindowsTask(defn, ready).stop() is False and [call[1] for call in ready.calls] == ["/Query"]
    absent = Recorder({("schtasks", "/Query"): (1, "")})
    assert LS.WindowsTask(defn, absent).stop() is False and [call[1] for call in absent.calls] == ["/Query"]
    # systemd's stop returns once the unit's processes have ended.
    assert LS.SystemdUser(defn, Recorder(), unit_dir=tmp_path / "units").stop() is False
    loaded = LS.LaunchAgent(defn, Recorder(), agent_dir=tmp_path / "agents", uid=501)
    assert loaded.stop() is True
    assert LS.LaunchAgent(defn, Recorder({("launchctl", "bootout"): (3, "")}), agent_dir=tmp_path / "agents",
                          uid=501).stop() is False
