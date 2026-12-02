"""The badge of the row of an MCP server whose files changed (desktop/plugin.js, run in Node through
tests/js/switch_harness.mjs): its tip says that a revert turns the server off and moves none of its files."""
from test_desktop_switch_js import run  # noqa: F401  (the Node run, once per module)

TURNS_OFF = "No earlier copy was kept. Revert turns it off and leaves its files as the sandbox changed them."
LEAVES = "No earlier copy was kept. Revert leaves it as the sandbox changed it."


def test_the_tip_of_a_server_whose_files_changed_says_that_revert_turns_it_off(run):  # noqa: F811
    """One list with a changed file of which no copy was kept and a server whose files changed: each row has
    the badge, and each tip says what a revert does with that row."""
    card = run["buttons"]["turnsOff"]
    badges = {row["name"]: row["badge"] for row in card["rows"]}
    assert badges == {"scripts/big.py": {"text": "No copy kept", "tip": LEAVES},
                      "notes": {"text": "No copy kept", "tip": TURNS_OFF}}
    assert len(card["buttons"]) == 2  # both rows take an answer


def test_a_row_of_bytecode_alone_has_no_badge_and_takes_an_answer(run):  # noqa: F811
    """Bytecode that Python wrote beside a server's files, in a folder outside the profile: a revert moves it
    out and the server stays on, so the row says nothing of a copy and both buttons are there."""
    card = run["buttons"]["bytecodeOutside"]
    assert [(row["name"], row["badge"]) for row in card["rows"]] == [("weather", None)]
    assert len(card["buttons"]) == 2
