"""A profile whose model is Hermes's built-in Local Models option, with the sandbox on.

The desktop's Local Models page writes provider ``llamacpp`` and a model id, and no address: Hermes finds its own
model server through a state file in the Hermes data folder and the process that file records. A sandbox sees
neither. The launcher asks Hermes's reader on this computer at every sandbox start and hands the sandbox the
answer: an entry in the managed scope under the name the profile uses, and the server's key as a placeholder that
is valid at that one address. While the sandbox runs it looks again every few seconds, so a server that stopped
reads as "off" inside instead of failing to connect, and a server that started after the sandbox gets a sandbox
that starts with it: the launcher restarts the sandbox by itself. The Sandbox page says what the sandbox reaches.

Hermes's reader is replaced by a fake throughout, and so are the gateways: no model server runs, no process is
started, and nothing here talks to a network.
"""
import asyncio
import os
import threading
import time

import hermes_yaml
import pytest

import test_openshell_driver as LD
import test_openshell_windows as WD
from openshell.launcher import openshell_driver as OD
from openshell.launcher import pins
from openshell.launcher import provider_rows as PR
from openshell.launcher import settings_view as SV
from openshell.launcher import supervisor as S
from openshell.launcher.spec import load_spec, save_spec

ALIAS = "host.openshell.internal"
PORT = 18434
HOST_URL = f"http://127.0.0.1:{PORT}"  # what Hermes's reader answers: the server's root on this computer
INSIDE_URL = f"http://{ALIAS}:{PORT}/v1"
KEY = "local-server-key-" + "k" * 24
KEY_ENV = "HERMES_LOCAL_MODEL_KEY"
PLACEHOLDER = f"openshell:resolve:env:{KEY_ENV}"
RULE = f"hermes_builtin_model_{PORT}"
# As the Local Models page writes it: the model, and the page's own switch for the server.
DESKTOP = "model:\n  default: qwen3.5-0.8b\n  provider: llamacpp\nlocal_runtime:\n  enabled: true\n"
NO_BOOT = {"enabled": False}  # Hermes inside starts no model server of its own, and waits for none
ENTRY = {"base_url": INSIDE_URL, "key_env": KEY_ENV}
WORKS = "Works in the sandbox. The key stays on this computer and is used only at localhost:18434."
OFF_BEFORE = "The local model server isn't running. Start it before you turn the sandbox on."
OFF_NOTE = ("This profile's model runs on the local model server, which isn't running. It won't answer in the sandbox "
            "until the server runs.")
STOPPED = "The local model server isn't running. The model answers again once it is started."
OFF_AT_START = "The local model server isn't running. Start it, and the sandbox restarts to use it."
RESTARTS = "The local model server started after the sandbox. The sandbox restarts to use it once no reply is running."
# What the row says while the launcher makes no restart for the server (the limit): the user's turn.
OFF_LIMIT = ("The local model server wasn't running when the sandbox started. Start it, then turn the sandbox off "
             "and on.")
RESTART_LIMIT = "The local model server started after the sandbox. Turn the sandbox off and on to use it."
RESTARTING = "Restarting the sandbox to use the local model server"
TURNED_OFF = "The local model server is turned off."  # what Hermes itself says for a server that is off
CAPS = {"driver": "openshell", "model_endpoints": "provider", "host_loopback": "closed"}
DENY = {"egress": "deny", "allow": []}


class Server:
    """Hermes's reader of its model server's state, as the launcher asks it. ``answer`` is what it says now.

    ``started`` records every call of what could start a server or look for one on a port: the launcher makes
    none. ``inside`` is set while a test asks Hermes as the sandbox runs it (``_inside``): Hermes's own resolver
    then runs for real, with nothing on the sandbox's own loopback."""

    def __init__(self, monkeypatch, answer=(HOST_URL, KEY)):
        from hermes_cli.local_runtime import bootstrap, detect, endpoint

        self.answer, self.asked, self.started, self.inside = answer, 0, [], False
        resolve = endpoint.resolve_llamacpp_endpoint
        monkeypatch.setattr(endpoint, "managed_root", self._read)
        monkeypatch.setattr(endpoint, "resolve_llamacpp_endpoint",
                            lambda *a, **k: resolve(*a, **k) if self.inside else self.started.append("resolve"))
        monkeypatch.setattr(bootstrap, "ensure_local_runtime", lambda *a, **k: self.started.append("boot"))
        monkeypatch.setattr(detect, "detect_server",
                            lambda *a, **k: None if self.inside else self.started.append("detect"))

    def _read(self):
        self.asked += 1
        return self.answer


@pytest.fixture
def server(monkeypatch):
    return Server(monkeypatch)


@pytest.fixture
def every_look_is_due(monkeypatch):
    """The supervisor's looks are ``LOCAL_SERVER_LOOK`` seconds apart; here each step of a test makes one."""
    monkeypatch.setattr(OD, "LOCAL_SERVER_LOOK", 0.0, raising=False)


def _look(driver):
    """One of the driver's looks at the server while the sandbox runs."""
    return getattr(driver, "follow_local_server", lambda: None)()


async def _step(sup):
    """One step of the supervisor's watch for the server: a look when one is due, and the restart it asks for."""
    step = getattr(sup, "follow_local_server", None)
    return await step() if step is not None else None


def _entries(route_pin, key=KEY):
    """What the launcher writes into the sandbox's managed scope for a pin, with the server running."""
    build = getattr(OD, "local_server_override", lambda pin, server: {})
    return build(route_pin, {"url": HOST_URL + "/v1", "key": key})


def _pin(config=DESKTOP):
    return {"present": True, "allowed": [], "models": pins.model_entries(hermes_yaml.safe_load(config))}


def _opened(routes):
    return [(route["host"], route["port"]) for route in routes]


def _managed(layout):
    return hermes_yaml.safe_load((layout.state_dir / "managed" / "config.yaml").read_text(encoding="utf-8")) or {}


def _inside(tmp_path, monkeypatch, layout, server, config=DESKTOP, requested=None, ask=None):
    """What Hermes resolves inside the sandbox, with Hermes's own resolver: the profile's config in a home of its
    own, the managed scope the launcher wrote, the key's placeholder in its variable, no server state in reach
    and nothing on its own loopback. Returns the route, or the error Hermes raises. *ask*: another question to
    put to Hermes there instead."""
    from hermes_cli import managed_scope
    from hermes_cli import runtime_provider as RP

    root = tmp_path / f"inside-{time.monotonic_ns()}"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    (root / "config.yaml").write_text("", encoding="utf-8")
    (home / "config.yaml").write_text(config, encoding="utf-8")
    with monkeypatch.context() as inside:
        for name in list(os.environ):
            if name.endswith(("_API_KEY", "_TOKEN", "_BASE_URL")):
                inside.delenv(name, raising=False)
        inside.setenv("HERMES_HOME", str(home))
        inside.setenv("HERMES_MANAGED_DIR", str(layout.state_dir / "managed"))
        inside.setenv(KEY_ENV, PLACEHOLDER)
        managed_scope.invalidate_managed_cache()
        server.inside = True
        try:
            return ask() if ask is not None else RP.resolve_runtime_provider(requested=requested)
        except Exception as exc:  # Hermes's own typed error is the answer for a server that is off
            return exc
        finally:
            server.inside = False
            managed_scope.invalidate_managed_cache()


def _provider_row(rows):
    found = [row for row in rows if row.get("label") == "Local models"]
    return (found[0]["state"], found[0]["detail"], found[0]["main"]) if len(found) == 1 else found


# -- what the launcher reads and hands in -------------------------------------------------------------------

def test_a_running_server_with_a_key_is_bound_like_any_key_at_its_one_address(server):
    found = OD.discover_routes(None, {}, _pin())
    assert [(r["label"], r["env"], r["host"], r["port"], r["placement"], r["source"]) for r in found.routes] == [
        ("Model", KEY_ENV, ALIAS, PORT, "bearer", "configured")]
    assert found.routes[0]["url"] == HOST_URL + "/v1" and found.routes[0]["loopback_rewrite"] is True
    assert found.withheld == []
    # the key's provider opens the address: the launcher adds no rule of its own
    assert OD.local_models(_pin(), _opened(found.routes)) == []
    (decl, env), = OD.key_declarations(found.routes)
    assert env == KEY_ENV and [(ep.host, ep.port) for ep in decl.endpoints] == [(ALIAS, PORT)]
    assert server.started == []


def test_a_running_server_without_a_key_gets_the_launchers_rule_for_its_port(server):
    server.answer = (HOST_URL, "")
    found = OD.discover_routes(None, {}, _pin())
    assert found.routes == []
    models = OD.local_models(_pin(), _opened(found.routes))
    assert [(m["label"], m["host"], m["port"]) for m in models] == [("Model", ALIAS, PORT)]
    assert OD.model_rules({}, models, ["/store/python3"]) == {
        RULE: {"name": RULE, "endpoints": [{"host": ALIAS, "port": PORT}], "binaries": [{"path": "/store/python3"}]}}


def test_no_server_binds_nothing_and_opens_nothing(server):
    server.answer = None
    found = OD.discover_routes(None, {}, _pin())
    assert found.routes == [] and OD.local_models(_pin()) == []
    assert server.asked >= 1 and server.started == []  # it was asked, and nothing was started for the answer


def test_every_entry_that_names_the_server_is_covered_under_the_name_it_uses(server):
    config = (DESKTOP + "fallback_providers:\n- provider: llama.cpp\n  model: other\n"
              "auxiliary:\n  vision:\n    provider: llama-cpp\n    model: qwen3.5-0.8b\n")
    found = OD.discover_routes(None, {}, _pin(config))
    assert [(r["env"], r["host"], r["port"]) for r in found.routes] == [(KEY_ENV, ALIAS, PORT)]  # one key, one address
    assert _entries(_pin(config)) == {"providers": {"llamacpp": ENTRY, "llama.cpp": ENTRY, "llama-cpp": ENTRY}}
    assert _entries(_pin(config), key="") == {"providers": {name: {"base_url": INSIDE_URL} for name in (
        "llamacpp", "llama.cpp", "llama-cpp")}}


def test_a_saved_endpoint_under_the_servers_name_keeps_its_own_address(server):
    # Hermes uses a saved endpoint of that name before its own server, so the launcher leaves the name to it.
    config = DESKTOP + ("providers:\n  llamacpp:\n    base_url: http://127.0.0.1:18999/v1\n")
    found = OD.discover_routes(None, {}, _pin(config))
    assert found.routes == [] and server.asked == 0
    assert [m["port"] for m in OD.local_models(_pin(config))] == [18999]  # the saved endpoint, as before
    assert _entries(_pin(config)) == {}


def test_a_model_with_an_address_of_its_own_is_read_as_before(server):
    custom = "model:\n  default: m\n  provider: custom\n  base_url: http://127.0.0.1:18530/v1\n  key_env: LOCAL_KEY\n"
    found = OD.discover_routes(None, {"LOCAL_KEY": "sk-local-" + "k" * 24}, _pin(custom))
    assert [(r["env"], r["port"]) for r in found.routes] == [("LOCAL_KEY", 18530)]
    assert server.asked == 0  # a profile that does not name Hermes's own server never asks for it
    both = custom + "fallback_providers:\n- provider: llamacpp\n  model: qwen3.5-0.8b\n"
    found = OD.discover_routes(None, {"LOCAL_KEY": "sk-local-" + "k" * 24}, _pin(both))
    assert sorted((r["env"], r["port"]) for r in found.routes) == [(KEY_ENV, PORT), ("LOCAL_KEY", 18530)]


def test_an_answer_that_is_no_address_on_this_computer_is_no_server(server):
    elsewhere = HOST_URL.replace("127.0.0.1", "models.example.net")
    for answer in ((elsewhere, KEY), ("http://127.0.0.1:" + "9" * 200_000, KEY),
                   ("http://" + "a." * 100_000 + "example", KEY), ("", KEY), "http://127.0.0.1:18434", (HOST_URL,)):
        server.answer = answer
        started = time.monotonic()
        assert OD.discover_routes(None, {}, _pin()).routes == [] and OD.local_models(_pin()) == []
        assert time.monotonic() - started < 5


def test_without_a_pin_the_server_is_not_handed_in(server):
    assert OD.discover_routes(None, {}, {"present": False, "models": [], "allowed": []}).routes == []
    assert OD.discover_routes(None, {}, None).routes == [] and server.asked == 0


# -- the Linux driver ---------------------------------------------------------------------------------------

def _linux(tmp_path, monkeypatch, config=DESKTOP):
    layout = LD._layout(tmp_path)
    (layout.home / "config.yaml").write_text(config, encoding="utf-8")
    (layout.home / ".env").write_text("", encoding="utf-8")
    spec = load_spec(layout)
    spec.update(driver="openshell", folders=LD._folders(tmp_path), network=dict(DENY))
    save_spec(layout, spec)
    pins.take(layout)
    monkeypatch.setattr(S, "_profile_secrets", lambda _layout: {})
    api, rec = LD.FakeApi(), LD.Recorder()
    driver = OD.OpenShellDriver(LD._cfg(tmp_path), api=api, run=rec.run, popen=rec.popen)
    return S.Supervisor(layout, LD._runtime(tmp_path), load_spec(layout), driver, outer_port=1), api, layout


def _created(api):
    return [call for call in api.calls if call[0] == "create"][-1][2]


def test_linux_the_first_sandboxed_chat_reaches_the_server_the_user_chose(tmp_path, monkeypatch, server):
    sup, api, layout = _linux(tmp_path, monkeypatch)
    before = (layout.home / "config.yaml").read_bytes()

    async def scenario():
        await sup.start()
        try:
            managed = _managed(layout)
            assert managed["providers"] == {"llamacpp": ENTRY}
            assert managed["plugins"]["hook_callback_timeout"] >= 1  # the supervisor's own pins are kept
            assert (layout.home / "config.yaml").read_bytes() == before  # the profile's config is not changed
            (row,) = sup.driver.registered_providers()
            assert (row["env"], row["endpoints"], row["placement"]) == (KEY_ENV, [f"{ALIAS}:{PORT}"], "bearer")
            # the key goes to the gateway's credential store and nowhere the sandbox reads
            assert api.providers[row["name"]]["credentials"] == {KEY_ENV: KEY}
            spec = _created(api)
            assert KEY not in repr(spec)
            assert KEY not in (layout.state_dir / "managed" / "config.yaml").read_text("utf-8")
            assert spec["providers"] == [row["name"]]
            assert not [name for name in spec["policy"]["network_policies"] if name.startswith("hermes_builtin_model_")]
            assert sup.driver.policy()["model_overrides"] == {"local_runtime": NO_BOOT,
                                                              "providers": {"llamacpp": ENTRY}}
            assert managed["local_runtime"] == NO_BOOT
            # Hermes inside resolves the profile's own entry to that address, with the placeholder as its key
            route = _inside(tmp_path, monkeypatch, layout, server)
            assert (route["base_url"], route["api_key"]) == (INSIDE_URL, PLACEHOLDER)
            assert route["requested_provider"] == "llamacpp"
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
            assert sup.driver.keys_saved({}, sup._route_pin()) is True  # a key saved on the page needs no restart
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_linux_a_server_without_a_key_is_reached_through_the_launchers_rule(tmp_path, monkeypatch, server):
    server.answer = (HOST_URL, "")
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert _managed(layout)["providers"] == {"llamacpp": {"base_url": INSIDE_URL}}
            assert sup.driver.registered_providers() == []
            rules = _created(api)["policy"]["network_policies"]
            assert rules[RULE] == {"name": RULE, "endpoints": [{"host": ALIAS, "port": PORT}],
                                   "binaries": [{"path": b} for b in sup.driver._binaries]}
            route = _inside(tmp_path, monkeypatch, layout, server)
            assert (route["base_url"], route["api_key"]) == (INSIDE_URL, "no-key-required")
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_linux_a_server_that_is_off_at_the_start_reads_as_off_inside(tmp_path, monkeypatch, server):
    server.answer = None
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert "providers" not in _managed(layout)
            assert sup.driver.registered_providers() == []
            rules = _created(api)["policy"]["network_policies"]
            assert not [name for name in rules if name.startswith("hermes_builtin_")]
            assert _managed(layout)["local_runtime"] == NO_BOOT
            asked = time.monotonic()
            said = _inside(tmp_path, monkeypatch, layout, server)
            assert type(said).__name__ == "LocalRuntimeUnavailableError" and str(said).startswith(TURNED_OFF)
            assert ALIAS not in str(said) and "127.0.0.1" not in str(said)
            assert time.monotonic() - asked < 5  # said at once: Hermes inside waits for no server to start
            assert _provider_row(sup.status()["providers"]) == ("not_running", OFF_AT_START, True)
            # started while the sandbox is on: this sandbox has no provider for its key, so it stays out
            server.answer = (HOST_URL, KEY)
            assert _look(sup.driver) == "restart" and "providers" not in _managed(layout)
            assert _provider_row(sup.status()["providers"]) == ("not_running", RESTARTS, True)
            await sup.restart()  # the next sandbox start finds it
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
            assert [row["endpoints"] for row in sup.driver.registered_providers()] == [[f"{ALIAS}:{PORT}"]]
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_linux_a_server_that_stops_and_comes_back_is_followed_without_a_restart(tmp_path, monkeypatch, server):
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            creates = len([call for call in api.calls if call[0] == "create"])
            assert _look(sup.driver) == "serving" and _managed(layout)["providers"] == {"llamacpp": ENTRY}
            server.answer = None  # the server is stopped
            assert _look(sup.driver) == "stopped"
            managed = _managed(layout)
            assert "providers" not in managed and managed["plugins"]["hook_callback_timeout"] >= 1
            said = _inside(tmp_path, monkeypatch, layout, server)  # Hermes's own sentence, and no address in it
            assert type(said).__name__ == "LocalRuntimeUnavailableError" and str(said).startswith(TURNED_OFF)
            assert _provider_row(sup.status()["providers"]) == ("not_running", STOPPED, True)
            assert sup.driver.keys_saved({}, sup._route_pin()) is True  # the stop asks for no restart
            server.answer = (HOST_URL, KEY)  # started again, at its address and with its key
            assert _look(sup.driver) == "serving" and _managed(layout)["providers"] == {"llamacpp": ENTRY}
            assert _inside(tmp_path, monkeypatch, layout, server)["base_url"] == INSIDE_URL
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
            # another port, or another key, is not what this sandbox's provider is bound to
            for answer in ((f"http://127.0.0.1:{PORT + 1}", KEY), (HOST_URL, KEY + "-other")):
                server.answer = answer
                assert _look(sup.driver) == "restart" and "providers" not in _managed(layout)
                assert _provider_row(sup.status()["providers"]) == ("not_running", RESTARTS, True)
            assert len([call for call in api.calls if call[0] == "create"]) == creates  # nothing restarted the sandbox
            server.answer = (f"http://127.0.0.1:{PORT + 1}", KEY)
            await sup.restart()
            assert _managed(layout)["providers"]["llamacpp"]["base_url"] == f"http://{ALIAS}:{PORT + 1}/v1"
            assert [row["endpoints"] for row in sup.driver.registered_providers()] == [[f"{ALIAS}:{PORT + 1}"]]
        finally:
            await sup.stop()
        assert _look(sup.driver) is None  # no sandbox, no look

    asyncio.run(scenario())
    assert server.started == []


def test_linux_a_look_waits_while_a_start_writes_the_managed_scope(tmp_path, monkeypatch, server):
    # A start reads the managed config and writes it whole, and so does a look: one at a time, so neither
    # undoes the other. The lock is held here as a start holds it.
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
            server.answer = None
            look = threading.Thread(target=_look, args=(sup.driver,), daemon=True)
            with getattr(sup.driver, "_managed_lock", None) or OD.managed_lock:  # the driver's own lock
                look.start()
                look.join(0.5)
                assert look.is_alive() and _managed(layout)["providers"] == {"llamacpp": ENTRY}
            look.join(10)
            assert not look.is_alive() and "providers" not in _managed(layout)
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_linux_a_fallback_and_an_auxiliary_model_on_the_server_answer_under_their_own_names(tmp_path, monkeypatch,
                                                                                            server):
    config = ("model:\n  default: m\n  provider: custom\n  base_url: https://api.example.com/v1\n"
              "fallback_providers:\n- provider: llama.cpp\n  model: other\n"
              "auxiliary:\n  vision:\n    provider: llama-cpp\n    model: qwen3.5-0.8b\n")
    sup, api, layout = _linux(tmp_path, monkeypatch, config)

    async def scenario():
        await sup.start()
        try:
            assert _managed(layout)["providers"] == {"llama.cpp": ENTRY, "llama-cpp": ENTRY}
            assert [row["endpoints"] for row in sup.driver.registered_providers()] == [[f"{ALIAS}:{PORT}"]]
            for name in ("llama.cpp", "llama-cpp"):  # as Hermes resolves a fallback or an auxiliary model's provider
                route = _inside(tmp_path, monkeypatch, layout, server, config=config, requested=name)
                assert (route["base_url"], route["api_key"]) == (INSIDE_URL, PLACEHOLDER), name
            from agent.auxiliary_local_runtime import bare_llamacpp_endpoint

            # the auxiliary client leaves such a name to its entry (None), where it has no server to name
            assert _inside(tmp_path, monkeypatch, layout, server, config=config,
                           ask=lambda: bare_llamacpp_endpoint("llama-cpp", "", None)) is None
            (row,) = [row for row in sup.status()["providers"] if row["label"] == "Local models"]
            assert (row["state"], row["main"], row.get("fallback")) == ("ready", False, True)
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_linux_another_local_model_chosen_while_on_needs_nothing_from_the_launcher(tmp_path, monkeypatch, server):
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            other = DESKTOP.replace("qwen3.5-0.8b", "another-model")
            (layout.home / "config.yaml").write_text(other, encoding="utf-8")  # the user picks another local model
            assert _look(sup.driver) == "serving"
            route = _inside(tmp_path, monkeypatch, layout, server, config=other)
            assert (route["base_url"], route["api_key"]) == (INSIDE_URL, PLACEHOLDER)  # one server serves every model
            assert sup.driver.keys_saved({}, sup._route_pin()) is True
        finally:
            await sup.stop()

    asyncio.run(scenario())


# -- a server that starts after the sandbox: the launcher restarts the sandbox by itself ---------------------------

def _creates(api):
    return len([call for call in api.calls if call[0] == "create"])


def test_linux_a_server_that_starts_after_the_sandbox_gets_one_restart_by_itself(tmp_path, monkeypatch, server,
                                                                                 every_look_is_due):
    # The ordinary morning: the launcher starts the sandbox at login, before the desktop app starts the server.
    server.answer = None
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert await _step(sup) == "off" and _creates(api) == 1  # no server: nothing to restart for
            assert _provider_row(sup.status()["providers"]) == ("not_running", OFF_AT_START, True)
            said = []
            sup.on_down.append(lambda why: said.append((why, (sup.restart_note or {}).get("label"))))
            server.answer = (HOST_URL, KEY)  # the server starts
            assert await _step(sup) == "restart"
            assert _creates(api) == 2 and sup.state == "running"  # one restart, and nobody asked for it
            assert said == [("restarting", RESTARTING)]
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}  # the new start found the server
            assert [row["endpoints"] for row in sup.driver.registered_providers()] == [[f"{ALIAS}:{PORT}"]]
            route = _inside(tmp_path, monkeypatch, layout, server)
            assert (route["base_url"], route["api_key"]) == (INSIDE_URL, PLACEHOLDER)
            assert await _step(sup) == "serving" and _creates(api) == 2  # and no second one
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
            # stopped and started again where it was: followed without a restart, as before
            server.answer = None
            assert await _step(sup) == "stopped" and "providers" not in _managed(layout)
            server.answer = (HOST_URL, KEY)
            assert await _step(sup) == "serving" and _creates(api) == 2
        finally:
            await sup.stop()
        assert await _step(sup) is None  # no sandbox, no look

    asyncio.run(scenario())
    assert server.started == []


def test_linux_the_looks_are_some_seconds_apart(tmp_path, monkeypatch, server):
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert await _step(sup) == "serving"  # the first look after a start is due at once
            asked = server.asked
            assert await _step(sup) is None and await _step(sup) is None  # the next one is not due yet
            assert server.asked == asked
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_linux_a_server_whose_address_keeps_changing_meets_the_limit(tmp_path, monkeypatch, server, every_look_is_due):
    sup, api, layout = _linux(tmp_path, monkeypatch)
    limit = getattr(S, "LOCAL_SERVER_LIMIT", 3)

    async def scenario():
        await sup.start()
        try:
            for n in range(1, limit + 1):  # it comes back on another port each time
                server.answer = (f"http://127.0.0.1:{PORT + n}", KEY)
                assert await _step(sup) == "restart" and _creates(api) == 1 + n
                assert _managed(layout)["providers"]["llamacpp"]["base_url"] == f"http://{ALIAS}:{PORT + n}/v1"
            server.answer = (f"http://127.0.0.1:{PORT + limit + 1}", KEY)
            for _ in range(3):  # past the limit the looks go on and the restarts do not
                assert await _step(sup) == "restart_limit"
            assert _creates(api) == 1 + limit and sup.state == "running"  # the sandbox keeps running as it is
            assert "providers" not in _managed(layout)
            assert _provider_row(sup.status()["providers"]) == ("not_running", RESTART_LIMIT, True)
            # the same limit for a sandbox that started without a server
            server.answer = None
            await sup.restart()
            assert await _step(sup) == "off_limit"
            assert _provider_row(sup.status()["providers"]) == ("not_running", OFF_LIMIT, True)
            # once the window has passed the launcher restarts for the server again
            monkeypatch.setattr(S, "GUARD_WINDOW", 0.0)
            server.answer = (HOST_URL, KEY)
            assert await _step(sup) == "restart" and _creates(api) == 3 + limit
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_linux_the_restart_waits_for_a_reply_that_is_running(tmp_path, monkeypatch, server, every_look_is_due):
    server.answer = None
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            server.answer = (HOST_URL, KEY)
            sup.driver.turns_idle = lambda: False  # the launcher's signal: a reply is running
            for _ in range(2):
                assert await _step(sup) == "restart" and _creates(api) == 1  # nothing a user waits for is cut
            assert _provider_row(sup.status()["providers"]) == ("not_running", RESTARTS, True)
            sup.driver.turns_idle = lambda: True  # the reply is over
            assert await _step(sup) == "restart" and _creates(api) == 2
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_linux_the_supervisors_watch_makes_the_looks(tmp_path, monkeypatch, server):
    monkeypatch.setattr(S, "WATCH_INTERVAL", 0.01)
    server.answer = None
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        server.answer = (HOST_URL, KEY)
        watch = asyncio.create_task(sup.watch())
        try:
            deadline = time.monotonic() + 30
            while (_creates(api) < 2 or sup.state != "running") and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert _creates(api) == 2 and sup.state == "running"
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            await sup.stop()

    asyncio.run(scenario())


def test_linux_the_model_under_the_servers_name_with_an_address_of_its_own(tmp_path, monkeypatch, server,
                                                                          every_look_is_due):
    # Provider ``llamacpp`` with a ``base_url``. The address is read as any model address on this computer is: the
    # loopback override, and for a server without a key the launcher's rule for its port. Hermes resolves the
    # model's provider through its own server whatever address the entry carries, so that server is handed in too.
    own = "model:\n  default: m\n  provider: llamacpp\n  base_url: http://127.0.0.1:8080/v1\n"
    sup, api, layout = _linux(tmp_path, monkeypatch, own)
    before = (layout.home / "config.yaml").read_bytes()

    async def scenario():
        await sup.start()
        try:
            managed = _managed(layout)
            assert managed["model"] == {"base_url": f"http://{ALIAS}:8080/v1"}  # as any custom local address
            rules = _created(api)["policy"]["network_policies"]
            assert [name for name in rules if name.startswith("hermes_builtin_model_")] == ["hermes_builtin_model_8080"]
            assert rules["hermes_builtin_model_8080"]["endpoints"] == [{"host": ALIAS, "port": 8080}]
            assert managed["providers"] == {"llamacpp": ENTRY} and managed["local_runtime"] == NO_BOOT
            assert [row["endpoints"] for row in sup.driver.registered_providers()] == [[f"{ALIAS}:{PORT}"]]
            route = _inside(tmp_path, monkeypatch, layout, server, config=own)  # Hermes's own answer inside
            assert (route["base_url"], route["api_key"]) == (INSIDE_URL, PLACEHOLDER)
            assert (layout.home / "config.yaml").read_bytes() == before
            server.answer = None  # Hermes's server is off: the address of its own is all the sandbox has
            await sup.restart()
            managed = _managed(layout)
            assert managed["model"] == {"base_url": f"http://{ALIAS}:8080/v1"} and "providers" not in managed
            assert "hermes_builtin_model_8080" in _created(api)["policy"]["network_policies"]
            assert sup.driver.registered_providers() == []
            assert _provider_row(sup.status()["providers"]) == ("not_running", OFF_AT_START, True)
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_a_fallback_under_the_servers_name_with_an_address_of_its_own_is_a_custom_address(server):
    # Hermes uses a fallback's or an auxiliary model's own address when it has one, so the launcher leaves it at that.
    config = ("model:\n  default: m\n  provider: custom\n  base_url: https://api.example.com/v1\n"
              "fallback_providers:\n- provider: llamacpp\n  model: other\n  base_url: http://127.0.0.1:8080/v1\n")
    assert OD.discover_routes(None, {}, _pin(config)).routes == [] and server.asked == 0
    assert [(m["label"], m["port"]) for m in OD.local_models(_pin(config))] == [("Fallback model", 8080)]
    assert _entries(_pin(config)) == {}


# -- the Windows driver -------------------------------------------------------------------------------------

def _windows(tmp_path, monkeypatch, config=DESKTOP):
    layout, runtime, cfg, bb = WD._tree(tmp_path)
    (layout.home / "config.yaml").write_text(config + "terminal:\n  backend: local\n", encoding="utf-8")
    (layout.home / ".env").write_text("", encoding="utf-8")
    monkeypatch.setattr(S, "_profile_secrets", lambda _layout: {})
    fake = WD.FakeCli()
    driver = WD._driver(cfg, fake, tmp_path)
    return WD._supervisor(layout, runtime, driver, bb), fake, driver, layout


def _windows_rules(fake):
    return fake.revisions["hermes-default"][-1]["policy"].get("network_policies") or {}


def test_windows_the_first_sandboxed_chat_reaches_the_server_the_user_chose(tmp_path, monkeypatch, server):
    sup, fake, driver, layout = _windows(tmp_path, monkeypatch)
    before = (layout.home / "config.yaml").read_bytes()

    async def scenario():
        await sup.start()
        try:
            managed = _managed(layout)
            assert managed["providers"] == {"llamacpp": ENTRY} and managed["terminal"]["backend"]  # the pins are kept
            assert (layout.home / "config.yaml").read_bytes() == before
            (row,) = driver.registered_providers()
            assert (row["env"], row["endpoints"], row["placement"]) == (KEY_ENV, [f"{ALIAS}:{PORT}"], "bearer")
            assert fake.providers[row["name"]] == {KEY_ENV: KEY}
            assert all(KEY not in " ".join(argv) for argv, _env in fake.calls)  # never in a command line
            assert KEY not in (layout.state_dir / "managed" / "config.yaml").read_text("utf-8")
            assert not [name for name in _windows_rules(fake) if name.startswith("hermes_builtin_model_")]
            assert driver.policy()["model_overrides"] == {"local_runtime": NO_BOOT, "providers": {"llamacpp": ENTRY}}
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
            server.answer = None
            assert _look(driver) == "stopped" and "providers" not in _managed(layout)
            assert _managed(layout)["terminal"]["backend"] == managed["terminal"]["backend"]
            assert _provider_row(sup.status()["providers"]) == ("not_running", STOPPED, True)
            server.answer = (HOST_URL, KEY)
            assert _look(driver) == "serving" and _managed(layout)["providers"] == {"llamacpp": ENTRY}
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


def test_windows_a_server_without_a_key_and_a_server_that_is_off(tmp_path, monkeypatch, server):
    server.answer = (HOST_URL, "")
    sup, fake, driver, layout = _windows(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert _managed(layout)["providers"] == {"llamacpp": {"base_url": INSIDE_URL}}
            assert driver.registered_providers() == []
            assert _windows_rules(fake)[RULE] == {"name": RULE, "endpoints": [{"host": ALIAS, "port": PORT}],
                                                  "binaries": [{"path": b} for b in driver._binaries]}
            server.answer = None
            await sup.restart()
            assert "providers" not in _managed(layout) and driver.registered_providers() == []
            assert not [name for name in _windows_rules(fake) if name.startswith("hermes_builtin_model_")]
            assert driver.policy()["model_overrides"] == {"local_runtime": NO_BOOT}
            assert _provider_row(sup.status()["providers"]) == ("not_running", OFF_AT_START, True)
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_windows_a_server_that_starts_after_the_sandbox_gets_one_restart_by_itself(tmp_path, monkeypatch, server,
                                                                                   every_look_is_due):
    server.answer = None
    sup, fake, driver, layout = _windows(tmp_path, monkeypatch)

    def creates():
        return len([argv for argv, _env in fake.calls if argv[1:3] == ["sandbox", "create"]])

    async def scenario():
        await sup.start()
        try:
            assert await _step(sup) == "off" and creates() == 1
            server.answer = (HOST_URL, KEY)
            assert await _step(sup) == "restart"
            assert creates() == 2 and sup.state == "running"
            assert _managed(layout)["providers"] == {"llamacpp": ENTRY}
            assert [row["endpoints"] for row in driver.registered_providers()] == [[f"{ALIAS}:{PORT}"]]
            assert await _step(sup) == "serving" and creates() == 2
            assert _provider_row(sup.status()["providers"]) == ("ready", WORKS, True)
        finally:
            await sup.stop()

    asyncio.run(scenario())
    assert server.started == []


# -- what the Sandbox page is told --------------------------------------------------------------------------

def _network_rows(layout, **kw):
    return [(row["label"], row["url"], row["reach"], row["via"])
            for row in SV.model_endpoints(layout, DENY, CAPS, lambda host: [], **kw)]


async def _launcher_network_rows(sup):
    """The model rows of the Network list as the launcher answers the page's ``config`` request while on."""
    target = "/api/plugins/openshell/config"
    code, payload, _headers = await LD.HostRoutes(sup, lambda: None).match("GET", target)(LD._req(target), b"")
    assert code == 200
    return [(row["label"], row["url"], row["reach"], row["via"]) for row in payload["endpoints"]]


def test_before_the_switch_the_page_says_whether_the_server_runs(tmp_path, server):
    layout = LD._layout(tmp_path)
    (layout.home / "config.yaml").write_text(DESKTOP, encoding="utf-8")
    (layout.home / ".env").write_text("", encoding="utf-8")
    rows = SV.host_rows(layout)
    assert _provider_row(rows) == ("ready", WORKS, True)
    assert SV.switch_note(rows) is None and PR.refusal(layout) is None
    assert _network_rows(layout) == [("Model", HOST_URL + "/v1", "allowed", "model")]
    server.answer = None
    rows = SV.host_rows(layout)
    assert _provider_row(rows) == ("not_running", OFF_BEFORE, True)
    assert PR.refusal(layout) is None  # a server that is off does not hold the switch
    assert SV.switch_note(rows) == {"code": "model_local_off", "reason": OFF_NOTE, "rows": ["local_server"]}
    assert _network_rows(layout) == []  # no address to show: the Providers row says why
    assert server.started == []


def test_while_on_the_network_row_follows_what_the_sandbox_reaches(tmp_path, monkeypatch, server):
    sup, api, layout = _linux(tmp_path, monkeypatch)

    async def scenario():
        await sup.start()
        try:
            assert await _launcher_network_rows(sup) == [("Model", HOST_URL + "/v1", "allowed", "model")]
            server.answer = (f"http://127.0.0.1:{PORT + 1}", KEY)  # it runs, where this sandbox cannot reach it
            _look(sup.driver)
            moved = f"http://127.0.0.1:{PORT + 1}/v1"
            assert await _launcher_network_rows(sup) == [("Model", moved, "blocked", None)]
            server.answer = None  # it stopped: the row stays, blocked, at the address the sandbox started with
            _look(sup.driver)
            assert await _launcher_network_rows(sup) == [("Model", HOST_URL + "/v1", "blocked", None)]
        finally:
            await sup.stop()

    asyncio.run(scenario())


def test_a_fallback_on_the_server_is_marked_as_a_fallback(tmp_path, server):
    layout = LD._layout(tmp_path)
    (layout.home / "config.yaml").write_text(
        "model:\n  default: m\n  provider: custom\n  base_url: https://api.example.com/v1\n  key_env: LLAMA_API_KEY\n"
        "fallback_providers:\n- provider: llamacpp\n  model: qwen3.5-0.8b\n", encoding="utf-8")
    server.answer = None
    (row,) = [row for row in SV.host_rows(layout) if row["label"] == "Local models"]
    assert (row["state"], row["main"], row.get("fallback")) == ("not_running", False, True)
    assert SV.switch_note(SV.host_rows(layout)) is None  # only the profile's model is worth the line


# -- a pin a sandbox can have written -------------------------------------------------------------------------

def test_a_pin_of_any_size_is_read_in_step_with_its_length(server):
    many = 200_000
    hostile = [{"label": "Fallback model", "provider": "llamacpp" + "p" * many, "base_url": "", "url": ""},
               {"label": "Saved endpoint " + "s" * many, "provider": "custom", "base_url": "", "url": ""},
               {"label": "Fallback model", "provider": " " * many + "llamacpp", "base_url": "", "url": ""},
               "not an entry", {"label": many, "provider": many}]
    entries = [{"label": "Fallback model", "provider": "openrouter", "base_url": "", "url": ""}] * many
    route_pin = {"present": True, "allowed": [],
                 "models": [*hostile, *entries, {"label": "Model", "provider": "LlamaCpp ", "base_url": "", "url": ""}]}
    started = time.monotonic()
    found = OD.discover_routes(None, {}, route_pin)
    assert [(r["label"], r["env"], r["port"]) for r in found.routes] == [("Model", KEY_ENV, PORT)]
    assert OD.local_models(route_pin, _opened(found.routes)) == []
    assert _entries(route_pin) == {"providers": {"llamacpp": ENTRY}}
    assert time.monotonic() - started < 5
