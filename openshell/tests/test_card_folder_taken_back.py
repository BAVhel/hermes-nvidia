"""A folder a chat card saved with Always allow, when the restart that adds it fails (launcher/cards.py
``_restart_failed``): the card's folder is put back as it was when the card was answered. What another client saved
in the folder list since then stays: a folder it removed does not come back, and one it added is not dropped. That
holds for the card's own folder too: listed before the card and removed by the other client, it stays out."""
import asyncio
import time
from pathlib import Path

import test_cards as TC
from openshell.launcher import spec as S
from test_cards import channel, harness  # noqa: F401  (the cards' launcher side and the sandbox's hook)


def _by_path(folders):
    return sorted(({"path": f["path"], "access": f["access"]} for f in folders), key=lambda f: f["path"])


def _refused_twice(sup, monkeypatch):
    """The supervisor's restart as a gateway that refuses the new folder: twice, then it starts as before."""
    restart, tries = sup.restart, []

    async def refused(note=None):
        tries.append(note)
        if len(tries) <= 2:
            raise RuntimeError("the gateway refused the folder")
        await restart(note)

    monkeypatch.setattr(sup, "restart", refused)
    return tries


async def _always_allow(harness, conn_cards):  # noqa: F811
    """A read of a file outside the sandbox raises a folder card, and the user answers Always allow."""
    cards, conn = conn_cards
    await TC._turn_start(cards, conn, tool_name="read_file")
    secret = harness["outside"] / "secret.txt"
    hook = asyncio.ensure_future(TC._run_hook("read_file", {"path": str(secret)},
                                              {"error": f"File not found: {secret}", "not_found": True}))
    await TC._pump_requests(cards, lambda: TC._cards(conn))
    [card] = TC._cards(conn)
    await cards._from_client(conn, TC._answer(card, "always"))
    await asyncio.wait_for(hook, 10)


async def _until(done, seconds=20.0):
    started = time.monotonic()
    while not done() and time.monotonic() - started < seconds:
        await asyncio.sleep(0.02)
    assert done()


def test_a_failed_restart_takes_back_the_cards_folder_and_keeps_what_another_client_saved(
        harness, channel, monkeypatch, tmp_path):  # noqa: F811
    sup, layout, work, outside = harness["sup"], harness["layout"], harness["work"], harness["outside"]
    added = tmp_path / "added-elsewhere"
    added.mkdir()
    monkeypatch.setattr(TC.H, "_visible_parent", lambda path: False)
    tries = _refused_twice(sup, monkeypatch)

    async def main():
        conn_cards = await TC._setup(harness)
        await _always_allow(harness, conn_cards)
        assert {Path(f["path"]) for f in S.load_spec(layout)["folders"]} == {work, outside.resolve()}  # saved by the card
        # Another client, before the restart: it removes one folder and adds one.
        S.edit_folders(layout, {"remove": {"path": str(work)}})
        S.edit_folders(layout, {"add": {"path": str(added), "access": "ro"}})
        await TC._turn_end(*conn_cards)
        await _until(lambda: len(tries) >= 3 and len(sup.restarts) == 1)
        await TC._settle()
        await conn_cards[0].stop()

    asyncio.run(main())
    want = [{"path": str(added.resolve()), "access": "ro"}]
    assert _by_path(S.load_spec(layout)["folders"]) == want    # the card's folder is out; `work` is not back
    assert _by_path(sup.spec["folders"]) == want               # and the launcher holds what the file holds


def test_a_failed_restart_puts_a_listed_folder_back_to_the_access_it_had(harness, channel):  # noqa: F811
    sup, layout, work, outside = harness["sup"], harness["layout"], harness["work"], harness["outside"]
    before = [{"path": str(work), "access": "rw"}, {"path": str(outside.resolve()), "access": "ro"}]
    # As an Always allow for read and write saved it: the listed folder's access went up.
    sup.set_spec(S.update_spec(layout, folders=[before[0], {**before[1], "access": "rw"}]))
    card = {"kind": "access", "path": before[1]["path"], "access": "read_write", "chat": "chatA", "id": "card-1"}

    async def main():
        cards, _conn = await TC._setup(harness)
        await cards._restart_failed([{"card": card, "scope": "always", "spec_folders_before": before}], [], "refused",
                                    {"errors": []})
        await cards.stop()

    asyncio.run(main())
    assert _by_path(S.load_spec(layout)["folders"]) == _by_path(before) == _by_path(sup.spec["folders"])


def test_a_failed_restart_leaves_out_a_listed_folder_another_client_removed_meanwhile(
        harness, channel, tmp_path):  # noqa: F811
    sup, layout, work, outside = harness["sup"], harness["layout"], harness["work"], harness["outside"]
    added = tmp_path / "added-elsewhere"
    added.mkdir()
    before = [{"path": str(work), "access": "rw"}, {"path": str(outside.resolve()), "access": "ro"}]
    sup.set_spec(S.update_spec(layout, folders=before))  # the card's folder is listed, read only
    card = {"kind": "access", "path": before[1]["path"], "access": "read_write", "chat": "chatA", "id": "card-1"}

    async def main():
        cards, _conn = await TC._setup(harness)
        cards._record_grant(card, "always")  # Always allow for read and write: the listed folder's access goes up
        entry = cards._pending_restart.pop()
        assert _by_path(S.load_spec(layout)["folders"]) == _by_path([before[0], {**before[1], "access": "rw"}])
        # Another client, before the restart: it removes the card's folder and adds one.
        S.edit_folders(layout, {"remove": {"path": before[1]["path"]}})
        S.edit_folders(layout, {"add": {"path": str(added), "access": "ro"}})
        theirs = S.load_spec(layout)["folders"]
        await cards._restart_failed([entry], [], "refused", {"errors": []})
        await cards.stop()
        return theirs

    theirs = asyncio.run(main())
    saved = S.load_spec(layout)["folders"]
    assert _by_path(theirs) == _by_path([before[0], {"path": str(added.resolve()), "access": "ro"}])
    assert before[1]["path"] not in [f["path"] for f in saved]  # no entry for the card's folder
    assert _by_path(saved) == _by_path(theirs)                  # every other entry as the other client left it
    assert _by_path(sup.spec["folders"]) == _by_path(saved)     # and the launcher holds what the file holds
