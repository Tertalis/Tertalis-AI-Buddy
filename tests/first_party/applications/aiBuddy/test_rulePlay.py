# file: tests/first_party/applications/aiBuddy/test_rulePlay.py ; version: 1
"""Rule-based Minesweeper play.

The model applies its rules (<apply>N: row,column</apply>) or says that none
fits (<norule>); a rule-writing step then writes one in the pattern format.
A loss is reviewed with the board as it was before the fatal move; a new
game follows. Rule writing and reviews pause at the rule breakpoint.
Scripted responses: these tests verify mechanics, not how well a model plays.
"""
from __future__ import annotations

import sys

import pytest

START = "aiBuddy.debug.game.start@1"
RULES = "aiBuddy.debug.rule.list@1"
GAME = "aiBuddy.game.minesweeper.state@1"
NO_RULE_BREAKS = {"ruleBreakpointsAtStart": False}

CORNER = "...\n.11\n.1M"
NEW_RULE = """<rule>
name: lone hidden neighbour
why: a 1 whose only hidden neighbour is that cell
action: flag
symmetry: all
pattern:
...
.1.
..M
</rule>"""


def _inference(harness, number: int) -> dict:
    return harness.state.load(f"aibuddy/inferences/i{number:06d}")


def _game(harness, number: int = 1) -> dict:
    return harness.state.load(f"aibuddy/games/g{number:06d}")


def _openedRulesGame(engine, width=5, height=5, mines=3):
    """First seed whose random opening (rule 'opening') leaves the game in progress; returns (seed, game)."""
    for seed in range(1000):
        game = engine.newGame(gameId="g000001", width=width, height=height, mines=mines, seed=seed,
                              now="t", workId=None, play="rules")
        cell = engine._randomHiddenCell(game)
        game, _outcome = engine.applyMove(game, "reveal", *cell, now="t", by="test")
        if game["status"] == "in-progress":
            return seed, game
    raise AssertionError("no playable seed found")


# ---------------------------------------------------------------------------
# Definitions (pure)
# ---------------------------------------------------------------------------

def test_definition_format_round_trips_and_reports_reasons(engine):
    definition = engine.parseRuleDefinition(
        "```\nname: corner one\nwhy: one hidden neighbour\naction: flag\nsymmetry: all\npattern:\n  . . .\n  .11\n  .1M\n```")
    assert definition == {"name": "corner one", "why": "one hidden neighbour", "action": "flag",
                          "symmetry": "all", "grid": ["...", ".11", ".1M"]}
    assert engine.parseRuleDefinition(engine.ruleDefinitionText(definition)) == definition
    implied = engine.parseRuleDefinition("name: x\npattern:\n1R")
    assert implied["action"] == "reveal" and implied["symmetry"] == "all"
    for text, reason in [
        ("", "empty"),
        ("pattern:\nR", "needs a name"),
        ("name: x", "needs a pattern"),
        ("name: x\npattern:\n#1\nR", "same number of cells"),
        ("name: x\npattern:\nRM", "not both"),
        ("name: x\npattern:\n#1", "needs a target"),
        ("name: x\npattern:\nRZ", "unknown pattern symbol"),
        ("name: x\naction: flag\npattern:\nR", "does not match"),
        ("name: x\nsymmetry: some\npattern:\nR", "symmetry must be"),
        ("name: x\ncolour: red\npattern:\nR", "unknown field"),
        ("name: x\nwhen: every cell is hidden", "reserved for base rules"),
        ("name: x\npattern:\n" + "\n".join(["R" * 8] * 8), "1 to 7"),
    ]:
        with pytest.raises(engine.RuleDefinitionError, match=reason) as raised:
            engine.parseRuleDefinition(text)
        # The wording is the prompt phrase ruleDefinition.<code> from prompt-parts.json5.
        assert str(raised.value) == engine._phrase(f"ruleDefinition.{raised.value.code}", **raised.value.values)
    condition = engine.parseRuleDefinition("name: opening\nwhen: every cell is hidden\naction: reveal",
                                           allowConditions=True)
    assert condition == {"name": "opening", "why": "", "action": "reveal", "condition": "all-hidden"}


def test_base_rule_patterns_fit_where_their_deductions_hold(engine):
    corner = engine.parseRuleDefinition(f"name: c\npattern:\n{CORNER}")
    assert len(engine.patternVariants(corner)) == 4  # the corner pattern is its own diagonal mirror
    assert engine.ruleTargets(corner, ["....", ".11#", ".1##", ".1##"]) == {(3, 3)}
    assert engine.ruleTargets(corner, ["#...", "#11.", "#1..", "...."]) == set(), "two hidden neighbours"
    edge = engine.parseRuleDefinition("name: e\npattern:\n---\n#1.\n#1.\nR1.")
    # Top edge: the third hidden cell is safe; mirrored, the bottom edge gives the second.
    assert engine.ruleTargets(edge, ["#1..", "#1..", "#1..", "#1.."]) == {(3, 1), (2, 1)}
    assert engine.ruleTargets(edge, ["....", "#1..", "#1..", "#1..", "...."]) == set(), "not at the edge"
    exact = engine.parseRuleDefinition("name: e\nsymmetry: none\npattern:\n---\n#1.\n#1.\nR1.")
    assert engine.ruleTargets(exact, ["#1..", "#1..", "#1..", "#1.."]) == {(3, 1)}
    opening = engine.parseRuleDefinition("name: o\nwhen: all-hidden", allowConditions=True)
    assert len(engine.ruleTargets(opening, ["##", "##"])) == 4
    assert engine.ruleTargets(opening, ["#1", "##"]) == set()


# ---------------------------------------------------------------------------
# Play
# ---------------------------------------------------------------------------

def test_rules_game_is_played_by_applying_rules_and_base_rules_are_seeded(makeHarness, engine):
    seed, opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<stop>enough</stop>"], settings=NO_RULE_BREAKS)
    assert [rule["id"] for rule in harness.read(RULES)] == ["r000001"], "base rules wait for the first rules game"
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})

    rules = harness.read(RULES)
    assert [(rule["origin"].get("baseId"), rule["editable"]) for rule in rules if rule.get("definition")] == [
        ("minesweeper.opening", False), ("minesweeper.corner-one", False), ("minesweeper.edge-one-one-one", False)]
    prompt = harness.providerPrompts()[0]
    assert "You are playing Minesweeper by rules.\n" in prompt, "no origin: it does not help choose a rule"
    assert "Every move applies one of your numbered rules" in prompt
    assert "1. opening\n" in prompt and "write <apply>1</apply>" in prompt
    assert "2. corner one\n   why: the centre 1 has only one hidden neighbour" in prompt
    assert "   pattern:\n   ...\n   .11\n   .1M" in prompt
    assert "3. edge 1-1-1\n" in prompt and "   ---\n   #1.\n   #1.\n   R1." in prompt
    assert "(protected)" not in prompt, "protection matters only where rules can be changed"
    assert "Pattern symbols:" in prompt
    assert "<apply>N: row,column</apply>" in prompt and "<norule>why</norule>" in prompt
    for absent in ("<reveal>row,column</reveal>", "<rule>", "<revise>", "<disregard>", "In Minesweeper a hidden cell"):
        assert absent not in prompt
    assert _inference(harness, 1)["inputs"]["ruleWork"] is False

    game = _game(harness)
    assert game["play"] == "rules" and game["visible"] == opened["visible"]
    move = game["moves"][0]
    assert (move["op"], move["ruleName"], move["ruleId"], move["ruleMatched"]) == ("reveal", "opening", "r000002", True)
    second = harness.providerPrompts()[1]
    assert "by rule 'opening' (you): revealed" in second
    assert "You applied rule 'opening' at" in second
    assert "[pattern fits]" not in second and "ruleMatched" not in second, "no help: the match is never shown"
    assert harness.work("w000001")["endedReason"] == "stopped-by-ai-buddy"


def test_applying_a_rule_where_it_does_not_fit_still_moves_and_is_recorded(makeHarness, engine):
    seed, opened = _openedRulesGame(engine)
    hidden = next((r, c) for r in range(1, 6) for c in range(1, 6)
                  if opened["visible"][r - 1][c - 1] == "#")
    harness = makeHarness(["<apply>1</apply>", f"<apply>2: {hidden[0]},{hidden[1]}</apply>",
                           "<apply>9: 1,1</apply>", "<apply>2</apply><apply>2: 1,1</apply>", "<stop>x</stop>"],
                          settings=NO_RULE_BREAKS)
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    moves = [step["gameMoves"] for step in harness.work("w000001")["steps"]]
    flag = moves[1][0]
    assert flag["op"] == "flag" and flag["outcome"] == "flagged" and flag["ruleName"] == "corner one"
    assert flag["ruleMatched"] is (hidden in engine.ruleTargets(
        engine.parseRuleDefinition(f"name: c\npattern:\n{CORNER}"), opened["visible"]))
    assert moves[2][0]["outcome"] == "illegal: there is no rule '9' in your list"
    assert moves[3] == [{"op": "flag", "cell": "2", "row": None, "column": None,
                         "outcome": "illegal: write the cell as 2: row,column", "ruleId": "r000003",
                         "ruleName": "corner one", "rule": 2}]
    assert "applies-beyond-limit-ignored" in _inference(harness, 4)["interpretation"]["warnings"]
    assert ("You applied rule '9: 1,1' at - (apply): illegal: there is no rule '9' in your list"
            in harness.providerPrompts()[3])


def test_no_rule_leads_to_a_rule_writing_step_and_the_new_rule_is_offered(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<norule>nothing fits this board</norule>", NEW_RULE,
                           "<stop>done</stop>"], settings=NO_RULE_BREAKS)
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})

    writing = harness.providerPrompts()[2]
    assert "None of your rules fits this board (your reason: nothing fits this board)." in writing
    assert "How to write a rule, one field per line:" in writing and "Example:" in writing
    assert "<rule>rule in the format above</rule>" in writing and "<revise>N: the whole corrected rule" in writing
    assert "<apply>" not in writing.split("What to do:")[1]
    assert "2. corner one (protected)\n" in writing, "rule writing must know which rules cannot change"
    record = _inference(harness, 3)
    assert record["purpose"] == "write-rule" and record["inputs"]["ruleWork"] is True

    rule = harness.state.load("aibuddy/rules/r000005")
    assert rule["definition"]["name"] == "lone hidden neighbour" and rule["editable"] is True
    assert rule["scope"] == "minesweeper" and rule["origin"]["by"] == "ai-buddy"
    assert rule["text"].startswith("name: lone hidden neighbour\nwhy:")
    after = harness.providerPrompts()[3]
    assert "4. lone hidden neighbour\n" in after and "You are playing Minesweeper by rules" in after
    assert "You found no rule that fits: nothing fits this board" in after
    assert "Rule change (establish): new rule r000005: 'lone hidden neighbour'" in after
    work = harness.work("w000001")
    assert [step.get("rulePhase") for step in work["steps"]] == ["play", "play", "write-rule", "play"]
    assert work["rulePhase"] == "play" and work["idleSteps"] == 1, "only the final step made no move"


def test_an_unusable_rule_is_not_established_and_counts_as_idle(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<norule>stuck</norule>", "<rule>always reveal the middle</rule>",
                           "<stop>done</stop>"], settings=NO_RULE_BREAKS)
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    change = harness.work("w000001")["steps"][2]["ruleChanges"][0]
    assert change["applied"] is False and change["outcome"].startswith("rule not established: cannot read")
    assert "rule-definition-invalid-ignored" in _inference(harness, 3)["interpretation"]["warnings"]
    assert harness.work("w000001")["idleSteps"] == 2, "the failed rule and the final step made no progress"
    assert "Rule change (establish): rule not established" in harness.providerPrompts()[3]


def test_user_input_during_a_rules_game_cannot_make_direct_moves(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<reveal>1,1</reveal><say>Sure.</say>"], settings=NO_RULE_BREAKS)
    harness.stepInferences(1)
    harness.driver.developerJob(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    harness.settle()
    harness.run("reveal 1,1 please")
    prompt = harness.providerPrompts()[1]
    assert "<reveal>row,column</reveal>" not in prompt and "<apply>" not in prompt
    assert "game-action-not-offered-ignored" in _inference(harness, 2)["interpretation"]["warnings"]
    assert len(_game(harness)["moves"]) == 1


# ---------------------------------------------------------------------------
# Loss review
# ---------------------------------------------------------------------------

def test_a_loss_is_reviewed_with_the_board_before_the_fatal_move_then_a_new_game_starts(makeHarness, engine):
    seed, opened = _openedRulesGame(engine)
    mine = tuple(opened["mines"][0])
    harness = makeHarness([
        "<apply>1</apply>",
        f"I am sure the edge rule fits. <apply>3: {mine[0]},{mine[1]}</apply>",
        "<retire>3: it lost a game</retire>" + NEW_RULE,
        "<stop>later</stop>",
    ], settings=NO_RULE_BREAKS)
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})

    game = _game(harness)
    assert game["status"] == "lost"
    lost = game["lostBy"]
    assert lost["visibleBefore"] == opened["visible"]
    assert (lost["row"], lost["column"], lost["ruleName"], lost["op"]) == (mine[0], mine[1], "edge 1-1-1", "reveal")
    assert lost["thinking"] == "I am sure the edge rule fits."
    assert game["moves"][-1]["ruleMatched"] is False

    review = harness.providerPrompts()[2]
    assert (f"You lost Minesweeper game g000001 when you applied rule 'edge 1-1-1' at {mine[0]},{mine[1]} "
            "(reveal): that cell was a mine.") in review
    before = review.split("The board just before that move, exactly as you saw it:\n")[1]
    assert before.startswith("\n".join(engine.renderBoard(opened)))
    shown = review.split("The same board with every mine shown")[1]
    assert "*" in shown and " M" in shown
    assert "The rule you applied, as it read then:\n   name: edge 1-1-1" in review
    assert "3. edge 1-1-1 (protected)\n" in review
    assert "Your thinking when you applied it: I am sure the edge rule fits." in review
    assert "A new game starts after this review." in review and "How to write a rule" in review
    record = _inference(harness, 3)
    assert record["inputs"]["ruleWork"] is True and record["inputs"]["rulePlay"]["phase"] == "review"

    changes = harness.work("w000002")["steps"][0]["ruleChanges"]
    assert [(change["action"], change["applied"]) for change in changes] == [("retire", False), ("establish", True)]
    assert harness.state.load("aibuddy/rules/r000005")["origin"]["investigates"] == "g000001"
    nextGame = harness.work("w000003")
    assert nextGame["kind"] == "minesweeper"
    assert nextGame["origin"] == {"by": "orchestration", "afterReview": "w000002", "previousGameId": "g000001"}
    assert _game(harness, 2)["play"] == "rules" and (_game(harness, 2)["width"], _game(harness, 2)["mineCount"]) == (5, 3)
    assert "4. lone hidden neighbour" in harness.providerPrompts()[3], "the protected rule stays; the new one follows"


def test_no_new_game_after_review_when_disabled(makeHarness, engine):
    seed, opened = _openedRulesGame(engine)
    mine = tuple(opened["mines"][0])
    harness = makeHarness(["<apply>1</apply>", f"<apply>3: {mine[0]},{mine[1]}</apply>", "Bad luck."],
                          settings={**NO_RULE_BREAKS, "minesweeper": {"newGameAfterReview": False}})
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    assert "A new game starts after this review." not in harness.providerPrompts()[2]
    assert harness.read("aiBuddy.debug.status@1")["openWork"] == []


# ---------------------------------------------------------------------------
# Rule breakpoints
# ---------------------------------------------------------------------------

def test_rule_breakpoints_pause_only_rule_work_before_and_after_the_model(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<norule>none fits</norule>", NEW_RULE, "<stop>done</stop>"])
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    assert harness.driver.debug.breakOnRuleWork is True, "on by default"

    assert len(harness.providerPrompts()) == 2, "play steps run without pausing; rule writing waits"
    pause = harness.driver.pausedSnapshot
    assert pause["phase"] == "prompt" and pause["reason"] == "rule" and pause["inferenceId"] == "i000003"
    assert "None of your rules fits this board" in pause["prompt"]
    assert any("(rule work)" in line for line in harness.diagnostics)

    harness.driver.continueExecution()
    harness.settle()
    pause = harness.driver.pausedSnapshot
    assert pause["phase"] == "output" and pause["reason"] == "rule"
    assert "name: lone hidden neighbour" in pause["rawOutput"]
    assert "r000005" not in [rule["id"] for rule in harness.read(RULES)], "nothing is applied before Continue"

    harness.driver.continueExecution()
    harness.settle()
    assert harness.state.load("aibuddy/rules/r000005")["definition"]["name"] == "lone hidden neighbour"
    assert harness.driver.pausedSnapshot is None and len(harness.providerPrompts()) == 4


def test_rule_breakpoints_can_be_switched_off_and_on(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<norule>none fits</norule>", NEW_RULE, "<stop>done</stop>"])
    harness.driver.setBreakOnRuleWork(False).result(timeout=5)
    harness.settle()
    assert harness.read("aiBuddy.debug.debugger.describe@1")["ruleBreakpoints"] is False
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    assert harness.driver.pausedSnapshot is None and len(harness.providerPrompts()) == 4
    harness.driver.setBreakOnRuleWork(True).result(timeout=5)
    harness.settle()
    assert harness.driver.debug.breakOnRuleWork is True


def test_browser_toggles_rule_breakpoints_and_labels_rule_pauses(makeHarness, engine):
    protocol = None

    def invoke(target, arguments):
        nonlocal protocol
        protocol = protocol or sys.modules[type(h.channel).__module__.rsplit(".", 1)[0] + ".protocol"]
        status, _reply = h.channel.submit(protocol.Invocation(f"rule-{target}-{len(h.diagnostics)}", target,
                                                              arguments, None))
        assert status == 202
        h.bridge.pump()

    def drain():
        for _ in range(3):
            h.settle()
            h.bridge.pump()

    def track(name):
        snapshot = h.channel.snapshot(name)
        return snapshot["items"] if snapshot["style"] == "log" else snapshot["value"]

    seed, _opened = _openedRulesGame(engine)
    h = makeHarness(["<apply>1</apply>", "<norule>none fits</norule>", NEW_RULE], frontend=True)
    drain()
    assert track("aibuddy.loop")["ruleBreakpoints"] is True
    invoke("aiBuddy.intervene", {"capability": START, "payload": {"width": 5, "height": 5, "mines": 3, "seed": seed}})
    drain()
    paused = track("aibuddy.breakpoint")
    assert paused["reason"] == "rule" and paused["phase"] == "prompt"
    invoke("aiBuddy.ruleBreakpoints", {"enabled": False})
    drain()
    assert track("aibuddy.loop")["ruleBreakpoints"] is False
    game = track("aibuddy.game")
    assert game["play"] == "rules" and game["moves"][0]["ruleName"] == "opening"


# ---------------------------------------------------------------------------
# Developer authority and base rule seeding
# ---------------------------------------------------------------------------

def test_developer_pattern_rules_and_base_rules_are_seeded_once(makeHarness, engine):
    seed, _opened = _openedRulesGame(engine)
    harness = makeHarness(["<apply>1</apply>", "<stop>a</stop>", "<stop>b</stop>"], settings=NO_RULE_BREAKS)
    added = harness.developer("aiBuddy.debug.rule.add@1", {
        "scope": "minesweeper", "text": "name: safe two\naction: reveal\npattern:\n----\n#22#\n?R??"})
    rule = harness.state.load(f"aibuddy/rules/{added['ruleId']}")
    assert rule["definition"]["name"] == "safe two" and rule["editable"] is False
    with pytest.raises(ValueError, match="Invalid Minesweeper rule definition: the pattern needs a target"):
        harness.developer("aiBuddy.debug.rule.add@1", {"scope": "minesweeper", "text": "name: x\npattern:\n#1"})
    with pytest.raises(ValueError, match="revise it with a definition"):
        harness.developer("aiBuddy.debug.rule.change@1", {"ruleId": added["ruleId"], "action": "revise",
                                                          "text": "just prose"})
    harness.developer("aiBuddy.debug.rule.change@1", {"ruleId": added["ruleId"], "action": "revise",
                                                      "text": "name: safe two\npattern:\n.R"})
    assert harness.state.load(f"aibuddy/rules/{added['ruleId']}")["definition"]["grid"] == [".R"]

    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed})
    baseIds = [rule["origin"].get("baseId") for rule in harness.read(RULES, {"includeRetired": True})]
    assert baseIds.count("minesweeper.corner-one") == 1
    corner = next(rule for rule in harness.read(RULES) if rule["origin"].get("baseId") == "minesweeper.corner-one")
    harness.developer("aiBuddy.debug.rule.change@1", {"ruleId": corner["id"], "action": "retire"})
    harness.developer(START, {"width": 5, "height": 5, "mines": 3, "seed": seed + 1})
    baseIds = [rule["origin"].get("baseId") for rule in harness.read(RULES, {"includeRetired": True})]
    assert baseIds.count("minesweeper.corner-one") == 1, "a retired base rule is not recreated"
    assert "corner one" not in harness.providerPrompts()[-1]
    assert "safe two" in harness.providerPrompts()[0]
