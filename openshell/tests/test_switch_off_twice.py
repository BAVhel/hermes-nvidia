"""Switching a profile's sandbox off again, right after it was switched off.

A launcher that has switched its profile off stays up for a few seconds, so that a desktop's last status probes
still find it. ``hermes sandbox off`` run again in that time meets a launcher that is alive and has nothing left
to switch off. Whatever that second command and a third one find, each answers ``"state": "off"`` with exit
status 0, and once nothing of the profile runs the profile is not marked: no switch-off leaves a marker that only
another switch-off clears. A launcher ends without marking its profile only when the switch is off and it has no
sandbox to end; a sandbox that runs, is starting, or is not known to be gone is ended under a marked profile.

The launcher here is the plugin's own (``launcher_cli._serve``) in a thread of its own: its routes behind its
proxy on a loopback port, its supervisor over the Linux driver, its watcher. The command is the plugin's own
``hermes sandbox off`` and reaches the launcher over loopback. The marker is core's own, in the test's Hermes
root. What stands in: the gateway (the SDK's calls, a loopback socket at its address, its registration with the
CLI), the program that forwards the sandbox's port, and the service manager, which ends a launcher's process
when its service is stopped and releases the root's gateway when the last profile's service is removed, as the
plugin's managers do. Nothing starts a sandbox, and no test asks this computer's service manager.
"""
import argparse
import asyncio
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

import test_gateway_gone as GG
import test_openshell_driver as LD
from openshell import launcher_cli as CLI
from openshell.launcher import gateway_service as GS
from openshell.launcher import gateway_watch as GW
from openshell.launcher import handback as H
from openshell.launcher import host_routes as HR
from openshell.launcher import layout as L
from openshell.launcher import login_service as LS
from openshell.launcher import openshell_driver as OD
from openshell.launcher import pins
from openshell.launcher import supervisor as S
from openshell.launcher import switch as SW
from openshell.launcher.spec import ensure_token, free_loopback_port, load_spec, save_spec
from test_switch_flow import FakeDriver, FakeService, env  # noqa: F401  (the switch fixture)

CALL = SW.launcher_call  # the plugin's own call: the command reaches the launcher over loopback
CORE_MARKERS = SW.marker_api  # core's own marker module
MAIN = threading.main_thread()  # the test's own thread: the first command of a test runs in it
GAPS = [0.0, 1.0, 4.0]  # seconds between two commands; the launcher stays up 5 seconds after it switched off


class Markers:
    """Core's marker module. It notes who marks the profile and who clears the marker.

    ``lock`` is held over every call to core and over each look these tests take at the marker themselves
    (``World.marked``, and the watcher's look in the ``world`` fixture). The launcher, the commands and the
    tests' own threads share one process here, and Windows does not remove or replace a file that another
    thread has open: a marker cleared during a look of ``Unowned`` raised ``PermissionError``. Under the lock
    a look of the watcher is also one moment: what it answered and the marker it is noted with are the same."""

    def __init__(self, world):
        self.world, self.core, self.lock = world, CORE_MARKERS(), threading.RLock()

    def run_elsewhere(self, profile, *, root=None):
        with self.lock:
            return self.core.run_elsewhere(profile, root=root)

    def mark_profile_run_elsewhere(self, profile, plugin, *, root=None):
        with self.lock:
            entry = self.core.mark_profile_run_elsewhere(profile, plugin, root=root)
        self.world.marks.append(self.world.who())
        self.world.sandbox_at_mark.append(self.world.sandbox_runs())
        self.world.note("marks the profile")
        return entry

    def clear_profile_run_elsewhere(self, profile, plugin, *, root=None):
        there = self.world.sandbox_runs()
        with self.lock:
            had = self.core.clear_profile_run_elsewhere(profile, plugin, root=root)
        if had:
            self.world.sandbox_at_clear.append(there)
        self.world.note("clears the marker" if had else "finds no marker to clear")
        return had


class Api(LD.FakeApi):
    """The gateway as the SDK reaches it. Once the gateway's process has ended, no call is answered."""

    def __init__(self, world):
        super().__init__()
        self.world = world

    def _reach(self, what):
        if self.world.gateway_ended:
            self.world.note(f"asks the gateway {what}: no answer")
            raise ConnectionError("failed to connect to all addresses; connection refused")

    def sandbox_state(self, name):
        self._reach(f"about {name}")
        return super().sandbox_state(name)

    def delete_sandbox(self, name, timeout):
        self._reach(f"to delete {name}")
        self.world.note(f"asks the gateway to delete {name}: {'deleted' if name in self.sandboxes else 'it has none'}")
        if self.world.gateway_waits is not None:  # the gateway takes its time over the delete
            self.world.deleting.set()
            assert self.world.gateway_waits.wait(60)
        time.sleep(self.world.delete_takes)
        super().delete_sandbox(name, timeout)


class Service(FakeService):
    """One service of the service manager: a profile's launcher, or the gateway. ``stop`` returns once the
    service's process has ended, as systemd's does. ``uninstall`` does what each of the plugin's managers does
    after it removed a launcher's service: the root's gateway is released when no other profile uses it."""

    def __init__(self, defn, world):
        super().__init__(defn, world.log)
        self.world, self.registered, self.running = world, True, True

    def stop(self):
        self.log.append("stop")
        if self.defn.profile:
            self.world.note("stops the launcher's service")
            self.world.end_launcher()
        elif not self.world.gateway_ended:
            self.world.note("stops the gateway's service: the gateway ends")
            self.world.gateway.end()
            self.world.gateway_ended = True
        self.running = False
        return False

    def uninstall(self):
        super().uninstall()
        if self.defn.profile:
            self.world.note("removes the launcher's service")
            self._after_uninstall()

    def state(self):
        if not self.registered:
            return "absent"
        alive = self.world.launcher_alive() if self.defn.profile else not self.world.gateway_ended
        return "running" if alive else "stopped"


class World:
    """One profile that is switched on and marked, the gateway of its Hermes root, the service manager, and the
    profile's launcher once ``start_launcher`` has run."""

    def __init__(self, layout, tmp_path, capsys):
        self.layout, self.capsys, self.began = layout, capsys, time.monotonic()
        self.runtime = LD._runtime(tmp_path)
        self.events, self.marks, self.log, self.locks, self.services = [], [], [], [], {}
        self.asked, self.said = [], []  # who asked the launcher to switch off; what the launcher wrote to its log
        self.looks = []  # for each look of the launcher's watcher: whether the sandbox was there, and the mark
        # Whether the gateway had the sandbox each time the profile was marked, and each time a marker was cleared.
        self.sandbox_at_mark, self.sandbox_at_clear = [], []
        self.gateway_ended = False
        self.backend_answers = True  # False: the sandbox's backend does not answer, so its start stays under way
        self.delete_takes = 0.0  # seconds the gateway takes over each delete
        self.wait_for_the_mark = False  # the held command goes on only after the launcher's next look (``call``)
        self.loop = self.task = self.thread = None
        self.ended = threading.Event()
        # A second command that has the launcher's status and has not sent its request yet (``held_back``).
        self.has_status, self.may_go_on = threading.Event(), threading.Event()
        # Set to an event, the gateway deletes a sandbox only once that event is set; ``deleting`` says it waits.
        self.gateway_waits, self.deleting = None, threading.Event()
        home = layout.home
        (home / "config.yaml").write_text("model:\n  provider: custom\n  base_url: http://127.0.0.1:18500/v1\n"
                                          "  key_env: LLAMA_API_KEY\n", encoding="utf-8")
        (home / ".env").write_text(f"LLAMA_API_KEY={LD.SECRET}\n", encoding="utf-8")
        (home / "auth.json").write_text("{}", encoding="utf-8")
        spec = load_spec(layout)
        spec.update(driver="openshell", folders=[], network={"egress": "deny", "allow": []}, port=free_loopback_port())
        save_spec(layout, spec)
        self.port, self.token = int(spec["port"]), ensure_token(layout, rotate=True)
        # The root's own gateway: its folder holds its registration with the CLI, and goes when it is released.
        folder = GS.gateway_dir(layout.root)
        self.cfg = OD.OpenShellConfig(gateway=GS.gateway_name(layout.root), config_home=folder / "cli",
                                      cli=LD._cfg(tmp_path).cli, image="hermes:test", run_as=("1000", "1000"),
                                      container_cli=None)
        self.gateway = GG.Gateway(self.cfg.gateway_dir)
        (folder / GS.GATEWAY_FILE).write_text(json.dumps({"name": self.cfg.gateway, "port": self.gateway.port}),
                                              encoding="utf-8")
        self.api, self.programs = Api(self), LD.Recorder()
        self.markers = Markers(self)
        # Switched on: the keys pinned, the home recorded, the service defined and registered, the profile marked.
        pins.take(layout)
        H.take_baseline(layout.home, layout.state_dir, replace=True)
        LS.write_definition(LS.define(layout, self.runtime, {}))
        self.markers.core.mark_profile_run_elsewhere(layout.name, SW.PLUGIN_ID, root=layout.root)
        self.parser = argparse.ArgumentParser(prog="hermes sandbox")
        CLI._setup(self.parser)

    # -- what is noted ---------------------------------------------------------------------------------
    def who(self) -> str:
        name = threading.current_thread().name
        return "command" if threading.current_thread() is MAIN or name.startswith("command") else "launcher"

    def note(self, what: str, who: str = "") -> None:
        self.events.append((time.monotonic() - self.began, who or self.who(), what))

    def timeline(self) -> str:
        self.said.append(self.capsys.readouterr().err)
        lines = [f"{at:7.2f}  {who:8}  {what}" for at, who, what in self.events]
        return "\n".join(["", "seconds  who       what", *lines, f"the profile is marked: {self.marked()}",
                          "what the launcher and the commands wrote:", "".join(self.said)[-1500:]])

    # -- the launcher's port, as a command reaches it --------------------------------------------------
    def call(self, port, token, method, route, body=None, timeout=5.0):
        """The plugin's own call. It notes each request to switch off, and holds a command of the thread
        ``command-held`` back between the launcher's status and its next request, until ``may_go_on`` is set.
        With ``wait_for_the_mark`` that command also goes on from the launcher's answer only once the launcher
        has had its next look."""
        if route == "switch/off":
            self.asked.append(self.who())
            self.note("asks the launcher to switch off")
        answer = CALL(port, token, method, route, body, timeout)
        held = threading.current_thread().name == "command-held"
        if route == "switch/off":
            self.note(f"is answered {answer[0]} by the launcher")
            until = time.monotonic() + 30
            while held and self.wait_for_the_mark and not self._marked_and_tried() and time.monotonic() < until:
                time.sleep(0.01)
        if route == "status" and held:
            self.has_status.set()
            assert self.may_go_on.wait(60)
        return answer

    def _marked_and_tried(self) -> bool:
        """Whether the launcher has marked the profile and has then asked the gateway to delete its sandbox."""
        events = [what for _, who, what in self.events if who == "launcher"]
        return "marks the profile" in events and any(
            what.startswith("asks the gateway") for what in events[events.index("marks the profile"):])

    # -- the service manager and the gateway -----------------------------------------------------------
    def manager(self, defn, *_):
        if defn.name not in self.services:
            self.services[defn.name] = Service(defn, self)
        return self.services[defn.name]

    def driver(self):
        """A driver over the fake gateway, as the launcher makes one and as a command makes one of its own."""
        made = OD.OpenShellDriver(self.cfg, api=self.api, run=self.programs.run, popen=self.programs.popen)
        made._gateway = GW.GatewayWatch(self.cfg, service=lambda: "stopped" if self.gateway_ended else "running")
        return made

    # -- the launcher ----------------------------------------------------------------------------------
    def start_launcher(self, until: str = "running") -> None:
        """The profile's launcher as its login service runs it, until its sandbox runs. With *until*
        ``"starting"`` (and a backend that does not answer): until the gateway has the sandbox and the start is
        under way."""
        driver = self.driver()

        async def main():
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.ensure_future(CLI._serve(self.layout, load_spec(self.layout), driver, self.token,
                                                         service=True))
            try:
                return await self.task
            except asyncio.CancelledError:
                return None

        def run() -> None:
            try:
                asyncio.run(main())
            finally:
                for lock in self.locks:  # the system gives a lock back when the process that holds it ends
                    lock.release()
                self.note("has ended", "launcher")
                self.ended.set()

        self.thread = threading.Thread(target=run, daemon=True, name="launcher")
        self.thread.start()
        until_time = time.monotonic() + 60
        while time.monotonic() < until_time:
            code, said = CALL(self.port, self.token, "GET", "status")
            if code == 200 and said.get("state") == until and (until == "running" or self.sandbox_runs()):
                break
            time.sleep(0.05)
        else:
            raise AssertionError(f"the launcher's sandbox did not get to {until!r}")
        self.began = time.monotonic()
        self.capsys.readouterr()

    def sandbox_runs(self) -> bool:
        """Whether the gateway has the profile's sandbox."""
        return OD.sandbox_name(self.layout.name) in self.api.sandboxes

    def another_profile_uses_the_gateway(self) -> None:
        """A second profile of this root is switched on, so the gateway stays when this one is switched off."""
        other = self.layout.root / "openshell" / "peer" / "service"
        other.mkdir(parents=True)
        (other / "service.json").write_text("{}", encoding="utf-8")

    def the_switch_goes_off(self) -> None:
        """The profile's service definition goes, then its marker, in the order of a switch-off, while the
        launcher is alive and nobody has ended its sandbox."""
        LS.remove_definition(self.layout)
        with self.markers.lock:
            self.markers.core.clear_profile_run_elsewhere(self.layout.name, SW.PLUGIN_ID, root=self.layout.root)
        self.note("the definition and the marker are gone", "someone")

    def launcher_alive(self) -> bool:
        return self.thread is not None and not self.ended.is_set()

    def end_launcher(self) -> None:
        """The launcher's process is ended by its service manager."""
        if self.launcher_alive():
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:  # its loop is over: the launcher is ending by itself
                pass
            assert self.ended.wait(60)

    # -- the command -----------------------------------------------------------------------------------
    def off(self, *flags):
        """``hermes -p work sandbox off`` from a terminal: its exit status, the answer it printed, its stderr."""
        self.said.append(self.capsys.readouterr().err)
        self.note("`sandbox off` begins")
        code = CLI._dispatch(self.parser.parse_args(["off", *flags]))
        said = self.capsys.readouterr()
        self.said.append(said.err)
        answer = json.loads(said.out) if said.out.lstrip().startswith("{") else None
        shown = {key: answer[key] for key in ("stopped", "state", "marker_cleared") if key in answer} if answer else {}
        self.note(f"`sandbox off` ends: exit {code} {json.dumps(shown) if answer else said.err.strip()[:300]}")
        return code, answer, said.err

    def marked(self) -> bool:
        """Whether Hermes on this computer is kept from the profile, by core's own answer."""
        with self.markers.lock:
            return self.markers.core.run_elsewhere(self.layout.name, root=self.layout.root) is not None

    def in_a_thread(self, name: str) -> dict:
        """A second terminal: ``turn_off_here`` in a thread named *name*. Its answer or its error lands in the
        dictionary returned, under ``answer`` or ``error``; ``thread`` is the thread."""
        box: dict = {}

        def run() -> None:
            self.note("`sandbox off` begins")
            try:
                box["answer"] = SW.turn_off_here(self.layout)
                self.note(f"`sandbox off` ends: {json.dumps(box['answer'])}")
            except Exception as exc:
                box["error"] = exc
                self.note(f"`sandbox off` ends with an error: {exc}")

        box["thread"] = threading.Thread(target=run, daemon=True, name=name)
        box["thread"].start()
        return box

    def over(self) -> None:
        self.may_go_on.set()
        if self.gateway_waits is not None:
            self.gateway_waits.set()
        self.delete_takes = 0.0
        self.end_launcher()
        if not self.gateway_ended:
            self.gateway.end()


class Unowned:
    """A look every few milliseconds at the gateway and at core's marker, from a thread of its own: the longest
    time for which the gateway had the profile's sandbox while the profile was not marked."""

    def __init__(self, world):
        self.world, self.longest, self._since, self._over = world, 0.0, None, threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="command-looks")
        self._thread.start()

    def _run(self) -> None:
        while not self._over.is_set():
            at = time.monotonic()
            if self.world.sandbox_runs() and not self.world.marked():
                self._since = at if self._since is None else self._since
                self.longest = max(self.longest, at - self._since)
            else:
                self._since = None
            time.sleep(0.005)

    def stop(self) -> float:
        self._over.set()
        self._thread.join(10)
        return self.longest


@pytest.fixture
def world(env, tmp_path, monkeypatch, capsys):  # noqa: F811
    made = World(env["layout"], tmp_path, capsys)
    monkeypatch.setattr(SW, "launcher_call", made.call)
    monkeypatch.setattr(SW, "marker_api", lambda: made.markers)
    for module in (SW, LS):
        monkeypatch.setattr(module, "manager_for", made.manager)
    # The launcher's route removes its service through the same function, with the fixture's manager.
    monkeypatch.setattr(HR, "unregister", lambda layout, runtime: SW.unregister(layout, runtime, made.manager))
    monkeypatch.setattr(L, "current_profile", lambda: made.layout)
    monkeypatch.setattr(L, "current_runtime", lambda: made.runtime)
    monkeypatch.setattr(S, "_profile_secrets", lambda _layout: {"LLAMA_API_KEY": LD.SECRET})
    monkeypatch.setattr(CLI, "make_driver", lambda spec: made.driver())
    health, look = S._health, SW.cut_off

    async def answers(port):
        return made.backend_answers and await health(port)

    def cut_off(layout, *more, **how):
        """The plugin's own answer. Each look of the launcher's watcher is noted with what it could find."""
        with made.markers.lock:
            found = look(layout, *more, **how)
            if threading.current_thread().name == "launcher":
                made.looks.append((made.sandbox_runs(), made.marked()))
        return found

    monkeypatch.setattr(S, "_health", answers)
    monkeypatch.setattr(SW, "cut_off", cut_off)
    command = SW.turn_off_here
    monkeypatch.setattr(SW, "turn_off_here", lambda layout, **how: command(
        layout, runtime=made.runtime, manager=made.manager, **how))
    lock = getattr(LS, "LauncherLock", None)
    if lock is not None:
        class Lock(lock):
            """A launcher's lock, noted so that the fixture can give it back when the launcher's thread ends."""

            def __init__(self, layout):
                super().__init__(layout)
                if made.who() == "launcher":
                    made.locks.append(self)

        monkeypatch.setattr(LS, "LauncherLock", Lock)
    yield made
    made.over()


def _three_times(world, gap, first):
    """Three commands in a row, *gap* seconds apart. Returns what each answered, whether the profile was marked
    once nothing of it ran after the second and after the third, and the timeline."""
    one = world.off()
    time.sleep(gap)
    two = world.off()
    nothing_runs = world.ended.wait(60)
    marked_after_two = world.marked()
    three = world.off()
    told = world.timeline()
    assert one[0] == 0 and one[1]["stopped"] == first and one[1]["state"] == "off", told
    assert one[1]["marker_cleared"] is True, told
    assert nothing_runs, told
    return two, marked_after_two, three, told


def _is_off(result, told):
    code, answer, err = result
    assert code == 0, f"exit {code}: {err}{told}"
    assert answer["state"] == "off", told


# -- the first switch-off is the launcher's own ---------------------------------------------------------------------

@pytest.mark.parametrize("gap", GAPS)
def test_a_second_and_a_third_switch_off_after_the_launchers_own_leave_the_profile_unmarked(world, gap):
    """The first command hands the switch-off to the launcher, which stays up for a few seconds afterwards. The
    second command comes *gap* seconds later, while that launcher is still up."""
    world.start_launcher()
    two, marked_after_two, three, told = _three_times(world, gap, "launcher")
    _is_off(two, told)
    assert not marked_after_two, f"the profile is marked although nothing of it runs{told}"
    assert world.marks == [], f"the profile was marked again after it was switched off{told}"
    assert world.asked == ["command"], f"the launcher was asked to switch off a second time{told}"
    _is_off(three, told)
    assert three[1]["marker_cleared"] is False, f"only the third switch-off cleared the marker{told}"
    assert not world.marked() and not LS.switched_on(world.layout), told


@pytest.mark.parametrize("gateway", ["kept by another profile", "released with the first switch-off"])
def test_a_launcher_that_is_asked_again_marks_its_profile_only_when_it_cannot_confirm_the_sandbox_gone(world, gateway):
    """A second request to switch off reaches the launcher after it has switched its profile off. ``hermes
    sandbox off`` sends none; a request with the launcher's token does. The launcher runs its teardown again.
    A gateway that still answers says that the sandbox is gone: the launcher answers off again and nothing is
    marked. With the gateway released by the first switch-off the driver cannot confirm it. The launcher keeps
    to its rule for a sandbox that is not known to be gone: it marks the profile, and the mark stays until the
    next ``sandbox off``, which finds the sandbox gone and clears it."""
    kept = gateway == "kept by another profile"
    if kept:
        world.another_profile_uses_the_gateway()
    world.start_launcher()
    one = world.off()
    code, _ = world.call(world.port, world.token, "POST", "switch/off", {})
    nothing_runs = world.ended.wait(60)
    marked = world.marked()
    three = world.off()
    told = world.timeline()
    assert one[0] == 0 and one[1]["marker_cleared"] is True and nothing_runs, told
    _is_off(three, told)
    assert not world.marked() and not LS.switched_on(world.layout), told
    if kept:
        assert code == 200 and world.marks == [] and not marked, told
        assert three[1]["marker_cleared"] is False, told
    else:
        assert code == 409 and world.marks == ["launcher"] and marked, told
        assert three[1]["marker_cleared"] is True, told
        assert "could not be ended; the profile stays marked. Run `hermes -p work sandbox off`." in told


@pytest.mark.parametrize("first", ["the command ends the launcher", "the launcher looks"])
def test_two_commands_at_once_both_answer_off_and_leave_the_profile_unmarked(world, monkeypatch, first):
    """The second command asked for the launcher's status before the first one's switch-off began, and sends
    its own request after that switch-off is done. The launcher runs its teardown again and refuses: with the
    gateway released it cannot confirm that the sandbox is gone. The second command finds the profile switched
    off and finishes the job itself. Either it ends the launcher before the launcher's next look, or the
    launcher has looked first and marked the profile, as it does for a sandbox that is not known to be gone:
    the command clears that mark itself once the launcher has ended."""
    looks = first == "the launcher looks"
    if not looks:
        monkeypatch.setattr(S, "WATCH_INTERVAL", 30.0)  # the watcher's look at its start is its only one here
    world.wait_for_the_mark = looks
    world.start_launcher()
    second = world.in_a_thread("command-held")
    assert world.has_status.wait(30)
    one = world.off()
    world.may_go_on.set()
    second["thread"].join(90)
    nothing_runs = world.ended.wait(60)
    told = world.timeline()
    assert one[0] == 0 and one[1]["stopped"] == "launcher" and one[1]["marker_cleared"] is True, told
    assert not second["thread"].is_alive() and nothing_runs, told
    assert "error" not in second, f"the second command failed: {second.get('error')}{told}"
    assert second["answer"]["state"] == "off" and second["answer"]["marker_cleared"] is looks, told
    assert world.marks == (["launcher"] if looks else []), told
    assert not world.marked() and not LS.switched_on(world.layout), told


def test_a_command_that_comes_while_the_launcher_switches_off_for_another_waits_for_the_outcome(world):
    """The launcher is in the middle of a switch-off for the first command (the gateway takes a second to delete
    the sandbox) when the second command comes. The second asks for nothing: it waits, and answers off."""
    world.start_launcher()
    world.gateway_waits = threading.Event()
    first = world.in_a_thread("command-1")
    assert world.deleting.wait(30)
    slow = threading.Timer(1.0, world.gateway_waits.set)
    slow.start()
    two = world.off()
    first["thread"].join(60)
    nothing_runs = world.ended.wait(60)
    told = world.timeline()
    assert "error" not in first and first["answer"]["stopped"] == "launcher", told
    assert first["answer"]["marker_cleared"] is True, told
    assert world.asked == ["command"], f"the launcher was asked to switch off a second time{told}"
    _is_off(two, told)
    assert two[1]["marker_cleared"] is False and nothing_runs, told
    assert world.marks == [] and not world.marked() and not LS.switched_on(world.layout), told


# -- a switch that goes off under a launcher whose sandbox is still there ------------------------------------------

LOOK = 0.5  # seconds one look of the launcher is given on a busy computer, on top of the wait between two looks


@pytest.mark.parametrize("sandbox", ["runs", "is starting"])
def test_a_launcher_marks_the_profile_before_it_ends_a_sandbox_whose_switch_went_off(world, sandbox):
    """The definition and the marker of a profile go while its launcher's sandbox runs, or while the start of
    that sandbox is under way (the gateway has it, its backend does not answer). The launcher's next look marks
    the profile. Only then is the sandbox ended, which takes this gateway a while, and the marker is cleared
    after the sandbox has gone. The sandbox is under an unmarked profile for the wait between two looks at
    most: one look finds it so, and no second one does."""
    world.delete_takes, world.backend_answers = 1.5, sandbox == "runs"
    world.start_launcher(until="running" if sandbox == "runs" else "starting")
    unowned = Unowned(world)
    world.the_switch_goes_off()
    ended = world.ended.wait(90)
    longest = unowned.stop()
    told = world.timeline()
    events = [what for _, who, what in world.events if who == "launcher"]
    deletes = [at for at, what in enumerate(events) if what.startswith("asks the gateway to delete")]
    assert ended and world.marks == ["launcher"] and deletes, f"the launcher did not mark the profile{told}"
    assert events.index("marks the profile") < deletes[0], f"the sandbox was ended under an unmarked profile{told}"
    assert world.sandbox_at_mark == [True], f"the profile was marked after its sandbox had gone{told}"
    assert world.sandbox_at_clear == [False], f"the marker went while the gateway had the sandbox{told}"
    assert world.looks.count((True, False)) == 1, f"looks that found the sandbox, unmarked: {world.looks}{told}"
    assert longest <= S.WATCH_INTERVAL + LOOK, f"the sandbox was there unmarked for {longest:.2f} seconds{told}"
    assert not world.sandbox_runs() and not world.marked() and not LS.switched_on(world.layout), told


# -- the first switch-off is the command's own (no launcher answers it) ---------------------------------------------

@pytest.mark.parametrize("gap", GAPS)
def test_a_second_and_a_third_switch_off_after_the_commands_own_leave_the_profile_unmarked(world, gap):
    """The launcher's state file is gone, so the first command stops the launcher's service and does the work
    itself. Nothing of the profile runs when the second command comes."""
    world.start_launcher()
    world.layout.state_path.unlink()
    two, marked_after_two, three, told = _three_times(world, gap, "service")
    _is_off(two, told)
    assert not marked_after_two, f"the profile is marked although nothing of it runs{told}"
    assert world.marks == [], f"the profile was marked again after it was switched off{told}"
    _is_off(three, told)
    assert two[1]["marker_cleared"] is False and three[1]["marker_cleared"] is False, told
    assert not world.marked() and not LS.switched_on(world.layout), told


# -- what the command does with each answer of a launcher that is switching off -------------------------------------

STILL_SWITCHING_OFF = ("The sandbox couldn't be stopped (another switch-off has not finished). It stays switched on. "
                       "Run `hermes -p work sandbox off` again.")


class Ending(FakeService):
    """A service whose stop ends the launcher's process: its state file names no live process any more."""

    def stop(self):
        super().stop()
        self.defn_layout.state_path.unlink(missing_ok=True)
        return False


def _a_launcher_that_answers(env, monkeypatch, answers):  # noqa: F811
    """A profile that is switched on and marked, and a launcher whose state file names a live process. *answers*
    is what its status says about switching off, one after the other (the last one from then on); None is a
    launcher that answers nothing. A request to switch off is answered 200. Returns what the launcher was asked,
    and the service manager whose stop ends that launcher."""
    layout, asked, left = env["layout"], [], list(answers)
    LS.write_definition(LS.define(layout, env["runtime"], {}))
    env["markers"].marked.add("work")
    layout.state_path.write_text(json.dumps({"pid": os.getpid(), "port": 1, "since": time.time(),
                                             "start_ticks": LS.process_start_ticks(os.getpid())}), encoding="utf-8")

    def call(port, token, method, route, body=None, timeout=5.0):
        asked.append(f"{method} {route}")
        if route == "status":
            said = left.pop(0) if len(left) > 1 else left[0]
            return (0, None) if said is None else (200, {"state": "stopped", "switching_off": said})
        if route == "switch/off":
            SW.unregister(layout, env["runtime"], env["manager"])
            return 200, {"ok": True, "state": "off", "marker_cleared": SW.clear_marker(layout), "handback": None}
        return 404, None

    def manager(defn):
        service = Ending(defn, env["log"])
        service.defn_layout = layout
        return service

    monkeypatch.setattr(SW, "launcher_call", call)
    monkeypatch.setattr(CLI, "make_driver", lambda spec: SimpleNamespace(drop_leftover=lambda name: False))
    return asked, manager


def test_a_launcher_that_never_finishes_switching_off_is_waited_for_within_a_limit(env, monkeypatch):  # noqa: F811
    asked, manager = _a_launcher_that_answers(env, monkeypatch, [True])
    monkeypatch.setattr(SW, "SWITCH_OFF_TIMEOUT", 0.3)
    monkeypatch.setattr(SW, "OTHER_OFF_POLL", 0.05, raising=False)
    began = time.monotonic()
    with pytest.raises(SW.SwitchError) as refused:
        SW.turn_off_here(env["layout"], runtime=env["runtime"], manager=manager)
    assert str(refused.value) == STILL_SWITCHING_OFF and refused.value.status == 502
    assert 0.3 <= time.monotonic() - began < 10.0
    # Nothing was asked of the launcher but its status, and nothing was changed here.
    assert set(asked) == {"GET status"} and env["log"] == []
    assert "work" in env["markers"].marked and LS.switched_on(env["layout"])


def test_a_launcher_whose_switch_off_failed_is_handed_this_one(env, monkeypatch):  # noqa: F811
    """The launcher was switching off for another command and then says that it is not: that switch-off failed
    and the sandbox is still on. The command asks the launcher as it asks any launcher that runs."""
    asked, manager = _a_launcher_that_answers(env, monkeypatch, [True, True, False])
    result = SW.turn_off_here(env["layout"], runtime=env["runtime"], manager=manager, sleep=lambda s: None)
    assert asked == ["GET status", "GET status", "GET status", "POST switch/off"]
    assert result["stopped"] == "launcher" and result["state"] == "off" and result["marker_cleared"] is True
    assert "work" not in env["markers"].marked and "stop" not in env["log"]


def test_a_launcher_that_ends_or_stops_answering_while_it_switches_off_is_not_needed(env, monkeypatch):  # noqa: F811
    """The launcher said it was switching off and then answers nothing. The command goes on without it, as with
    any launcher that does not answer: it stops the service, and finishes what is left."""
    asked, manager = _a_launcher_that_answers(env, monkeypatch, [True, None])
    result = SW.turn_off_here(env["layout"], runtime=env["runtime"], manager=manager, sleep=lambda s: None)
    assert asked == ["GET status", "GET status"]  # no request to switch off
    assert result == {"stopped": "service", "marker_cleared": True, "state": "off", "handback": None}
    assert env["log"] == ["stop", "uninstall", "clear"] and "work" not in env["markers"].marked


# -- the launcher's watcher, a profile whose switch is off, and what the launcher's supervisor says ------------------

SANDBOX_THERE = ["starting", "restarting", "running", "stopping", "failed", "exited"]  # every state but "stopped"


class Watcher:
    """The launcher's watcher (``launcher_cli._end_when_cut_off``) in a thread of its own, over a supervisor of
    the test's in *state*. *gone* is what its driver says of the sandbox before a stop, *removed* what it says
    after one. ``asked_to_end`` is set when the watcher asks its launcher to end. ``stopped_under`` holds, for
    each stop of the sandbox, whether the profile was marked at that moment and whether a start was told to
    give up."""

    def __init__(self, layout, env_, state="stopped", gone=True, removed=True):
        self.layout, self.asked_to_end, self.loop, self.task = layout, threading.Event(), None, None
        self.gone, self.stopped_under = gone, []

        async def stop() -> None:
            self.stopped_under.append(("work" in env_["markers"].marked, self.sup.abandon_start))
            env_["log"].append("sandbox stopped")
            self.sup.state, self.gone = "stopped", removed

        self.sup = SimpleNamespace(state=state, switching_off=False, abandon_start=False, runtime=env_["runtime"],
                                   stop=stop, driver=SimpleNamespace(sandbox_gone=lambda: self.gone))
        ready = threading.Event()

        async def main() -> None:
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.ensure_future(CLI._end_when_cut_off(layout, self.sup, self.asked_to_end.set))
            ready.set()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

        self.thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True, name="launcher")
        self.thread.start()
        assert ready.wait(10)

    def end(self) -> None:
        """The launcher's process ends: the watcher runs nothing more and its lock is free."""
        try:
            self.loop.call_soon_threadsafe(self.task.cancel)
        except RuntimeError:  # the watcher has returned and its loop is over
            pass
        self.thread.join(20)
        lock = getattr(self.sup, "launcher_lock", None)
        if lock is not None:
            lock.release()


@pytest.fixture
def watched(env, monkeypatch):  # noqa: F811
    """The switch fixture with a watcher that looks every 10 ms; the test starts it with ``watched.start()``,
    which takes what ``Watcher`` takes."""
    monkeypatch.setattr(SW, "manager_for", env["manager"])
    monkeypatch.setattr(S, "WATCH_INTERVAL", 0.01)
    env["layout"].state_dir.mkdir(parents=True, exist_ok=True)
    made = SimpleNamespace(env=env, watcher=None)
    made.start = lambda **how: setattr(made, "watcher", Watcher(env["layout"], env, **how)) or made.watcher
    yield made
    if made.watcher is not None:
        made.watcher.end()


def test_a_launcher_without_a_sandbox_whose_profile_is_switched_off_marks_nothing_and_ends(watched, capsys):
    """The profile is not marked and has no service definition: it was switched off. The launcher's supervisor
    is stopped and its driver says that the sandbox is gone: nothing is left to take back."""
    env_ = watched.env
    assert not LS.switched_on(env_["layout"]) and not env_["markers"].marked
    watcher = watched.start(state="stopped", gone=True)
    assert watcher.asked_to_end.wait(10)
    watcher.thread.join(10)
    assert env_["log"] == [], "the launcher marked a profile that is switched off, or ended a sandbox for it"
    assert not env_["markers"].marked and watcher.sup.switching_off is False
    assert watcher.sup.abandon_start is True  # a start that begins before the launcher has ended gives up
    assert "hermes sandbox: the sandbox switch is off for profile 'work'; stopping." in capsys.readouterr().err


@pytest.mark.parametrize("state", [*SANDBOX_THERE, "stopped, and the driver's removal failed"])
def test_a_launcher_marks_before_it_ends_a_sandbox_that_runs_or_is_not_known_to_be_gone(watched, capsys, state):
    """The profile is not marked and has no service definition, and the launcher's supervisor is in a state
    other than stopped (a start under way among them), or is stopped under a driver that could not remove the
    sandbox. The launcher marks the profile first, tells a start to give up, ends the sandbox, and clears the
    marker once the sandbox is gone."""
    env_ = watched.env
    assert not LS.switched_on(env_["layout"]) and not env_["markers"].marked
    stopped = state not in SANDBOX_THERE
    watcher = watched.start(state="stopped" if stopped else state, gone=not stopped)
    assert watcher.asked_to_end.wait(10)
    assert env_["log"] == ["mark", "sandbox stopped", "uninstall", "clear"], "the sandbox was not marked first"
    assert watcher.stopped_under == [(True, True)]  # marked, and a start told to give up, when the sandbox ended
    assert not env_["markers"].marked
    said = capsys.readouterr().err
    assert "is not marked as run elsewhere; ending its sandbox." in said and "the sandbox switch is off" not in said


def test_a_launcher_that_cannot_confirm_its_sandbox_gone_leaves_the_profile_marked(watched, capsys):
    """The same, and the driver cannot remove the sandbox: the profile stays marked, and the launcher goes on
    running with nothing more to end."""
    env_ = watched.env
    watcher = watched.start(state="running", removed=False)
    watcher.thread.join(10)  # the watcher returns; the launcher's process is not asked to end
    assert not watcher.thread.is_alive() and not watcher.asked_to_end.is_set()
    assert env_["log"] == ["mark", "sandbox stopped"] and "work" in env_["markers"].marked
    assert watcher.stopped_under == [(True, True)]
    assert ("hermes sandbox: the sandbox of profile 'work' could not be ended; the profile stays marked. "
            "Run `hermes -p work sandbox off`.") in capsys.readouterr().err


def test_a_launcher_still_takes_back_the_sandbox_of_a_profile_whose_switch_is_on(watched, capsys):
    """The definition is there and the marker is gone: the launcher marks the profile, ends the sandbox, removes
    its service and clears the marker, whatever its supervisor says."""
    env_ = watched.env
    LS.write_definition(LS.define(env_["layout"], env_["runtime"], {}))
    watcher = watched.start(state="stopped", gone=True)
    assert watcher.asked_to_end.wait(10)
    assert env_["log"] == ["mark", "sandbox stopped", "uninstall", "clear"] and not env_["markers"].marked
    assert "is not marked as run elsewhere; ending its sandbox." in capsys.readouterr().err


def test_a_switch_on_that_is_taken_back_under_a_launcher_whose_sandbox_runs_is_marked_until_it_is_ended(
        watched, monkeypatch):
    """A switch-on fails, and the launcher does not answer its stop request: its service is stopped and removed,
    and the launcher is alive for a moment longer, with its sandbox. It finds the switch off and the profile
    unmarked: it marks the profile, ends its sandbox and clears the marker. The profile is never unmarked while
    that sandbox is ended. A launcher that the service manager ends between its mark and its clear leaves the
    mark behind: the next ``sandbox off`` clears it."""
    env_, layout = watched.env, watched.env["layout"]
    real = SW.launcher_call
    monkeypatch.setattr(SW, "launcher_call", lambda port, token, method, route, body=None, timeout=5.0: (
        (0, None) if route == "stop" else real(port, token, method, route, body, timeout)))
    started = SW._start(layout, runtime=env_["runtime"], manager=env_["manager"], environ={},
                        make_driver=lambda spec: FakeDriver(), sleep=lambda s: None)
    assert LS.switched_on(layout) and not env_["markers"].marked
    watcher = watched.start(state="running")
    time.sleep(0.1)  # several looks: the switch-on is under way, and the launcher leaves it alone
    assert not watcher.asked_to_end.is_set() and "mark" not in env_["log"]
    env_["log"].clear()
    SW._undo(layout, started.service, started.port, started.token, False, lambda s: None, started.taken)
    assert watcher.asked_to_end.wait(10)
    watcher.thread.join(10)
    log = [step for step in env_["log"] if step in ("mark", "sandbox stopped", "clear")]
    assert log == ["mark", "sandbox stopped", "clear"], env_["log"]
    assert watcher.stopped_under == [(True, True)]
    assert not env_["markers"].marked and not LS.switched_on(layout)
