"""The notice of a switch-on that OpenShell refused because an IP address or range shares its port
(launcher/switch.py ``wait_ready``): the page's own words with the way out, where the launcher's error holds
OpenShell's words for that refusal. Any other error reads as the launcher gave it."""
import threading

import pytest

from test_switch_flow import _ask, _until, env  # noqa: F401

from openshell.launcher import login_service as LS
from openshell.launcher import switch as SW

NOTICE = ("The sandbox didn't start: an IP address or range in the allowed destinations shares its port with another "
          "destination. Remove the address, then turn the sandbox on.")
LONG = 200_000
# The launcher's error after a start with an address on port 443 beside a website and a site allowed from a chat:
# the end of what the CLI printed, whose frame breaks the lines.
ONE_ADDRESS = ("openshell sandbox create --name failed (1): : \\\"network endpoint ambiguity validation failed: \u2502\n"
               "  \u2502 \\nnetwork policies 'hermes_addr_203_0_113_7_32_443_fe0c306537' endpoint[0] \u2502\n  \u2502 "
               "(<any-host>:443) and 'hermes_site_postman_echo_com_443_2735eba083' \u2502\n  \u2502 endpoint[0] "
               "(postman-echo.com:443) overlap on port(s) 443 with conflicting \u2502\n  \u2502 metadata: "
               "allowed_ips=[\\\"203.0.113.7/32\\\"] vs []\\nnetwork policies \u2502\n  \u2502 "
               "'hermes_addr_203_0_113_7_32_443_fe0c306537' endpoint[0] (<any-host>:443) \u2502\n  \u2502 and "
               "'allowed_host_www_wikipedia_org' endpoint[1] (www.wikipedia.org:443) \u2502\n  \u2502 overlap on port(s) "
               "443 with conflicting metadata: \u2502\n  \u2502 allowed_ips=[\\\"203.0.113.7/32\\\"] vs []\\\"")
# The same with two addresses on the port: the title of the refusal is cut off, the pairs are left.
TWO_ADDRESSES = ("openshell sandbox create --name failed (1): \\\"203.0.113.9/32\\\"] vs []\\nnetwork policies \u2502\n"
                 "  \u2502 'hermes_addr_203_0_113_9_32_443_596dafd89d' endpoint[0] (<any-host>:443) \u2502\n  \u2502 and "
                 "'hermes_addr_203_0_113_7_32_443_fe0c306537' endpoint[0] (<any- \u2502\n  \u2502 host>:443) overlap on "
                 "port(s) 443 with conflicting metadata: \u2502\n  \u2502 allowed_ips=[\\\"203.0.113.9/32\\\"] vs "
                 "[\\\"203.0.113.7/32\\\"]\\\"")
# What the gRPC client says for the same refusal.
OVER_GRPC = ('<_InactiveRpcError of RPC that terminated with:\n\tstatus = StatusCode.FAILED_PRECONDITION\n\tdetails = '
             '"network endpoint ambiguity validation failed:\nnetwork policies \'a\' endpoint[0] (<any-host>:443) and '
             '\'b\' endpoint[0] (postman-echo.com:443) overlap on port(s) 443 with conflicting metadata: '
             'allowed_ips=["203.0.113.7/32"] vs []"\n>')


def _answer(monkeypatch, error, state="failed"):
    """What ``wait_ready`` raises when the launcher's status says *state* with *error*."""
    monkeypatch.setattr(SW, "launcher_call", lambda *args, **kw: (200, {"state": state, "error": error}))
    with pytest.raises(SW.SwitchError) as refused:
        SW.wait_ready(None, 1, "token", None, timeout=5.0, sleep=lambda seconds: None)
    return str(refused.value), refused.value.status


@pytest.mark.parametrize("error", [ONE_ADDRESS, TWO_ADDRESSES, OVER_GRPC], ids=["one", "two", "grpc"])
def test_a_start_refused_for_a_shared_port_says_so_and_what_to_do(monkeypatch, error):
    assert _answer(monkeypatch, error) == (NOTICE, 502)


@pytest.mark.parametrize("error, said", [
    ("sandbox exited with 1\ntraceback...", "The sandbox didn't start: sandbox exited with 1"),
    ("openshell sandbox create --name failed (1): Error: denied path C:\\x contains filesystem grant C:\\x\\y",
     "The sandbox didn't start: openshell sandbox create --name failed (1): Error: denied path C:\\x contains "
     "filesystem grant C:\\x\\y"),
    ("overlap on port(s) 443 with conflicting metadata: tls=skip vs terminate",
     "The sandbox didn't start: overlap on port(s) 443 with conflicting metadata: tls=skip vs terminate"),
    (None, "The sandbox didn't start: failed"),
])
def test_any_other_error_reads_as_the_launcher_gave_it(monkeypatch, error, said):
    assert _answer(monkeypatch, error) == (said, 502)


def test_the_whole_switch_on_answers_with_the_notice(env):  # noqa: F811
    starts = SW.Starts(tick=0.01)
    env["launcher"]["state"] = "starting"
    assert _ask(env, starts)["pending"] is True
    env["launcher"].update(state="failed", error=ONE_ADDRESS)
    with pytest.raises(SW.SwitchError) as refused:
        _until(lambda: not _ask(env, starts, wait=5.0).get("pending"))
    assert str(refused.value) == NOTICE and refused.value.status == 502
    assert "mark" not in env["log"] and not LS.switched_on(env["layout"]) and env["services"][0].state() == "absent"


def test_a_long_error_is_answered_within_five_seconds(monkeypatch):
    out = []

    def work():
        out.append(_answer(monkeypatch, ONE_ADDRESS + "\nnetwork policies \u2502 'a' and 'b'" * (LONG // 30)))
        out.append(_answer(monkeypatch, "conflicting metadata: \u2502\n" * (LONG // 24) + "allowed_ips=[]"))
        out.append(_answer(monkeypatch, "x" * LONG))

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(5)
    assert len(out) == 3, "no answer within five seconds"
    assert out[0] == (NOTICE, 502)
    assert out[1] == ("The sandbox didn't start: conflicting metadata: \u2502", 502)  # the words are past the look
    assert out[2] == ("The sandbox didn't start: " + "x" * LONG, 502)
