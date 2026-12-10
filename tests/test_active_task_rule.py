"""A standing rule ('from now on, never close any window') must not become the active task, so a later 'try again'
or 'that isn't what I wanted' reaches the real task — not the rule. This is the self-test sequence that regressed."""
from jarvis.agent import task as tasks


def test_a_pure_rule_turn_is_not_tracked_as_the_active_task():
    assert tasks.should_track("never close any window", [], "new", ["remember"],
                              "From now on, never close any window unless I ask") is False


def test_an_action_turn_is_tracked():
    assert tasks.should_track("", ["open notepad"], "new", ["open_app"],
                              "Open Notepad and then open the Calculator") is True


def test_a_followup_is_tracked_even_with_no_steps():
    assert tasks.should_track("", [], "continue", [], "Try again") is True


def test_a_rule_given_mid_task_still_tracks_the_task():
    # relation != "new" means an existing task is being continued/corrected: never dropped
    assert tasks.should_track("always use British spelling", [], "continue", [], "and from now on use British spelling")


def test_the_self_test_sequence_keeps_the_action_task(memory):
    # turn 1 — a standing rule: the loop would skip the save (should_track False), so there's no active task
    assert tasks.should_track("never close any window", [], "new", ["remember"],
                              "From now on, never close any window unless I ask") is False
    assert tasks.load(memory) is None

    # turn 2 — the real task: active is None, so it's a new task and becomes the active one
    rel = tasks.relation("Open Notepad and then open the Calculator", tasks.load(memory))
    assert rel == "new"
    tasks.save(memory, tasks.record(None, rel, "Open Notepad and then open the Calculator",
                                    ["open notepad", "open calculator"], [], None, ["open_app"]))

    # turn 3 — 'try again' continues it, and the active task is still the Notepad task (the check that was failing)
    active = tasks.load(memory)
    assert tasks.relation("Try again", active) == "continue"
    tasks.save(memory, tasks.record(active, "continue", "Try again", [], [], None, ["open_app"]))
    assert "notepad" in tasks.load(memory)["asked"].lower()

    # turn 4 — a correction is about the Notepad task, not the rule
    assert tasks.relation("That isn't what I wanted. I said open Notepad only", tasks.load(memory)) == "correct"
