"""The "No copy kept" badge of a link that leads out of the profile (desktop/plugin.js, run in Node through
tests/js/switch_harness.mjs): its tip says what a revert does with that row, whatever it does with the others."""
from test_desktop_switch_js import run  # noqa: F401  (the Node run, once per module)

REMOVES = "Reverting removes the sandbox's version. The earlier one can't be restored."
LEAVES = "No earlier copy was kept. Revert leaves it as the sandbox changed it."


def test_the_tip_of_a_link_without_a_copy_says_that_revert_removes_it(run):  # noqa: F811
    """One list whose launcher leaves a changed file without a copy in place: the file's tip says so, and the
    tip of the link out of the profile says that the link is removed and the earlier file cannot be restored."""
    card = run["buttons"]["noCopyLink"]
    badges = {row["name"]: row["badge"] for row in card["rows"]}
    assert badges == {"scripts/big.py": {"text": "No copy kept", "tip": LEAVES},
                      "scripts/large.sh": {"text": "No copy kept", "tip": REMOVES}}
    assert len(card["buttons"]) == 2  # both rows take an answer


def test_a_file_without_a_copy_keeps_the_tip_the_launcher_chose(run):  # noqa: F811
    tips = {name: run["buttons"][name]["rows"][0]["badge"]["tip"] for name in ("noCopyLeave", "noCopyHold")}
    assert tips == {"noCopyLeave": LEAVES, "noCopyHold": REMOVES}
