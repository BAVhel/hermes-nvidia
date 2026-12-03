"""The Sandbox page's folder and network edits (desktop/plugin.js) in the Node harness (tests/js/switch_harness.mjs):
a request names the one change it makes. Each dialog is opened, the config answer changes as after another window's
edit, the page is drawn again, and the dialog that stayed open is confirmed."""
from test_desktop_switch_js import run  # noqa: F401  (the Node run, once per module)


def _found(run, part):  # noqa: F811
    found = run["oneChange"]
    assert not {"error", "foldersError", "refusedError"} & set(found), found
    return found[part]


def _put(path, body):
    return {"path": path, "method": "PUT", "body": body}


def test_add_destination_confirmed_after_the_list_changed_names_the_one_destination(run):  # noqa: F811
    net = _found(run, "network")
    assert net["dialogs"] == ["destination", "confirm"]
    assert net["confirm"] == {"title": "Allow this destination?", "target": "new.example \u00b7 Port 443", "confirmLabel": "Allow"}
    assert net["sent"][0] == _put("/network", {"add": {"host": "new.example", "port": 443}})


def test_all_internet_confirmed_after_the_list_changed_names_the_setting_alone(run):  # noqa: F811
    assert _found(run, "network")["sent"][1] == _put("/network", {"set": {"egress": "allow"}})


def test_one_click_network_edits_name_their_one_row(run):  # noqa: F811
    sent = _found(run, "network")["sent"]
    assert sent[2:] == [
        _put("/network", {"remove": {"host": "kept.example", "port": 443}}),
        _put("/network", {"set": {"egress": "deny"}}),
        _put("/network", {"remove": {"host": "tool.example", "port": 8443, "binary": "/opt/test/client"}}),
        _put("/network", {"remove": {"cidr": "203.0.113.0/24", "port": 22}}),
    ]


def test_add_folder_confirmed_after_the_list_changed_names_the_one_folder(run):  # noqa: F811
    folders = _found(run, "folders")
    assert folders["dialogs"] == ["folder", "confirm"]
    assert folders["confirm"] == {"title": "Give the sandbox access?", "target": "/home/you/new", "confirmLabel": "Give access"}
    assert folders["sent"][0] == _put("/folders", {"add": {"path": "/home/you/new", "access": "rw"}})


def test_read_and_write_confirmed_after_the_list_changed_names_the_one_folder(run):  # noqa: F811
    folders = _found(run, "folders")
    assert folders["write"] == {"title": "Allow changes in kept?", "target": "/home/you/kept", "confirmLabel": "Allow changes"}
    assert folders["sent"][1] == _put("/folders", {"set": {"path": "/home/you/kept", "access": "rw"}})


def test_one_click_folder_edits_name_their_one_row(run):  # noqa: F811
    assert _found(run, "folders")["sent"][2:] == [
        _put("/folders", {"remove": {"path": "/home/you/kept"}}),
        _put("/folders", {"set": {"path": "/home/you/added-elsewhere", "access": "ro"}}),
    ]


def test_a_refusal_that_comes_from_the_save_is_what_the_add_dialog_shows(run):  # noqa: F811
    refused = _found(run, "refused")
    sentence = "spec.yaml has its own rule for new.example:443; edit it there."
    assert refused["words"] == sentence    # the route's 422, as the page words a failed call
    assert refused["outcome"] == sentence  # the confirm fails with it: no success, and nothing swallowed as a toast
    assert refused["notices"] == 0
    assert refused["dialog"] == {"type": "ConfirmDialog", "open": True, "confirmIsTheCall": True}
