# file: tests/first_party/applications/aiBuddy/test_breakpointFollowUp.py ; version: 1
"""Breakpoint interventions: Continue with an edited prompt, follow-up
conversations about a response, using a follow-up reply, and Accept anyway.

A follow-up sends the whole conversation (prompt as submitted, the model's
response, earlier follow-up turns, the new message) as one message list. Its
reply is shown and never acted on unless the developer uses it; the turns stay
in the inference record and never reach later prompts.
"""
from __future__ import annotations

import sys
import time

import pytest

GOOD = "<thinking>Reply to the greeting.</thinking><say>Hello</say>"


def raw(text):
    return {"text": text, "verbatim": True}


def _messages(harness, index):
    """The message list of the index-th provider call (a follow-up)."""
    prompt = harness.providerPrompts()[index]
    assert isinstance(prompt, list), "a follow-up is sent as a message list"
    return [(message["role"], message["content"]) for message in prompt]


def _pausedAtOutput(harness, responses, *, settings=None):
    harness = harness(responses, settings={"breakpointsAtStart": True, **(settings or {})})
    harness.run("hello")
    harness.driver.continueExecution().result(timeout=5)   # past the prompt breakpoint
    harness.settle()
    pause = harness.driver.pausedSnapshot
    assert pause["phase"] == "output"
    return harness, pause


def test_continue_sends_an_edited_prompt_and_records_it(makeHarness):
    h = makeHarness([GOOD, GOOD], settings={"breakpointsAtStart": True})
    h.run("hello")
    pause = h.driver.pausedSnapshot
    assert pause["phase"] == "prompt"
    h.driver.continueExecution(pauseId=pause["pauseId"], editedPrompt="EDITED PROMPT").result(timeout=5)
    h.settle()
    assert h.providerPrompts() == ["EDITED PROMPT"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": pause["inferenceId"]})
    assert [item["kind"] for item in record["interventions"]] == ["prompt-replaced"]
    # Unchanged text is not an edit.
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    h.run("again")
    pause = h.driver.pausedSnapshot
    unchanged = h.read("aiBuddy.debug.record.describe@1", {"id": pause["inferenceId"]})["prompt"]
    h.driver.continueExecution(pauseId=pause["pauseId"], editedPrompt=unchanged).result(timeout=5)
    h.settle()
    assert h.read("aiBuddy.debug.record.describe@1", {"id": pause["inferenceId"]})["interventions"] == []
    with pytest.raises(Exception, match="prompt breakpoint"):
        h.driver.continueExecution(pauseId=h.driver.pausedSnapshot["pauseId"], editedPrompt="x").result(timeout=5)


def test_follow_up_carries_the_whole_conversation_and_is_not_acted_on(makeHarness):
    h, pause = _pausedAtOutput(makeHarness, [GOOD, raw("Because you greeted me."),
                                             raw("<say>also not acted on</say> I would say Hello again."), GOOD])
    prompt = h.providerPrompts()[0]
    h.driver.followUp(pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    opened = h.driver.pausedSnapshot
    assert opened["phase"] == "follow-up" and opened["message"] == ""
    assert opened["conversation"] == [{"role": "user", "content": prompt}, {"role": "assistant", "content": GOOD}]

    h.driver.continueExecution(pauseId=opened["pauseId"], followUp="Why did you say Hello?").result(timeout=5)
    h.settle()
    assert _messages(h, 1) == [("user", prompt), ("assistant", GOOD), ("user", "Why did you say Hello?")]
    back = h.driver.pausedSnapshot
    assert back["phase"] == "output" and back["rawOutput"] == GOOD, "the response to act on stays the original"
    assert [(turn["role"], turn["content"]) for turn in back["followUp"]] == [
        ("user", "Why did you say Hello?"), ("assistant", "Because you greeted me.")]
    assert h.spoken == []

    h.driver.followUp("Would you say it again?", pauseId=back["pauseId"]).result(timeout=5)
    h.settle()
    assert _messages(h, 2) == [("user", prompt), ("assistant", GOOD), ("user", "Why did you say Hello?"),
                               ("assistant", "Because you greeted me."), ("user", "Would you say it again?")]
    assert h.spoken == [], "actions in a reply are not acted on"

    h.driver.continueExecution().result(timeout=5)
    h.settle()
    assert h.spoken == ["Hello"]
    record = h.finished[0]
    assert [turn["role"] for turn in record["followUp"]] == ["user", "assistant", "user", "assistant"]
    assert [item["kind"] for item in record["interventions"]] == ["follow-up", "follow-up"]

    h.run("next")
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    later = h.providerPrompts()[3]
    for private in ("Why did you say Hello?", "Because you greeted me.", "Would you say it again?"):
        assert private not in later, "later prompts never see the follow-up conversation"


def test_empty_follow_up_returns_to_the_response(makeHarness):
    h, pause = _pausedAtOutput(makeHarness, [GOOD])
    h.driver.followUp(pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    h.driver.continueExecution(pauseId=h.driver.pausedSnapshot["pauseId"], followUp="  ").result(timeout=5)
    h.settle()
    assert h.driver.pausedSnapshot["phase"] == "output" and len(h.providerPrompts()) == 1
    with pytest.raises(Exception, match="needs text"):
        h.driver.followUp("   ").result(timeout=5)


def test_use_reply_makes_a_follow_up_reply_the_response_to_act_on(makeHarness):
    corrected = "<thinking>Answer more warmly.</thinking><say>Hello, friend!</say>"
    h, pause = _pausedAtOutput(makeHarness, [GOOD, raw(corrected)])
    with pytest.raises(Exception, match="no follow-up reply"):
        h.driver.useReply(pauseId=pause["pauseId"]).result(timeout=5)
    h.driver.followUp("Answer more warmly, in the same format.", pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    back = h.driver.pausedSnapshot
    h.driver.useReply(pauseId=back["pauseId"]).result(timeout=5)
    h.settle()
    assert h.driver.pausedSnapshot["rawOutput"] == corrected
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    assert h.spoken == ["Hello, friend!"]
    assert h.finished[0]["generatedOutput"] == GOOD
    assert [item["kind"] for item in h.finished[0]["interventions"]] == ["follow-up", "output-replaced"]


def test_follow_up_works_on_invalid_responses_and_retry_keeps_it_as_evidence(makeHarness):
    h = makeHarness([raw("Hello there <say>hi</say>"), raw("I forgot the thinking block."), GOOD])
    h.run("hello")
    pause = h.driver.pausedSnapshot
    assert pause["formatError"]
    h.driver.followUp("Why is there no <thinking>?", pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    back = h.driver.pausedSnapshot
    assert back["formatError"] and back["followUp"][-1]["content"] == "I forgot the thinking block."
    h.driver.retryOutput(pauseId=back["pauseId"]).result(timeout=5)
    h.settle()
    assert h.spoken == ["Hello"]
    attempt = h.finished[0]["rejectedAttempts"][0]
    assert attempt["rawOutput"] == "Hello there <say>hi</say>" and len(attempt["followUp"]) == 2
    assert "followUp" not in h.finished[0]


def test_accept_anyway_acts_on_an_invalid_response_leniently(makeHarness):
    invalid = "Sure! <say>Hi there</say> <remember>The user said hello.</remember> <recall>unclosed"
    h = makeHarness([raw(invalid)])
    h.run("hello")
    pause = h.driver.pausedSnapshot
    assert pause["formatError"]
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    assert h.driver.pausedSnapshot["formatError"], "Continue keeps failing the check"
    h.driver.acceptAnyway(pauseId=h.driver.pausedSnapshot["pauseId"]).result(timeout=5)
    h.settle()
    assert h.spoken == ["Hi there"]
    record = h.finished[0]
    assert record["acceptedUnchecked"] is True
    assert "accepted-without-format-check" in record["interpretation"]["warnings"]
    assert "unclosed-recall-ignored" in record["interpretation"]["warnings"]
    assert record["interpretation"]["remember"] == ["The user said hello."]
    assert record["interventions"][-1]["kind"] == "accepted-unchecked"


def test_accept_anyway_takes_an_edited_response_and_refuses_valid_ones(makeHarness):
    h = makeHarness([raw("no frame"), GOOD])
    h.run("hello")
    h.driver.acceptAnyway(pauseId=h.driver.pausedSnapshot["pauseId"], editedOutput="Fixed: <say>Edited</say>").result(timeout=5)
    h.settle()
    assert h.spoken == ["Edited"]
    h2, pause = _pausedAtOutput(makeHarness, [GOOD])
    with pytest.raises(Exception, match="valid; use Continue"):
        h2.driver.acceptAnyway(pauseId=pause["pauseId"]).result(timeout=5)


def test_browser_follow_up_use_reply_and_accept(makeHarness):
    protocol = None
    h = makeHarness([GOOD, raw("Because.")], frontend=True,
                    settings={"breakpointsAtStart": True})

    def invoke(target, arguments):
        nonlocal protocol
        protocol = protocol or sys.modules[type(h.channel).__module__.rsplit(".", 1)[0] + ".protocol"]
        pause = track("aibuddy.breakpoint")  # the UI names the pause it acts on, as here
        expect = {"pause": pause["pauseId"]} if pause else None
        status, _reply = h.channel.submit(protocol.Invocation(f"fu-{target}-{len(h.providerPrompts())}-{id(arguments)}",
                                                              target, arguments, expect))
        assert status == 202
        h.bridge.pump()
        for _ in range(3):
            h.settle()
            h.bridge.pump()

    def track(name):
        snapshot = h.channel.snapshot(name)
        return snapshot["items"] if snapshot["style"] == "log" else snapshot["value"]

    h.run("hello")
    h.bridge.pump()
    invoke("aiBuddy.continue", {"editedPrompt": "BROWSER PROMPT"})
    assert h.providerPrompts()[0] == "BROWSER PROMPT"
    assert track("aibuddy.breakpoint")["phase"] == "output"
    invoke("aiBuddy.followUp", {})
    asking = track("aibuddy.breakpoint")
    assert asking["phase"] == "follow-up" and asking["text"] == "" and len(asking["conversation"]) == 2
    invoke("aiBuddy.continue", {"followUp": "Why?"})
    replied = track("aibuddy.breakpoint")
    assert replied["phase"] == "output" and replied["text"] == GOOD
    assert replied["followUp"][-1]["content"] == "Because."
    invoke("aiBuddy.useReply", {})
    assert track("aibuddy.breakpoint")["text"] == "Because."
    invoke("aiBuddy.continue", {})
    invalid = track("aibuddy.breakpoint")
    assert invalid["formatError"] and invalid["text"] == "Because.", "the used reply has no <thinking> block"
    assert h.spoken == []
    invoke("aiBuddy.accept", {"editedOutput": "edited <say>Accepted</say>"})
    assert h.spoken == ["Accepted"] and track("aibuddy.breakpoint") is None


def test_interrupting_a_follow_up_keeps_the_message_and_acts_on_nothing(makeHarness):
    h, pause = _pausedAtOutput(makeHarness, [GOOD, {"block": True}, raw("Because.")])
    h.driver.followUp("Why?", pauseId=pause["pauseId"]).result(timeout=5)
    for _ in range(200):
        if h.driver.link.runningInference:
            break
        time.sleep(0.01)
    assert h.driver.interrupt() is True
    h.settle()
    stopped = h.driver.pausedSnapshot
    assert stopped["phase"] == "follow-up" and stopped["message"] == "Why?"
    assert h.spoken == [] and "followUp" not in h.read("aiBuddy.debug.record.describe@1",
                                                       {"id": pause["inferenceId"]})
    h.driver.continueExecution(pauseId=stopped["pauseId"], followUp="Why?").result(timeout=5)
    h.settle()
    assert h.driver.pausedSnapshot["followUp"][-1]["content"] == "Because."
