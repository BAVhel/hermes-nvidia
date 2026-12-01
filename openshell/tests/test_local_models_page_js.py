"""The "Local models" row on the Sandbox page (desktop/plugin.js, run in Node through tests/js/switch_harness.mjs).

Hermes's own model server (the Local Models option) has one row in the Providers section. While the server does
not answer in the sandbox the row's state is ``not_running``: the page draws it with a state badge beside the
badge that says which model uses it, and with the backend's sentence, before the switch and while the sandbox is
on. While the server answers the row is a key's row and has no state badge.
"""
from test_desktop_switch_js import run  # noqa: F401  (the Node run, once per module)

OFF = "The local model server isn't running. Start it before you turn the sandbox on."
STOPPED = "The local model server isn't running. The model answers again once it is started."
WORKS = "Works in the sandbox. The key stays on this computer and is used only at localhost:18434."
MODEL = {"text": "Model", "variant": "muted"}
FALLBACK = {"text": "Fallback", "variant": "muted"}
NOT_RUNNING = {"text": "Not running", "variant": "muted"}


def _rows(run, case):  # noqa: F811
    providers = run["providers"]
    assert "error" not in providers, providers.get("error")
    return providers["localServer"][case]["rows"]


def test_a_local_model_server_that_is_not_running_has_its_badge_before_the_switch(run):  # noqa: F811
    (row,) = _rows(run, "off")
    assert row == {"title": "Local models", "plain": True, "code": [], "badges": [MODEL, NOT_RUNNING],
                   "tips": ["This profile's model uses this provider."], "note": OFF, "buttons": []}


def test_the_badge_is_drawn_while_the_sandbox_is_on_too(run):  # noqa: F811
    (row,) = _rows(run, "on")
    assert (row["title"], row["note"], row["badges"]) == ("Local models", STOPPED, [FALLBACK, NOT_RUNNING])
    assert row["buttons"] == []  # nothing to move, replace or reveal


def test_a_server_that_answers_is_a_keys_row_without_a_state_badge(run):  # noqa: F811
    (row,) = _rows(run, "works")
    assert (row["title"], row["note"], row["badges"]) == ("Local models", WORKS, [MODEL])
    assert row["code"] == [{"text": "HERMES_LOCAL_MODEL_KEY", "mono": True}]
