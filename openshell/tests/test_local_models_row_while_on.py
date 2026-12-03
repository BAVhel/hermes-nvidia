"""The "Local models" row and the model's Network row while the sandbox is on, read where the page reads them:
the launcher's own status (``Supervisor.status``) and its ``config`` route, with the real driver class of each
system and nothing between the driver's look at the server and the answer.

What a running sandbox knows of Hermes's own model server is kept on the driver that runs it, and the supervisor
asks the driver it holds. A launcher runs for days, and in that time code that already runs can meet a second
copy of one of this package's modules: Hermes's plugin loader takes a plugin's modules out of ``sys.modules``
before it loads the plugin again, and the next import made by running code then gets a fresh copy. So every case
below runs twice: as the modules were loaded, and after they were all taken out of ``sys.modules`` once the
sandbox runs. The rows are the same both times.

Hermes's reader of the server's state is a fake, and so are the gateways: no model server runs, no process is
started, and nothing here talks to a network.
"""
import asyncio
import sys
import threading

import pytest

import test_local_models_option as T
import test_openshell_driver as LD
from openshell.launcher import openshell_driver as OD
from openshell.launcher import supervisor as S

URL = T.HOST_URL + "/v1"  # the server as Hermes on this computer dials it
KEY_ROW = ("key:" + T.KEY_ENV, "ready", T.WORKS, True)
SYSTEMS = pytest.mark.parametrize("system", ["linux", "windows"])
AGAIN = pytest.mark.parametrize("again", [False, True], ids=["as loaded", "modules loaded again"])
DRIVER = {"linux": "OpenShellDriver", "windows": "OpenShellWindowsDriver"}

server = T.server  # the fixture: Hermes's reader of its model server's state


@pytest.fixture
def loaded_again():
    """A function that takes every module of this package out of ``sys.modules``, as Hermes's plugin loader
    does before it loads a plugin again. What already runs keeps the modules it has; its next import of one gets
    a fresh copy. The modules are put back when the test ends."""
    package = OD.__name__.split(".")[0]
    saved: dict = {}

    def mine(name: str) -> bool:
        return (name == package or name.startswith(package + ".")) and ".tests" not in name

    def again() -> None:
        for name in [name for name in list(sys.modules) if mine(name)]:
            saved.setdefault(name, sys.modules.pop(name))
        assert sys.modules.get(OD.__name__) is None

    yield again
    if saved:
        for name in [name for name in list(sys.modules) if mine(name)]:
            del sys.modules[name]
        sys.modules.update(saved)


def _build(system, tmp_path, monkeypatch):
    """A supervisor with the real driver class of *system* (gateway and command line faked, as the suite does)."""
    if system == "windows":
        sup, _fake, _driver, _layout = T._windows(tmp_path, monkeypatch)
    else:
        sup, _api, _layout = T._linux(tmp_path, monkeypatch)
    assert type(sup.driver).__name__ == DRIVER[system]
    return sup


async def _look(sup):
    """One step of the supervisor's watch with a look due (the seconds between two looks are not waited for)."""
    sup._local_looked = float("-inf")
    return await sup.follow_local_server()


def _providers(sup):
    """The provider rows of the launcher's status, each as the page shows it."""
    return [(row["id"], row["state"], row["detail"], row["main"]) for row in sup.status()["providers"]]


def _not_running(sentence):
    return [("local_server", "not_running", sentence, True)]


@SYSTEMS
@AGAIN
def test_the_server_stops_while_the_sandbox_is_on_and_comes_back(system, again, tmp_path, monkeypatch, server,
                                                                 loaded_again):
    sup = _build(system, tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            if again:
                loaded_again()
            assert await _look(sup) == "serving"
            assert _providers(sup) == [KEY_ROW]
            assert await T._launcher_network_rows(sup) == [("Model", URL, "allowed", "model")]
            server.answer = None  # the server stops
            assert await _look(sup) == "stopped"
            assert _providers(sup) == _not_running(T.STOPPED)
            assert not [row for row in sup.status()["providers"] if row.get("env") == T.KEY_ENV]  # no row of its key
            assert await T._launcher_network_rows(sup) == [("Model", URL, "blocked", None)]
            server.answer = (T.HOST_URL, T.KEY)  # it is back at the same address, with the same key
            assert await _look(sup) == "serving"
            assert _providers(sup) == [KEY_ROW]
            assert await T._launcher_network_rows(sup) == [("Model", URL, "allowed", "model")]
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


@SYSTEMS
@AGAIN
def test_a_sandbox_switched_on_without_the_server_says_so(system, again, tmp_path, monkeypatch, server, loaded_again):
    server.answer = None
    sup = _build(system, tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            if again:
                loaded_again()
            assert _providers(sup) == _not_running(T.OFF_AT_START)  # from the first status on: the list is not empty
            assert await _look(sup) == "off"
            assert _providers(sup) == _not_running(T.OFF_AT_START)
            assert await T._launcher_network_rows(sup) == []  # no address to show: the Providers row says why
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


@SYSTEMS
@AGAIN
def test_past_the_limit_the_row_asks_for_off_and_on(system, again, tmp_path, monkeypatch, server, loaded_again):
    sup = _build(system, tmp_path, monkeypatch)
    limit = S.LOCAL_SERVER_LIMIT

    async def scenario():
        await sup.start()
        try:
            for n in range(1, limit + 1):  # the server comes back on another port each time: a restart each
                server.answer = (f"http://127.0.0.1:{T.PORT + n}", T.KEY)
                assert await _look(sup) == "restart" and sup.state == "running"
            if again:
                loaded_again()
            moved = f"http://127.0.0.1:{T.PORT + limit + 1}"
            server.answer = (moved, T.KEY)
            assert await _look(sup) == "restart_limit" and sup.state == "running"
            assert _providers(sup) == _not_running(T.RESTART_LIMIT)
            assert await T._launcher_network_rows(sup) == [("Model", moved + "/v1", "blocked", None)]
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


@SYSTEMS
def test_the_driver_holds_what_its_sandbox_knows_of_the_server(system, tmp_path, monkeypatch, server):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sup = _build(system, tmp_path / "a", monkeypatch)
    other = _build(system, tmp_path / "b", monkeypatch)  # another profile's launcher: it runs no sandbox

    def said(supervisor):
        return getattr(supervisor.driver, "local_server_state", lambda: "no such answer")()

    async def scenario():
        assert said(sup) is None  # no sandbox runs
        await sup.start()
        try:
            assert said(sup) == {"state": "serving", "url": URL} and sup.local_server_state() == said(sup)
            assert said(other) is None and other.local_server_state() is None
            server.answer = None
            assert await _look(sup) == "stopped"
            assert said(sup) == {"state": "stopped", "url": URL}  # the address the sandbox started with
        finally:
            await sup.stop()
        assert said(sup) is None and sup.local_server_state() is None

    asyncio.run(scenario())
    # Nothing a running sandbox knows of the server is kept in the module.
    assert [name for name in ("_local_states", "_resolved", "managed_lock", "local_server_state", "local_server_of")
            if hasattr(OD, name)] == []


@SYSTEMS
def test_a_start_and_a_look_take_the_lock_the_driver_holds(system, tmp_path, monkeypatch, server):
    # A start reads the sandbox's managed config and writes it whole, and so does a look: one at a time. The lock
    # is the driver's own, so both take the same one whatever copy of a module their code came from.
    sup = _build(system, tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            lock = getattr(sup.driver, "_managed_lock", None)
            assert lock is not None, "the driver holds the lock of its sandbox's managed config"
            assert T._managed(sup.layout)["providers"] == {"llamacpp": T.ENTRY}
            server.answer = None
            look = threading.Thread(target=sup.driver.follow_local_server, daemon=True)
            with lock:  # as a start holds it
                look.start()
                look.join(0.5)
                assert look.is_alive() and T._managed(sup.layout)["providers"] == {"llamacpp": T.ENTRY}
            look.join(10)
            assert not look.is_alive() and "providers" not in T._managed(sup.layout)
        finally:
            await sup.stop()

    asyncio.run(scenario())
