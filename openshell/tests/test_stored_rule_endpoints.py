"""A stored website rule keeps the settings a person wrote on its endpoint, and a file is saved as it loads.

The page's own rule for a destination holds the address alone and the programs ``spec.hermes_binaries`` gives.
A person can tighten its endpoint in ``spec.yaml`` and leave the programs: the sandbox gets the endpoint as
written, open for the interpreter the driver runs, and the file keeps the pattern and the settings through
every write. A rule that is kept as written stays in the file as written as well, whatever form the launcher
sent it in. Where the file holds a rule of a person's own under the name another rule of the file is saved
under, the person's rule stands alone. Both driver classes start here against a fake gateway.
"""
import copy
import itertools

import pytest

import test_openshell_driver as LD
import test_stored_rule_programs as RP
from openshell.launcher import layout as L
from openshell.launcher import openshell_driver as OD
from openshell.launcher import spec as SP
from openshell.launcher.spec import load_spec, save_spec, update_spec

HOST, SITE, BLOCK, NAME, ADDR = RP.HOST, RP.SITE, RP.BLOCK, RP.NAME, RP.ADDR
FALSE, CURL, WGET, ONLY_FALSE, PYTHON = RP.FALSE, RP.CURL, RP.WGET, RP.ONLY_FALSE, RP.PYTHON
SHORT = OD.folded_rule_name("site", HOST, 443)
TIGHT = {"host": HOST, "port": 443, "protocol": "rest", "enforcement": "enforce", "access": "read-only"}
LINUX_FORM = "/home/me/.hermes/tools/python-*/bin/python3*"
WINDOWS_FORM = "C:/Users/me/AppData/Local/hermes/tools/python-*/python.exe"
MOMENTS = ("start", "update", "restored")


def rows(view, host=HOST):
    """The destinations the page lists for *host* in a view of the network."""
    return [entry for entry in view["allow"] if entry.get("host") == host]


def walked(make, tmp_path, monkeypatch, edit):
    """``RP.walk`` for a file a hand changed with *edit* (it answers the name of the rule the test is about):
    the walk's answer, that name, and the file's rules as the hand left them."""
    seen = {}

    def edited(rules):
        seen["name"] = edit(rules)
        seen["before"] = copy.deepcopy(rules)

    out = RP.walk(make(tmp_path, monkeypatch, edited))
    return out, seen["name"], seen["before"]


# -- a tightened endpoint with the page's own programs -----------------------------------------------------------

PAGE_PROGRAMS = [("as this computer saves it", None), ("the linux pattern", [LINUX_FORM]),
                 ("both patterns", [WINDOWS_FORM, LINUX_FORM]), ("no programs", [])]


@RP.BOTH
@pytest.mark.parametrize("name", [NAME, SHORT], ids=["full name", "short name"])
@pytest.mark.parametrize("row, text", PAGE_PROGRAMS, ids=[row[0] for row in PAGE_PROGRAMS])
def test_a_tightened_endpoint_with_the_pages_programs_is_open_for_the_interpreter(make, name, row, text, tmp_path,
                                                                                  monkeypatch):
    def edit(rules):
        rule = rules.pop(NAME)
        rule.update(name=name, endpoints=[dict(TIGHT)])
        if text is not None:
            rule["binaries"] = [{"path": p} for p in text]
        rules[name] = rule
        return name

    out, _name, before = walked(make, tmp_path, monkeypatch, edit)
    for moment in MOMENTS:
        rule = out[moment][name]
        assert RP.paths(rule) == out["own"], moment      # the interpreter the driver runs, not the file's pattern
        assert rule["endpoints"] == [TIGHT], moment      # the endpoint as written
        assert RP.programs(out[moment], HOST) == out["own"], moment  # and no other rule opens the site
        assert RP.paths(out[moment][ADDR]) == out["own"], moment
    for view in (out["view"], out["live"], out["again"]):
        assert rows(view) == [] and name in view["approved"]  # a rule the page does not list
    assert out["view"]["approved"][name] == before[name] == out["again"]["approved"][name]
    assert out["saved"] == before  # the file keeps the pattern and the settings, never the path that was bound


@RP.BOTH
def test_a_tightened_address_rule_with_the_pages_programs_is_open_for_the_interpreter(make, tmp_path, monkeypatch):
    block = {"port": 8443, "allowed_ips": ["203.0.113.0/24"], "enforcement": "enforce"}

    def edit(rules):
        rules[ADDR]["endpoints"] = [dict(block)]
        return ADDR

    out, _name, before = walked(make, tmp_path, monkeypatch, edit)
    for moment in MOMENTS:
        assert RP.paths(out[moment][ADDR]) == out["own"] and out[moment][ADDR]["endpoints"] == [block], moment
    for view in (out["view"], out["live"], out["again"]):
        assert [entry for entry in view["allow"] if entry.get("cidr")] == [] and ADDR in view["approved"]
    assert out["saved"] == before


def test_only_the_pages_own_rule_gets_the_interpreter():
    other = {"host": "other.example.com", "port": 443, "access": "read-only"}
    full = {"host": HOST, "port": 443, "access": "full"}
    many = [LINUX_FORM.replace("me", f"user{i}") for i in range(OD.MAX_RULE_PROGRAMS + 1)]
    table = {
        "both patterns": (NAME, [TIGHT], [WINDOWS_FORM, LINUX_FORM], [PYTHON]),
        "two endpoints of the one address": (NAME, [TIGHT, full], [LINUX_FORM], [PYTHON]),
        "no programs under the short name": (SHORT, [TIGHT], [], [PYTHON]),
        "the pattern beside another program": (NAME, [TIGHT], [LINUX_FORM, CURL], [LINUX_FORM, CURL]),
        "an endpoint of another address": (NAME, [TIGHT, other], [LINUX_FORM], [LINUX_FORM]),
        "a name the page makes for no address of the rule": ("hermes_site_hand_written_443", [TIGHT], [], []),
        "a name of a person's own": ("my_rule", [TIGHT], [LINUX_FORM], [LINUX_FORM]),
        "the name for one program": (ONLY_FALSE, [TIGHT], [LINUX_FORM], [LINUX_FORM]),
        "more patterns than the launcher reads": (NAME, [TIGHT], many, many[:OD.MAX_RULE_PROGRAMS]),
    }
    for case, (name, endpoints, programs, want) in table.items():
        rule = {"name": name, "endpoints": endpoints, "binaries": [{"path": p} for p in programs]}
        doc = {"version": 1, "network_policies": {name: rule}}
        written = copy.deepcopy(rule)
        _folders, network = SP.view_from_policy(doc)
        sent = OD.network_rules(network, (PYTHON,))
        assert network["allow"] == [] and list(sent) == [name], case
        assert RP.paths(sent[name]) == want and sent[name]["endpoints"] == endpoints, case
        assert rule == written, case  # the view's own copy of the rule is not changed by the binding
    noted = {"name": NAME, "endpoints": [TIGHT], "binaries": [{"path": LINUX_FORM, "note": "mine"}]}
    _folders, network = SP.view_from_policy({"version": 1, "network_policies": {NAME: copy.deepcopy(noted)}})
    assert OD.network_rules(network, (PYTHON,)) == {NAME: noted}  # a program entry with more than a path


# -- a kept rule stays in the file as written ----------------------------------------------------------------------

def _spelled(rules):
    rules[NAME]["binaries"] = [{"path": "C:/Program Files/Git/usr/bin/curl.exe"}, {"path": WGET}]
    return NAME


def _many(rules):
    rules[NAME]["binaries"] = [{"path": f"/usr/bin/tool{i}"} for i in range(OD.MAX_RULE_PROGRAMS + 1)]
    return NAME


def _tight_for_one(rules):
    rules[NAME].update(endpoints=[dict(TIGHT)], binaries=[{"path": FALSE}])
    return NAME


def _short_for_two(rules):
    rules[SHORT] = {**rules.pop(NAME), "name": SHORT, "binaries": [{"path": CURL}, {"path": WGET}]}
    return SHORT


def _own_name_many(rules):
    rules["my_rule"] = {"name": "my_rule", "endpoints": [{"host": "other.example.com", "port": 443}],
                        "binaries": [{"path": f"/usr/bin/tool{i}"} for i in range(OD.MAX_RULE_PROGRAMS + 1)]}
    return "my_rule"


KEPT = [("a drive path with forward slashes", _spelled), ("more programs than the launcher reads", _many),
        ("endpoint settings and one program", _tight_for_one), ("two programs under the short name", _short_for_two),
        ("more programs than the launcher reads, under a name of a person's own", _own_name_many)]


@RP.BOTH
@pytest.mark.parametrize("case, edit", KEPT, ids=[case[0] for case in KEPT])
def test_a_rule_kept_as_written_is_in_the_file_as_written_after_the_write_that_follows_a_restored_revision(
        make, case, edit, tmp_path, monkeypatch):
    out, name, before = walked(make, tmp_path, monkeypatch, edit)
    named = {out["spell"](p) for p in RP.paths(before[name])}
    for moment in MOMENTS:
        assert set(RP.paths(out[moment][name])) <= named, moment  # the programs the file names, or fewer
    assert out["saved"] == before
    assert out["again"]["approved"][name] == before[name]


# -- two rules of one file for one destination's name --------------------------------------------------------------

def _short_page_rule(rules):
    """The page's rule under the short form of its name, beside a rule of a person's own under the full name."""
    rules[SHORT] = {**rules.pop(NAME), "name": SHORT}
    rules[NAME] = {"name": NAME, "endpoints": [dict(SITE)], "binaries": [{"path": CURL}, {"path": WGET}]}
    return NAME


def _narrowed_rule(rules):
    """A rule narrowed to one program, beside a rule of a person's own under the name for that program."""
    rules[NAME]["binaries"] = [{"path": FALSE}]
    rules[ONLY_FALSE] = {"name": ONLY_FALSE, "endpoints": [dict(TIGHT)], "binaries": [{"path": FALSE}]}
    return ONLY_FALSE


def _kept_first(rules):
    """The same two rules as ``_short_page_rule``, the person's rule first in the file."""
    page = rules.pop(NAME)
    block = rules.pop(ADDR)
    rules[NAME] = {"name": NAME, "endpoints": [dict(SITE)], "binaries": [{"path": CURL}, {"path": WGET}]}
    rules[SHORT] = {**page, "name": SHORT}
    rules[ADDR] = block
    return NAME


TWO_RULES = [("the page's rule under the short name", _short_page_rule, SITE),
             ("a rule narrowed to one program", _narrowed_rule, {**SITE, "binary": FALSE}),
             ("the person's rule first in the file", _kept_first, SITE)]


@RP.BOTH
@pytest.mark.parametrize("case, edit, _added", TWO_RULES, ids=[case[0] for case in TWO_RULES])
def test_the_kept_rule_of_two_for_one_destinations_name_reaches_the_sandbox_alone(make, case, edit, _added, tmp_path,
                                                                                 monkeypatch):
    out, name, before = walked(make, tmp_path, monkeypatch, edit)
    for moment in MOMENTS:
        assert RP.programs(out[moment], HOST) == sorted(RP.paths(before[name])), moment  # never the interpreter
        assert RP.bare(out[moment][name]) == before[name]["endpoints"], moment
        assert [n for n, rule in out[moment].items() if RP.programs({n: rule}, HOST)] == [name], moment
    for view in (out["view"], out["live"], out["again"]):
        assert rows(view) == [] and name in view["approved"]  # the other rule's destination is not listed
    assert out["saved"] == {name: before[name], ADDR: before[ADDR]}  # the kept rule stands, as written


@pytest.mark.parametrize("case, edit, added", TWO_RULES, ids=[case[0] for case in TWO_RULES])
def test_a_file_with_two_rules_for_one_destinations_name_is_saved_as_it_loads(case, edit, added, tmp_path):
    layout = LD._layout(tmp_path)
    spec = load_spec(layout)
    spec["network"] = {"egress": "deny", "allow": [SITE, BLOCK]}
    save_spec(layout, spec)
    seen = {}
    RP.hand_edit(layout, lambda rules: seen.update(name=edit(rules)))
    name, written = seen["name"], RP.stored(layout)[seen["name"]]
    spec = load_spec(layout)
    assert rows(spec["network"]) == [] and spec["network"]["allow"] == [BLOCK]
    save_spec(layout, spec)  # the save of a switch-on: nothing was added, and nothing is refused
    assert RP.stored(layout)[name] == written and set(RP.stored(layout)) == {name, ADDR}
    text = layout.spec_path.read_text(encoding="utf-8")
    save_spec(layout, load_spec(layout))
    assert layout.spec_path.read_text(encoding="utf-8") == text
    # a destination that is added under the kept rule's name is refused, and the file stays
    with pytest.raises(L.LayoutError, match=r"spec\.yaml has its own rule for api\.example\.com:443; edit it there\."):
        update_spec(layout, network={**load_spec(layout)["network"], "allow": [BLOCK, added]})
    assert layout.spec_path.read_text(encoding="utf-8") == text


# -- cost: a rule's endpoints are a file's text ----------------------------------------------------------------------

@pytest.mark.parametrize("lifted", [False, True], ids=["limits as shipped", "limits lifted"])
def test_many_endpoints_and_a_long_address_are_read_in_bounded_time(lifted, monkeypatch):
    if lifted:
        monkeypatch.setattr(SP, "MAX_HOST", 10 ** 9)
    # every host folds to the short name, so each of the endpoints is one the page's name stands for
    joins = itertools.islice(itertools.product(".-_", repeat=12), RP.LONG)
    hosts = ["api" + "".join(join) + "example.com" for join in joins]
    many = {"name": SHORT, "binaries": [{"path": LINUX_FORM}],
            "endpoints": [{"host": host, "port": 443, "access": "read-only"} for host in hosts]}
    alike = {"name": NAME, "binaries": [{"path": LINUX_FORM}], "endpoints": [dict(TIGHT) for _ in range(RP.LONG)]}
    long_host = "a" * RP.LONG
    long_name = OD.rule_name("site", long_host, 443)
    long = {"name": long_name, "binaries": [{"path": LINUX_FORM}],
            "endpoints": [{"host": long_host, "port": 443, "access": "read-only"}]}
    assert len(set(hosts)) == RP.LONG and {OD.folded_rule_name("site", host, 443) for host in hosts[::997]} == {SHORT}
    for case, rule, bound in (("many addresses under the short name", many, True),
                              ("one address many times", alike, True), ("a long host", long, lifted)):
        doc = {"version": 1, "network_policies": {rule["name"]: rule}}
        (network, sent, _live, saved), took = RP._within(5.0, lambda: RP._read(doc))
        print(f"{case}, lifted={lifted}: {took:.2f} s")
        assert network["allow"] == [] and saved == {rule["name"]: rule}, case
        assert RP.paths(sent[rule["name"]]) == ([PYTHON] if bound else [LINUX_FORM]), case
        assert sent[rule["name"]]["endpoints"] == rule["endpoints"], case
