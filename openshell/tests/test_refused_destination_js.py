"""The Sandbox page (desktop/plugin.js) in the Node harness (tests/js/switch_harness.mjs) when the launcher did not
keep a destination that OpenShell refused: the Add dialog shows the launcher's sentence, and the page drawn from the
answers that follow has no "Pending" row and no restart bar."""
from test_desktop_switch_js import run  # noqa: F401  (the Node run, once per module)

SENTENCE = "Not added: an IP address or range needs a port that nothing else in the sandbox uses."


def _found(run):  # noqa: F811
    found = run["oneChange"]
    assert "notKeptError" not in found, found
    return found["notKept"]


def test_the_add_dialog_shows_the_sentence_for_a_destination_that_was_not_kept(run):  # noqa: F811
    found = _found(run)
    assert found["words"] == SENTENCE    # the launcher's 422, as the page words a failed call
    assert found["outcome"] == SENTENCE  # the confirm fails with it: no success, and nothing swallowed as a toast
    assert found["notices"] == 0
    assert found["dialog"] == {"type": "ConfirmDialog", "open": True, "confirmIsTheCall": True}


def test_the_list_after_it_has_no_pending_row_and_the_page_no_restart_bar(run):  # noqa: F811
    found = _found(run)
    assert found["rows"] == [{"title": "postman-echo.com", "pending": False}]
    assert found["bar"] is None
    # The same page with the destination saved and the sandbox running without it: the row and the bar it draws.
    assert found["kept"]["rows"] == [{"title": "postman-echo.com", "pending": False},
                                     {"title": "203.0.113.7/32", "pending": True}]
    assert found["kept"]["bar"] == "Changes apply after restart. | Restart"
