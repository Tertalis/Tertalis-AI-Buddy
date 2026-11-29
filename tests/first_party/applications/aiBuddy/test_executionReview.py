# file: tests/first_party/applications/aiBuddy/test_executionReview.py ; version: 1
"""Step 6 review regressions (S6-R1 to S6-R3).

S6-R1: a step batch is acted on only when its commit is confirmed for
exactly that batch, never inferred from the executor snapshot.
S6-R2: HostLink records reach the adapter in sequence order; startup has
one consistent view; delivery is contiguous and acknowledged only through
what was spoken.
S6-R3: under the cancel policy the interruption record and the message are
queued before the cancellation, which targets exactly the streaming step.
"""
from __future__ import annotations

import threading

STEP = "aiBuddy.step@1"
ACK = "aiBuddy.outbox.acknowledge@1"
RECORD = "aiBuddy.cycle.recordInterrupted@1"
INPUT = "aiBuddy.input.receive@1"


def _processed(batch) -> bool:
    return batch.get("capabilityId") == STEP and batch.get("outcome") == "returned" and any(
        event["kind"] == "processed" for event in batch["events"])


def _recordJobs(harness, *capabilityIds):
    """Records (capabilityId, payload) of the Jobs the executor runs for the given capabilities."""
    seen = []
    original = harness.runtime.runJob

    def recording(capabilityId, payload=None, *, job=None):
        if capabilityId in capabilityIds:
            seen.append((capabilityId, payload))
        return original(capabilityId, payload, job=job)

    harness.runtime.runJob = recording
    return seen


def _cancelFirstProcessedStep(harness):
    """Cancels the first processing step after it returned, before the runtime commits it."""
    cancelled = []
    after = harness.driver.link.sequence

    def listener(batch):
        if batch["sequence"] > after and not cancelled and _processed(batch):
            cancelled.append(batch["jobId"])
            harness.runtime.executor.cancel(batch["jobId"])

    harness.driver.link.attach(listener)
    return cancelled


def _streaming(harness) -> threading.Event:
    """Set once the running inference has streamed its first fragment."""
    started = threading.Event()
    append = harness.driver.link.appendPartial

    def appendPartial(text):
        append(text)
        started.set()

    harness.driver.link.appendPartial = appendPartial
    return started


# -- S6-R1 ------------------------------------------------------------------------

def test_a_step_cancelled_after_it_returned_is_never_spoken_or_acknowledged(makeHarness):
    h = makeHarness(["<say>Once.</say>"])
    h.settle()
    acks = _recordJobs(h, ACK)
    cancelled = _cancelFirstProcessedStep(h)
    h.run("Hi")
    assert cancelled, "the cancellation reached a returned processing step before its commit"
    assert h.spoken == ["Once."], "spoken once, from the committed retry only"
    assert [payload["throughId"] for _cap, payload in acks] == ["o000001"]
    assert h.state.load("aibuddy/outbox/delivered") == 1
    assert h.state.load("aibuddy/outbox/sequence") == 1, "the cancelled processing left nothing behind"
    assert any("cancelled before it committed" in text for text in h.diagnostics)
    assert len(h.finished) == 1, "the discarded processing was not presented"


def test_a_delayed_mirror_presents_only_committed_outcomes_across_later_faults(makeHarness):
    h = makeHarness(["<say>Once.</say>"])
    h.settle()
    release = threading.Event()
    faulted = threading.Event()
    cancelled = _cancelFirstProcessedStep(h)
    original = h.runtime.runJob
    retried = []

    def faultAfterRetry(capabilityId, payload=None, *, job=None):
        if capabilityId == STEP and len(retried) == 1 and not faulted.is_set():
            faulted.set()
            raise RuntimeError("injected refusal after the committed retry")
        result = original(capabilityId, payload, job=job)
        return result

    def listener(batch):
        if cancelled and batch.get("jobId") != cancelled[0] and _processed(batch):
            retried.append(batch["jobId"])

    h.driver.link.attach(listener)
    h.runtime.runJob = faultAfterRetry
    h.driver.events.received = lambda *_args: release.wait(10)   # holds the mirror
    h.driver.submitInput("Hi")
    assert faulted.wait(10), "cancelled processing, committed retry, then a fault, all while the mirror waits"
    assert h.spoken == []
    release.set()
    h.settle()
    assert h.runtime.executor.snapshot()["phase"] == "faulted"
    assert h.spoken == ["Once."]
    assert h.state.load("aibuddy/outbox/delivered") == 0, "acknowledgements wait while faulted"
    h.runtime.runJob = original
    h.driver.continueExecution()
    h.settle()
    assert h.spoken == ["Once."] and h.state.load("aibuddy/outbox/delivered") == 1


# -- S6-R2 ------------------------------------------------------------------------

def test_attach_replays_kept_records_before_any_newer_one(engine):
    link = engine.HostLink("run-x")
    for number in range(3):
        link.publish({"n": number})
    inAttach, release = threading.Event(), threading.Event()
    seen = []

    def listener(batch):
        if not inAttach.is_set():
            inAttach.set()
            release.wait(5)
        seen.append(batch["sequence"])

    attacher = threading.Thread(target=link.attach, args=(listener,))
    attacher.start()
    assert inAttach.wait(5)
    publisher = threading.Thread(target=link.publish, args=({"n": 3},))
    publisher.start()
    release.set()
    attacher.join(5)
    publisher.join(5)
    assert seen == [1, 2, 3, 4]


def test_commit_confirmation_names_exactly_the_pending_token(engine):
    link = engine.HostLink("run-x")
    records = []
    link.attach(records.append)
    link.resolve(None)
    assert records == [], "nothing pending, nothing confirmed"
    link.publishPending({"token": 1})
    link.resolve({"applicationRunId": "run-x", "token": 1})
    link.publishPending({"token": 2})
    link.resolve({"applicationRunId": "run-x", "token": 1})       # the older step's evidence
    link.publishPending({"token": 3})
    link.resolve({"applicationRunId": "other-run", "token": 3})   # an earlier run's evidence
    confirmations = [(item["token"], item["committed"]) for item in records if item.get("kind") == "confirmation"]
    assert confirmations == [(1, True), (2, False), (3, False)]


def test_startup_delivers_pending_output_once_while_the_first_step_runs(makeHarness):
    first = makeHarness(["<say>Again?</say>"])
    applicationId = first.runtime.applicationRun.application.applicationId
    original = first.runtime.runJob

    def refuseAcknowledgement(capabilityId, payload=None, *, job=None):
        if capabilityId == ACK:
            raise RuntimeError("acknowledgement refused for the test")
        return original(capabilityId, payload, job=job)

    first.runtime.runJob = refuseAcknowledgement
    first.run("Hi")
    first.driver.setBreakBeforeInference(True)
    first.run("Second")
    assert first.spoken == ["Again?"] and len(first.pauses) == 1
    first.close()

    second = makeHarness(["<say>Yes.</say>"], applicationId=applicationId)  # its first step answers at once
    second.settle()
    assert second.spoken == ["Again?", "Yes."], "in id order, each once"
    assert second.state.load("aibuddy/outbox/delivered") == 2


def test_a_failed_delivery_is_retried_and_never_acknowledged_past(makeHarness):
    h = makeHarness(["<say>One.</say> <say>Two.</say>", "<say>Three.</say>"])
    order = []
    failed = []
    acks = _recordJobs(h, ACK)
    original = h.runtime.runJob

    def recordingAck(capabilityId, payload=None, *, job=None):
        if capabilityId == ACK:
            order.append(("ack", int(payload["throughId"][1:])))
        return original(capabilityId, payload, job=job)

    h.runtime.runJob = recordingAck

    def speak(text):
        if text == "Two." and not failed:
            failed.append(text)
            raise OSError("terminal went away")
        order.append(("speak", text))
        h.spoken.append(text)

    h.driver.events.speak = speak
    h.run("Hi")
    assert failed and h.spoken[0] == "One."
    assert any("delivery of o000002 failed" in text for text in h.diagnostics)
    h.run("More")
    assert h.spoken == ["One.", "Two.", "Three."], "retried in order, nothing twice"
    assert h.state.load("aibuddy/outbox/delivered") == 3
    spokenSoFar = 0
    for kind, value in order:
        if kind == "speak":
            spokenSoFar += 1
        else:
            assert value <= spokenSoFar, "never acknowledged through an entry that was not spoken"
    assert acks


# -- S6-R3 ------------------------------------------------------------------------

def test_cancel_policy_queues_the_record_and_the_message_before_cancelling(makeHarness):
    h = makeHarness([{"block": True}, "<say>ok</say>"], interruptPolicy="cancel")
    h.settle()
    streaming = _streaming(h)
    jobs = _recordJobs(h, RECORD, INPUT)
    queuedAtCancel = []
    cancel = h.runtime.executor.cancel

    def recordingCancel(jobId):
        queuedAtCancel.append(h.runtime.executor.snapshot()["queued"])
        return cancel(jobId)

    h.runtime.executor.cancel = recordingCancel
    h.driver.submitInput("think hard")
    assert streaming.wait(5)
    h.driver.submitInput("actually, never mind")
    h.settle()
    assert queuedAtCancel == [2], "record and message were queued before the cancellation"
    assert [capabilityId for capabilityId, _payload in jobs] == [INPUT, RECORD, INPUT]
    record = h.state.load("aibuddy/inferences/i000001")
    assert record["state"] == "interrupted" and record["partialOutput"] == "partial thought"
    assert "never mind" in h.providerPrompts()[-1] and h.spoken == ["ok"]


def test_a_late_interruption_record_does_not_rewrite_a_completed_inference(makeHarness):
    h = makeHarness(["<say>done</say>"])
    h.run("Hello")
    before = h.state.load("aibuddy/inferences/i000001")
    result = h.developer(RECORD, {"inferenceId": "i000001", "reason": "a new message arrived", "ifPrepared": True})
    assert result == {"inferenceId": "i000001", "recorded": False, "state": "completed"}
    assert h.state.load("aibuddy/inferences/i000001") == before


def test_concurrent_messages_under_the_cancel_policy_are_both_kept_in_order(makeHarness):
    h = makeHarness([{"block": True}, "<say>both</say>"], interruptPolicy="cancel")
    h.settle()
    streaming = _streaming(h)
    h.driver.submitInput("first")
    assert streaming.wait(5)
    gate = threading.Barrier(2)

    def send(text):
        gate.wait(5)
        h.driver.submitInput(text)

    senders = [threading.Thread(target=send, args=(text,)) for text in ("second", "third")]
    for sender in senders:
        sender.start()
    for sender in senders:
        sender.join(5)
    h.settle()
    texts = [h.state.load(f"aibuddy/experiences/e{n:06d}")["text"] for n in (1, 2, 3)]
    assert texts[0] == "first" and sorted(texts[1:]) == ["second", "third"]
    assert h.state.load("aibuddy/inferences/i000001")["state"] == "interrupted"
    prompt = h.providerPrompts()[-1]
    assert all(f"<message>\n{text}\n</message>" in prompt for text in texts)
    assert h.spoken == ["both"]
