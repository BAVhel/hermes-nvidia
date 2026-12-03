"""A destination to add that OpenShell refuses while the sandbox runs is not kept (launcher/host_routes.py
``_put_network``). The launcher's real route, the real supervisor and each system's real driver run; the fake
gateway of that driver's own tests answers the policy update.

* OpenShell refuses the policy, at the request or when the sandbox loads the revision: the destination is taken out
  of the saved policy again, the answer is 422 with one sentence, and what the page reads is as it was before the
  request. What another client saved between the save and the way back stays.
* A destination that was listed already stays listed, and a refused removal stays removed.
* A policy that could not be sent and a revision the sandbox has not confirmed in time are no refusals: the
  destination stays saved.
* Both drivers say a refusal with one type. OpenShell's answer is another program's text: it is read in step with
  its length.
"""
import asyncio
import copy
import json
import threading
import types

import pytest

import test_openshell_driver as TD
import test_openshell_windows as TW

from openshell.launcher import driver as D
from openshell.launcher import openshell_driver as OD
from openshell.launcher import openshell_windows as W
from openshell.launcher import spec as S
from openshell.launcher import supervisor as SUP
from openshell.launcher.host_routes import HostRoutes

SITE = {"host": "postman-echo.com", "port": 443}
OTHER = {"host": "other.example", "port": 443}
ADDRESS = {"cidr": "203.0.113.7/32", "port": 8443}
NETWORK = {"egress": "deny", "allow": [SITE]}
LONG = 200_000
# OpenShell's words for an address on a port that another rule uses: its gateway's answer to the policy update.
WORDS = ("network endpoint ambiguity validation failed:\nnetwork policies 'hermes_addr_203_0_113_7_32_8443_0f0f0f0f0f' "
         "endpoint[0] (<any-host>:8443) and 'hermes_builtin_model_8443' endpoint[0] (host.openshell.internal:8443) "
         'overlap on port(s) 8443 with conflicting metadata: allowed_ips=["203.0.113.7/32"] vs []')
# The same refusal as the CLI prints it: the status first, then the message in quotes.
PRINTED = f"Error:   x status: FailedPrecondition, message: {json.dumps(WORDS)}"
# The end of a longer answer, where the CLI's frame breaks the lines and the status and the title are cut off.
FRAMED = ("'hermes_addr_203_0_113_9_32_443_596dafd89d' endpoint[0] (<any-host>:443) \u2502\n  \u2502 and "
          "'hermes_addr_203_0_113_7_32_443_fe0c306537' endpoint[0] (<any- \u2502\n  \u2502 host>:443) overlap on "
          "port(s) 443 with conflicting\n  \u2502 metadata: \u2502 allowed_ips=[\\\"203.0.113.9/32\\\"] vs "
          "[\\\"203.0.113.7/32\\\"]\"")
NO_GATEWAY = "Error:   x transport error\n  the gateway did not answer: connection refused (os error 10061)"
NOT_ADDED_PORT = "Not added: an IP address or range needs a port that nothing else in the sandbox uses."
NOT_ADDED = "Not added: OpenShell refused the sandbox's policy with this destination."
SAVED_ONLY = "Saved; not applied to the running sandbox: "


class _Cli(TW.FakeCli):
    """The CLI of the Windows driver's tests. ``policy set`` first runs ``meanwhile`` (what another client does
    while the update is on its way), then answers with ``answer`` (exit code, stdout, stderr) when one is set."""

    answer = meanwhile = None

    def __call__(self, argv, env=None, **kw):
        if list(argv[1:3]) != ["policy", "set"]:
            return super().__call__(argv, env=env, **kw)
        if self.meanwhile:
            self.meanwhile()
        if self.answer is None:
            return super().__call__(argv, env=env, **kw)
        self.calls.append((list(argv), dict(env or {})))
        return TW.Done(*self.answer)


class _Windows:
    """The Windows driver, which asks the gateway through the ``openshell`` CLI."""

    said = {"request": "openshell policy set failed (1): ", "load": "the sandbox rejected policy revision"}

    def __init__(self, tmp_path, monkeypatch, network):
        monkeypatch.setattr(SUP, "_profile_secrets", lambda _layout: {"TEST_MODEL_KEY": TW.SECRET,
                                                                     "OTHER_TOKEN": TW.DECOY})
        self.layout, runtime, cfg, bb = TW._tree(tmp_path)
        self.cli = _Cli()
        self.driver = TW._driver(cfg, self.cli, tmp_path)
        self.sup = TW._supervisor(self.layout, runtime, self.driver, bb, network=network)
        self.routes = HostRoutes(self.sup, lambda: None)

    def refuse(self, how, words=WORDS):
        if how == "request":
            self.cli.answer = (1, "", f"Error:   x status: FailedPrecondition, message: {json.dumps(words)}")
        else:
            self.cli.load = "fail"

    def unreachable(self):
        self.cli.answer = (1, "", NO_GATEWAY)

    def accept(self):
        self.cli.answer, self.cli.load = None, 0

    def meanwhile(self, edit):
        self.cli.meanwhile = edit


class _GatewaySays(Exception):
    """What the gRPC client raises for an answer that is an error: a status code and the gateway's words."""

    def __init__(self, status, details):
        super().__init__(f'<RpcError of RPC that terminated with: status = StatusCode.{status} details = "{details}">')
        self._status, self._details = status, details

    def code(self):
        return types.SimpleNamespace(name=self._status)

    def details(self):
        return self._details


class _Linux:
    """The Linux driver, which asks the gateway over gRPC."""

    said = {"request": "FAILED_PRECONDITION", "load": "the sandbox rejected policy revision"}

    def __init__(self, tmp_path, monkeypatch, network):
        self.sup, self.api, _rec, self.layout = TD._supervisor(tmp_path, monkeypatch, network=network)
        self.driver = self.sup.driver
        self.routes = HostRoutes(self.sup, lambda: None)
        self._update, self._answer, self._meanwhile = self.api.update_policy, None, None
        self.api.update_policy = self._update_policy

    def _update_policy(self, name, policy, annotations):
        if self._meanwhile:
            self._meanwhile()
        return (self._answer or self._update)(name, policy, annotations)

    def refuse(self, how, words=WORDS):
        def refused(name, policy, annotations):
            raise _GatewaySays("FAILED_PRECONDITION", words)

        def fails_to_load(name, policy, annotations):
            result = self._update(name, policy, annotations)
            self.api.revisions[name][-1].update(status="failed", load_error="invalid endpoint")
            return result

        self._answer = refused if how == "request" else fails_to_load

    def unreachable(self):
        def gone(name, policy, annotations):
            raise _GatewaySays("UNAVAILABLE", "failed to connect to all addresses")

        self._answer = gone

    def accept(self):
        self._answer = None

    def meanwhile(self, edit):
        self._meanwhile = edit


@pytest.fixture(params=[_Windows, _Linux], ids=["windows", "linux"])
def sandbox(request, tmp_path, monkeypatch):
    """``sandbox(network)``: a sandbox of one driver with *network* saved; ``_while_running`` starts it."""
    return lambda network=NETWORK: request.param(tmp_path, monkeypatch, copy.deepcopy(network))


def _while_running(box, scenario):
    async def run():
        await box.sup.start()
        try:
            return await scenario()
        finally:
            await box.sup.stop()

    return asyncio.run(run())


async def _put(box, body):
    handler = box.routes.match("PUT", "/api/plugins/openshell/network")
    status, payload, _ = await handler(TD._req(), json.dumps(body).encode())
    return status, payload


async def _page(box):
    """What the page reads: the list and the restart flag of ``GET config``, and the launcher's status."""
    _, config, _ = await box.routes.match("GET", "/api/plugins/openshell/config")(TD._req(), b"")
    status = box.sup.status()
    return {"allow": config["network"]["allow"], "restart": (config["restart_required"], status["restart_required"]),
            "pending": status["pending"], "applied": status["applied"]["network"],
            "saved": status["saved"]["network"]}


def _within_five_seconds(call):
    """The answer of *call*, which has five seconds for it; what it raises is the answer too."""
    out = []

    def work():
        try:
            out.append(call())
        except Exception as exc:
            out.append(exc)

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(5)
    assert out, "no answer within five seconds"
    return out[0]


# -- the refused destination --------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["request", "load"])
def test_a_destination_openshell_refuses_is_taken_back_and_the_page_reads_what_it_read_before(sandbox, how):
    box = sandbox()

    async def scenario():
        before, saved = await _page(box), S.load_spec(box.layout)
        assert before["allow"] == [SITE] and before["restart"] == (False, False)
        box.refuse(how)
        status, payload = await _put(box, {"add": ADDRESS})
        assert (status, payload) == (422, {"detail": NOT_ADDED_PORT if how == "request" else NOT_ADDED})
        assert await _page(box) == before                                    # the list, the flag, saved and applied
        assert S.load_spec(box.layout) == saved                              # the file holds what it held
        assert S.network_policy(box.sup.spec) == S.network_policy(saved)     # and so does the launcher
        box.accept()
        status, payload = await _put(box, {"add": ADDRESS})                  # the next edit is taken and applied
        assert status == 200 and payload["network"]["allow"] == [SITE, ADDRESS] and not payload["restart_required"]

    _while_running(box, scenario)


def test_what_another_client_saved_between_the_save_and_the_way_back_stays(sandbox):
    box = sandbox()

    def another_client():
        S.edit_network(box.layout, {"remove": SITE})
        S.edit_network(box.layout, {"add": OTHER}, rules=("cidr", "host"))

    async def scenario():
        box.refuse("request")
        box.meanwhile(another_client)
        status, payload = await _put(box, {"add": ADDRESS})
        assert (status, payload) == (422, {"detail": NOT_ADDED_PORT})
        assert S.load_spec(box.layout)["network"]["allow"] == [OTHER]
        page = await _page(box)
        assert page["allow"] == [OTHER] and page["saved"]["allow"] == [OTHER] and page["applied"]["allow"] == [SITE]

    _while_running(box, scenario)


def test_a_refused_add_of_a_destination_that_was_listed_already_changes_nothing(sandbox):
    box = sandbox({"egress": "deny", "allow": [SITE, ADDRESS]})

    async def scenario():
        before, saved = await _page(box), S.load_spec(box.layout)
        box.refuse("request")
        status, payload = await _put(box, {"add": ADDRESS})
        assert (status, payload) == (422, {"detail": NOT_ADDED_PORT})
        assert S.load_spec(box.layout) == saved and saved["network"]["allow"] == [SITE, ADDRESS]
        assert await _page(box) == before

    _while_running(box, scenario)


def test_a_removal_openshell_refuses_stays_removed(sandbox):
    box = sandbox({"egress": "deny", "allow": [SITE, ADDRESS]})

    async def scenario():
        box.refuse("request")
        status, payload = await _put(box, {"remove": ADDRESS})
        assert status == 200 and payload["live_error"].startswith(SAVED_ONLY), payload
        assert payload["network"]["allow"] == [SITE] and S.load_spec(box.layout)["network"]["allow"] == [SITE]
        assert box.sup.status()["pending"]["network"] is True

    _while_running(box, scenario)


# -- what is no refusal -------------------------------------------------------------------------------------

def test_a_destination_that_could_not_be_sent_stays_saved_and_pending(sandbox):
    box = sandbox()

    async def scenario():
        box.unreachable()
        status, payload = await _put(box, {"add": ADDRESS})
        assert status == 200 and payload["live_error"].startswith(SAVED_ONLY), payload
        assert S.load_spec(box.layout)["network"]["allow"] == [SITE, ADDRESS]
        page = await _page(box)
        assert page["allow"] == [SITE, ADDRESS] and page["restart"] == (True, True) and page["pending"]["network"]

    _while_running(box, scenario)


def test_a_destination_the_sandbox_has_not_confirmed_in_time_stays_saved(tmp_path, monkeypatch):
    box = _Windows(tmp_path, monkeypatch, copy.deepcopy(NETWORK))

    async def scenario():
        box.cli.load = 10 ** 6  # the revision is submitted and does not load while ``policy set`` waits
        status, payload = await _put(box, {"add": ADDRESS})
        assert status == 200 and payload["live_note"] == "Saved; the sandbox has not confirmed the new rules yet."
        assert payload["network"]["allow"] == [SITE, ADDRESS] and "live_error" not in payload
        assert S.load_spec(box.layout)["network"]["allow"] == [SITE, ADDRESS]

    _while_running(box, scenario)


# -- what the drivers say -----------------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["request", "load"])
def test_each_driver_says_a_refusal_with_the_one_type_and_in_its_own_words(sandbox, how):
    box = sandbox()
    network = {"egress": "deny", "allow": [SITE, ADDRESS]}

    async def scenario():
        box.refuse(how)
        with pytest.raises(RuntimeError) as refused:
            box.driver.apply_network(network)
        assert type(refused.value) is D.PolicyRefused and box.said[how] in str(refused.value)
        box.accept()
        box.unreachable()
        with pytest.raises(Exception) as failed:
            box.driver.apply_network(network)
        assert not isinstance(failed.value, D.PolicyRefused)

    _while_running(box, scenario)


def _policy_set(tmp_path, code, text):
    """``openshell policy set`` through the Windows driver's gateway class, with a CLI that ends as told."""
    cfg = OD.OpenShellConfig(gateway="hermes-oswin", config_home=tmp_path / "xdg", cli=tmp_path / "openshell.exe")
    gateway = W.CliGateway(cfg, run=lambda argv, **kw: TW.Done(code, "", text))
    return gateway.set_policy("hermes-work", tmp_path / "policy.yaml", timeout=1)


@pytest.mark.parametrize("text", [PRINTED, FRAMED, "Error:   x status: InvalidArgument, message: \"no such field\"",
                                  "Error: network endpoint ambiguity validation failed: 3 conflicts"],
                         ids=["status-and-message", "framed-end", "invalid-argument", "title"])
def test_the_gateways_words_in_what_policy_set_prints_make_it_a_refusal(tmp_path, text):
    with pytest.raises(RuntimeError) as refused:
        _policy_set(tmp_path, 1, text)
    assert type(refused.value) is D.PolicyRefused
    assert str(refused.value) == f"openshell policy set failed (1): {text[-600:]}"


@pytest.mark.parametrize("code, text", [(1, NO_GATEWAY), (2, "error: unexpected argument '--wait' found"), (1, ""),
                                        (-1, "the policy file failed to open")])
def test_a_policy_set_that_ends_without_the_gateways_words_is_no_refusal(tmp_path, code, text):
    with pytest.raises(W.CliError) as failed:
        _policy_set(tmp_path, code, text)
    assert not isinstance(failed.value, D.PolicyRefused)
    assert str(failed.value) == f"openshell policy set failed ({code}): {text}"


def test_only_openshells_words_for_a_shared_port_read_as_one():
    assert D.shares_a_port(WORDS) and D.shares_a_port(PRINTED) and D.shares_a_port(FRAMED)
    assert D.shares_a_port(D.PolicyRefused(f"openshell policy set failed (1): {PRINTED}"))
    for other in ("", "the sandbox rejected policy revision 5: invalid endpoint", NO_GATEWAY,
                  "overlap on port(s) 443 with conflicting metadata: tls=skip vs terminate",
                  "allowed_ips=[] is no list of address blocks", None, 443):
        assert not D.shares_a_port(other), other


# -- a long answer ------------------------------------------------------------------------------------------

def test_a_long_answer_of_the_cli_is_read_within_five_seconds(tmp_path):
    frames = "\u2502 \n" * (LONG // 3)
    near = "status: Failed Precondition, conflicting  meta data " * (LONG // 52)
    refused = _within_five_seconds(lambda: _policy_set(tmp_path, 1, frames + PRINTED))
    assert type(refused) is D.PolicyRefused and len(str(refused)) < 700
    refused = _within_five_seconds(lambda: _policy_set(tmp_path, 1, PRINTED + frames))
    assert type(refused) is D.PolicyRefused
    for text in (frames, near, "validation failed " * (LONG // 18), near + PRINTED + near):
        failed = _within_five_seconds(lambda: _policy_set(tmp_path, 1, text))  # noqa: B023
        assert type(failed) is W.CliError and len(str(failed)) < 700, str(failed)[:80]


def test_a_long_text_is_looked_at_for_the_shared_port_within_five_seconds():
    assert _within_five_seconds(lambda: D.shares_a_port(WORDS + " x" * LONG)) is True
    assert _within_five_seconds(lambda: D.shares_a_port("conflicting metadata: " * (LONG // 22))) is False
    assert _within_five_seconds(lambda: D.shares_a_port("\u2502 \n" * (LONG // 3) + WORDS)) is False
    assert _within_five_seconds(lambda: D.shares_a_port("allowed_ips=" * (LONG // 12))) is False


def test_a_long_refusal_is_answered_with_the_one_sentence_within_five_seconds(sandbox):
    box = sandbox()

    pair = ("\nnetwork policies 'a' endpoint[0] (<any-host>:1) and 'b' endpoint[0] (b.example:1) overlap on port(s) 1 "
            'with conflicting metadata: allowed_ips=["203.0.113.7/32"] vs []')

    async def scenario():
        box.refuse("request", WORDS + pair * (LONG // len(pair)))
        status, payload = await asyncio.wait_for(_put(box, {"add": ADDRESS}), 5)
        assert (status, payload) == (422, {"detail": NOT_ADDED_PORT})
        assert S.load_spec(box.layout)["network"]["allow"] == [SITE]

    _while_running(box, scenario)
