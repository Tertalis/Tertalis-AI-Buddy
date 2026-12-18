# file: tests/first_party/applications/aiBuddy/test_execution.py ; version: 4
"""Application execution (step 6): AI Buddy's declared step under the platform executor.

Step outcomes, due-time sleep, breakpoints and developer holds as idle,
run-scoped debugger state, delivery acknowledged after delivery, and the
frontend services obtained by the run hook.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import threading

import pytest

from backend.application.executionScope import ExecutionAdmissionRefused

STEP = "aiBuddy.step@1"
ACK = "aiBuddy.outbox.acknowledge@1"


def test_autosave_does_not_block_delivery_behind_the_next_inference(makeHarness, monkeypatch):
    h = makeHarness(["<say>first answer</say><continue>more</continue>", {"block": True}])
    h.settle()
    releaseReceipt = threading.Event()
    secondStarted = threading.Event()
    spoken = threading.Event()
    beginInference = h.driver.link.beginInference

    def begin(identifier, jobId=None):
        beginInference(identifier, jobId)
        if identifier == "i000002":
            secondStarted.set()

    def speak(text):
        h.spoken.append(text)
        spoken.set()

    monkeypatch.setattr(h.driver.link, "beginInference", begin)
    h.driver.events.received = lambda *_args: releaseReceipt.wait(5)
    h.driver.events.speak = speak
    try:
        h.driver.submitInput("Hello")
        assert secondStarted.wait(5)
        releaseReceipt.set()
        assert spoken.wait(1), "a completed reply must not wait for the following inference's lane"
        assert h.spoken == ["first answer"]
        assert h.driver.link.runningInference == "i000002"
        assert not h.driver.waitQuiet(0.01), "pending saves still count as unfinished work"
    finally:
        releaseReceipt.set()
        h.driver.interrupt()
        h.settle()


@pytest.mark.parametrize("failFirst", [False, True])
def test_pending_saves_are_coalesced_and_drained_even_after_failure(makeHarness, monkeypatch, failFirst):
    h = makeHarness([])
    h.settle()
    started = threading.Event()
    release = threading.Event()
    requestsTaken = threading.Event()
    attempts = []
    saveApplication = h.runtime.saveApplication

    def save():
        attempts.append(threading.current_thread().name)
        if len(attempts) == 1:
            started.set()
            assert release.wait(5)
            if failFirst:
                raise OSError("test save failure")
        return saveApplication()

    monkeypatch.setattr(h.runtime, "saveApplication", save)
    try:
        h.driver.requestSave()
        assert started.wait(5)
        for _ in range(20):
            h.driver.requestSave()
        h.driver._take(("call", requestsTaken.set))
        assert requestsTaken.wait(1), "the mirror must remain responsive while a save waits"
        assert len(attempts) == 1
        assert not h.driver.waitQuiet(0.01)
    finally:
        release.set()
        h.settle()
    assert len(attempts) == 2, "requests arriving during one save need only one follow-up save"
    assert any("requests folded into follow-up=0" in text for text in h.diagnostics)
    if not failFirst:
        assert any("requests folded into follow-up=20" in text for text in h.diagnostics)
    assert all(name.startswith("aiBuddySave") for name in attempts)
    assert any("test save failure" in text for text in h.diagnostics) is failFirst


def _record(harness) -> list[dict]:
    """Records the HostLink batches published from now on."""
    batches: list[dict] = []
    after = harness.driver.link.sequence
    harness.driver.link.attach(lambda batch: batches.append(batch) if batch["sequence"] > after else None)
    return batches


def _steps(batches) -> list[dict]:
    return [batch for batch in batches if batch.get("capabilityId") == STEP and batch["outcome"] == "returned"]


def _snapshot(harness) -> dict:
    return harness.runtime.executor.snapshot()


def test_the_run_is_executor_driven_by_the_declared_step(makeHarness):
    h = makeHarness([])
    h.settle()
    assert h.runtime.executor.stepCapabilityId == STEP
    with pytest.raises(ExecutionAdmissionRefused):
        h.runtime.invokeCapability("aiBuddy.debug.status@1")
    snapshot = _snapshot(h)
    assert snapshot["phase"] == "idle" and snapshot["nextStepAt"] is None and snapshot["lastFault"] is None


def test_one_phase_per_step_now_after_progress_then_idle(makeHarness):
    h = makeHarness(["<say>Hi.</say>"])
    h.settle()
    batches = _record(h)
    h.run("Hello")
    steps = _steps(batches)
    phases = [[event["kind"] for event in step["events"] if event["kind"] != "diagnostic"] for step in steps]
    assert phases[:3] == [["prepared"], ["executed"], ["processed"]]
    assert [step["directive"]["next"] for step in steps[:3]] == ["now", "now", "now"]
    assert {step["directive"]["next"] for step in steps[3:]} == {"idle"}, "then nothing is eligible"
    assert h.spoken == ["Hi."]
    assert _snapshot(h)["phase"] == "idle"


def test_a_future_task_sleeps_until_due_and_runs_when_the_clock_reaches_it(makeHarness):
    h = makeHarness(["<say>The oven.</say>"])
    start = h.now
    h.developer("aiBuddy.debug.work.add@1", {"kind": "task", "purpose": "Check the oven", "notBeforeSeconds": 60})
    snapshot = _snapshot(h)
    assert snapshot["phase"] == "sleeping"
    assert datetime.fromisoformat(snapshot["nextStepAt"]) == start + timedelta(seconds=60)

    h.advance(59)
    h.settle()
    assert h.providerPrompts() == [] and _snapshot(h)["phase"] == "sleeping"

    h.advance(1)
    h.settle()
    assert len(h.providerPrompts()) == 1 and h.spoken == ["The oven."]
    assert _snapshot(h)["phase"] == "idle"


def test_periodic_checks_move_the_due_time_forward(makeHarness):
    h = makeHarness([], settings={"periodic": [{"name": "heartbeat", "everySeconds": 30}]})
    h.settle()
    start = h.now
    first = datetime.fromisoformat(_snapshot(h)["nextStepAt"])
    assert first == start + timedelta(seconds=30)
    h.advance(30)
    h.settle()
    assert datetime.fromisoformat(_snapshot(h)["nextStepAt"]) == start + timedelta(seconds=60)
    completed = [h.work(f"w{n:06d}") for n in (1, 2)]
    assert [work["state"] for work in completed] == ["completed", "completed"]


def test_an_idle_check_writes_nothing(makeHarness):
    h = makeHarness([])
    h.settle()
    before = h.state.load("aibuddy/lifecycle")
    assert before.get("lastSeenAt") is None
    batches = _record(h)
    h.runtime.executor.wake()
    h.settle()
    assert _steps(batches) and h.state.load("aibuddy/lifecycle") == before


def test_a_breakpoint_is_idle_not_a_busy_loop(makeHarness):
    h = makeHarness(["<say>later</say>"])
    h.driver.setBreakBeforeInference(True)
    h.run("Hi")
    snapshot = _snapshot(h)
    assert snapshot["phase"] == "idle" and not snapshot["stepPending"] and snapshot["nextStepAt"] is None
    assert len(h.pauses) == 1 and h.providerPrompts() == []

    h.runtime.executor.wake()
    h.settle()
    assert len(h.pauses) == 1 and h.providerPrompts() == [], "a wake does not pass a breakpoint"

    h.continueRun()
    assert h.spoken == ["later"]


def test_a_developer_hold_is_idle_and_interventions_still_apply(makeHarness):
    h = makeHarness(["<say>after the hold</say>"])
    h.driver.pause()
    h.run("Hi")
    assert h.driver.debug.paused and h.providerPrompts() == []
    assert h.state.load("aibuddy/experiences/sequence") == 1, "input is recorded while held"
    h.developer("aiBuddy.debug.situation.change@1", {"action": "add", "text": "It is raining."})
    h.driver.continueExecution()
    h.settle()
    assert not h.driver.debug.paused and h.spoken == ["after the hold"]


def _setState(harness, address, value) -> None:
    """Writes committed state directly (only while nothing runs)."""
    transaction = harness.state.openTransaction()
    transaction.set(address, value)
    transaction.commit()


def test_a_step_fault_pauses_until_continue(makeHarness):
    h = makeHarness(["<say>recovered</say>"])
    h.settle()
    _setState(h, "aibuddy/work/open", ["w999999"])   # an index entry without its record
    h.runtime.executor.wake()
    h.settle()
    snapshot = _snapshot(h)
    assert snapshot["phase"] == "faulted" and snapshot["lastFault"]["kind"] == "step-failed"
    assert h.driver.debug.paused and any("step ended failed" in text and "driver paused" in text
                                         for text in h.diagnostics)

    h.driver.submitInput("Hello")
    h.settle()
    assert h.state.load("aibuddy/experiences/sequence") == 0, "nothing runs while faulted"
    _setState(h, "aibuddy/work/open", [])
    h.driver.continueExecution()
    h.settle()
    assert h.spoken == ["recovered"] and not h.driver.debug.paused


def test_debugger_state_belongs_to_its_run(makeHarness):
    first = makeHarness(["<say>never used</say>"])
    applicationId = first.runtime.applicationRun.application.applicationId
    firstRunId = first.runtime.applicationRun.applicationRunId
    first.driver.setBreakBeforeInference(True)
    first.run("Hello")
    pause = first.driver.pausedSnapshot
    assert pause["phase"] == "prompt" and firstRunId in pause["pauseId"]
    first.driver.requestSave()
    first.settle()
    first.close()

    second = makeHarness(["<say>Now.</say>"], applicationId=applicationId)
    assert second.state.load("aibuddy/debug")["applicationRunId"] == firstRunId, "saved, but not this run's"
    second.settle()
    assert second.spoken == ["Now."], "a new run starts without breakpoints or a pause"
    debugger = second.read("aiBuddy.debug.debugger.describe@1")
    assert debugger["applicationRunId"] == second.runtime.applicationRun.applicationRunId
    assert debugger["breakpoints"] is False and debugger["pause"] is None and debugger["held"] is False

    stale = second.driver.continueExecution(pauseId=pause["pauseId"])
    second.settle()
    with pytest.raises(Exception) as raised:
        stale.result(timeout=5)
    assert type(raised.value).__name__ == "StaleBreakpoint", "a pause id from an earlier run is always stale"


def test_breakpoints_at_start_come_from_the_configuration(makeHarness):
    first = makeHarness([])
    applicationId = first.runtime.applicationRun.application.applicationId
    first.driver.setBreakBeforeInference(True)
    first.run("Hello")
    first.close()

    second = makeHarness(["<say>unused</say>"], applicationId=applicationId, settings={"breakpointsAtStart": True})
    second.settle()
    assert second.providerPrompts() == [], "the first step of the run already honours it"
    assert len(second.pauses) == 1 and second.pauses[0]["phase"] == "prompt"
    assert second.driver.debug.breakBeforeInference is True


def test_delivery_is_acknowledged_only_after_it_happened(makeHarness):
    h = makeHarness(["<say>One.</say> <say>Two.</say>"])
    order = []
    jobs = []
    original = h.runtime.runJob

    def recording(capabilityId, payload=None, *, job=None):
        if capabilityId == ACK:
            jobs.append(payload)
            order.append(("ack", payload["throughId"]))
        return original(capabilityId, payload, job=job)

    h.runtime.runJob = recording
    speak = h.driver.events.speak
    h.driver.events.speak = lambda text: (order.append(("speak", text)), speak(text))
    h.run("Hi")
    assert order == [("speak", "One."), ("speak", "Two."), ("ack", "o000002")]
    assert h.state.load("aibuddy/outbox/delivered") == 2
    h.runtime.executor.wake()
    h.settle()
    assert h.spoken == ["One.", "Two."] and len(jobs) == 1, "nothing is delivered or acknowledged twice"


def test_unacknowledged_delivery_is_delivered_again_after_a_restart(makeHarness):
    first = makeHarness(["<say>Again?</say>"])
    applicationId = first.runtime.applicationRun.application.applicationId
    original = first.runtime.runJob

    def refuseAcknowledgement(capabilityId, payload=None, *, job=None):
        if capabilityId == ACK:
            raise RuntimeError("acknowledgement refused for the test")
        return original(capabilityId, payload, job=job)

    first.runtime.runJob = refuseAcknowledgement
    first.run("Hi")
    assert first.spoken == ["Again?"] and first.state.load("aibuddy/outbox/delivered") == 0
    assert any("delivered again after a restart" in text for text in first.diagnostics)
    first.close()

    second = makeHarness([], applicationId=applicationId)
    second.settle()
    assert second.spoken == ["Again?"], "at-least-once across restarts"
    assert second.state.load("aibuddy/outbox/delivered") == 1


def test_frontend_services_come_from_the_run_hook_and_are_sealed(makeHarness):
    h = makeHarness([], frontend=True)
    link = h.driver.link
    assert link.service("channel") is h.channel
    assert link.service("connection")["url"].startswith("http://127.0.0.1:")
    with pytest.raises(RuntimeError, match="sealed"):
        link.provide("channel", None)
    without = makeHarness([])
    assert without.driver.link.service("channel") is None
