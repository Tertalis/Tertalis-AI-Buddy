# file: tests/first_party/applications/aiBuddy/test_attemptContinuity.py ; version: 2
"""Increment 9a. Job boundaries, historical evidence and expression across lifecycle changes."""
from __future__ import annotations

import threading

import pytest

WORK = "aiBuddy.debug.work.change@1"
LIFE = "aiBuddy.debug.lifecycle.change@1"
WHY = "aiBuddy.debug.memory.provenance@1"
BREAKS = {"breakpointsAtStart": True}
OLD = "<remember>original</remember><say>obsolete</say><intend>unwanted</intend>"
NEW = "<remember>corrected</remember><say>updated</say>"


def _advance(h):
    h.driver.continueExecution().result(timeout=5)
    h.settle()


def _output(h):
    h.run("A")
    _advance(h)
    pause = h.driver.pausedSnapshot
    assert pause["phase"] == "output"
    return pause["pauseId"]


def _attempt(h, n=1):
    return h.read("aiBuddy.debug.record.describe@1", {"id": f"i{n:06d}"})


def test_coalesced_messages_share_a_silent_processing_opportunity(makeHarness):
    h = makeHarness(["No reply needed."])
    h.holdQueue()
    h.driver.submitInput("A")
    h.driver.submitInput("B")
    h.settle()
    work = h.work("w000001")
    assert _attempt(h)["amendmentSequence"] == work["amendmentSequence"] == 1
    assert _attempt(h)["inputs"]["experienceIds"] == ["e000001", "e000002"]
    assert h.read(WHY, {"id": "e000001"})["channel"] == "terminal"
    assert not h.spoken and len(h.providerPrompts()) == 1
    for key in work["inputExperienceIds"]:
        disposition = work["inputDispositions"][key]
        assert disposition["state"] == "processed" and disposition["inferenceId"] == "i000001"
        assert not disposition["speechRequested"]


def test_late_correction_replaces_generated_actions_and_rejects_old_controls(makeHarness):
    h = makeHarness([OLD, NEW], settings=BREAKS)
    pause = _output(h)
    h.driver.replaceOutput("<thinking>Edit.</thinking><say>edited</say>", pauseId=pause).result(timeout=5)
    h.run("B")
    original = _attempt(h)
    assert original["state"] == "superseded" and original["supersededFrom"] == "generated"
    assert "obsolete" in original["generatedOutput"] and "edited" in original["rawOutput"]
    assert original["inputs"]["experienceIds"] == ["e000001"]
    assert h.driver.pausedSnapshot["phase"] == "prompt"
    for stale in (h.driver.retryOutput(pauseId=pause), h.driver.followUp("why?", pauseId=pause),
                  h.driver.continueExecution(pauseId=pause)):
        with pytest.raises(Exception) as caught:
            stale.result(timeout=5)
        assert type(caught.value).__name__ == "StaleBreakpoint"
    h.continueRun()
    assert h.spoken == ["updated"] and h.state.load("aibuddy/work/sequence") == 1
    assert h.state.load("aibuddy/memories/sequence") == 1
    assert _attempt(h, 2)["inputs"]["experienceIds"] == ["e000001", "e000002"]
    assert h.work("w000001")["inputDispositions"]["e000002"]["inferenceId"] == "i000002"


@pytest.mark.parametrize("policy", ["finish", "cancel"])
def test_message_queued_during_stream_does_not_apply_old_actions(makeHarness, monkeypatch, policy):
    h = makeHarness([OLD, NEW], interruptPolicy=policy)
    h.settle()
    started, release = threading.Event(), threading.Event()
    append = h.driver.link.appendPartial

    def waitAtFirstDelta(text):
        append(text)
        if not started.is_set():
            started.set()
            assert release.wait(5)

    monkeypatch.setattr(h.driver.link, "appendPartial", waitAtFirstDelta)
    try:
        h.driver.submitInput("A")
        assert started.wait(5)
        h.driver.submitInput("B")
    finally:
        release.set()
    h.settle()
    assert _attempt(h)["state"] in ({"interrupted", "superseded"} if policy == "cancel" else {"superseded"})
    assert h.spoken == ["updated"] and h.state.load("aibuddy/memories/sequence") == 1
    assert h.state.load("aibuddy/work/sequence") == 1


def test_committed_speech_retains_its_own_sources_on_later_amendment(makeHarness):
    h = makeHarness(["<say>first</say><continue>more</continue>", NEW], settings=BREAKS)
    h.run("A")
    h.continueRun()
    assert h.spoken == ["first"]
    h.run("B")
    h.continueRun()
    assert h.spoken == ["first", "updated"]
    source = h.read(WHY, {"id": "e000002"})
    assert source["sourceBasis"] == "frozen-inputs"
    assert [row["text"] for row in source["sourceExperiences"]] == ["A"]
    assert h.work("w000001")["inputDispositions"]["e000001"]["inferenceId"] == "i000001"


@pytest.mark.parametrize("phase", ["prompt", "output"])
@pytest.mark.parametrize("action", ["suspend", "deactivate"])
def test_parked_attempt_allows_passive_work_and_resumes_once(makeHarness, phase, action):
    h = makeHarness(["<say>ready</say>", "Background."] if phase == "output" else ["Background.", "<say>ready</say>"],
                    settings=BREAKS)
    h.run("A")
    if phase == "output":
        _advance(h)
    old = h.driver.pausedSnapshot
    work = {"workId": "w000001"} if action == "suspend" else {}
    capability = WORK if work else LIFE
    h.developer(capability, {**work, "action": action})
    assert h.driver.pausedSnapshot is None
    h.driver.continueExecution(pauseId=old["pauseId"]).result(timeout=5)
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert h.driver.pausedSnapshot["workId"] != "w000001"
    h.continueRun()
    assert not h.spoken and h.driver.pausedSnapshot is None
    h.developer(capability, {**work, "action": "resume" if work else "activate"})
    resumed = h.driver.pausedSnapshot
    assert resumed["phase"] == phase and resumed["inferenceId"] == old["inferenceId"]
    assert resumed["pauseId"] != old["pauseId"]
    h.continueRun()
    assert h.spoken == ["ready"] and len(h.providerPrompts()) == 2


def test_abandon_after_generation_is_terminal_even_with_continue(makeHarness):
    h = makeHarness([OLD], settings=BREAKS)
    pause = _output(h)
    h.developer(WORK, {"workId": "w000001", "action": "abandon"})
    h.driver.continueExecution(pauseId=pause).result(timeout=5)
    h.settle()
    assert _attempt(h)["state"] == "superseded"
    assert h.work("w000001")["state"] == "abandoned"
    assert h.work("w000001")["inputDispositions"]["e000001"]["state"] == "abandoned"
    assert not h.spoken and h.state.load("aibuddy/memories/sequence") == 0
    assert h.state.load("aibuddy/work/sequence") == 1


def test_changed_purpose_discards_pending_output(makeHarness):
    h = makeHarness([OLD, NEW], settings=BREAKS)
    h.developer("aiBuddy.debug.work.add@1", {"kind": "task", "purpose": "initial question"})
    _advance(h)
    h.developer(WORK, {"workId": "w000001", "action": "amend", "purpose": "new question"})
    assert "new question" in h.driver.pausedSnapshot["prompt"]
    h.continueRun()
    assert h.spoken == ["updated"] and _attempt(h)["state"] == "superseded"


def test_unsubmitted_notices_reoffered_once_and_starvation_visible(makeHarness):
    h = makeHarness(["Done."], settings=BREAKS)
    h.run("A", "B", "C", "D")
    for n in range(1, 4):
        assert _attempt(h, n)["requeuedNoticeCount"] == 1
    assert len(_attempt(h, 4)["inputs"]["notices"]) == 1
    assert any("3 attempts displaced" in line for line in h.diagnostics)
    h.continueRun()
    assert h.state.load("aibuddy/lifecycle")["notices"] == []
    assert h.work("w000001")["supersessionsSinceProgress"] == 0


def test_superseded_format_error_is_acknowledged_without_applying_it(makeHarness):
    h = makeHarness([{"text": "<say>bad</say>", "verbatim": True}, NEW])
    h.run("A")
    pause = h.driver.pausedSnapshot
    h.run("B")
    assert h.driver.pausedSnapshot == pause and not h.spoken
    h.driver.retryOutput(pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    assert _attempt(h)["state"] == "superseded" and h.spoken == ["updated"]
    assert len(h.providerPrompts()) == 2


def test_deactivation_between_fragments_holds_delivery_through_restart(makeHarness):
    h = makeHarness(["<say>one</say><say>two</say>"])
    applicationId = h.runtime.applicationRun.application.applicationId

    def speak(text):
        h.spoken.append(text)
        if text == "one":
            h.driver.developerJob(LIFE, {"action": "deactivate"})

    h.driver.events.speak = speak
    h.run("A")
    assert h.spoken == ["one"] and h.state.load("aibuddy/outbox/delivered") == 1
    assert h.state.load("aibuddy/experiences/e000003")["deliveryState"] == "pending"
    h.runtime.saveApplication()
    h.close()
    restored = makeHarness([], applicationId=applicationId)
    restored.settle()
    assert not restored.spoken
    restored.developer(LIFE, {"action": "activate"})
    assert restored.spoken == ["two"]
    assert restored.state.load("aibuddy/experiences/e000003")["deliveryState"] == "delivered"


def test_restore_detects_old_generated_work_with_late_input(makeHarness):
    h = makeHarness([OLD], settings=BREAKS)
    _output(h)
    applicationId = h.runtime.applicationRun.application.applicationId
    tx = h.state.openTransaction()
    record = tx.load("aibuddy/inferences/i000001")
    work = tx.load("aibuddy/work/w000001")
    tx.set("aibuddy/inferences/i000001", {k: v for k, v in record.items() if k != "amendmentSequence"})
    legacy = {k: v for k, v in work.items() if k not in ("amendmentSequence", "inputDispositions")}
    tx.set("aibuddy/work/w000001", {**legacy, "inputExperienceIds": ["e000001", "e000002"]})
    tx.set("aibuddy/experiences/sequence", 2)
    tx.set("aibuddy/experiences/e000002", {"kind": "user-message", "id": "e000002", "text": "B",
                                           "receivedAt": h.clock(), "source": "terminal"})
    tx.commit()
    h.runtime.saveApplication()
    h.close()
    restored = makeHarness([NEW], applicationId=applicationId)
    restored.settle()
    assert _attempt(restored)["supersededBy"] == "restored-amendment"
    assert restored.spoken == ["updated"]
    assert restored.read(WHY, {"id": "e000002"})["channel"] == "unknown"
    assert _attempt(restored, 2)["inputs"]["experienceIds"] == ["e000001", "e000002"]
