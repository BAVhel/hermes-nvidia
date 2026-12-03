"""One change per request to the Sandbox page's two routers (launcher/spec.py ``changed_folders`` and
``changed_network``): the launcher's host routes while the sandbox is on, the dashboard router while it is off.

* Two clients on one profile. One opens a dialog; the other removes an entry and adds one; the first confirms. What
  the dialog named is all that changes: nothing the other client removed comes back, nothing it added is dropped.
* Outcomes are true: removing what is gone works, adding what is listed adds no second entry, setting the access of
  a folder that is not listed is refused, and the limits hold for the list that results.
* Rules saved from chat cards stay as the file holds them, and ``spec.yaml`` is written as a save of the same lists
  writes it.
* A body is a client's text: every value is read in step with its length, and a refusal repeats little of it.
* What the save itself refuses is the route's refusal, with the save's sentence, and nothing is saved.
"""
import threading
import time

import pytest

from test_settings_routes import _call, _layout, _plugin_api, _supervisor, fake_home  # noqa: F401

from openshell.launcher import cards as C
from openshell.launcher import spec as S
from openshell.launcher.host_routes import HostRoutes
from openshell.launcher.layout import LayoutError, current_profile

A = {"cidr": "203.0.113.1/32", "port": 443}
B = {"cidr": "203.0.113.2/32", "port": 443}
ELSEWHERE = {"cidr": "203.0.113.3/32", "port": 8444}
NAMED = {"cidr": "203.0.113.4/32", "port": 8443}
WIKI = C.host_rule("www.wikipedia.org", (80, 443))
LONG = 200_000
ONE_FOLDER_CHANGE = ('Expected one change: {"add": {"path": ..., "access": ...}}, {"remove": {"path": ...}} or '
                     '{"set": {"path": ..., "access": ...}}.')
ONE_NETWORK_CHANGE = 'Expected one change: {"add": {...}}, {"remove": {...}} or {"set": {"egress": ...}}.'
NO_ALL_INTERNET = "This sandbox has no rule for all internet access; add the websites it needs."


class _On:
    """The launcher's host routes, as a sandbox that is on answers the page."""

    spec_module, refusal = S, LayoutError  # the modules this router runs, and the refusal they raise

    def __init__(self, tmp_path):
        self.layout = _layout(tmp_path)
        self.sup = _supervisor(tmp_path, self.layout)
        self.routes = HostRoutes(self.sup, lambda: None)

    def put(self, path, body):
        status, payload, _ = _call(self.routes, "PUT", path, body)
        return status, payload

    def config(self):
        return _call(self.routes, "GET", "config")[1]

    def seed(self, **lists):
        self.sup.set_spec(S.update_spec(self.layout, **lists))


class _Off:
    """The dashboard router, as the host backend answers the page for a profile whose sandbox is off."""

    def __init__(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        self.api = _plugin_api()
        # A driver with a rule for all internet access, so the internet setting has two values to set.
        caps = {**self.api._capabilities(), "egress_allow_all": True}
        monkeypatch.setattr(self.api, "_capabilities", lambda spec=None: caps)
        self.spec_module, self.refusal = self.api._spec, self.api._layout.LayoutError
        self.app = FastAPI()
        self.app.include_router(self.api.router, prefix="/api/plugins/openshell")
        self.client, self.layout = TestClient(self.app), current_profile()

    def put(self, path, body, client=None):
        done = (client or self.client).put("/api/plugins/openshell/" + path, json=body)
        return done.status_code, done.json()

    def config(self):
        return self.client.get("/api/plugins/openshell/config").json()

    def seed(self, **lists):
        S.update_spec(self.layout, **lists)


@pytest.fixture(params=["on", "off"])
def router(request, tmp_path, fake_home, monkeypatch):  # noqa: F811
    if request.param == "on":
        yield _On(tmp_path)
        return
    off = _Off(monkeypatch)
    try:
        yield off
    finally:
        S.update_spec(off.layout, folders=[], network={"egress": "deny", "allow": []})


def _saved(router):
    return S.load_spec(router.layout)


def _by_path(folders):
    """The folders by path: the saved policy lists them by access, so their order is the file's own."""
    return sorted(({"path": f["path"], "access": f["access"]} for f in folders), key=lambda f: f["path"])


def _dirs(home, *names):
    out = []
    for name in names:
        (home / name).mkdir(exist_ok=True)
        out.append(str((home / name).resolve()))
    return out


def _ok(answer):
    status, payload = answer
    assert status == 200, payload
    return payload


# -- two clients ---------------------------------------------------------------------------------------------

def test_a_confirmed_add_adds_the_destination_it_names_and_brings_nothing_back(router):
    router.seed(network={"egress": "deny", "allow": [A, B]})
    assert router.config()["network"]["allow"] == [A, B]                     # the first client opens Add
    _ok(router.put("network", {"remove": B}))                                # the second removes one
    _ok(router.put("network", {"add": ELSEWHERE}))                           # and adds one
    answer = _ok(router.put("network", {"add": NAMED}))                      # the first confirms its dialog
    assert answer["network"]["allow"] == [A, ELSEWHERE, NAMED]
    assert _saved(router)["network"] == {"egress": "deny", "allow": [A, ELSEWHERE, NAMED]}


def test_a_remove_from_a_page_that_is_behind_drops_nothing_another_client_added(router):
    router.seed(network={"egress": "deny", "allow": [A, B]})
    _ok(router.put("network", {"add": ELSEWHERE}))
    answer = _ok(router.put("network", {"remove": A}))                       # sent by a page that lists A and B
    assert answer["network"]["allow"] == [B, ELSEWHERE] == _saved(router)["network"]["allow"]


def test_the_internet_setting_confirmed_late_changes_the_setting_alone(router):
    router.seed(network={"egress": "deny", "allow": [A, B]})
    _ok(router.put("network", {"remove": B}))
    _ok(router.put("network", {"add": ELSEWHERE}))
    answer = _ok(router.put("network", {"set": {"egress": "allow"}}))        # "Allow internet access?" confirmed
    assert answer["network"]["egress"] == "allow"
    assert _saved(router)["network"] == {"egress": "allow", "allow": [A, ELSEWHERE]}
    _ok(router.put("network", {"set": {"egress": "deny"}}))
    assert _saved(router)["network"] == {"egress": "deny", "allow": [A, ELSEWHERE]}


def test_a_confirmed_add_adds_the_folder_it_names_and_brings_nothing_back(router, fake_home):  # noqa: F811
    kept, removed, elsewhere, named = _dirs(fake_home, "kept", "removed", "elsewhere", "named")
    router.seed(folders=[{"path": kept, "access": "ro"}, {"path": removed, "access": "ro"}])
    assert len(router.config()["folders"]) == 2                              # the first client opens Add folder
    _ok(router.put("folders", {"remove": {"path": removed}}))
    _ok(router.put("folders", {"add": {"path": elsewhere, "access": "rw"}}))
    answer = _ok(router.put("folders", {"add": {"path": named, "access": "ro"}}))
    want = _by_path([{"path": kept, "access": "ro"}, {"path": elsewhere, "access": "rw"}, {"path": named, "access": "ro"}])
    assert _by_path(answer["folders"]) == want == _by_path(_saved(router)["folders"])


def test_read_and_write_confirmed_late_changes_the_one_folder(router, fake_home):  # noqa: F811
    kept, removed, elsewhere = _dirs(fake_home, "kept", "removed", "elsewhere")
    router.seed(folders=[{"path": kept, "access": "ro"}, {"path": removed, "access": "ro"}])
    _ok(router.put("folders", {"remove": {"path": removed}}))
    _ok(router.put("folders", {"add": {"path": elsewhere, "access": "ro"}}))
    _ok(router.put("folders", {"set": {"path": kept, "access": "rw"}}))      # "Allow changes in kept?" confirmed
    want = _by_path([{"path": kept, "access": "rw"}, {"path": elsewhere, "access": "ro"}])
    assert _by_path(_saved(router)["folders"]) == want
    _ok(router.put("folders", {"set": {"path": elsewhere, "access": "ro"}}))  # as it is: nothing changes
    assert _by_path(_saved(router)["folders"]) == want


def test_the_whole_list_an_open_dialog_built_is_refused_and_brings_nothing_back(router, fake_home):  # noqa: F811
    kept, removed, named = _dirs(fake_home, "kept", "removed", "named")
    ro = lambda *paths: [{"path": p, "access": "ro"} for p in paths]  # noqa: E731
    router.seed(network={"egress": "deny", "allow": [A, B]}, folders=ro(kept, removed))
    _ok(router.put("network", {"remove": B}))
    _ok(router.put("folders", {"remove": {"path": removed}}))
    before = router.layout.spec_path.read_bytes()
    for path, body in (("network", {"egress": "deny", "allow": [A, B, NAMED]}), ("network", {"egress": "allow", "allow": [A, B]}),
                       ("folders", {"folders": ro(kept, removed, named)})):
        status, payload = router.put(path, body)
        assert status == 422 and payload["detail"] == (ONE_NETWORK_CHANGE if path == "network" else ONE_FOLDER_CHANGE)
    assert router.layout.spec_path.read_bytes() == before
    assert _saved(router)["network"] == {"egress": "deny", "allow": [A]} and _by_path(_saved(router)["folders"]) == ro(kept)


# -- outcomes ------------------------------------------------------------------------------------------------

def test_removing_what_is_gone_works_and_adding_what_is_listed_adds_no_second_entry(router, fake_home):  # noqa: F811
    kept, other = _dirs(fake_home, "kept", "other")
    router.seed(folders=[{"path": kept, "access": "ro"}], network={"egress": "deny", "allow": [A]})
    assert _ok(router.put("network", {"remove": B}))["network"]["allow"] == [A]
    assert _ok(router.put("network", {"add": {"cidr": "203.0.113.1", "port": "443"}}))["network"]["allow"] == [A]
    assert _ok(router.put("folders", {"remove": {"path": other}}))["folders"][0]["path"] == kept
    _ok(router.put("folders", {"add": {"path": kept, "access": "ro"}}))
    assert _saved(router)["folders"] == [{"path": kept, "access": "ro"}]
    _ok(router.put("folders", {"add": {"path": kept, "access": "rw"}}))      # the access the dialog named
    assert _saved(router)["folders"] == [{"path": kept, "access": "rw"}]
    assert _saved(router)["network"] == {"egress": "deny", "allow": [A]}


def test_the_access_of_a_folder_that_is_not_listed_is_refused_and_adds_nothing(router, fake_home):  # noqa: F811
    kept, other = _dirs(fake_home, "kept", "other")
    router.seed(folders=[{"path": kept, "access": "ro"}])
    before = router.layout.spec_path.read_bytes()
    status, payload = router.put("folders", {"set": {"path": other, "access": "rw"}})
    assert status == 422 and payload["detail"] == f"Not in the folder list: {other}"
    assert router.layout.spec_path.read_bytes() == before


def test_the_limits_hold_for_the_list_that_results(router, fake_home):  # noqa: F811
    full = [{"cidr": f"198.51.100.{n}/32", "port": 443} for n in range(S.MAX_ALLOWS)]
    names = _dirs(fake_home, *[f"folder-{n:02d}" for n in range(S.MAX_FOLDERS + 1)])
    router.seed(network={"egress": "deny", "allow": full}, folders=[{"path": p, "access": "ro"} for p in names[:-1]])
    status, payload = router.put("network", {"add": NAMED})
    assert status == 422 and payload["detail"] == f"At most {S.MAX_ALLOWS} destinations."
    status, payload = router.put("folders", {"add": {"path": names[-1], "access": "ro"}})
    assert status == 422 and payload["detail"] == f"At most {S.MAX_FOLDERS} folders."
    _ok(router.put("network", {"add": full[3]}))                             # listed: nothing is added
    _ok(router.put("network", {"remove": full[0]}))
    _ok(router.put("network", {"add": NAMED}))
    _ok(router.put("folders", {"remove": {"path": names[0]}}))
    _ok(router.put("folders", {"add": {"path": names[-1], "access": "ro"}}))
    saved = _saved(router)
    assert saved["network"]["allow"] == [*full[1:], NAMED]
    assert sorted(f["path"] for f in saved["folders"]) == names[1:]


def test_a_destination_is_checked_when_it_is_added_as_before(router):
    router.seed(network={"egress": "deny", "allow": [A]})
    for bad in ({"cidr": "not an address", "port": 443}, {"cidr": "203.0.113.9", "port": 0},
                {"cidr": "203.0.113.9", "port": True}, {"cidr": "203.0.113.9"}):
        status, payload = router.put("network", {"add": bad})
        assert status == 422 and payload["detail"], bad
    assert router.put("network", {"set": {"egress": "sometimes"}}) == (422, {"detail": "Internet access must be deny or allow."})
    assert _saved(router)["network"] == {"egress": "deny", "allow": [A]}


def test_a_driver_without_a_rule_for_all_internet_refuses_the_setting_and_keeps_the_list(tmp_path, fake_home, monkeypatch):  # noqa: F811
    on = _On(tmp_path)
    driver = type(on.sup.driver)
    monkeypatch.setattr(driver, "capabilities_info", {**driver.capabilities_info, "egress_allow_all": False})
    on.seed(network={"egress": "deny", "allow": [A]})
    assert on.put("network", {"set": {"egress": "allow"}}) == (422, {"detail": NO_ALL_INTERNET})
    assert _saved(on)["network"] == {"egress": "deny", "allow": [A]}
    # A setting saved by hand is set back, and the destinations stay.
    on.seed(network={"egress": "allow", "allow": [A]})
    _ok(on.put("network", {"set": {"egress": "deny"}}))
    assert _saved(on)["network"] == {"egress": "deny", "allow": [A]}


def test_a_folder_that_is_gone_from_the_disk_is_removed_and_holds_no_other_edit(router, fake_home):  # noqa: F811
    kept, = _dirs(fake_home, "kept")
    gone = str(fake_home / "deleted-since")
    router.seed(folders=[{"path": gone, "access": "rw"}, {"path": kept, "access": "ro"}])
    _ok(router.put("folders", {"set": {"path": kept, "access": "rw"}}))
    assert _by_path(_saved(router)["folders"]) == _by_path([{"path": gone, "access": "rw"}, {"path": kept, "access": "rw"}])
    status, payload = router.put("folders", {"set": {"path": gone, "access": "ro"}})
    assert status == 422 and payload["detail"].startswith("Not a folder")
    _ok(router.put("folders", {"remove": {"path": gone}}))
    assert _saved(router)["folders"] == [{"path": kept, "access": "rw"}]


def test_a_destination_is_removed_by_its_host_its_port_and_its_program(router):
    every = {"host": "download.example", "port": 443}
    one = {**every, "binary": "/opt/test/client-a"}
    other = {**every, "binary": "/opt/test/client-b"}
    router.seed(network={"egress": "deny", "allow": [one, other, every, {**every, "port": 8443}]})
    _ok(router.put("network", {"remove": {"host": "Download.Example.", "port": "443"}}))
    assert _saved(router)["network"]["allow"] == [one, other, {**every, "port": 8443}]
    _ok(router.put("network", {"remove": other}))
    assert _saved(router)["network"]["allow"] == [one, {**every, "port": 8443}]
    assert router.put("network", {"remove": {"host": "download.example"}}) == (
        422, {"detail": "Each destination needs an address and a port."})


@pytest.mark.parametrize("path, body", [
    ("network", {"add": A, "remove": B}), ("network", {"add": A, "allow": [A]}), ("network", {"add": [A]}),
    ("network", {"set": "allow"}), ("network", [{"add": A}]), ("network", "add"),
    ("folders", {"add": {"path": "/x", "access": "ro"}, "folders": []}), ("folders", {"remove": "/x"}),
    ("folders", {"set": None}), ("folders", ["add"]),
    ("network", {"egress": "deny", "allow": [A, B]}), ("network", {"egress": "deny"}), ("network", {}),
    ("network", {"egress": "deny", "allow": [], "approved": []}), ("network", {"replace": {"allow": []}}),
    ("folders", {"folders": []}), ("folders", {"folders": [{"path": "/x", "access": "ro"}]}), ("folders", {}),
])
def test_a_body_that_names_no_single_change_is_refused_with_what_to_send(router, path, body):
    router.seed(network={"egress": "deny", "allow": [A]})
    before = router.layout.spec_path.read_bytes()
    status, payload = router.put(path, body)
    assert status == 422
    assert payload["detail"] == (ONE_NETWORK_CHANGE if path == "network" else ONE_FOLDER_CHANGE)
    assert router.layout.spec_path.read_bytes() == before


# -- what the edit leaves as it is saved ---------------------------------------------------------------------------

def test_rules_saved_from_chat_cards_stay_as_the_file_holds_them(router):
    router.seed(network={"egress": "deny", "allow": [A], "approved": {WIKI["name"]: WIKI}})
    for body in ({"remove": A}, {"add": NAMED}, {"set": {"egress": "allow"}}, {"set": {"egress": "deny"}}):
        assert _ok(router.put("network", body))["network"]["approved"] == {WIKI["name"]: WIKI}
    assert S.network_policy(_saved(router)) == {"egress": "deny", "allow": [NAMED], "approved": {WIKI["name"]: WIKI}}


def test_a_rule_another_writer_saved_since_the_launcher_read_the_spec_is_kept(tmp_path, fake_home):  # noqa: F811
    on = _On(tmp_path)
    on.seed(network={"egress": "deny", "allow": [A]})
    S.update_spec(on.layout, network={"egress": "deny", "allow": [A, B], "approved": {WIKI["name"]: WIKI}})
    assert "approved" not in S.network_policy(on.sup.spec)                   # the launcher holds what it read
    answer = _ok(on.put("network", {"add": NAMED}))
    assert answer["network"]["approved"] == {WIKI["name"]: WIKI}
    assert S.network_policy(_saved(on)) == {"egress": "deny", "allow": [A, B, NAMED], "approved": {WIKI["name"]: WIKI}}
    assert S.network_policy(on.sup.spec) == S.network_policy(_saved(on))     # and holds what the file holds


OLDER_FORM = """port: 47811
driver: openshell
folders:
- path: {kept}
  access: ro
network:
  egress: deny
  allow:
  - cidr: 203.0.113.1/32
    port: 443
"""


@pytest.mark.parametrize("form", ["policy", "folders and network keys"])
def test_the_file_is_written_as_a_save_of_the_same_lists_writes_it(tmp_path, fake_home, form):  # noqa: F811
    kept, named = _dirs(fake_home, "kept", "named")
    layout = _layout(tmp_path)
    layout.state_dir.mkdir(parents=True, exist_ok=True)
    if form == "policy":
        spec = S.update_spec(layout, folders=[{"path": kept, "access": "ro"}],
                             network={"egress": "deny", "allow": [A], "approved": {WIKI["name"]: WIKI}})
        spec["policy"]["filesystem_policy"]["deny"] = [str(fake_home / "kept" / "private")]
        S.save_spec(layout, spec)
    else:
        layout.spec_path.write_text(OLDER_FORM.format(kept=kept.replace("\\", "/")), encoding="utf-8")
    start = layout.spec_path.read_bytes()
    S.edit_network(layout, {"add": NAMED})
    S.edit_folders(layout, {"add": {"path": named, "access": "rw"}})
    S.edit_network(layout, {"remove": A})
    S.edit_folders(layout, {"set": {"path": kept, "access": "rw"}})
    edited, lists = layout.spec_path.read_bytes(), S.load_spec(layout)
    assert S.network_policy(lists)["allow"] == [NAMED] and {f["access"] for f in lists["folders"]} == {"rw"}
    assert sorted(S._path_key(f["path"]) for f in lists["folders"]) == sorted(S._path_key(p) for p in (kept, named))
    layout.spec_path.write_bytes(start)
    S.update_spec(layout, network=S.network_policy(lists), folders=lists["folders"])
    assert edited == layout.spec_path.read_bytes()
    text = edited.decode("utf-8")
    assert "policy:" in text and "203.0.113.4/32" in text and "203.0.113.1/32" not in text
    if form == "policy":
        assert "private" in text and WIKI["name"] in text


# -- a refusal that comes from the save ------------------------------------------------------------------------------

OWN_RULE = "spec.yaml has its own rule for 203.0.113.4:8443; edit it there."


@pytest.mark.parametrize("path, change", [
    ("network", {"add": NAMED}), ("network", {"remove": A}), ("network", {"set": {"egress": "allow"}}),
    ("folders", {"add": "named"}), ("folders", {"remove": "kept"}), ("folders", {"set": "kept"}),
])
def test_what_the_save_refuses_is_the_routes_refusal_and_nothing_is_saved(router, fake_home, monkeypatch, path, change):  # noqa: F811
    dirs = dict(zip(("kept", "named"), _dirs(fake_home, "kept", "named")))
    body = change if path == "network" else {kind: {"path": dirs[name], "access": "rw"} for kind, name in change.items()}
    router.seed(network={"egress": "deny", "allow": [A]}, folders=[{"path": dirs["kept"], "access": "ro"}])
    before, held = router.layout.spec_path.read_bytes(), S.load_spec(router.layout)
    save = router.spec_module.save_spec

    def refuse(layout, spec):
        raise router.refusal(OWN_RULE)  # the save's own check of the document, after the body was read

    monkeypatch.setattr(router.spec_module, "save_spec", refuse)
    try:
        assert router.put(path, body) == (422, {"detail": OWN_RULE})
    finally:
        monkeypatch.setattr(router.spec_module, "save_spec", save)
    assert router.layout.spec_path.read_bytes() == before
    assert not list(router.layout.spec_path.parent.glob("*.tmp"))
    if isinstance(router, _On):  # the launcher holds what the file holds
        assert (router.sup.spec["folders"], S.network_policy(router.sup.spec)) == (held["folders"], S.network_policy(held))
    _ok(router.put(path, body))  # the next edit is taken: the refusal left nothing held
    assert router.layout.spec_path.read_bytes() != before


# -- one writer at a time in a process --------------------------------------------------------------------------

def test_a_second_edit_waits_until_the_first_is_saved(fake_home, monkeypatch):  # noqa: F811
    off = _Off(monkeypatch)
    off.seed(network={"egress": "deny", "allow": [A]})
    spec_module = off.api._spec
    save, reading, release = spec_module.save_spec, threading.Event(), threading.Event()

    def slow_save(layout, spec):
        if not reading.is_set():     # the first edit has read the list and holds its change
            reading.set()
            release.wait(30)
        save(layout, spec)

    def edit(rule, answers):
        # The route's own function, as the host backend calls it for a request.
        answers.append(off.api.put_network({"add": rule})["network"]["allow"])

    monkeypatch.setattr(spec_module, "save_spec", slow_save)
    one, two = [], []
    first = threading.Thread(target=edit, args=(NAMED, one), daemon=True)
    second = threading.Thread(target=edit, args=(ELSEWHERE, two), daemon=True)
    try:
        first.start()
        assert reading.wait(30)
        second.start()
        second.join(0.5)
        waited = second.is_alive() and not two
    finally:
        release.set()
        first.join(30)
        second.join(30)
        monkeypatch.setattr(spec_module, "save_spec", save)
    try:
        assert waited and one == [[A, NAMED]] and two == [[A, NAMED, ELSEWHERE]]
        assert _saved(off)["network"]["allow"] == [A, NAMED, ELSEWHERE]
    finally:
        S.update_spec(off.layout, network={"egress": "deny", "allow": []})


# -- a body is a client's text ------------------------------------------------------------------------------------

def _within(seconds, call):
    """The answer of ``call()``, which must come within *seconds* (a slow reader would hold the route)."""
    out = []

    def run():
        try:
            out.append(("answer", call()))
        except LayoutError as exc:
            out.append(("refused", str(exc)))

    started = time.monotonic()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"no answer within {seconds} s"
    assert time.monotonic() - started < seconds
    return out[0]


_NET = {"egress": "deny", "allow": [A, {"host": "example.org", "port": 443}]}
_HOSTILE_NETWORK = [
    ({"add": {"cidr": "1" * LONG, "port": 443}}, "Not an IP address or CIDR block: 1111"),
    ({"add": {"cidr": "1." * (LONG // 2), "port": 443}}, "Not an IP address or CIDR block: 1.1."),
    ({"add": {"cidr": ":" * LONG, "port": 443}}, "Not an IP address or CIDR block: ::::"),
    ({"add": {"cidr": "203.0.113.9", "port": "9" * LONG}}, "Port must be a number from 1 to 65535, not '9999"),
    ({"add": {"cidr": "203.0.113.9", "port": [[0]] * (LONG // 4)}}, "Port must be a number from 1 to 65535, not [[0]"),
    ({"add": {"host": "a." * (LONG // 2) + "example", "port": 443}}, "Not a website hostname: a.a."),
    ({"add": {"host": "a-" * (LONG // 2) + ".example", "port": 443}}, "Not a website hostname: a-a-"),
    ({"add": {"host": "example.org", "port": 443, "binary": "/" + "b" * LONG}}, "The program's path is too long."),
    ({"add": {"host": "example.org", "port": 443, "binary": "b " * (LONG // 2)}}, "The program's path is too long."),
    ({"remove": {"host": "a." * (LONG // 2), "port": "9" * LONG}}, "Each destination needs an address and a port."),
    ({"set": {"egress": "allow" * (LONG // 5)}}, "Internet access must be deny or allow."),
    ({"add": {"cidr": "203.0.113.9", "port": 443}, **{f"k{n}": n for n in range(LONG // 8)}}, ONE_NETWORK_CHANGE),
    ({"add" * (LONG // 3): {}}, ONE_NETWORK_CHANGE),
    ({"egress": "deny", "allow": [{"cidr": "203.0.113.9", "port": 443}] * (LONG // 40)}, ONE_NETWORK_CHANGE),
]


@pytest.mark.parametrize("body, refusal", _HOSTILE_NETWORK, ids=[f"{n}" for n in range(len(_HOSTILE_NETWORK))])
def test_a_long_value_in_a_network_change_is_refused_within_five_seconds_in_a_short_sentence(body, refusal):
    kind, text = _within(5, lambda: S.changed_network(_NET, body, host_loopback="closed", rules=("host", "cidr")))
    assert kind == "refused" and text.startswith(refusal)
    assert len(text) <= 160


@pytest.mark.parametrize("entry", [
    {"host": "a." * (LONG // 2), "port": 443}, {"host": "example.org", "port": 443, "binary": "/" + "b" * LONG},
    {"cidr": "1" * LONG, "port": 443}, {"cidr": "1/" * (LONG // 2), "port": "443"}, {"cidr": ":" * LONG, "port": 1},
])
def test_removing_a_destination_named_by_a_long_value_answers_within_five_seconds_and_removes_nothing(entry):
    assert _within(5, lambda: S.changed_network(_NET, {"remove": entry})) == ("answer", _NET)


def test_a_long_path_in_a_folder_change_is_refused_within_five_seconds(tmp_path, fake_home):  # noqa: F811
    layout = _layout(tmp_path)
    kept, = _dirs(fake_home, "kept")
    folders = [{"path": kept, "access": "ro"}]
    sep = "\\" if "\\" in kept else "/"
    for path in ("x" * LONG, kept + (sep + "..") * (LONG // 3), kept + sep * LONG, (kept + sep) * (LONG // len(kept))):
        for kind in ("add", "remove", "set"):
            got = _within(5, lambda: S.changed_folders(folders, {kind: {"path": path, "access": "rw"}}, layout))
            assert got == ("refused", "The path is too long."), (kind, path[:40])
    # Under the limit the path is read as a path, and a spelling of a listed folder names that folder.
    spelled = kept + (sep + "." + sep) * 500 + sep
    assert _within(5, lambda: S.changed_folders(folders, {"remove": {"path": spelled}}, layout)) == ("answer", [])
    crowded = {"add": {"path": kept, "access": "rw"}, **{f"k{n}": n for n in range(LONG // 8)}}
    assert _within(5, lambda: S.changed_folders(folders, crowded, layout)) == ("refused", ONE_FOLDER_CHANGE)
    for body in ({"x" * LONG: {"path": kept}}, {"folders": [{"path": kept, "access": "ro"}] * (LONG // 40)}):
        assert _within(5, lambda: S.changed_folders(folders, body, layout)) == ("refused", ONE_FOLDER_CHANGE)


def test_a_port_given_as_text_is_a_number_of_at_most_five_ascii_digits():
    add = lambda port: S.changed_network(_NET, {"add": {"cidr": "203.0.113.9", "port": port}})  # noqa: E731
    assert add(" 8443 ")["allow"][-1] == {"cidr": "203.0.113.9/32", "port": 8443}
    for port in ("\u00b2", "\u0663", "443443", "9" * 5000, "4 43", ""):
        with pytest.raises(LayoutError, match="Port must be a number from 1 to 65535"):
            add(port)
