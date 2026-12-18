# file: tests/first_party/applications/aiBuddy/test_checkpointG.py ; version: 6
"""Checkpoint G: browser frontend - the bridge maps Invocations to the loop and loop events to tracks.

HTTP and browser behaviour of frontend.host/frontend.kit are platform-tested;
here the channel is driven directly and the executor is settled before each check.
"""
from __future__ import annotations

import sys
from itertools import count

import pytest

_ids = count(1)


def invoke(harness, target, arguments=None, expect=None):
    """Submits one Invocation as the host would after HTTP intake; returns its id."""
    protocol = sys.modules[type(harness.channel).__module__.rsplit(".", 1)[0] + ".protocol"]
    invocationId = f"t-{next(_ids)}"
    status, _reply = harness.channel.submit(protocol.Invocation(invocationId, target, arguments or {}, expect))
    assert status == 202
    harness.bridge.pump()
    return invocationId


def outcome(harness, invocationId):
    """The Result/FlowError published for an Invocation, or None while pending."""
    items = harness.channel.snapshot("flow.invocations")["items"]
    return next((item for item in items if item["invocationId"] == invocationId), None)


def track(harness, name):
    snapshot = harness.channel.snapshot(name)
    return snapshot["items"] if snapshot["style"] == "log" else snapshot["value"]


def drain(harness):
    """Settles the loop and lets the bridge publish what changed (status refresh included)."""
    for _ in range(3):              # a status refresh issued by one pump is answered by the next settle
        harness.settle()
        harness.bridge.pump()


def test_browser_composition_holds_initiation_without_recording_a_message(makeHarness):
    h = makeHarness([], frontend=True, settings={"proactive": {"enabled": True}})
    drain(h)
    typing = invoke(h, "aiBuddy.composition", {"clientId": "browser", "active": True})
    drain(h)
    assert outcome(h, typing)["value"]["composingUntil"]
    h.advance(30)
    drain(h)
    assert not h.providerPrompts() and not track(h, "aibuddy.conversation")
    assert track(h, "aibuddy.status")["buddy"]["experiences"] == 0
    cleared = invoke(h, "aiBuddy.composition", {"clientId": "browser", "active": False})
    drain(h)
    assert outcome(h, cleared)["role"] == "result"


def test_browser_composition_rejects_invalid_presence(makeHarness):
    h = makeHarness([], frontend=True)
    bad = invoke(h, "aiBuddy.composition", {"clientId": "browser", "active": "yes"})
    assert outcome(h, bad)["role"] == "flowError"
    assert not h.read("aiBuddy.debug.status@1")["composingUntil"]


def test_messages_from_the_browser_reach_ai_buddy_and_the_conversation_track(makeHarness):
    h = makeHarness(["<say>Hello from Buddy</say>"], frontend=True)
    said = invoke(h, "aiBuddy.say", {"text": "Hi there"})
    assert outcome(h, said) == {"role": "result", "invocationId": said, "value": {"queued": True}}
    drain(h)
    assert h.state.load("aibuddy/experiences/e000001")["source"] == "browser"
    conversation = track(h, "aibuddy.conversation")
    assert [(item["from"], item["text"]) for item in conversation] == [("user", "Hi there"), ("buddy", "Hello from Buddy")]
    assert h.spoken == ["Hello from Buddy"], "terminal events still fire"
    assert any("input recorded" in item["text"] for item in track(h, "aibuddy.diagnostics"))
    assert track(h, "aibuddy.inference")["last"]["state"] == "completed"
    assert track(h, "aibuddy.status")["buddy"]["experiences"] >= 1
    assert track(h, "aibuddy.loop") == {"busy": False, "quiescent": False, "paused": False, "breakpoints": False,
                                        "ruleBreakpoints": True, "interruptPolicy": "finish", "phase": "idle"}


def test_breakpoints_from_the_browser_carry_pause_ids_and_reject_stale_actions(makeHarness):
    h = makeHarness(["<say>original</say>"], frontend=True)
    invoke(h, "aiBuddy.breakpoints", {"enabled": True})
    invoke(h, "aiBuddy.say", {"text": "Hi"})
    drain(h)
    pause = track(h, "aibuddy.breakpoint")
    assert pause["phase"] == "prompt" and pause["pauseId"] and "Hi" in pause["text"]

    edited = invoke(h, "aiBuddy.replacePrompt", {"text": "EDITED PROMPT"}, {"pause": pause["pauseId"]})
    drain(h)
    assert outcome(h, edited)["value"] == {"replaced": "prompt"}
    assert track(h, "aibuddy.breakpoint")["text"] == "EDITED PROMPT"

    resumed = invoke(h, "aiBuddy.continue", {}, {"pause": pause["pauseId"]})
    drain(h)
    assert outcome(h, resumed)["role"] == "result"
    assert h.providerPrompts()[-1] == "EDITED PROMPT"
    output = track(h, "aibuddy.breakpoint")
    assert output["phase"] == "output" and output["pauseId"] != pause["pauseId"]

    stale = invoke(h, "aiBuddy.continue", {}, {"pause": pause["pauseId"]})
    drain(h)
    assert outcome(h, stale)["code"] == "conflict"
    assert track(h, "aibuddy.breakpoint")["pauseId"] == output["pauseId"], "a stale action changes nothing"

    resumed = invoke(h, "aiBuddy.continue",
                     {"editedOutput": "<thinking>Choose a greeting.</thinking><say>replaced</say>"},
                     {"pause": output["pauseId"]})
    drain(h)
    assert outcome(h, resumed)["value"] == {"continued": True}
    assert track(h, "aibuddy.breakpoint") is None
    assert track(h, "aibuddy.conversation")[-1]["text"] == "replaced"


def test_a_breakpoint_made_stale_by_a_developer_change_is_cleared_not_failed(makeHarness):
    """Recorded defect: continuing a paused inference that was superseded stopped the loop."""
    h = makeHarness(["<say>never used</say>", "<say>later</say>"], frontend=True)
    h.driver.setBreakBeforeInference(True)
    h.run("Start something")
    pause = h.driver.pausedSnapshot
    assert pause and pause["phase"] == "prompt"
    abandoned = invoke(h, "aiBuddy.intervene", {"capability": "aiBuddy.debug.work.change@1",
                                                "payload": {"workId": pause["workId"], "action": "abandon"}})
    drain(h)
    assert outcome(h, abandoned)["role"] == "result"
    resumed = invoke(h, "aiBuddy.continue", {}, {"pause": pause["pauseId"]})
    drain(h)
    assert outcome(h, resumed)["value"] == {"continued": True, "stale": True}
    assert not h.driver.debug.paused and h.driver.pausedSnapshot is None
    assert not any("driver paused" in text for text in h.diagnostics)
    assert any("is stale" in text for text in h.diagnostics)


def test_terminal_continue_on_a_stale_breakpoint_no_longer_stops_the_loop(makeHarness):
    h = makeHarness(["<say>never used</say>"])
    h.driver.setBreakBeforeInference(True)
    h.run("Start something")
    pause = h.driver.pausedSnapshot
    h.developer("aiBuddy.debug.work.change@1", {"workId": pause["workId"], "action": "abandon"})
    h.driver.continueExecution()
    h.settle()
    assert not h.driver.debug.paused
    assert not any("driver paused" in text for text in h.diagnostics)


def test_reads_and_interventions_are_limited_to_the_allow_lists(makeHarness):
    h = makeHarness([], frontend=True)
    read = invoke(h, "aiBuddy.read", {"capability": "aiBuddy.debug.personality.describe@1"})
    refused = invoke(h, "aiBuddy.read", {"capability": "aiBuddy.cycle.execute@1"})
    refusedJob = invoke(h, "aiBuddy.intervene", {"capability": "aiBuddy.outbox.acknowledge@1", "payload": {}})
    unknown = invoke(h, "aiBuddy.format", {})
    badExpect = invoke(h, "aiBuddy.continue", {}, {"other": 1})
    badText = invoke(h, "aiBuddy.say", {"text": "   "})
    drain(h)
    assert outcome(h, read)["value"]["name"] == "Buddy"
    assert outcome(h, refused)["code"] == outcome(h, refusedJob)["code"] == "forbidden-target"
    assert outcome(h, unknown)["code"] == "unknown-target"
    assert outcome(h, badExpect)["code"] == "invalid-expectation"
    assert outcome(h, badText)["code"] == "invalid-arguments"


def test_interventions_run_as_jobs_and_failures_become_flow_errors(makeHarness):
    h = makeHarness([], frontend=True)
    added = invoke(h, "aiBuddy.intervene", {"capability": "aiBuddy.debug.work.add@1",
                                            "payload": {"kind": "task", "purpose": "Tidy up"}})
    broken = invoke(h, "aiBuddy.intervene", {"capability": "aiBuddy.debug.rule.change@1",
                                             "payload": {"ruleId": "r999999", "action": "retire"}})
    drain(h)
    assert outcome(h, added)["role"] == "result"
    failure = outcome(h, broken)
    assert failure["role"] == "flowError" and failure["code"] == "failed"
    assert not h.driver.debug.paused, "a failed developer intervention does not stop the loop"


def test_game_track_follows_minesweeper(makeHarness):
    h = makeHarness(["<say>Let me look at the board.</say>"], frontend=True)
    assert track(h, "aibuddy.game") is None
    invoke(h, "aiBuddy.intervene", {"capability": "aiBuddy.debug.game.start@1",
                                    "payload": {"width": 4, "height": 4, "mines": 2, "seed": 7}})
    drain(h)
    game = track(h, "aibuddy.game")
    assert game["status"] == "in-progress" and len(game["board"]) == 5  # header row + 4 rows


def test_loop_controls_publish_flags_immediately(makeHarness):
    h = makeHarness([], frontend=True)
    invoke(h, "aiBuddy.pause")
    h.settle()
    h.bridge.pump()
    assert track(h, "aibuddy.loop")["paused"] is True
    interrupted = invoke(h, "aiBuddy.interrupt")
    assert outcome(h, interrupted)["value"] == {"interrupted": False}


@pytest.mark.parametrize("frontend", [False, True])
def test_without_a_browser_the_buddy_behaves_the_same(makeHarness, frontend):
    h = makeHarness(["<say>same</say>"], frontend=frontend)
    h.run("Hello")
    assert h.spoken == ["same"]


def test_inference_history_is_bounded_summaries_and_details_load_on_demand(makeHarness, scriptResponse):
    h = makeHarness(["<say>original</say>"], frontend=True)
    tracks = {item["name"]: item for item in h.channel.describeTracks()}
    assert tracks["aibuddy.inferences"] == {"name": "aibuddy.inferences", "style": "log", "maxItems": 200}
    invoke(h, "aiBuddy.breakpoints", {"enabled": True})
    invoke(h, "aiBuddy.say", {"text": "Hi"})
    drain(h)
    pause = track(h, "aibuddy.breakpoint")
    invoke(h, "aiBuddy.replacePrompt", {"text": "EDITED PROMPT"}, {"pause": pause["pauseId"]})
    invoke(h, "aiBuddy.continue", {}, {"pause": pause["pauseId"]})
    drain(h)
    output = track(h, "aibuddy.breakpoint")
    invoke(h, "aiBuddy.replaceOutput", {"text": "<thinking>Choose a greeting.</thinking><say>replaced</say>"}, {"pause": output["pauseId"]})
    invoke(h, "aiBuddy.continue", {}, {"pause": output["pauseId"]})
    drain(h)
    (summary,) = track(h, "aibuddy.inferences")
    assert summary["id"] == pause["inferenceId"] and summary["state"] == "completed"
    assert summary["promptEdited"] is True and summary["outputEdited"] is True
    assert not {"prompt", "builtPrompt", "rawOutput", "generatedOutput"} & set(summary), "no prompts in the list"
    assert track(h, "aibuddy.inference")["last"] == summary
    details = invoke(h, "aiBuddy.read", {"capability": "aiBuddy.debug.record.describe@1", "payload": {"id": summary["id"]}})
    drain(h)
    record = outcome(h, details)["value"]
    assert record["submittedPrompt"] == "EDITED PROMPT" and record["builtPrompt"] != "EDITED PROMPT"
    assert record["generatedOutput"] == scriptResponse("<say>original</say>")
    assert record["rawOutput"] == "<thinking>Choose a greeting.</thinking><say>replaced</say>"


def test_inference_history_keeps_only_the_most_recent(makeHarness, monkeypatch):
    monkeypatch.setattr(sys.modules["aiBuddyFrontendBridge"], "INFERENCE_HISTORY", 3)
    h = makeHarness([f"<say>reply {n}</say>" for n in range(5)], frontend=True)
    for n in range(5):
        h.run(f"message {n}")
    h.bridge.pump()
    ids = [item["id"] for item in track(h, "aibuddy.inferences")]
    assert len(ids) == 3 and ids == sorted(ids) and ids[-1] == track(h, "aibuddy.inference")["last"]["id"]


def test_prompt_reload_browser_result_commits_and_invalid_candidate_preserves_active(makeHarness, tmp_path):
    import json

    path = tmp_path / "prompt-overrides.json5"

    def edit(parts):
        path.write_text(json.dumps({"format": "aibuddy.prompt-template@2", "parts": parts}), encoding="utf-8")

    edit({"introduction": "Original browser prompt"})
    h = makeHarness(["<say>ok</say>"], frontend=True, settings={"promptOverrides": str(path)})
    read = {"capability": "aiBuddy.debug.prompt.describe@1"}
    reload = {"capability": "aiBuddy.debug.prompt.reload@1", "payload": {}}
    originalId = invoke(h, "aiBuddy.read", read)
    drain(h)
    original = outcome(h, originalId)["value"]
    invoke(h, "aiBuddy.breakpoints", {"enabled": True})
    invoke(h, "aiBuddy.say", {"text": "First"})
    drain(h)
    pause = track(h, "aibuddy.breakpoint")
    assert "Original browser prompt" in pause["text"]
    edit({"thinkingProtocol": []})
    rejected = invoke(h, "aiBuddy.intervene", reload)
    drain(h)
    assert outcome(h, rejected)["role"] == "flowError"
    unchanged = invoke(h, "aiBuddy.read", read)
    drain(h)
    assert outcome(h, unchanged)["value"] == original

    edit({"introduction": "Revised browser prompt"})
    accepted = invoke(h, "aiBuddy.intervene", reload)
    drain(h)
    result = outcome(h, accepted)
    assert result["role"] == "result"
    assert result["value"]["revision"] == original["revision"] + 1
    described = invoke(h, "aiBuddy.read", read)
    drain(h)
    assert outcome(h, described)["value"] == result["value"]
    assert track(h, "aibuddy.breakpoint") == pause


def test_browser_prompt_preview_frozen_and_fresh_reads_do_not_intervene(makeHarness):
    h = makeHarness([], frontend=True)
    h.driver.setBreakBeforeInference(True)
    h.run("inspect me")
    drain(h)
    before = h.state.snapshot()
    capability = "aiBuddy.debug.prompt.preview@1"
    frozenId = invoke(h, "aiBuddy.read", {"capability": capability, "payload": {}})
    drain(h)
    frozen = outcome(h, frozenId)["value"]
    assert frozen["mode"] == "frozen"
    assert frozen["prompt"] == track(h, "aibuddy.breakpoint")["text"]
    freshId = invoke(h, "aiBuddy.read", {"capability": capability, "payload": {"workId": frozen["workId"]}})
    drain(h)
    fresh = outcome(h, freshId)["value"]
    assert fresh["mode"] == "fresh-current-state"
    assert "inspect me" in fresh["prompt"] and fresh["rendering"]["composition"]
    deniedId = invoke(h, "aiBuddy.intervene", {"capability": capability, "payload": {}})
    drain(h)
    assert outcome(h, deniedId)["code"] == "forbidden-target"
    assert h.state.snapshot() == before and not h.providerPrompts()
