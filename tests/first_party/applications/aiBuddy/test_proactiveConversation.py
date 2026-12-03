"""Timed, delivery-counted conversation, bounded silence and user handoff."""
from __future__ import annotations

import pytest
import threading

STATUS = "aiBuddy.debug.status@1"
LIFECYCLE = "aiBuddy.debug.lifecycle.change@1"
PROACTIVE = {"proactive": {"enabled": True}}


@pytest.mark.parametrize("acknowledge", ["continueExecution", "retryOutput"])
def test_superseded_format_error_requires_acknowledgement_after_restart(makeHarness, acknowledge):
    h = makeHarness([{"verbatim": True, "text": "invalid"}], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    oldPause = h.driver.pausedSnapshot
    h.run("I am here")
    applicationId = h.runtime.applicationRun.application.applicationId
    h.runtime.saveApplication()
    h.close()

    h = makeHarness(["<say>answer</say>"], applicationId=applicationId, settings=PROACTIVE)
    h.settle()
    pause = h.driver.pausedSnapshot
    assert pause["formatError"] and pause["pauseId"] != oldPause["pauseId"]
    assert pause["inferenceId"] == oldPause["inferenceId"]
    before = len(h.providerPrompts())
    assert before == 1 and not h.spoken
    getattr(h.driver, acknowledge)(pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    assert h.spoken == ["answer"] and len(h.providerPrompts()) == before + 1
    h.runtime.saveApplication()
    h.close()

    h = makeHarness([], applicationId=applicationId, settings=PROACTIVE)
    h.settle()
    assert not h.driver.pausedSnapshot and len(h.providerPrompts()) == before + 1


def test_invalid_proactive_output_holds_through_input_and_timer_wakes(makeHarness):
    h = makeHarness([{"verbatim": True, "text": "invalid"}, "<say>answer</say>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    pause = h.driver.pausedSnapshot
    assert pause["formatError"]
    h.run("I am here")
    tick(h, 300)
    assert h.driver.pausedSnapshot["pauseId"] == pause["pauseId"]
    assert len(h.providerPrompts()) == 1 and not h.spoken
    h.driver.continueExecution(pauseId=pause["pauseId"])
    h.settle()
    assert h.spoken == ["answer"]


def episode(h):
    return h.read(STATUS)["conversation"]


def tick(h, seconds):
    h.advance(seconds)
    h.settle()


def test_five_delivered_initiations_including_closing_then_rest(makeHarness):
    h = makeHarness([f"<say>opening {n}</say><say>chunk {n}</say><continue>evade spacing</continue>"
                     "<intend>evade cap</intend><activity>minesweeper</activity>" for n in range(5)], settings=PROACTIVE)
    h.settle()
    assert h.spoken == [] and episode(h)["state"] == "waiting"
    tick(h, 14)
    assert not h.providerPrompts()
    tick(h, 1)
    assert h.spoken == ["opening 0", "chunk 0"]
    assert episode(h)["delivered"] == 1
    for n in range(1, 5):
        tick(h, 59)
        assert len(h.providerPrompts()) == n
        tick(h, 1)
        assert episode(h)["delivered"] == n + 1
    assert len(h.spoken) == 10
    assert h.read(STATUS)["lifecycle"]["state"] == "resting"
    assert episode(h)["state"] == "exhausted"
    assert "This is the final initiation" in h.providerPrompts()[-1]
    assert "Earlier unanswered initiation" in h.providerPrompts()[1]
    assert all("initiate-conversation" not in item["kind"] for item in h.read(STATUS)["openWork"])
    tick(h, 3600)
    assert len(h.providerPrompts()) == 5


@pytest.mark.parametrize("action", ["rest", "deactivate"])
def test_no_self_wake_or_idle_inference_during_explicit_rest(makeHarness, action):
    h = makeHarness([], settings=PROACTIVE)
    h.settle()
    h.developer(LIFECYCLE, {"action": action})
    tick(h, 3600)
    assert not h.providerPrompts()


def test_internal_steps_do_not_count_but_silent_attempt_is_bounded(makeHarness):
    h = makeHarness(["<recall>topic</recall><continue>consider</continue>"] * 8,
                    settings=PROACTIVE, memory={"maxContinuations": 2})
    h.settle()
    tick(h, 15)
    assert len(h.providerPrompts()) == 3
    assert not h.spoken and episode(h)["delivered"] == 0
    assert h.read(STATUS)["lifecycle"]["state"] == "resting"
    tick(h, 600)
    assert len(h.providerPrompts()) == 3


def test_recall_then_speech_is_one_initiation_and_early_rest_waits_for_delivery(makeHarness):
    h = makeHarness(["<recall>topic</recall>", "<say>hello</say><rest>quiet</rest>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    assert h.spoken == ["hello"] and len(h.providerPrompts()) == 2
    assert episode(h)["delivered"] == 1
    assert h.read(STATUS)["lifecycle"]["state"] == "resting"


def test_failed_delivery_holds_budget_and_user_reply_suppresses_unsent_chunks(makeHarness):
    h = makeHarness(["<say>hello</say><say>obsolete</say>", "<say>user reply</say>"], settings=PROACTIVE)
    h.settle()
    original = h.driver.events.speak

    def fail(_text):
        raise OSError("not delivered")

    h.driver.events.speak = fail
    tick(h, 15)
    assert not h.spoken and episode(h)["delivered"] == 0
    assert episode(h)["state"] == "delivery"
    tick(h, 180)
    assert len(h.providerPrompts()) == 1
    h.driver.events.speak = original
    h.run("I'm here")
    assert h.spoken == ["user reply"]
    assert episode(h)["delivered"] == 0
    assert h.state.load("aibuddy/experiences/e000001")["deliveryState"] == "suppressed"
    assert "do not assume the user received it" in h.providerPrompts()[-1]


def test_input_from_first_speech_callback_suppresses_remaining_chunks_and_rest(makeHarness):
    h = makeHarness(["<say>opening</say><say>goodbye</say>", "<say>glad you're here</say>"],
                    settings={"proactive": {"enabled": True, "maxInitiations": 1}})
    h.settle()

    def speak(text):
        h.spoken.append(text)
        if text == "opening":
            h.driver.submitInput("hello")

    h.driver.events.speak = speak
    tick(h, 15)
    assert h.spoken == ["opening", "glad you're here"]
    assert h.state.load("aibuddy/experiences/e000001")["deliveryState"] == "delivered"
    assert h.state.load("aibuddy/experiences/e000002")["deliveryState"] == "suppressed"
    assert h.read(STATUS)["lifecycle"]["state"] == "active"
    assert episode(h)["delivered"] == 0


def test_future_periodic_work_does_not_block_initiation_but_due_work_precedes_it(makeHarness):
    h = makeHarness(["<say>hello</say>"], settings={**PROACTIVE, "periodic": [{"name": "check", "everySeconds": 600}]})
    h.settle()
    tick(h, 15)
    assert h.spoken == ["hello"]
    assert any(item["kind"] == "periodic-check" for item in h.read(STATUS)["openWork"])


def test_restart_retains_count_and_deadline_and_duplicate_ack_does_not_count(makeHarness):
    h = makeHarness(["<say>one</say>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    before = episode(h)
    h.developer("aiBuddy.outbox.acknowledge@1", {"throughId": "o000001"})
    assert episode(h)["delivered"] == 1
    applicationId = h.runtime.applicationRun.application.applicationId
    h.close()
    restored = makeHarness(["<say>two</say>"], applicationId=applicationId, settings=PROACTIVE)
    restored.settle()
    assert episode(restored) == before
    tick(restored, 74)
    assert not restored.spoken
    tick(restored, 1)
    assert restored.spoken == ["two"] and episode(restored)["delivered"] == 2


def test_user_reply_at_prompt_breakpoint_supersedes_proactive_work(makeHarness):
    h = makeHarness(["<say>answer</say>"], settings={**PROACTIVE, "breakpointsAtStart": True})
    h.settle()
    tick(h, 15)
    assert h.driver.pausedSnapshot["phase"] == "prompt"
    h.run("hello")
    assert "hello" in h.driver.pausedSnapshot["prompt"]
    h.continueRun()
    assert h.spoken == ["answer"]


def test_invalid_proactive_output_pauses_and_retry_preserves_budget(makeHarness):
    h = makeHarness([{"verbatim": True, "text": "bad"}, "<say>repaired</say>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    assert h.driver.pausedSnapshot["formatError"]
    assert not h.spoken and episode(h)["delivered"] == 0
    h.driver.retryOutput()
    h.settle()
    assert h.spoken == ["repaired"] and episode(h)["delivered"] == 1


@pytest.mark.parametrize("interruptPolicy", ["finish", "cancel"])
def test_user_input_during_generation_discards_obsolete_initiation(makeHarness, monkeypatch, interruptPolicy):
    h = makeHarness(["<say>obsolete</say><rest>alone</rest>", "<say>answer</say>"],
                    settings=PROACTIVE, interruptPolicy=interruptPolicy)
    h.settle()
    started, release = threading.Event(), threading.Event()
    original = h.driver.link.appendPartial

    def append(text):
        original(text)
        if h.driver.link.runningInference == "i000001" and not started.is_set():
            started.set()
            assert release.wait(5)

    monkeypatch.setattr(h.driver.link, "appendPartial", append)
    try:
        h.advance(15)
        assert started.wait(5)
        h.driver.submitInput("I'm here")
    finally:
        release.set()
    h.settle()
    assert "obsolete" not in h.spoken
    assert h.spoken == ["answer"]
    assert h.read(STATUS)["lifecycle"]["state"] == "active"
    assert episode(h)["delivered"] == 0


def test_background_work_wins_at_shared_deadline_and_retains_spacing(makeHarness):
    h = makeHarness(["<say>one</say>", "<remember>background</remember>", "<say>two</say>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert len(h.providerPrompts()) == 2
    tick(h, 15)
    assert h.spoken == ["one"], "background work cannot shorten the 60-second spacing"
    tick(h, 45)
    assert h.spoken == ["one", "two"]


def test_ordinary_work_at_first_deadline_precedes_conversation(makeHarness):
    h = makeHarness(["<say>task</say>", "<say>opening</say>"], settings=PROACTIVE)
    h.settle()
    h.developer("aiBuddy.debug.work.add@1", {"kind": "task", "purpose": "urgent task", "notBeforeSeconds": 15})
    tick(h, 15)
    assert h.spoken == ["task"]
    tick(h, 15)
    assert h.spoken == ["task", "opening"]


def test_unacknowledged_turn_survives_restart_without_double_budget(makeHarness):
    h = makeHarness(["<say>one</say>"], settings=PROACTIVE)
    h.settle()
    original = h.runtime.runJob

    def refuse(capabilityId, payload=None, *, job=None):
        if capabilityId == "aiBuddy.outbox.acknowledge@1":
            raise RuntimeError("no ack")
        return original(capabilityId, payload, job=job)

    h.runtime.runJob = refuse
    tick(h, 15)
    assert episode(h)["state"] == "delivery" and episode(h)["delivered"] == 0
    applicationId = h.runtime.applicationRun.application.applicationId
    h.close()
    restored = makeHarness([], settings=PROACTIVE, applicationId=applicationId)
    restored.settle()
    assert restored.spoken == ["one"]  # existing at-least-once transport contract
    assert episode(restored)["delivered"] == 1
    assert not restored.finished


def test_exhaustion_survives_restart_and_explicit_wake_starts_new_episode(makeHarness):
    settings = {"proactive": {"enabled": True, "maxInitiations": 1}}
    h = makeHarness(["<say>closing</say>"], settings=settings)
    h.settle()
    tick(h, 15)
    applicationId = h.runtime.applicationRun.application.applicationId
    h.close()
    restored = makeHarness(["<say>new closing</say>"], settings=settings, applicationId=applicationId)
    restored.settle()
    tick(restored, 3600)
    assert not restored.spoken and episode(restored)["delivered"] == 1
    restored.developer(LIFECYCLE, {"action": "wake"})
    tick(restored, 15)
    assert restored.spoken == ["new closing"] and episode(restored)["delivered"] == 1


def test_paused_buddy_does_not_initiate_and_explicit_rest_clears_proactive_pause(makeHarness):
    h = makeHarness([], settings={**PROACTIVE, "breakpointsAtStart": True})
    h.settle()
    h.driver.pause()
    h.settle()
    tick(h, 60)
    assert not h.driver.pausedSnapshot and not h.providerPrompts()
    h.driver.continueExecution()
    h.settle()
    assert h.driver.pausedSnapshot["phase"] == "prompt"
    h.developer(LIFECYCLE, {"action": "rest"})
    assert not h.driver.pausedSnapshot
    tick(h, 60)
    assert not h.providerPrompts()


@pytest.mark.parametrize("override", [{"intervalSeconds": 0}, {"maxInitiations": True},
                                       {"initialDelaySeconds": float("inf")}, {"unknown": 1}])
def test_invalid_policy_is_rejected_at_start(makeHarness, override):
    with pytest.raises((ValueError, RuntimeError), match="proactive|conversation"):
        makeHarness([], settings={"proactive": override})


def test_provider_failure_ends_episode_without_repeated_attempts(makeHarness):
    h = makeHarness([{"fail": "offline"}], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    assert episode(h)["state"] == "exhausted" and episode(h)["delivered"] == 0
    assert h.read(STATUS)["lifecycle"]["state"] == "resting"
    tick(h, 600)
    assert len(h.providerPrompts()) == 1


def test_disabling_feature_on_restart_discards_pending_initiation(makeHarness):
    h = makeHarness([], settings={**PROACTIVE, "breakpointsAtStart": True})
    h.settle()
    tick(h, 15)
    applicationId = h.runtime.applicationRun.application.applicationId
    h.close()
    restored = makeHarness([], applicationId=applicationId)
    restored.settle()
    assert episode(restored) is None and not restored.providerPrompts()


def composing(h, active=True, clientId="browser-one"):
    future = h.driver.setComposition(clientId, active)
    h.settle()
    return future.result(timeout=5)


def test_draft_heartbeats_hold_next_initiation_without_resetting_count(makeHarness):
    h = makeHarness(["<say>one</say>", "<say>two</say>"], settings=PROACTIVE)
    h.settle()
    tick(h, 15)
    for _ in range(10):
        composing(h)
        tick(h, 10)
    assert h.spoken == ["one"] and episode(h)["delivered"] == 1
    assert h.read(STATUS)["experiences"] == 1
    composing(h, False)
    tick(h, 14)
    assert h.spoken == ["one"]
    tick(h, 1)
    assert h.spoken == ["one", "two"] and episode(h)["delivered"] == 2


def test_disconnected_draft_lease_expires_and_another_browser_cannot_clear_it(makeHarness):
    h = makeHarness(["<say>opening</say>"], settings=PROACTIVE)
    h.settle()
    composing(h)
    composing(h, False, "another-browser")
    tick(h, 44)
    assert not h.providerPrompts()
    tick(h, 1)
    assert not h.read(STATUS)["composingUntil"]
    tick(h, 15)
    assert h.spoken == ["opening"]


def test_draft_does_not_block_normal_response_or_wake_rest(makeHarness):
    h = makeHarness(["<say>answer</say><rest>done</rest>"], settings=PROACTIVE)
    h.settle()
    composing(h)
    h.run("hello")
    assert h.spoken == ["answer"]
    composing(h)
    tick(h, 120)
    assert h.read(STATUS)["lifecycle"]["state"] == "resting" and len(h.providerPrompts()) == 1


def test_draft_during_generation_holds_output_until_user_sends(makeHarness, monkeypatch):
    h = makeHarness(["<say>obsolete</say>", "<say>answer</say>"], settings=PROACTIVE)
    h.settle()
    started, release = threading.Event(), threading.Event()
    original = h.driver.link.appendPartial

    def append(text):
        original(text)
        if h.driver.link.runningInference == "i000001" and not started.is_set():
            started.set()
            assert release.wait(5)

    monkeypatch.setattr(h.driver.link, "appendPartial", append)
    try:
        h.advance(15)
        assert started.wait(5)
        h.driver.setComposition("browser-one", True)
    finally:
        release.set()
    h.settle()
    assert not h.spoken and episode(h)["delivered"] == 0
    h.run("hello")
    assert h.spoken == ["answer"]


def test_composition_from_speech_callback_holds_remaining_fragments(makeHarness):
    h = makeHarness(["<say>opening</say><say>follow-up</say>", "<say>answer</say>"], settings=PROACTIVE)
    h.settle()

    def speak(text):
        h.spoken.append(text)
        if text == "opening":
            h.driver.setComposition("browser-one", True)

    h.driver.events.speak = speak
    tick(h, 15)
    assert h.spoken == ["opening"] and episode(h)["delivered"] == 0
    h.run("hello")
    assert h.spoken == ["opening", "answer"]


def test_saved_composition_does_not_hold_a_new_run(makeHarness):
    h = makeHarness([], settings=PROACTIVE)
    h.settle()
    composing(h)
    h.runtime.saveApplication()
    applicationId = h.runtime.applicationRun.application.applicationId
    h.close()
    restored = makeHarness(["<say>opening</say>"], applicationId=applicationId, settings=PROACTIVE)
    restored.settle()
    assert not restored.read(STATUS)["composingUntil"]
    tick(restored, 15)
    assert restored.spoken == ["opening"]
