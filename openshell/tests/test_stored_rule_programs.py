"""A website rule in the stored policy keeps the programs its text names.

The Sandbox page writes one rule per destination, under a name made from the destination, with the programs
``spec.hermes_binaries`` gives; each driver binds such a rule to the interpreter it runs. A rule under such a
name whose text a person changed in ``spec.yaml`` is that person's: one other program makes it a destination
for that program, and any other text reaches the sandbox as written. Both driver classes start here against a
fake gateway, from a ``spec.yaml`` the page's own save wrote and a hand then edited.
"""
import asyncio
import threading
import time

import hermes_yaml
import pytest

import test_openshell_driver as LD
import test_openshell_windows as WD
from openshell.launcher import layout as L
from openshell.launcher import openshell_driver as OD
from openshell.launcher import openshell_windows as W
from openshell.launcher import pins
from openshell.launcher import spec as SP
from openshell.launcher import supervisor as S
from openshell.launcher.spec import load_spec, network_policy, save_spec, update_spec

HOST = "api.example.com"
SITE = {"host": HOST, "port": 443}
BLOCK = {"cidr": "203.0.113.0/24", "port": 8443}
NAME = OD.rule_name("site", HOST, 443)
ADDR = OD.rule_name("addr", "203.0.113.0/24", 8443)
FALSE, CURL, WGET = "/usr/bin/false", "/usr/bin/curl", "/usr/bin/wget"
ONLY_FALSE = OD.rule_name("site", HOST, 443, FALSE)


def hand_edit(layout, edit):
    """Change the stored rules as a person with an editor does: the file is read, changed and written."""
    data = hermes_yaml.safe_load(layout.spec_path.read_text(encoding="utf-8"))
    edit(data["policy"].setdefault("network_policies", {}))
    layout.spec_path.write_text(hermes_yaml.safe_dump(data, sort_keys=False, width=1 << 16), encoding="utf-8")


def stored(layout):
    return hermes_yaml.safe_load(layout.spec_path.read_text(encoding="utf-8"))["policy"]["network_policies"]


def paths(rule):
    return [b.get("path") for b in rule.get("binaries") or []]


def bare(rule):
    """A rule's endpoints without the TLS mode the Windows driver sets on its own."""
    return [{k: v for k, v in ep.items() if k != "tls"} for ep in rule.get("endpoints") or []]


def programs(rules, host):
    """Every program that some rule lets reach *host*."""
    return sorted({p for rule in rules.values() for ep in rule.get("endpoints") or [] if ep.get("host") == host
                   for p in paths(rule)})


def linux(tmp_path, monkeypatch, edit=None):
    layout = LD._layout(tmp_path)
    spec = load_spec(layout)
    spec.update(driver="openshell", folders=LD._folders(tmp_path), network={"egress": "deny", "allow": [SITE, BLOCK]})
    save_spec(layout, spec)
    if edit:
        hand_edit(layout, edit)
    pins.take(layout)
    monkeypatch.setattr(S, "_profile_secrets", lambda _layout: {"LLAMA_API_KEY": LD.SECRET, "DECOY_TOKEN": LD.DECOY})
    api, rec = LD.FakeApi(), LD.Recorder()
    driver = OD.OpenShellDriver(LD._cfg(tmp_path), api=api, run=rec.run, popen=rec.popen)
    sup = S.Supervisor(layout, LD._runtime(tmp_path), load_spec(layout), driver, outer_port=1)
    return sup, layout, lambda: api.revisions["hermes-work"][-1], str


def windows(tmp_path, monkeypatch, edit=None):
    layout, runtime, cfg, bb = WD._tree(tmp_path)
    monkeypatch.setattr(S, "_profile_secrets", lambda _layout: {"TEST_MODEL_KEY": WD.SECRET, "OTHER_TOKEN": WD.DECOY})
    fake = WD.FakeCli()
    driver = WD._driver(cfg, fake, tmp_path)
    spec = load_spec(layout)
    spec.update(busybox=str(bb), folders=[], network={"egress": "deny", "allow": [SITE, BLOCK]})
    save_spec(layout, spec)
    if edit:
        hand_edit(layout, edit)
    pins.take(layout)
    sup = S.Supervisor(layout, runtime, load_spec(layout), driver, outer_port=1)
    return sup, layout, lambda: fake.revisions["hermes-default"][-1], W.native


BOTH = pytest.mark.parametrize("make", [linux, windows], ids=["linux", "windows"])


def walk(run, learn=None):
    """What the sandbox holds at a start, after a network update with the saved list and after its first
    revision is restored; then the write that follows a restored revision, and the file after it. *learn*
    first starts once, hands over the interpreter the driver bound and reads the file again."""
    sup, layout, last, spell = run
    out = {"spell": spell}

    def rules():
        return last()["policy"].get("network_policies") or {}

    async def scenario():
        if learn:
            await sup.start()
            own = str(sup.driver._binaries[0])
            await sup.stop()
            learn(own)
            sup.set_spec(load_spec(layout))
        out["view"] = load_spec(layout)["network"]
        await sup.start()
        try:
            first = int(last()["version"])
            out["own"] = [str(b) for b in sup.driver._binaries]
            out["start"] = rules()
            await sup.apply_network(network_policy(load_spec(layout)))
            out["update"] = rules()
            sup.driver.rollback(first)
            out["restored"] = rules()
            out["live"] = sup.driver.current_network()
        finally:
            await sup.stop()

    asyncio.run(scenario())
    update_spec(layout, network=out["live"])
    out["saved"] = stored(layout)
    out["again"] = load_spec(layout)["network"]
    return out


# -- one other program, and the interpreter by name -------------------------------------------------------------

@BOTH
def test_a_rule_narrowed_to_one_program_reaches_the_sandbox_with_that_program_alone(make, tmp_path, monkeypatch):
    def edit(rules):
        rules[NAME]["binaries"] = [{"path": FALSE}]
        rules["my_rule"] = {"name": "my_rule", "endpoints": [{"host": "other.example.com", "port": 443}],
                            "binaries": [{"path": FALSE}]}

    out = walk(make(tmp_path, monkeypatch, edit))
    for moment in ("start", "update", "restored"):
        assert programs(out[moment], HOST) == [FALSE], moment  # the interpreter is not among them
        assert programs(out[moment], "other.example.com") == [FALSE], moment  # the same rule under a name of its own
        assert paths(out[moment][ADDR]) == out["own"], moment  # the untouched rule stays Hermes's
    # the page lists it as a destination for that program, and a save stores it under that destination's name
    assert out["view"]["allow"] == [{**SITE, "binary": FALSE}, BLOCK]
    assert {**SITE, "binary": FALSE} in out["live"]["allow"] and SITE not in out["live"]["allow"]
    assert NAME not in out["saved"] and paths(out["saved"][ONLY_FALSE]) == [FALSE]
    assert paths(out["saved"]["my_rule"]) == [FALSE]
    assert {**SITE, "binary": FALSE} in out["again"]["allow"] and SITE not in out["again"]["allow"]


@BOTH
def test_a_rule_that_names_the_interpreter_is_a_rule_for_that_program(make, tmp_path, monkeypatch):
    run = make(tmp_path, monkeypatch)
    named = []

    def learn(own):
        named.append(own)
        hand_edit(run[1], lambda rules: rules[NAME].update(binaries=[{"path": own}]))

    out = walk(run, learn)
    assert out["own"] == named
    for moment in ("start", "update", "restored"):
        assert programs(out[moment], HOST) == named, moment  # Hermes reaches the site, as the rule says
    # it names one program, so it is not the page's rule for whichever interpreter Hermes runs: the view lists
    # no plain destination, and the write after a restored revision leaves the file's rule with that program
    assert SITE not in out["view"]["allow"] and SITE not in out["again"]["allow"]
    assert programs(out["saved"], HOST) == named


# -- rules the page does not edit -------------------------------------------------------------------------------

def _several(rules):
    rules[NAME]["binaries"] = [{"path": CURL}, {"path": WGET}]
    return NAME


def _beside(rules):
    rules[NAME]["binaries"] = [*rules[NAME]["binaries"], {"path": CURL}]
    return NAME


def _unlisted(rules):
    rules[NAME]["binaries"] = [{"path": "C:/Program Files/Git/usr/bin/curl.exe"}]
    return NAME


def _address(rules):
    rules[ADDR]["binaries"] = [{"path": FALSE}]
    return ADDR


def _endpoint(rules):
    rules[NAME]["endpoints"] = [{"host": HOST, "port": 443, "protocol": "rest", "enforcement": "enforce",
                                 "access": "read-only"}]
    rules[NAME]["binaries"] = [{"path": FALSE}]
    return NAME


AS_WRITTEN = [("several programs", _several), ("the page's programs beside another", _beside),
              ("one program the page cannot list", _unlisted), ("an address for one program", _address),
              ("settings on the endpoint and one program", _endpoint)]


@BOTH
@pytest.mark.parametrize("case, edit", AS_WRITTEN, ids=[case[0] for case in AS_WRITTEN])
def test_a_rule_the_page_does_not_edit_reaches_the_sandbox_as_written(make, case, edit, tmp_path, monkeypatch):
    seen = {}

    def edited(rules):
        seen["name"] = edit(rules)
        seen["rule"] = dict(rules[seen["name"]])

    out = walk(make(tmp_path, monkeypatch, edited))
    name, written = seen["name"], seen["rule"]
    want = [out["spell"](p) for p in paths(written)]
    for moment in ("start", "update", "restored"):
        rule = out[moment][name]
        assert paths(rule) == want and bare(rule) == written["endpoints"], moment
        if name == NAME:
            assert programs(out[moment], HOST) == sorted(want), moment  # no other rule opens the site
    # no reader makes a destination of it: not the saved view, not the reader of the running policy
    for view in (out["view"], out["live"], out["again"]):
        assert [e for e in view["allow"] if e.get("host") == HOST] == ([] if name == NAME else [SITE])
        assert [e for e in view["allow"] if e.get("cidr")] == ([BLOCK] if name == NAME else [])
        assert name in view["approved"]
    assert out["view"]["approved"][name] == written
    assert out["saved"][name] == written  # in the file as written, whatever spelling the driver sent


# -- what the page wrote stays the page's own -------------------------------------------------------------------

PAGE_FORMS = [
    ("windows, the default store", ["C:/Users/me/AppData/Local/hermes/tools/python-*/python.exe"]),
    ("windows, a runtime folder of its own", ["D:/hermes runtime/python-*/python.exe"]),
    ("windows, no local app data folder", ["hermes/tools/python-*/python.exe"]),
    ("linux, the default store", ["/home/me/.hermes/tools/python-*/bin/python3*"]),
    ("linux, a runtime folder of its own", ["/srv/hermes-runtime/python-*/bin/python3*"]),
    ("the programs of a build that names its own", ["/opt/hermes/bin/python3"]),
    ("no programs", []),
    ("as this computer saves it", None),
]


@BOTH
@pytest.mark.parametrize("row, text", PAGE_FORMS, ids=[row[0] for row in PAGE_FORMS])
def test_a_rule_as_the_page_wrote_it_is_bound_to_the_interpreter_the_driver_runs(make, row, text, tmp_path,
                                                                                 monkeypatch):
    if row.startswith("the programs of a build"):
        monkeypatch.setattr(OD, "DEFAULT_BINARIES", tuple(text))
    before = {}

    def edit(rules):
        if text is not None:
            rules[NAME]["binaries"] = [{"path": p} for p in text]
        before.update(rules)

    out = walk(make(tmp_path, monkeypatch, edit))
    for moment in ("start", "update", "restored"):
        assert paths(out[moment][NAME]) == out["own"] and paths(out[moment][ADDR]) == out["own"], moment
        assert set(out[moment]) == {NAME, ADDR}, moment
    for view in (out["view"], out["live"], out["again"]):
        assert sorted(view["allow"], key=str) == sorted([SITE, BLOCK], key=str) and not view.get("approved")
    assert out["saved"] == before  # the write after a restored revision leaves the file's rules as they were


# -- the reader of the running policy -----------------------------------------------------------------------------

PYTHON = "/opt/python/bin/python3.13"


def test_the_reader_of_the_running_policy_makes_destinations_of_the_rules_the_launcher_built_only():
    built = OD.network_rules({"allow": [SITE, {"host": "pypi.org", "port": 443, "binary": CURL}, BLOCK]}, (PYTHON,))
    back = OD.network_from_policy({"network_policies": built}, (PYTHON,))
    assert sorted(back["allow"], key=str) == sorted(
        [SITE, {"host": "pypi.org", "port": 443, "binary": CURL}, BLOCK], key=str) and "approved" not in back
    # a destination for the interpreter by name stays one: it is not the rule for whichever interpreter runs
    built = OD.network_rules({"allow": [{**SITE, "binary": PYTHON}]}, (PYTHON,))
    assert OD.network_from_policy({"network_policies": built}, (PYTHON,))["allow"] == [{**SITE, "binary": PYTHON}]
    endpoint, block = [dict(SITE)], [{"port": 8443, "allowed_ips": ["203.0.113.0/24"]}]
    kept = {
        "several programs": (NAME, endpoint, [{"path": CURL}, {"path": WGET}]),
        "another program under the name without one": (NAME, endpoint, [{"path": FALSE}]),
        "the interpreter beside another": (NAME, endpoint, [{"path": PYTHON}, {"path": CURL}]),
        "settings on the endpoint": (NAME, [{**SITE, "protocol": "rest", "access": "read-only"}], [{"path": PYTHON}]),
        "a setting on the program": (NAME, endpoint, [{"path": PYTHON, "note": "mine"}]),
        "two endpoints": (NAME, [dict(SITE), {"host": "b.example.com", "port": 443}], [{"path": PYTHON}]),
        "the short form of the name": (OD.folded_rule_name("site", HOST, 443), endpoint, [{"path": PYTHON}]),
        "an address for one program": (ADDR, block, [{"path": FALSE}]),
    }
    for case, (name, endpoints, binaries) in kept.items():
        rule = {"name": name, "endpoints": endpoints, "binaries": binaries}
        assert OD.network_from_policy({"network_policies": {name: rule}}, (PYTHON,)) == {
            "egress": "deny", "allow": [], "approved": {name: rule}}, case


# -- other names a stored file can hold -----------------------------------------------------------------------------

@BOTH
def test_a_stored_rule_under_the_launchers_own_prefix_opens_nothing_and_a_saved_grant_keeps_its_programs(
        make, tmp_path, monkeypatch):
    def edit(rules):
        rules["hermes_builtin_mine"] = {"name": "hermes_builtin_mine", "binaries": [{"path": "**"}],
                                        "endpoints": [{"host": "builtin.example.com", "port": 443}]}
        rules["allowed_host_grant_example_com"] = {"name": "allowed_host_grant_example_com",
                                                   "endpoints": [{"host": "grant.example.com", "port": 443}],
                                                   "binaries": [{"path": FALSE}]}

    out = walk(make(tmp_path, monkeypatch, edit))
    for moment in ("start", "update", "restored"):
        assert programs(out[moment], "builtin.example.com") == [], moment
        assert programs(out[moment], "grant.example.com") == [FALSE], moment


# -- a destination and a rule written by hand under one name ----------------------------------------------------------

def test_a_destination_is_not_saved_over_a_rule_written_by_hand(tmp_path):
    layout = LD._layout(tmp_path)
    spec = load_spec(layout)
    spec["network"] = {"egress": "deny", "allow": [SITE]}
    save_spec(layout, spec)
    hand_edit(layout, _several)
    text = layout.spec_path.read_text(encoding="utf-8")
    spec = load_spec(layout)
    assert spec["network"]["allow"] == [] and set(spec["network"]["approved"]) == {NAME}
    with pytest.raises(L.LayoutError, match=r"spec\.yaml has its own rule for api\.example\.com:443"):
        update_spec(layout, network={**spec["network"], "allow": [SITE]})
    assert layout.spec_path.read_text(encoding="utf-8") == text
    # a write that lists the destination and not the rule leaves the file's rule too: the reader of the running
    # policy gives such a list for a rule that names exactly the programs the driver runs
    answered = update_spec(layout, network={"egress": "deny", "allow": [SITE]})
    assert paths(stored(layout)[NAME]) == [CURL, WGET] and answered["network"]["allow"] == []
    # another destination is saved beside it, and the rule stays as written
    update_spec(layout, network={**spec["network"], "allow": [{"host": "pypi.org", "port": 443}]})
    assert paths(stored(layout)[NAME]) == [CURL, WGET]


# -- cost: a rule's programs are a file's text ------------------------------------------------------------------------

LONG = 200_000


def _within(seconds, work):
    box = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as exc:  # noqa: BLE001 - handed to the test's own thread
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    started = time.monotonic()
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"no answer within {seconds} s"
    if "error" in box:
        raise box["error"]
    return box["value"], time.monotonic() - started


def _read(doc):
    """Every reader a stored rule passes: the view, the rules a driver sends (both spellings), the reader of
    the running policy, and the document the next save writes."""
    _folders, view = SP.view_from_policy(doc)
    network = network_policy({"network": view})
    sent = OD.network_rules(network, (PYTHON,))
    W.passthrough(W.native_rules(sent), [])
    live = OD.network_from_policy({"network_policies": sent}, (PYTHON,))
    saved = SP.policy_document({"network": network, "policy": doc})["network_policies"]
    return network, sent, live, saved


def _doc(binaries):
    return {"version": 1, "network_policies": {NAME: {"name": NAME, "endpoints": [dict(SITE)], "binaries": binaries}}}


LONG_PATH = "/" + "a" * LONG
LONG_FORM = "/" + "a/" * (LONG // 2) + "python-*/bin/python3*"


@pytest.mark.parametrize("lifted", [False, True], ids=["limits as shipped", "limits lifted"])
def test_long_programs_and_long_lists_of_them_are_read_in_bounded_time(lifted, monkeypatch, tmp_path):
    if lifted:
        monkeypatch.setattr(OD, "MAX_PROGRAM", 10 ** 9, raising=False)
        monkeypatch.setattr(OD, "MAX_RULE_PROGRAMS", 10 ** 9, raising=False)
    many = [{"path": f"/usr/bin/tool{i}"} for i in range(LONG)]
    for case, binaries in (("a long path", [{"path": LONG_PATH}]), ("a long path of the page's form",
                           [{"path": LONG_FORM}]), ("a long list", many)):
        doc = _doc(binaries)
        (network, sent, live, saved), took = _within(5.0, lambda: _read(doc))
        print(f"{case}, lifted={lifted}: {took:.2f} s")
        assert saved[NAME if not (lifted and case == "a long path") else OD.rule_name("site", HOST, 443, LONG_PATH)][
            "binaries"] == binaries, case  # the file keeps every program it named
        if lifted and case == "a long path":
            assert network["allow"] == [{**SITE, "binary": LONG_PATH}] and programs(sent, HOST) == [LONG_PATH]
        elif lifted and case == "a long path of the page's form":
            assert network["allow"] == [SITE] and programs(sent, HOST) == [PYTHON]
        elif lifted:
            assert network["allow"] == [] and paths(sent[NAME]) == [b["path"] for b in many]
        elif case == "a long list":  # the first programs of the list, never another
            assert network["allow"] == [] and paths(sent[NAME]) == [b["path"] for b in many[:OD.MAX_RULE_PROGRAMS]]
        else:  # a path past the limit is no program the launcher sends: the rule opens nothing
            assert network["allow"] == [] and programs(sent, HOST) == [] and NAME in network["approved"]
        assert SITE not in live["allow"] or programs(sent, HOST) == [PYTHON], case
    # the same through the file: a start reads it, and a save writes it back
    layout = LD._layout(tmp_path)
    layout.state_dir.mkdir(parents=True, exist_ok=True)
    layout.spec_path.write_text(hermes_yaml.safe_dump({"driver": "openshell", "egress": "deny",
                                                       "policy": _doc([{"path": LONG_PATH}])}, sort_keys=False,
                                                      width=1 << 16), encoding="utf-8")

    def through_the_file():
        spec = load_spec(layout)
        save_spec(layout, spec)
        return OD.network_rules(network_policy(load_spec(layout)), (PYTHON,))

    sent, took = _within(5.0, through_the_file)
    print(f"through the file, lifted={lifted}: {took:.2f} s")
    assert programs(sent, HOST) == ([LONG_PATH] if lifted else [])
    assert LONG_PATH in layout.spec_path.read_text(encoding="utf-8")
