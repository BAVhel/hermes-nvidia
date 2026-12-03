"""An IP address or range is added only on a port to itself (launcher/spec.py ``_port_to_itself``). Both of the
Sandbox page's routers refuse the pair at the add: the launcher's host routes while the sandbox is on, the dashboard
router while it is off.

* An address is refused on a port that a listed website, another listed address or an endpoint of a rule saved
  under ``approved`` uses (its ``port`` or its ``ports``), and a website on a port that an address uses. The answer
  is 422 with one sentence, and nothing is saved.
* Only the destination to add is checked: a saved policy that holds such a pair loads, and every other change to
  it is saved. Removing one of the two is how the pair ends.
* The saved endpoints are a file's text: they are read in one pass, and the sentence repeats little of them.
"""
import threading

import pytest

from test_one_change_per_request import _Off, _On, _ok, _saved
from test_settings_routes import fake_home  # noqa: F401

from openshell.launcher import cards as C
from openshell.launcher import spec as S
from openshell.launcher.layout import LayoutError

SITE = {"host": "postman-echo.com", "port": 443}
EXAMPLE = {"host": "example.org", "port": 443}
ADDRESS = {"cidr": "203.0.113.7/32", "port": 443}
RANGE = {"cidr": "203.0.113.0/24", "port": 443}
ALONE = {"cidr": "203.0.113.7/32", "port": 8443}
WIKI = C.host_rule("www.wikipedia.org", (80, 443))
PROGRAMS = [{"path": "/usr/bin/curl"}]
# Rules a person wrote into spec.yaml: a website on two ports named as a list, and an address range on two.
LISTED_PORTS = {"name": "api_ports", "endpoints": [{"host": "api.example", "ports": [8080, 9443]}],
                "binaries": PROGRAMS}
INNER_RANGE = {"name": "inner_range", "endpoints": [{"ports": [7000, 7001], "allowed_ips": ["198.51.100.0/24"]}],
               "binaries": PROGRAMS}
LONG = 200_000
BOTH = ("cidr", "host")


def _sentence(port, user):
    return f"Port {port} is in use by {user}, and an IP address or range needs a port to itself."


@pytest.fixture(params=["on", "off"])
def page(request, tmp_path, fake_home, monkeypatch):  # noqa: F811
    """One of the page's two routers, with a driver that takes websites and addresses."""
    if request.param == "on":
        on = _On(tmp_path)
        driver = type(on.sup.driver)
        monkeypatch.setattr(driver, "capabilities_info", {**driver.capabilities_info, "network_rules": BOTH})
        yield on
        return
    off = _Off(monkeypatch)
    caps = {**off.api._capabilities(), "network_rules": BOTH}
    monkeypatch.setattr(off.api, "_capabilities", lambda spec=None: caps)
    try:
        yield off
    finally:
        S.update_spec(off.layout, folders=[], network={"egress": "deny", "allow": []})


def _refused(page, destination, user):
    before = page.layout.spec_path.read_bytes()
    assert page.put("network", {"add": destination}) == (422, {"detail": _sentence(destination["port"], user)})
    assert page.layout.spec_path.read_bytes() == before


def _allow(page):
    return _saved(page)["network"]["allow"]


# -- the pair at the add ------------------------------------------------------------------------------------

def test_an_address_is_refused_on_a_port_that_a_listed_website_uses(page):
    page.seed(network={"egress": "deny", "allow": [SITE]})
    _refused(page, ADDRESS, "postman-echo.com")
    _refused(page, RANGE, "postman-echo.com")
    _refused(page, {"cidr": "203.0.113.7", "port": "443"}, "postman-echo.com")
    assert _ok(page.put("network", {"add": ALONE}))["network"]["allow"] == [SITE, ALONE] == _allow(page)


def test_an_address_is_refused_on_a_port_that_another_listed_address_uses(page):
    page.seed(network={"egress": "deny", "allow": [ADDRESS]})
    _refused(page, RANGE, "203.0.113.7/32")
    _refused(page, {"cidr": "2001:db8::/32", "port": 443}, "203.0.113.7/32")
    assert _ok(page.put("network", {"add": ADDRESS}))["network"]["allow"] == [ADDRESS]  # listed: nothing is added
    assert _ok(page.put("network", {"add": {**RANGE, "port": 8443}}))["network"]["allow"] == [
        ADDRESS, {**RANGE, "port": 8443}] == _allow(page)


def test_a_website_is_refused_on_a_port_that_a_listed_address_uses(page):
    page.seed(network={"egress": "deny", "allow": [ADDRESS, {"host": "other.example", "port": 8443}]})
    _refused(page, EXAMPLE, "203.0.113.7/32")
    _refused(page, {**EXAMPLE, "binary": "/opt/test/client"}, "203.0.113.7/32")
    _ok(page.put("network", {"add": {**EXAMPLE, "port": 8443}}))            # two websites share a port
    assert _allow(page) == [ADDRESS, {"host": "other.example", "port": 8443}, {**EXAMPLE, "port": 8443}]


def test_an_address_is_refused_on_a_port_that_a_rule_saved_from_a_chat_card_uses(page):
    page.seed(network={"egress": "deny", "allow": [], "approved": {WIKI["name"]: WIKI}})
    _refused(page, ADDRESS, "www.wikipedia.org")
    _refused(page, {**RANGE, "port": 80}, "www.wikipedia.org")
    assert _ok(page.put("network", {"add": ALONE}))["network"]["allow"] == [ALONE]
    assert S.network_policy(_saved(page))["approved"] == {WIKI["name"]: WIKI}


def test_the_ports_of_a_saved_rule_are_its_port_or_its_list_of_ports(page):
    page.seed(network={"egress": "deny", "allow": [], "approved": {
        LISTED_PORTS["name"]: LISTED_PORTS, INNER_RANGE["name"]: INNER_RANGE}})
    _refused(page, {"cidr": "203.0.113.7/32", "port": 9443}, "api.example")
    _refused(page, {"cidr": "203.0.113.7/32", "port": 8080}, "api.example")
    _refused(page, {"cidr": "203.0.113.7/32", "port": 7000}, "198.51.100.0/24")
    _refused(page, {"host": "example.org", "port": 7001}, "198.51.100.0/24")
    _ok(page.put("network", {"add": {"host": "example.org", "port": 9443}}))  # a website beside a website
    _ok(page.put("network", {"add": {"cidr": "198.51.100.0/24", "port": 7001}}))  # the range the rule names
    _ok(page.put("network", {"add": {"cidr": "203.0.113.7/32", "port": 7002}}))
    assert _allow(page) == [{"host": "example.org", "port": 9443}, {"cidr": "198.51.100.0/24", "port": 7001},
                            {"cidr": "203.0.113.7/32", "port": 7002}]


# -- a pair the saved policy holds already ------------------------------------------------------------------

def test_a_saved_policy_that_holds_a_pair_loads_and_takes_every_other_change(page):
    page.seed(network={"egress": "deny", "allow": [SITE, ADDRESS], "approved": {WIKI["name"]: WIKI}})
    assert page.config()["network"]["allow"] == [SITE, ADDRESS]
    assert _ok(page.put("network", {"add": ALONE}))["network"]["allow"] == [SITE, ADDRESS, ALONE]
    _ok(page.put("network", {"add": {**EXAMPLE, "port": 8080}}))
    _ok(page.put("network", {"remove": ALONE}))
    _refused(page, EXAMPLE, "203.0.113.7/32")                               # one more on the address's port
    _ok(page.put("network", {"remove": ADDRESS}))                           # the way the pair ends
    assert _ok(page.put("network", {"add": EXAMPLE}))["network"]["allow"] == [
        SITE, {**EXAMPLE, "port": 8080}, EXAMPLE] == _allow(page)
    assert S.network_policy(_saved(page))["approved"] == {WIKI["name"]: WIKI}


# -- the saved endpoints are a file's text ------------------------------------------------------------------

def _within_five_seconds(call):
    out = []

    def work():
        try:
            out.append(("answer", call()))
        except LayoutError as exc:
            out.append(("refused", str(exc)))

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(5)
    assert out, "no answer within five seconds"
    return out[0]


def test_a_long_list_of_saved_endpoints_is_read_within_five_seconds():
    add = {"add": {"cidr": "203.0.113.7/32", "port": 8443}}
    wide = {"name": "wide", "endpoints": [{"host": f"h{n}.example", "port": 9000 + n % 1000} for n in range(LONG)],
            "binaries": PROGRAMS}
    many = {"egress": "deny", "allow": [], "approved": {"wide": wide}}
    kind, network = _within_five_seconds(lambda: S.changed_network(many, add, rules=BOTH))
    assert kind == "answer" and network["allow"] == [{"cidr": "203.0.113.7/32", "port": 8443}]
    ports = {"name": "ports", "endpoints": [{"host": "a.example", "ports": [9000] * LONG + [8443]}],
             "binaries": PROGRAMS}
    listed = {"egress": "deny", "allow": [], "approved": {"ports": ports}}
    assert _within_five_seconds(lambda: S.changed_network(listed, add, rules=BOTH)) == (
        "refused", _sentence(8443, "a.example"))
    blocks = {"name": "blocks", "endpoints": [{"port": 8443, "allowed_ips": ["198.51.100.0/24"] * LONG}],
              "binaries": PROGRAMS}
    limited = {"egress": "deny", "allow": [], "approved": {"blocks": blocks}}
    assert _within_five_seconds(lambda: S.changed_network(limited, add, rules=BOTH)) == (
        "refused", _sentence(8443, "198.51.100.0/24"))


def test_the_sentence_repeats_at_most_eighty_characters_of_a_saved_name():
    long_host = "a" * LONG + ".example"
    rule = {"name": "long", "endpoints": [{"host": long_host, "port": 8443}], "binaries": PROGRAMS}
    network = {"egress": "deny", "allow": [], "approved": {"long": rule, "odd": "not a rule", "bare": {"endpoints": [
        "not an endpoint", {"port": True}, {"ports": "8443"}]}}}
    kind, sentence = _within_five_seconds(
        lambda: S.changed_network(network, {"add": {"cidr": "203.0.113.7/32", "port": 8443}}, rules=BOTH))
    assert (kind, sentence) == ("refused", _sentence(8443, "a" * 80 + "..."))
