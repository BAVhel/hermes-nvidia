"""Writers of the saved spec that hold what they read over a slow step (launcher/spec.py ``save_changes``,
``edit_spec``): a switch-on and ``hermes sandbox serve`` check this computer between their read and their save, and
the removal of a saved grant reads the rules before it writes them. What another client saved in between stays: a
destination it removed does not come back, and one it added is not dropped."""
import threading
from types import SimpleNamespace

import test_settings_routes as SR
from openshell import launcher_cli as CLI
from openshell.launcher import cards as C
from openshell.launcher import spec as S
from openshell.launcher import switch as SW
from openshell.launcher.layout import current_profile
from test_pins import _serve_args, layout, serve  # noqa: F401  (`hermes sandbox serve` up to the launcher)
from test_settings_routes import fake_home  # noqa: F401
from test_switch_flow import env  # noqa: F401  (the switch fixture)
from test_switch_on_cut_off import host  # noqa: F401  (the profile as the launcher's own process finds it)

A = {"cidr": "203.0.113.1/32", "port": 443}
B = {"cidr": "203.0.113.2/32", "port": 443}
ELSEWHERE = {"cidr": "203.0.113.3/32", "port": 8444}
WIKI = C.host_rule("www.wikipedia.org", (80, 443))


def _seed(lay, egress="deny"):
    S.update_spec(lay, folders=[], network={"egress": egress, "allow": [A, B]})


def _another_client(lay, shared):
    """What a second client saves while the first one's command checks this computer."""
    S.edit_network(lay, {"remove": B})
    S.edit_network(lay, {"add": ELSEWHERE})
    S.update_spec(lay, folders=[{"path": str(shared), "access": "ro"}])
    return {}


def _switch_on(host, tmp_path, capabilities):  # noqa: F811
    lay, shared = host["layout"], tmp_path / "shared"
    shared.mkdir()
    driver = SimpleNamespace(preflight=lambda: _another_client(lay, shared), capabilities=lambda: dict(capabilities))
    result = SW.turn_on(lay, runtime=host["runtime"], manager=host["manager"], environ={}, sleep=lambda s: None,
                        make_driver=lambda spec: driver)
    saved = S.load_spec(lay)
    assert saved["port"] == int(result["url"].rsplit(":", 1)[1])            # what the switch-on set is saved
    assert saved["folders"] == [{"path": str(shared), "access": "ro"}]       # and what the other client saved stays
    return result, saved["network"]


def test_a_switch_on_keeps_what_another_client_saved_while_it_checked_this_computer(host, tmp_path):  # noqa: F811
    _seed(host["layout"])
    _result, network = _switch_on(host, tmp_path, SR.FakeDriver.capabilities_info)
    assert network == {"egress": "deny", "allow": [A, ELSEWHERE]}


def test_a_switch_on_that_sets_internet_access_to_blocked_keeps_the_destinations_saved_meanwhile(host, tmp_path):  # noqa: F811
    _seed(host["layout"], egress="allow")
    result, network = _switch_on(host, tmp_path, {**SR.FakeDriver.capabilities_info, "egress_allow_all": False})
    assert result["note"] and network == {"egress": "deny", "allow": [A, ELSEWHERE]}


def _serve_with(monkeypatch, lay, shared, **args):
    started = []

    class Checks(SR.FakeDriver):
        def preflight(self):
            return _another_client(lay, shared)

    async def launcher(lay_, spec, driver, token, service=False, own_pin=False):
        started.append(spec)
        return 0

    monkeypatch.setattr(CLI, "make_driver", lambda spec: Checks())
    monkeypatch.setattr(CLI, "_serve", launcher)
    assert CLI._cmd_serve(_serve_args(**args)) == 0
    return started[0], S.load_spec(lay)


def test_a_serve_start_keeps_what_another_client_saved_and_starts_with_it(layout, serve, monkeypatch, tmp_path):  # noqa: F811
    shared = tmp_path / "shared"
    shared.mkdir()
    _seed(layout)
    started, saved = _serve_with(monkeypatch, layout, shared)
    assert saved["network"] == {"egress": "deny", "allow": [A, ELSEWHERE]} and saved["port"]
    assert saved["folders"] == [{"path": str(shared), "access": "ro"}]
    assert (started["network"], started["folders"], started["port"]) == (saved["network"], saved["folders"], saved["port"])


def test_a_serve_start_writes_the_folders_and_the_port_its_own_flags_set(layout, serve, monkeypatch, tmp_path):  # noqa: F811
    shared, mine = tmp_path / "shared", tmp_path / "mine"
    shared.mkdir()
    mine.mkdir()
    _seed(layout)
    started, saved = _serve_with(monkeypatch, layout, shared, folder=[f"{mine}:ro"], port=47999)
    assert saved["folders"] == [{"path": str(mine.resolve()), "access": "ro"}] and saved["port"] == 47999
    assert saved["network"] == {"egress": "deny", "allow": [A, ELSEWHERE]}   # the network is the other client's
    assert started["folders"] == saved["folders"] and started["network"] == saved["network"]


def test_removing_a_saved_grant_keeps_the_destination_a_page_edit_saved_meanwhile(fake_home, monkeypatch):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = SR._plugin_api()
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/openshell")
    client, lay = TestClient(app), current_profile()
    S.update_spec(lay, network={"egress": "deny", "allow": [A], "approved": {WIKI["name"]: WIKI}})
    cards = api._plugin_module("launcher.cards")
    without, edits = cards.without_grant, []

    def with_a_page_edit(approved, target):
        # A page edit arrives while the removal holds the rules it read: it is saved before them or after them.
        edit = threading.Thread(target=lambda: api.put_network({"add": ELSEWHERE}), daemon=True)
        edit.start()
        edit.join(1.0)
        edits.append(edit)
        return without(approved, target)

    monkeypatch.setattr(cards, "without_grant", with_a_page_edit)
    try:
        done = client.request("DELETE", "/api/plugins/openshell/grants", json={"id": "network:always:www.wikipedia.org"})
    finally:
        monkeypatch.setattr(cards, "without_grant", without)
        for edit in edits:
            edit.join(30)
    try:
        assert done.status_code == 200 and done.json()["grants"] == []
        assert S.network_policy(S.load_spec(lay)) == {"egress": "deny", "allow": [A, ELSEWHERE]}
        missing = client.request("DELETE", "/api/plugins/openshell/grants", json={"id": "network:always:www.wikipedia.org"})
        assert missing.status_code == 404 and missing.json() == {"detail": "No such grant."}
    finally:
        S.update_spec(lay, network={"egress": "deny", "allow": []})
