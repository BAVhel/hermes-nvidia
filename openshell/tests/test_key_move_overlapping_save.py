"""A save by another Hermes command while a key moves from config.yaml to .env (launcher/config_keys.py).

Other Hermes commands save ``config.yaml`` and ``.env`` at any time. The move reads each file again right before
it writes it. When the file does not hold the bytes the move was made from, nothing is written over it and the
move starts again from what is there: a setting or a variable another command saved stays, and the key is moved.
A file that is saved at every look ends the move with a sentence, and the key is still in ``config.yaml``. A file
is put back only while it still holds what the move wrote. Every key here is made up.
"""
import json
import logging
import os
import threading

import pytest

pytest.importorskip("hermes_yaml", reason="Hermes's own YAML reader is not importable here")

import hermes_cli.config_backend as backend  # noqa: E402
import hermes_yaml  # noqa: E402
import page_provider_fixtures as fx  # noqa: E402

from openshell import launcher_cli as CLI  # noqa: E402
from openshell.launcher import config_keys as K  # noqa: E402
from openshell.launcher import settings_view as SV  # noqa: E402
from openshell.launcher.layout import ProfileLayout  # noqa: E402

KEY = "sk-made-up-" + "s" * 32
VARIABLE = f"MODEL_API_KEY={KEY}\n"
CONFIG = {"model": {"provider": "custom", "base_url": "http://127.0.0.1:18500/v1", "api_key": KEY, "default": "m"}}
SAVING = "Another command is saving {}. The key is still in config.yaml; move it again."
NOTHING_MOVED = "config.yaml still holds the key after it was written; nothing was moved"


def _profile(tmp_path, start="EXISTING=1\n", config=None):
    """A profile with a key written in its config.yaml, and a .env that holds *start* (None: no .env)."""
    root = tmp_path / "root"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(hermes_yaml.safe_dump(config or CONFIG, sort_keys=False), encoding="utf-8")
    if start is not None:
        (home / ".env").write_bytes(start.encode("utf-8"))
    return ProfileLayout(name="work", home=home, root=root)


def _doc(home):
    return hermes_yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))


def _text(home) -> str:
    return (home / ".env").read_bytes().decode("utf-8")


def _whole(path, data: bytes) -> bytes:
    """Another command writes the whole file, through a temp file and a rename as Hermes does."""
    tmp = path.with_name(".other-command.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return data


def _save_setting(home, name: str, value) -> bytes:
    """Another Hermes command saves one setting under ``display``: read, change, write."""
    doc = _doc(home)
    doc.setdefault("display", {})[name] = value
    return _whole(home / "config.yaml", hermes_yaml.safe_dump(doc, sort_keys=False).encode())


def _add_variable(home, name: str, value: str = "1") -> bytes:
    """Another Hermes command adds one variable to .env: read, change, write."""
    path = home / ".env"
    return _whole(path, (path.read_bytes() if path.exists() else b"") + f"{name}={value}\n".encode())


def _then(monkeypatch, name: str, another_command) -> None:
    """After every call the move makes of its own ``name``, another Hermes command runs."""
    real = getattr(K, name)

    def wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        another_command()
        return result

    monkeypatch.setattr(K, name, wrapped)


def _kept_the_key(path, document, **_kwargs):
    """A writer of the config that says done; what it wrote still holds the key."""
    with open(path, "ab") as handle:
        handle.write(b"# written\n")


def _holding(root, value=KEY):
    """Every file below the Hermes root that holds *value*, by its path below the root."""
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                  if path.is_file() and value.encode() in path.read_bytes())


def _files(home) -> list:
    return sorted(path.name for path in home.iterdir())


# The two places where another command's save can land: after the move read both files and before it wrote the
# first, and between its two writes.
@pytest.mark.parametrize("after", ["_quoted", "_write_whole"],
                         ids=["before .env is written", "between the two writes"])
def test_a_setting_another_command_saves_while_a_key_moves_stays(tmp_path, monkeypatch, after):
    layout = _profile(tmp_path)
    saved = []
    _then(monkeypatch, after, lambda: saved or saved.append(_save_setting(layout.home, "language", "de")))
    assert K.move_to_env(layout.home) == ["model.api_key"]
    doc = _doc(layout.home)
    assert saved and doc["display"] == {"language": "de"}  # the other command's setting is in the file
    assert doc["model"]["api_key"] == "${MODEL_API_KEY}" and doc["model"]["key_env"] == "MODEL_API_KEY"
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE
    assert _holding(layout.root) == ["profiles/work/.env"] and _files(layout.home) == [".env", "config.yaml"]


@pytest.mark.parametrize("start", [None, "EXISTING=1\n"], ids=["no .env at the start", "a .env with a variable"])
def test_a_variable_another_command_adds_to_env_while_a_key_moves_stays(tmp_path, monkeypatch, start):
    layout = _profile(tmp_path, start=start)
    added = []
    _then(monkeypatch, "_quoted", lambda: added or added.append(_add_variable(layout.home, "OTHER_TOKEN", "abc")))
    assert K.move_to_env(layout.home) == ["model.api_key"]
    assert added and _text(layout.home) == (start or "") + "OTHER_TOKEN=abc\n" + VARIABLE
    assert _doc(layout.home)["model"]["api_key"] == "${MODEL_API_KEY}"
    assert _holding(layout.root) == ["profiles/work/.env"] and _files(layout.home) == [".env", "config.yaml"]


def test_keys_named_by_an_iterator_are_moved_by_a_move_that_started_again(tmp_path, monkeypatch):
    layout = _profile(tmp_path)
    rows = [item for item in K.inline_keys(_doc(layout.home)) if item["env"]]
    saved = []
    _then(monkeypatch, "_quoted", lambda: saved or saved.append(_save_setting(layout.home, "language", "de")))
    assert K.move_to_env(layout.home, iter(rows)) == ["model.api_key"]
    assert saved and _doc(layout.home)["display"] == {"language": "de"}
    assert _holding(layout.root) == ["profiles/work/.env"]


def test_a_config_another_command_saves_at_every_look_ends_the_move_with_a_sentence(tmp_path, monkeypatch):
    layout = _profile(tmp_path)
    saves, saving = [], [True]
    _then(monkeypatch, "_quoted",
          lambda: saving and saves.append(_save_setting(layout.home, "language", f"l{len(saves)}")))
    with pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert str(ended.value) == SAVING.format("config.yaml")
    assert (layout.home / "config.yaml").read_bytes() == saves[-1]  # as the other command left it, key included
    assert len(saves) == K.MOVE_TRIES
    # No key is lost: it is in config.yaml still, and in .env under its variable, where the next move finds it.
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE
    assert _holding(layout.root) == ["profiles/work/.env", "profiles/work/config.yaml"]
    assert _files(layout.home) == [".env", "config.yaml"]
    saving.clear()  # the other command is done: the same move goes through
    assert K.move_to_env(layout.home) == ["model.api_key"]
    assert _doc(layout.home)["display"] == {"language": f"l{len(saves) - 1}"}
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE and _holding(layout.root) == ["profiles/work/.env"]


def test_an_env_file_another_command_saves_at_every_look_ends_the_move_and_nothing_is_written(
        tmp_path, monkeypatch, caplog):
    layout = _profile(tmp_path)
    config = (layout.home / "config.yaml").read_bytes()
    saves = []
    _then(monkeypatch, "_quoted", lambda: saves.append(_add_variable(layout.home, f"OTHER_{len(saves)}", "v-a-l")))
    with caplog.at_level(logging.DEBUG, logger="openshell.config_keys"), pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert str(ended.value) == SAVING.format(".env")
    assert (layout.home / ".env").read_bytes() == saves[-1]  # as the other command left it
    assert (layout.home / "config.yaml").read_bytes() == config
    assert len(saves) == K.MOVE_TRIES and _holding(layout.root) == ["profiles/work/config.yaml"]
    assert _files(layout.home) == [".env", "config.yaml"]
    # What the move logs names the file, and no value of it.
    assert ".env" in caplog.text and KEY not in caplog.text and "v-a-l" not in caplog.text


def test_the_page_and_the_command_say_the_sentence(tmp_path, monkeypatch):
    fx.offline_catalog(monkeypatch)
    SV.forget_providers()
    layout = _profile(tmp_path)
    saves = []
    _then(monkeypatch, "_quoted", lambda: saves.append(_save_setting(layout.home, "language", f"l{len(saves)}")))
    code, answer = SV.move_keys(layout, {"keys": ["model.api_key"]})
    SV.forget_providers()
    assert code == 500 and answer["detail"] == "Couldn't move model.api_key to .env: " + SAVING.format("config.yaml")
    assert KEY not in json.dumps(answer)
    with pytest.raises(K.MoveError) as ended:
        CLI._move_keys(layout)
    assert str(ended.value) == SAVING.format("config.yaml")


@pytest.mark.parametrize("saved_since", [False, True], ids=["nobody saved it since", "another command saved it"])
def test_env_goes_back_only_while_it_still_holds_what_the_move_wrote(tmp_path, monkeypatch, saved_since):
    layout = _profile(tmp_path)
    before = {name: (layout.home / name).read_bytes() for name in ("config.yaml", ".env")}
    theirs = []

    def not_read_back(env_path, secrets):  # Hermes's reader gives another value than the key
        if saved_since:
            theirs.append(_add_variable(layout.home, "OTHER_TOKEN", "abc"))
        return sorted(secrets)

    monkeypatch.setattr(K, "_not_read_back", not_read_back)
    with pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert (layout.home / "config.yaml").read_bytes() == before["config.yaml"]
    if saved_since:
        assert (layout.home / ".env").read_bytes() == theirs[0]  # left as the other command wrote it
        assert str(ended.value) == SAVING.format(".env")
    else:
        assert (layout.home / ".env").read_bytes() == before[".env"]
        assert str(ended.value) == "MODEL_API_KEY could not be written to .env as it is; nothing was moved"
    assert _files(layout.home) == [".env", "config.yaml"]


def test_config_goes_back_only_while_it_still_holds_what_the_move_wrote(tmp_path, monkeypatch):
    layout = _profile(tmp_path)
    read, reads, theirs = backend.read_config_doc, [], []

    def read_then_a_save(path):
        doc = read(path)
        reads.append(path)
        if len(reads) == 2:  # the move read its own write back; another command saves a setting right after
            theirs.append(_save_setting(layout.home, "language", "de"))
        return doc

    monkeypatch.setattr(backend, "write_config_document", _kept_the_key)
    monkeypatch.setattr(backend, "read_config_doc", read_then_a_save)
    with pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert theirs and (layout.home / "config.yaml").read_bytes() == theirs[0]  # left as the other command wrote it
    assert str(ended.value) == "Another command is saving config.yaml. The key is in .env; move it again to finish."
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE
    assert _holding(layout.root) == ["profiles/work/.env", "profiles/work/config.yaml"]
    monkeypatch.undo()  # the other command is done and the writer works: the next move finishes
    assert K.move_to_env(layout.home) == ["model.api_key"]
    assert _doc(layout.home)["display"] == {"language": "de"} and _holding(layout.root) == ["profiles/work/.env"]
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE


def test_a_config_that_goes_back_leaves_an_env_file_another_command_saved(tmp_path, monkeypatch):
    layout = _profile(tmp_path)
    before = (layout.home / "config.yaml").read_bytes()
    theirs = []

    def kept_the_key_and_a_save(path, document, **kwargs):
        _kept_the_key(path, document, **kwargs)
        theirs.append(_add_variable(layout.home, "OTHER_TOKEN", "abc"))  # another command, at that moment

    monkeypatch.setattr(backend, "write_config_document", kept_the_key_and_a_save)
    with pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert (layout.home / "config.yaml").read_bytes() == before
    assert theirs and (layout.home / ".env").read_bytes() == theirs[0]  # left as the other command wrote it
    assert str(ended.value) == SAVING.format(".env")
    assert _text(layout.home) == "EXISTING=1\n" + VARIABLE + "OTHER_TOKEN=abc\n"


def test_a_move_that_started_again_puts_env_back_as_it_was_before_its_first_write(tmp_path, monkeypatch):
    layout = _profile(tmp_path)
    saved = []
    _then(monkeypatch, "_write_whole", lambda: saved or saved.append(_save_setting(layout.home, "language", "de")))
    monkeypatch.setattr(backend, "write_config_document", _kept_the_key)
    with pytest.raises(K.MoveError) as ended:
        K.move_to_env(layout.home)
    assert saved and (layout.home / "config.yaml").read_bytes() == saved[0]  # the other command's setting stays
    assert str(ended.value) == NOTHING_MOVED
    assert _text(layout.home) == "EXISTING=1\n" and _holding(layout.root) == ["profiles/work/config.yaml"]
    assert _files(layout.home) == [".env", "config.yaml"]


def test_a_long_config_that_changes_at_every_look_ends_within_seconds(tmp_path, monkeypatch):
    """What the sandboxed side writes decides what each look costs: 1,500 servers, over 200,000 characters, and
    another save at every look."""
    servers = {f"server-{n:04d}": {"command": "calc", "args": ["x" * 96]} for n in range(1500)}
    layout = _profile(tmp_path, config={**CONFIG, "mcp_servers": servers})
    config = layout.home / "config.yaml"
    assert len(config.read_bytes()) > 200_000
    saves, got = [], {}

    def another_save() -> None:
        with open(config, "ab") as handle:
            handle.write(f"saved_{len(saves)}: {len(saves)}\n".encode())
        saves.append(len(saves))

    def run() -> None:
        try:
            got["moved"] = K.move_to_env(layout.home)
        except BaseException as exc:  # shown below
            got["error"] = exc

    _then(monkeypatch, "_quoted", another_save)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "the move did not end within 5 seconds"
    assert isinstance(got.get("error"), K.MoveError) and str(got["error"]) == SAVING.format("config.yaml"), got
    doc = _doc(layout.home)
    assert len(doc["mcp_servers"]) == 1500 and doc["model"]["api_key"] == KEY
    assert [doc[f"saved_{n}"] for n in saves] == saves and len(saves) == K.MOVE_TRIES
