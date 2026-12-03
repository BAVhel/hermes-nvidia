"""The Local Models page's routes while a profile's sandbox is on (launcher/local_models_page.py).

The page asks about this computer: the engine, the model store, the model server. The launcher answers its
routes on the host through Hermes's own handlers, and nothing under ``/api/local-models`` is forwarded into the
sandbox, where a backend sees no engine, no model and no server.

Hermes's handlers are the real ones. What they reach of this computer is replaced at Hermes's own boundary (the
installed engine, the server's recorded address, the server's answers, the hardware probe, the model catalog and
the model search, the engine's installer and the server's start and stop), so nothing is started, probed or
fetched. The profile is a folder of the test, bound as the process home the way a launcher's process has it.
"""
import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openshell.launcher import handback as H
from openshell.launcher import host_routes as HR
from openshell.launcher import layout as L
from openshell.launcher.proxy import MAX_HEAD, Proxy, Upstream, parse_head

PREFIX = "/api/local-models"
OUTER = "outer-" + "t" * 40
KEY = "sk-local-" + "k" * 24
SERVER = {"base_url": "http://127.0.0.1:9/v1", "api_key": KEY}
CONFIG = ("model:\n  provider: llamacpp\n  default: qwen-q4\n  base_url: http://127.0.0.1:18434/v1\n"
          "local_runtime:\n  enabled: true\n")
STORE_REFUSED = "Turn the sandbox off for this profile to download, add or delete a model."
CHOOSE_REFUSED = "Turn the sandbox off for this profile to choose a local model here."
SET_UP_REFUSED = "Turn the sandbox off for this profile to set up local models."
SETTINGS_CHANGED = ("The sandbox changed this profile's local model settings. Turn the sandbox off for this "
                    "profile and review the changes first.")
OTHERS_SERVER = "Another Hermes process owns this server, or its ownership could not be verified"
CHANGES = [("POST", "runtime/install", {"backend": None}), ("POST", "download", {"model_id": "qwen"}),
           ("POST", "download/pause", {"job_id": "abc"}), ("POST", "download/resume", {"job_id": "abc"}),
           ("DELETE", "models/qwen-q4", None), ("POST", "quickstart", {"model_id": None}),
           ("POST", "server", {"action": "stop"}), ("POST", "eject", {"model_id": "qwen-q4"}),
           ("POST", "activate", {"model_id": "qwen-q4"}),
           ("POST", "download-browsed", {"repo": "org/qwen-GGUF", "paths": ["qwen-q4.gguf"]}),
           ("POST", "sideload", {"path": "C:/models/qwen-q4.gguf"})]
# Hermes's handlers of the routes that are refused: a call of one is recorded in ``changed``.
REFUSED_HANDLERS = ("local_models_download", "local_models_delete", "local_models_quickstart",
                    "local_models_activate", "local_models_download_browsed", "local_models_sideload")


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A Hermes data folder with the profile ``work``, bound as the process home. ``engine``, ``server`` and
    ``loaded`` are what this computer has; ``asked`` records what Hermes's handlers asked of the network,
    ``changed`` every call of a handler whose route is refused, ``router`` what the server was told,
    ``installs`` every engine install and ``lifecycle`` every start, stop or restart of the server that Hermes
    was asked for. ``stops_recorded``: whether Hermes can stop the server the state file records (False while
    another live process owns it)."""
    import pm
    from hermes_cli.local_runtime import (binaries, bootstrap, catalog, hardware, hf_browse, load_progress, presets,
                                          recovery)
    from hermes_cli.web_routers import local_models as core

    root = tmp_path / "root"
    home = root / "profiles" / "work"
    _write(home / "config.yaml", CONFIG)
    monkeypatch.setenv("HERMES_HOME", str(home))
    box = SimpleNamespace(root=root, home=home, layout=L.ProfileLayout(name="work", home=home, root=root),
                          engine=None, server=None, loaded={}, asked=[], changed=[], core=core, router=[],
                          installs=[], lifecycle=[], stops_recorded=False,
                          real_engine=binaries.installed_engine, real_backend=binaries.resolve_backend)
    box.installed = lambda backend: box.engine
    box.backend = lambda requested: "cpu"

    def router(endpoint, path, *, timeout, payload=None):
        assert endpoint == box.server
        if payload is not None:
            return box.router.append((path, payload))
        if path == "/models":
            return {"data": [{"id": name, "status": {"value": state}} for name, state in box.loaded.items()]}
        return {"default_generation_settings": {"n_ctx": 65536}}

    def search(query, limit=20):
        box.asked.append(("search", query, limit))
        return [SimpleNamespace(repo="org/qwen-GGUF", downloads=5, likes=1, updated="2026-01-01", gated=False)]

    def files(repo, budget):
        box.asked.append(("files", repo))
        return [SimpleNamespace(label="Q4_K_M", paths=("qwen-q4.gguf",), total_bytes=4, fit="fits-gpu")]

    monkeypatch.setattr(binaries, "installed_engine", lambda backend="auto", **kw: box.installed(backend))
    monkeypatch.setattr(binaries, "resolve_backend", lambda requested="auto", **kw: box.backend(requested))
    monkeypatch.setattr(binaries, "ensure_engine", lambda backend, **kw: (
        box.installs.append(backend), binaries.Engine(backend, "b7000", Path("llama-server")))[1])
    monkeypatch.setattr(bootstrap, "get_supervisor", lambda: None)
    monkeypatch.setattr(bootstrap, "ensure_local_runtime", lambda config, force=False: (
        box.lifecycle.append(("start", force)), SimpleNamespace(models=dict))[1])
    monkeypatch.setattr(bootstrap, "shutdown_local_runtime", lambda: box.lifecycle.append("stop"))
    monkeypatch.setattr(bootstrap, "refresh_local_runtime", lambda: box.lifecycle.append("restart"))
    monkeypatch.setattr(recovery, "stop_recorded_orphan", lambda: (
        box.lifecycle.append("stop recorded"), box.stops_recorded)[1])
    monkeypatch.setattr(binaries, "pinned_tag", lambda backend: "b7000")
    monkeypatch.setattr(pm, "installed_package", lambda name, **kw: object())
    monkeypatch.setattr(core, "_state_endpoint", lambda: box.server)
    monkeypatch.setattr(core, "_router_request", router)
    monkeypatch.setattr(presets, "read_preset_decisions", lambda *a, **kw: {})
    monkeypatch.setattr(load_progress, "get_loading_progress", lambda: {})
    monkeypatch.setattr(hardware, "probe_budget", lambda *, planning=False: SimpleNamespace(
        uma=False, total_device_bytes=24 << 30, usable_vram_bytes=22 << 30))
    monkeypatch.setattr(hardware, "_ram_bytes", lambda: (64 << 30, 32 << 30))
    monkeypatch.setattr(hardware, "_cached_nvidia_gpu_query", lambda *a, **kw: None)
    monkeypatch.setattr(catalog, "refresh_catalog_soon", lambda: box.asked.append("catalog"))
    monkeypatch.setattr(catalog, "CATALOG", ())
    monkeypatch.setattr(catalog, "recommended_entry", lambda *a, **kw: None)
    monkeypatch.setattr(hf_browse, "search_models", search)
    monkeypatch.setattr(hf_browse, "priced_repo_files", files)
    monkeypatch.setattr(core, "_JOBS", {})
    monkeypatch.setattr(core, "_RUNNING", {})
    for name in REFUSED_HANDLERS:
        monkeypatch.setattr(core, name, lambda *a, _name=name, **kw: box.changed.append(_name))
    box.routes = HR.HostRoutes(SimpleNamespace(layout=box.layout), lambda: None)
    return box


def _ask(routes, method, path, body=None):
    """One request with the launcher's token, as the proxy hands it to a host route."""
    target = path.partition("?")[0]
    handler = routes.match(method, PREFIX + "/" + target)
    assert handler is not None, f"{method} {PREFIX}/{target} is passed on into the sandbox"
    req = parse_head(f"{method} {PREFIX}/{path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
    req.authenticated = True
    return asyncio.run(handler(req, b"" if body is None else json.dumps(body).encode()))


def _set_up(box):
    """An engine, one model in the store, and the server running with that model loaded."""
    from hermes_cli.local_runtime import binaries

    box.engine = binaries.Engine("cpu", "b7000", Path("llama-server"))
    box.server, box.loaded = dict(SERVER), {"qwen-q4": "loaded"}
    _write(box.root / "models" / "qwen-q4.gguf", "GGUF")


def _cfg_rows(box):
    """The settings of config.yaml the review lists as changed by the sandbox."""
    rows = H.diff(box.home, box.layout.state_dir)["rows"]
    return sorted(row["id"] for row in rows if row["id"].startswith("cfg:"))


def _as_the_sandbox(box, old, new):
    """Edit the profile's config.yaml the way a program in the sandbox does: in the file."""
    path = box.home / "config.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    _write(path, text.replace(old, new))


def _job_done(box, job_id):
    for _ in range(100):
        status, job, _extra = _ask(box.routes, "GET", "jobs/" + job_id)
        if status == 200 and job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("the job did not end")


def _within(seconds, call):
    out = {}
    thread = threading.Thread(target=lambda: out.update(answer=call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"no answer within {seconds} seconds"
    return out["answer"]


# -- the reads -------------------------------------------------------------------------------------------------

def test_status_says_what_this_computer_has(computer):
    _set_up(computer)
    status, payload, _ = _ask(computer.routes, "GET", "status")
    assert status == 200
    said = ("enabled", "runtime_installed", "runtime_backend", "tag", "server_running", "server_base_url",
            "active_model_id", "loaded_models", "update_available")
    assert {key: payload[key] for key in said} == {
        "enabled": True, "runtime_installed": True, "runtime_backend": "cpu", "tag": "b7000", "server_running": True,
        "server_base_url": "http://127.0.0.1:9/v1", "active_model_id": "qwen-q4",
        "loaded_models": {"qwen-q4": "loaded"}, "update_available": False}
    assert payload["models"] == [{"id": "qwen-q4", "size_bytes": 4, "size_label": "0.0 GB"}]
    assert payload["models_dir"] == str(computer.root / "models")
    assert payload["placement"] == {"qwen-q4": {"granted_window": 65536, "granted_window_label": "64K"}}
    # The page leads with its set-up card only while the engine or every model is missing.
    assert payload["runtime_installed"] and payload["models"]
    assert KEY not in json.dumps(payload)  # the server's key stays on this side


def test_a_computer_with_nothing_set_up_still_says_so(computer):
    _write(computer.home / "config.yaml", "model:\n  provider: openrouter\n  default: some/model\n")
    status, payload, _ = _ask(computer.routes, "GET", "status")
    assert status == 200
    assert (payload["enabled"], payload["runtime_installed"], payload["server_running"], payload["models"],
            payload["active_model_id"], payload["loaded_models"]) == (False, False, False, [], None, {})


def test_the_other_reads_are_answered_here_too(computer):
    _set_up(computer)
    routes, core = computer.routes, computer.core
    status, hardware, _ = _ask(routes, "GET", "hardware")
    assert status == 200 and (hardware["vram_total_bytes"], hardware["ram_total_bytes"], hardware["vram_label"],
                              hardware["gpu_name"]) == (24 << 30, 64 << 30, "24.0 GB", None)
    assert _ask(routes, "GET", "catalog") == (200, {"models": []}, {}) and computer.asked == ["catalog"]
    assert _ask(routes, "GET", "jobs") == (200, {"jobs": []}, {})
    job = core._job("model-download", "Qwen (Q4_K_M)", model_id="qwen")
    status, listed, _ = _ask(routes, "GET", "jobs")
    assert status == 200 and [(row["job_id"], row["kind"], row["status"]) for row in listed["jobs"]] == [
        (job["job_id"], "model-download", "running")]
    status, one, _ = _ask(routes, "GET", "jobs/" + job["job_id"])
    assert status == 200
    assert (one["job_id"], one["target"], one["can_pause"]) == (job["job_id"], "Qwen (Q4_K_M)", False)
    assert _ask(routes, "GET", "search?q=qwen%20coder&limit=5") == (200, {"hits": [
        {"repo": "org/qwen-GGUF", "downloads": 5, "likes": 1, "updated": "2026-01-01", "gated": False}]}, {})
    assert _ask(routes, "GET", "search?q=qwen")[0] == 200
    assert computer.asked[1:] == [("search", "qwen coder", 5), ("search", "qwen", 20)]
    assert _ask(routes, "GET", "search/files?repo=org%2Fqwen-GGUF") == (200, {"files": [
        {"label": "Q4_K_M", "paths": ["qwen-q4.gguf"], "total_bytes": 4, "fit": "fits-gpu"}]}, {})
    assert computer.asked[-1] == ("files", "org/qwen-GGUF")


def test_a_handler_that_refuses_or_fails_answers_as_hermes_route_does(computer, monkeypatch, caplog):
    from hermes_cli.local_runtime import hf_browse

    routes = computer.routes
    assert _ask(routes, "GET", "jobs/nosuchjob") == (404, {"detail": "job not found"}, {})

    def offline(query, limit=20):
        raise OSError("no route to host")

    monkeypatch.setattr(hf_browse, "search_models", offline)
    assert _ask(routes, "GET", "search?q=qwen") == (
        502, {"detail": "Hugging Face search unavailable: no route to host"}, {})
    # A request Hermes's own route refuses for its shape is refused here.
    for path in ("search", "search?limit=5", "search?q=qwen&limit=many", "search/files"):
        status, payload, _ = _ask(routes, "GET", path)
        assert status == 422 and isinstance(payload["detail"], str), path

    def broken():
        raise RuntimeError("Traceback (most recent call last): " + "secret-looking text " * 2000)

    _set_up(computer)
    monkeypatch.setattr(computer.core, "_state_endpoint", broken)
    with caplog.at_level("WARNING"):
        answer = _ask(routes, "GET", "status")
    assert answer == (500, {"detail": "Internal Server Error"}, {})  # no stack and nothing of the failure's text
    assert caplog.records and all(len(record.getMessage()) < 500 for record in caplog.records)


# -- what changes something is refused, and nothing is passed on ------------------------------------------------

def test_adding_deleting_and_choosing_a_model_are_refused_with_one_sentence_each(computer):
    _set_up(computer)
    before = (computer.home / "config.yaml").read_bytes()
    sentences = {"download": STORE_REFUSED, "download-browsed": STORE_REFUSED, "sideload": STORE_REFUSED,
                 "models/qwen-q4": STORE_REFUSED, "activate": CHOOSE_REFUSED, "quickstart": SET_UP_REFUSED}
    for method, path, body in CHANGES:
        if path in sentences:
            assert _ask(computer.routes, method, path, body) == (
                409, {"detail": sentences[path], "sandboxed": True}, {}), path
    assert computer.changed == [] and (computer.home / "config.yaml").read_bytes() == before
    assert (computer.root / "models" / "qwen-q4.gguf").exists()
    assert computer.lifecycle == [] and computer.installs == [] and computer.router == []
    # The page shows of a refusal what stands before the next quotation mark, so a sentence holds none.
    assert not any('"' in sentence for sentence in (STORE_REFUSED, CHOOSE_REFUSED, SET_UP_REFUSED, SETTINGS_CHANGED))


# -- what the user does to this computer's engine and server runs here ------------------------------------------

def test_ejecting_a_model_asks_the_server_that_runs(computer):
    _set_up(computer)
    assert _ask(computer.routes, "POST", "eject", {"model_id": "qwen-q4"}) == (200, {"ok": True}, {})
    assert computer.router == [("/models/unload", {"model": "qwen-q4"})] and computer.lifecycle == []
    computer.server = None
    assert _ask(computer.routes, "POST", "eject", {"model_id": "qwen-q4"}) == (
        409, {"detail": "local server is not running"}, {})
    status, payload, _ = _ask(computer.routes, "POST", "eject", {"model": "qwen-q4"})
    assert status == 422 and isinstance(payload["detail"], str) and len(payload["detail"]) <= 300
    assert _ask(computer.routes, "POST", "eject", ["qwen-q4"])[0] == 422


def test_the_engine_is_installed_by_a_job_of_this_process_and_no_server_is_restarted(computer):
    _set_up(computer)
    routes = computer.routes
    status, started, _ = _ask(routes, "POST", "runtime/install", {"backend": None})
    assert status == 200 and (started["backend"], started["tag"]) == ("cpu", "b7000")
    job = _job_done(computer, started["job_id"])
    assert (job["kind"], job["status"], job["error"]) == ("runtime-install", "done", None)
    assert computer.installs == ["cpu"] and computer.lifecycle == []
    assert [row["job_id"] for row in _ask(routes, "GET", "jobs")[1]["jobs"]] == [started["job_id"]]
    # Pause and resume act on the jobs of this process: this one is over, and no other job is known here.
    this = {"job_id": started["job_id"]}
    assert _ask(routes, "POST", "download/pause", this) == (200, {"ok": True, "paused": False}, {})
    assert _ask(routes, "POST", "download/resume", this) == (200, {"ok": True, "resumed": False}, {})
    for path in ("download/pause", "download/resume"):
        assert _ask(routes, "POST", path, {"job_id": "abc"}) == (404, {"detail": "unknown download job"}, {})
        assert _ask(routes, "POST", path, {})[0] == 422


def test_the_server_is_turned_on_and_off_by_the_users_request_alone(computer):
    _set_up(computer)
    routes, config = computer.routes, computer.home / "config.yaml"
    for path in ("status", "hardware", "catalog", "jobs", "search?q=qwen"):
        assert _ask(routes, "GET", path)[0] == 200
    for method, path, body in CHANGES:
        if path != "server":
            _ask(routes, method, path, body)
    assert computer.lifecycle == []  # nothing but the page's own switch starts, stops or restarts the server
    # Another Hermes process runs the server: Hermes's handler stops nothing and says so.
    before = config.read_bytes()
    assert _ask(routes, "POST", "server", {"action": "stop"}) == (409, {"detail": OTHERS_SERVER}, {})
    assert computer.lifecycle == ["stop recorded"] and config.read_bytes() == before
    # No server runs: off is written for the profile, and on starts one through Hermes's handler.
    computer.server, computer.stops_recorded, computer.lifecycle[:] = None, True, []
    assert _ask(routes, "POST", "server", {"action": "stop"}) == (200, {"ok": True, "action": "stop"}, {})
    assert "enabled: false" in config.read_text(encoding="utf-8") and computer.lifecycle == ["stop recorded"]
    assert _ask(routes, "POST", "server", {"action": "start"}) == (200, {"ok": True, "action": "start"}, {})
    assert "enabled: true" in config.read_text(encoding="utf-8")
    assert computer.lifecycle == ["stop recorded", ("start", True)]
    assert _ask(routes, "POST", "server", {"action": "explode"}) == (
        400, {"detail": "action must be 'stop' or 'start'"}, {})
    assert _ask(routes, "POST", "server", {})[0] == 422 and len(computer.lifecycle) == 2


def test_turning_the_server_on_or_off_is_the_users_own_write_in_the_review(computer):
    _set_up(computer)
    computer.server, computer.stops_recorded = None, True
    routes = computer.routes
    assert _ask(routes, "POST", "server", {"action": "start"})[0] == 200  # the file as Hermes writes it
    H.take_baseline(computer.home, computer.layout.state_dir)
    assert _cfg_rows(computer) == []
    assert _ask(routes, "POST", "server", {"action": "stop"})[0] == 200
    assert "enabled: false" in (computer.home / "config.yaml").read_text(encoding="utf-8")
    assert _cfg_rows(computer) == []  # the user's own write is no change of the sandbox's
    assert _ask(routes, "POST", "server", {"action": "start"})[0] == 200
    assert _cfg_rows(computer) == []
    # The same setting written in the file by a program in the sandbox is listed.
    _as_the_sandbox(computer, "enabled: true", "enabled: false")
    assert _cfg_rows(computer) == ["cfg:local_runtime.enabled"]


def test_no_server_and_no_engine_come_from_settings_the_sandbox_changed(computer):
    _set_up(computer)
    computer.server, computer.stops_recorded = None, True
    routes = computer.routes
    assert _ask(routes, "POST", "server", {"action": "start"})[0] == 200
    H.take_baseline(computer.home, computer.layout.state_dir)
    computer.lifecycle[:] = []
    _as_the_sandbox(computer, "enabled: true", "enabled: true\n  port: 18999\n  models_max: 64")
    refusal = (409, {"detail": SETTINGS_CHANGED, "sandboxed": True}, {})
    assert _ask(routes, "POST", "server", {"action": "start"}) == refusal
    assert _ask(routes, "POST", "runtime/install", {"backend": None}) == refusal
    assert computer.lifecycle == [] and computer.installs == []
    # Turning the server off, ejecting a model and every read still answer, and the user's own write takes
    # nothing of the sandbox's into the review's baseline.
    assert _ask(routes, "POST", "server", {"action": "stop"})[0] == 200
    assert _ask(routes, "GET", "status")[0] == 200
    assert _cfg_rows(computer) == ["cfg:local_runtime.models_max", "cfg:local_runtime.port"]
    assert _ask(routes, "POST", "server", {"action": "start"}) == refusal and computer.lifecycle == ["stop recorded"]
    # An engine name of 200,000 characters is a changed setting like any other, and is refused in step.
    _as_the_sandbox(computer, "port: 18999", "backend: " + "x" * 200_000)
    assert _within(5, lambda: _ask(routes, "POST", "runtime/install", {"backend": None})) == refusal
    assert computer.installs == []


def test_a_refusal_of_hermes_that_quotes_a_setting_comes_back_cut(computer):
    """Where no review is open the setting reaches Hermes's handler, which refuses an engine name it does not
    know and quotes it: 200,000 characters come back as 300, within 5 seconds."""
    _set_up(computer)
    computer.backend = computer.real_backend
    _write(computer.home / "config.yaml", "local_runtime:\n  enabled: true\n  backend: " + "x" * 200_000 + "\n")
    status, payload, _ = _within(5, lambda: _ask(computer.routes, "POST", "runtime/install", {"backend": None}))
    assert status == 400 and payload["detail"].startswith("unknown backend xxx") and len(payload["detail"]) == 300
    assert computer.installs == []


def test_every_path_of_the_page_stays_on_this_computer(computer):
    routes = computer.routes
    for method, path in (("GET", "new-thing"), ("POST", "status"), ("PUT", "server"), ("GET", "models/qwen-q4"),
                         ("DELETE", "jobs/abc"), ("GET", "")):
        assert _ask(routes, method, path) == (404, {"detail": "Not Found"}, {}), (method, path)
    # Another path is not this page's, and a method without a request of the page's is passed on as before.
    assert routes.match("GET", "/api/local-modelsx/status") is None
    assert routes.match("OPTIONS", PREFIX + "/status") is None
    assert routes.match("GET", "/api/model/info") is None


class _Inside:
    """The sandboxed backend behind the proxy: records every request that is passed on to it."""

    def __init__(self):
        self.heads = []

    async def handle(self, reader, writer):
        self.heads.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()


def _through_the_proxy(routes, requests):
    """Send each ``(method, path, headers)`` through the launcher's proxy in front of a recording backend.
    Returns the status lines and the heads that were passed on."""
    async def main():
        inside = _Inside()
        backend = await asyncio.start_server(inside.handle, "127.0.0.1", 0)
        port = backend.sockets[0].getsockname()[1]
        proxy = Proxy(outer_token=OUTER, upstream=lambda: Upstream("127.0.0.1", port, "inner"), unavailable=dict,
                      own_profile=lambda name: name in ("", "work", "current"), host_route=routes.match,
                      public_paths=frozenset())
        server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0, limit=MAX_HEAD)
        mine, lines = server.sockets[0].getsockname()[1], []
        try:
            for method, path, headers in requests:
                reader, writer = await asyncio.open_connection("127.0.0.1", mine)
                head = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{mine}", "Content-Length: 2", *headers]
                writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + b"{}")
                await writer.drain()
                lines.append((await asyncio.wait_for(reader.read(), 5)).split(b"\r\n", 1)[0].decode())
                writer.close()
        finally:
            server.close()
            backend.close()
        return lines, inside.heads
    return asyncio.run(main())


def test_only_a_request_with_the_launchers_token_is_answered(computer, monkeypatch):
    _set_up(computer)
    asked = []
    status = computer.core.local_models_status
    monkeypatch.setattr(computer.core, "local_models_status", lambda: asked.append("status") or status())
    token = f"X-Hermes-Session-Token: {OUTER}"
    everything = [("GET", f"{PREFIX}/{path}") for path in ("status", "hardware", "catalog", "jobs", "jobs/abc",
                                                             "search?q=qwen", "search/files?repo=org%2Fqwen")]
    everything += [(method, f"{PREFIX}/{path}") for method, path, _body in CHANGES]
    lines, passed_on = _through_the_proxy(computer.routes, [(m, p, ()) for m, p in everything]
                                          + [("GET", f"{PREFIX}/status", ("X-Hermes-Session-Token: inner",))])
    assert all(line.startswith("HTTP/1.1 401") for line in lines) and len(lines) == 19
    assert asked == [] and computer.asked == [] and computer.changed == [] and passed_on == []
    assert computer.installs == [] and computer.lifecycle == [] and computer.router == []
    lines, passed_on = _through_the_proxy(computer.routes, [(m, p, (token,)) for m, p in everything])
    # Each request carries an empty JSON object: a route that needs a field of its own answers 422 for it.
    assert [line.split()[1] for line in lines] == ["200", "200", "200", "200", "404", "200", "200"] + [
        "200", "409", "422", "422", "409", "409", "422", "422", "409", "409", "409"]
    assert asked == ["status"] and passed_on == []  # answered here, never by the backend in the sandbox
    lines, passed_on = _through_the_proxy(computer.routes, [("GET", f"{PREFIX}/status?profile=other", (token,))])
    assert lines[0].startswith("HTTP/1.1 403") and asked == ["status"] and passed_on == []


# -- what the sandbox can write: the profile's config.yaml -------------------------------------------------------

def test_settings_of_any_size_written_by_the_sandbox_are_answered_in_step(computer, monkeypatch, caplog):
    """``status`` and ``catalog`` read the profile's config.yaml through Hermes's reader. Each hostile file is
    200,000 characters; the answer is the right one and comes within 5 seconds."""
    _set_up(computer)
    routes, long = computer.routes, 200_000
    assert routes.match("GET", PREFIX + "/status") is not None, "status is passed on into the sandbox"
    from openshell.launcher import local_models_page as page

    def status_with(config):
        _write(computer.home / "config.yaml", config)
        return _within(5, lambda: _ask(routes, "GET", "status"))

    # A model id no file in the store can have is not passed on to the page.
    status, payload, _ = status_with(f"model:\n  provider: llamacpp\n  default: {'m' * long}\n")
    assert status == 200 and payload["active_model_id"] is None and payload["models"][0]["id"] == "qwen-q4"
    assert len(json.dumps(payload)) < 5000
    status, payload, _ = status_with(f"model:\n  provider: {'p' * long}\n  default: qwen-q4\n")
    assert status == 200 and payload["active_model_id"] is None and payload["server_running"] is True
    # An engine name Hermes does not know: its handler fails, as its own route does, and nothing is echoed.
    computer.installed = computer.real_engine
    with caplog.at_level("WARNING"):
        answer = status_with(f"local_runtime:\n  enabled: true\n  backend: {'x' * long}\n")
    assert answer == (500, {"detail": "Internal Server Error"}, {})
    assert all(len(record.getMessage()) < 500 for record in caplog.records)
    computer.installed = lambda backend: computer.engine
    # A file over the limit is not handed to Hermes's reader at all.
    asked = []
    real = computer.core.local_models_status
    monkeypatch.setattr(computer.core, "local_models_status", lambda: asked.append(1) or real())
    huge = f"model:\n  provider: llamacpp\n  default: {'m' * (page.MAX_CONFIG_BYTES + 1)}\n"
    refusal = (409, {"detail": "Can't read this profile's config.yaml. It is larger than 256 KB.",
                     "sandboxed": True}, {})
    assert status_with(huge) == refusal and asked == []
    assert _within(5, lambda: _ask(routes, "GET", "catalog")) == refusal
    assert _ask(routes, "GET", "hardware")[0] == 200  # a read that takes nothing from the file still answers
    # With the limits lifted the same texts are read in step with their length.
    size = page.MAX_CONFIG_BYTES + 1
    monkeypatch.setattr(page, "MAX_CONFIG_BYTES", 10 ** 9)
    monkeypatch.setattr(page, "MAX_MODEL_ID", 10 ** 9)
    status, payload, _ = status_with(huge)
    assert status == 200 and len(payload["active_model_id"]) == size and asked == [1]
