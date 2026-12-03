"""A chat card's saved grant beside another writer's edit (launcher/cards.py ``_record_grant``, ``_grants_failed``,
``remove_grant``). Always allow for a website and for a folder, a saved rule the sandbox rejects and a saved grant
removed on the page each change their own entry in the lists the file holds at the moment of the write. An edit
another writer saved after the cards' function read the lists is in the file afterwards, and so is the card's own
change."""
import asyncio
import threading

import test_cards as TC
from openshell.launcher import cards as C
from openshell.launcher import spec as S
from test_card_folder_taken_back import _always_allow, _by_path
from test_cards import channel, harness  # noqa: F401  (the cards' launcher side and the sandbox's hook)

A = {"cidr": "203.0.113.1/32", "port": 443}
B = {"cidr": "203.0.113.2/32", "port": 443}
ELSEWHERE = {"cidr": "203.0.113.3/32", "port": 8444}
WIKI = C.host_rule("www.wikipedia.org", (80, 443))


class Between:
    """Another writer's save, made right after a function of the cards read the saved lists.

    The save runs in a thread of its own, as a page edit does in the launcher. Where the cards' function reads the
    lists inside the locked write, that thread waits for the write and saves after it."""

    def __init__(self, monkeypatch, save):
        self.armed, self.thread = False, None
        read = S.load_spec

        def load_spec(layout):
            spec = read(layout)
            if self.armed:
                self.armed = False
                self.thread = threading.Thread(target=save, daemon=True)
                self.thread.start()
                self.thread.join(1.0)  # saved by now, unless the reader holds the lock of the write
            return spec

        monkeypatch.setattr(S, "load_spec", load_spec)

    def after_the_read_of(self, monkeypatch, cards, name):
        """Arm at the entry of ``cards.<name>``: the first read after it is that function's own."""
        entered = getattr(cards, name)

        def function(*args, **kwargs):
            self.armed = True
            return entered(*args, **kwargs)

        monkeypatch.setattr(cards, name, function)

    def saved(self):
        assert self.thread is not None, "the cards' function never read the saved lists"
        self.thread.join(30)
        assert not self.thread.is_alive()


def _seed(harness, **network):  # noqa: F811
    harness["sup"].set_spec(S.update_spec(harness["layout"], network={"egress": "deny", "allow": [A, B], **network}))


def _another_client(layout):
    """A second client's page edits: one destination removed, one added."""
    def save():
        S.edit_network(layout, {"remove": A})
        S.edit_network(layout, {"add": ELSEWHERE})

    return save


def test_always_allow_for_a_website_keeps_a_destination_edit_saved_meanwhile(harness, monkeypatch):  # noqa: F811
    drv, sup, layout = harness["driver"], harness["sup"], harness["layout"]
    _seed(harness, approved={WIKI["name"]: WIKI})
    between = Between(monkeypatch, _another_client(layout))

    async def main():
        cards, conn = await TC._setup(harness)
        between.after_the_read_of(monkeypatch, cards, "_record_grant")
        drv.add_chunk("c1")
        await cards._on_proposals(drv.proposals("all"))
        [card] = TC._cards(conn)
        await cards._from_client(conn, TC._answer(card, "always"))
        await TC._settle()
        await cards.stop()

    asyncio.run(main())
    between.saved()
    saved = S.network_policy(S.load_spec(layout))
    assert saved["allow"] == [B, ELSEWHERE]                                # the other client's edit
    assert sorted(saved["approved"]) == sorted([TC.RULE, WIKI["name"]])    # the card's rule beside the saved one
    assert saved["approved"][WIKI["name"]] == WIKI and saved["egress"] == "deny"
    assert TC.RULE in S.network_policy(sup.spec)["approved"]               # what the launcher was handed


def test_always_allow_for_a_folder_keeps_a_folder_edit_saved_meanwhile(harness, channel, monkeypatch, tmp_path):  # noqa: F811
    sup, layout, work, outside = harness["sup"], harness["layout"], harness["work"], harness["outside"]
    added = tmp_path / "added-elsewhere"
    added.mkdir()

    def save():
        S.edit_folders(layout, {"remove": {"path": str(work)}})
        S.edit_folders(layout, {"add": {"path": str(added), "access": "ro"}})

    monkeypatch.setattr(TC.H, "_visible_parent", lambda path: False)
    between = Between(monkeypatch, save)

    async def main():
        conn_cards = await TC._setup(harness)
        between.after_the_read_of(monkeypatch, conn_cards[0], "_record_grant")
        await _always_allow(harness, conn_cards)
        await conn_cards[0].stop()

    asyncio.run(main())
    between.saved()
    theirs, own = {"path": str(added.resolve()), "access": "ro"}, {"path": str(outside.resolve()), "access": "ro"}
    assert _by_path(S.load_spec(layout)["folders"]) == _by_path([theirs, own])
    assert own in _by_path(sup.spec["folders"])                            # what the launcher was handed


def test_a_saved_rule_the_sandbox_rejects_is_taken_out_beside_a_destination_edit_saved_meanwhile(
        harness, monkeypatch):  # noqa: F811
    drv, sup, layout = harness["driver"], harness["sup"], harness["layout"]
    _seed(harness, approved={WIKI["name"]: WIKI})
    sup.load_result = {"loaded": False, "timed_out": True, "waited": 20.0, "policy_version": 7}
    drv.load_states = [False]
    between = Between(monkeypatch, _another_client(layout))

    async def main():
        cards, conn = await TC._setup(harness, confirm_poll=0.02)
        between.after_the_read_of(monkeypatch, cards, "_grants_failed")
        await TC._turn_start(cards, conn)
        drv.add_chunk("c1")
        await cards._on_proposals(drv.proposals("all"))
        [card] = TC._cards(conn)
        await cards._from_client(conn, TC._answer(card, "always"))
        assert TC.RULE in S.network_policy(S.load_spec(layout))["approved"]  # saved with the answer
        for _ in range(500):
            if (cards.verdicts.get("net:example.com") or {}).get("status") == "failed":
                break
            await TC._settle(1)
        assert cards.verdicts.get("net:example.com")["status"] == "failed"
        await cards.stop()

    asyncio.run(main())
    between.saved()
    assert S.network_policy(S.load_spec(layout)) == {
        "egress": "deny", "allow": [B, ELSEWHERE], "approved": {WIKI["name"]: WIKI}}


def test_removing_a_saved_grant_keeps_a_destination_edit_saved_meanwhile(harness, monkeypatch):  # noqa: F811
    layout = harness["layout"]
    _seed(harness, approved={WIKI["name"]: WIKI})
    between = Between(monkeypatch, _another_client(layout))

    async def main():
        cards, _conn = await TC._setup(harness)
        between.armed = True
        first = await cards.remove_grant("network:always:www.wikipedia.org")
        between.saved()
        before = layout.spec_path.read_bytes()
        second = await cards.remove_grant("network:always:www.wikipedia.org")
        await cards.stop()
        return first, second, before

    first, second, before = asyncio.run(main())
    assert first[0] == 200 and second == (404, "No such grant.")
    assert layout.spec_path.read_bytes() == before                         # a grant that is not there writes nothing
    assert S.network_policy(S.load_spec(layout)) == {"egress": "deny", "allow": [B, ELSEWHERE]}


def test_the_cards_folder_is_recorded_as_it_was_listed_and_a_failed_restart_puts_it_back(harness, channel):  # noqa: F811
    sup, layout, work, outside = harness["sup"], harness["layout"], harness["work"], harness["outside"]
    listed = [{"path": str(work), "access": "rw"}, {"path": str(outside.resolve()), "access": "ro"}]
    raised = [listed[0], {**listed[1], "access": "rw"}]
    sup.set_spec(S.update_spec(layout, folders=listed))
    more = {"kind": "access", "path": listed[1]["path"], "access": "read_write", "chat": "chatA", "id": "card-1"}
    less = {"kind": "access", "path": listed[0]["path"], "access": "read", "chat": "chatA", "id": "card-2"}

    async def main():
        cards, _conn = await TC._setup(harness)
        cards._record_grant(more, "always")
        entry = cards._pending_restart.pop()
        assert _by_path(S.load_spec(layout)["folders"]) == _by_path(raised) == _by_path(sup.spec["folders"])
        cards._record_grant(less, "always")  # a folder that is listed read and write stays so
        cards._pending_restart.clear()
        assert _by_path(S.load_spec(layout)["folders"]) == _by_path(raised)
        await cards._restart_failed([entry], [], "refused", {"errors": []})
        await cards.stop()

    asyncio.run(main())
    assert _by_path(S.load_spec(layout)["folders"]) == _by_path(listed)
