# file: first-party/applications/aiBuddy/host/buddyLoop.py ; version: 13
"""Host adapter for an executor-driven AI Buddy run (application-execution step 6).

The platform ApplicationExecutor runs AI Buddy: its declared step
(aiBuddy.step@1) and the Jobs this adapter submits. The adapter keeps no AI
Buddy semantics and never runs a Job itself. It

- submits user input, developer interventions, breakpoint actions and
  delivery acknowledgements as Jobs (executor.submit);
- reads through invokeInspection, on a reader thread, so a caller is never
  blocked by a running inference (an inspection waits for the run lane);
- mirrors what happened into DriverEvents: each AI Buddy invocation
  publishes a batch to the run's HostLink, and the adapter acts on it once
  the Job's terminal outcome is known (done callbacks for its own Jobs; the
  executor snapshot for steps);
- delivers deliberate communication on its own mirror thread, then submits
  aiBuddy.outbox.acknowledge@1. One acknowledgement is in flight at a time
  and nothing at or below the highest id already delivered is delivered
  again; after a restart unacknowledged entries are delivered again
  (at-least-once);
- interrupts by cancelling the step Job that is streaming an inference;
- stands in executor pause for application quiescence (until G6).

Threads: done callbacks and HostLink listeners run on the executor worker
and only take note (and, for quiescence and stepping, request an executor
pause, which never blocks). DriverEvents callbacks run on the mirror thread.
Saves run serially on a separate worker, with repeated requests coalesced;
waiting for the run lane must not hold up mirroring or delivery.

Known platform gap: the executor publishes a step's outcome without telling
hosts. After a step's batch the mirror re-reads the snapshot until the step
is no longer current (a window of microseconds, re-checked every
PUBLICATION_RECHECK seconds); waitQuiet re-checks the same way.
"""
from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime

from backend.orchestration import JobState

__all__ = ["BuddyLoop", "DriverEvents", "STEP_CAPABILITY"]

STEP_CAPABILITY = "aiBuddy.step@1"
PUBLICATION_RECHECK = 0.002
PUBLICATION_LIMIT = 10.0
_QUIET_PHASES = ("idle", "sleeping")
_STOPPED_PHASES = ("paused", "faulted", "stopping", "stopped", "unsafe")


@dataclass
class DriverEvents:
    """Output callbacks. speak receives deliberate communication only."""

    speak: callable = lambda text: None
    diagnostic: callable = lambda text: None
    paused: callable = lambda inference: None
    inferenceFinished: callable = lambda record: None
    received: callable = lambda text, receivedAt: None
    breakpointCleared: callable = lambda: None
    pauseChanged: callable = lambda inference: None


class _DebugView:
    """Debugger flags as the host sees them (mirrored from AI Buddy's run-scoped state)."""

    def __init__(self, loop: "BuddyLoop") -> None:
        self._loop = loop
        self.breakBeforeInference = False
        self.held = False
        self.pausedInference: dict | None = None

    @property
    def paused(self) -> bool:
        """Held by the developer, or the executor stopped on a step fault."""
        return self.held or self._loop.executor.phase == "faulted"


def _outboxNumber(identifier: str) -> int:
    return int(identifier[1:])


class BuddyLoop:
    """Host adapter: submissions, inspection reads and event mirroring for one AI Buddy run.

    Breakpoint actions may name the pause they were made against (pauseId,
    from pausedSnapshot or the paused event). A stale one completes its
    Future with AI Buddy's StaleBreakpoint instead of acting on another pause.
    """

    INTERRUPT_POLICIES = ("finish", "cancel")

    def __init__(self, runtime, *, events: DriverEvents | None = None, saveAfterChanges: bool = True,
                 interruptPolicy: str = "finish", start: bool = True) -> None:
        """interruptPolicy decides what new user input does to a running inference:
        "finish" lets it complete before the input is processed; "cancel" stops it,
        records its partial output as an interrupted step and rebuilds the prompt.

        With start=False mirroring begins at start(), so events can be wired
        first (the frontend bridge wraps them); nothing is lost meanwhile.
        """
        if interruptPolicy not in self.INTERRUPT_POLICIES:
            raise ValueError(f"interruptPolicy must be one of {self.INTERRUPT_POLICIES}.")
        executor = runtime.executor
        if executor is None or executor.stepCapabilityId != STEP_CAPABILITY:
            raise RuntimeError("AI Buddy must run executor-driven (aiBuddy.step@1).")
        self.runtime = runtime
        self.executor = executor
        self.interruptPolicy = interruptPolicy
        self.events = events or DriverEvents()
        self.saveAfterChanges = saveAfterChanges
        self.debug = _DebugView(self)
        self.quiescent = False
        self.lastPartialOutput = ""
        self.link = runtime.invokeInspection("aiBuddy.host.link@1")
        self._cond = threading.Condition()
        self._busy = 0                      # notifications and reads not yet handled
        self._jobs = 0                      # own Jobs not yet terminal (then their done note counts)
        self._notes: queue.SimpleQueue = queue.SimpleQueue()
        self._jobBatches: dict[str, dict] = {}
        self._handledFault: str | None = None
        self._deliveredThrough = 0
        self._ackedThrough = 0
        self._ackInFlight = False
        self._holdAfterInferences = 0
        self._steppingHeld = False
        self._closed = False
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aiBuddyRead")
        self._saver = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aiBuddySave")
        self._saveRunning = False
        self._saveRequested = False
        self._thread = threading.Thread(target=self._mirror, name="aiBuddyMirror", daemon=True)
        self._take(("start",))
        for batch in self.link.attach(self._onBatch):
            self._take(("batch", batch))
        if start:
            self.start()

    def start(self) -> None:
        """Starts the mirror thread (once)."""
        if not self._thread.is_alive() and not self._closed:
            self._thread.start()

    # -- requests (any thread) ---------------------------------------------------

    def submitInput(self, text: str) -> None:
        """Submits one user message; its receipt time is taken now.

        Under the "cancel" policy a streaming inference is cancelled first; its
        partial output is recorded as an interrupted step before the message.
        """
        receivedAt = self._now()
        if self.interruptPolicy == "cancel":
            self._interrupt(byInput=True)
        self._submit("input", "aiBuddy.input.receive@1", {"text": text, "receivedAt": receivedAt},
                     context={"text": text, "receivedAt": receivedAt})

    def setBreakBeforeInference(self, enabled: bool) -> Future:
        """Breakpoint mode: pause before each inference (phase "prompt") and after
        the model answered, before anything is acted on (phase "output")."""
        return self._breakpoint({"action": "mode", "enabled": bool(enabled)})

    def replacePrompt(self, prompt: str, *, pauseId: str | None = None) -> Future:
        """Developer edit of the prompt of the inference paused at the breakpoint."""
        return self._breakpoint({"action": "replace-prompt", "text": prompt, "pauseId": pauseId})

    def replaceOutput(self, rawOutput: str, *, pauseId: str | None = None) -> Future:
        """Developer edit of the raw output of the inference paused after generation."""
        return self._breakpoint({"action": "replace-output", "text": rawOutput, "pauseId": pauseId})

    def continueExecution(self, *, pauseId: str | None = None) -> Future:
        """Continues from a breakpoint, a developer pause or a step fault."""
        future = self._breakpoint({"action": "continue", "pauseId": pauseId})
        if self.executor.phase == "faulted" and not self.quiescent:
            self.executor.resume()
        return future

    def pause(self) -> Future:
        """Holds AI Buddy: no new step work after the current one; interventions still run."""
        return self._breakpoint({"action": "pause"})

    def _breakpoint(self, payload: dict) -> Future:
        payload = {key: value for key, value in payload.items() if value is not None}
        future: Future = Future()
        self._submit("breakpoint", "aiBuddy.debug.breakpoint@1", payload, future=future)
        return future

    @property
    def pausedSnapshot(self) -> dict | None:
        """Copy of the current breakpoint pause (with its pauseId), or None."""
        paused = self.debug.pausedInference
        return None if paused is None else dict(paused)

    def interrupt(self) -> bool:
        """Cancels the step that is streaming an inference; the inference stays prepared and
        AI Buddy pauses before it. Bookkeeping Jobs are never cancelled."""
        return self._interrupt(byInput=False)

    def cancelRunning(self) -> bool:
        """Requests cancellation of whatever Job runs now (shutdown only; no hold, no record)."""
        current = self.executor.snapshot()["current"]
        return current is not None and self.executor.cancel(current["jobId"])

    def quiesce(self) -> None:
        """Application quiescence: deactivate AI Buddy, then the executor pauses.

        Submissions made meanwhile wait in the executor until unquiesce.
        """
        if self.quiescent:
            return
        self._submit("quiesce", "aiBuddy.debug.lifecycle.change@1",
                     {"action": "deactivate", "by": "quiescence", "reason": "application quiescence"})

    def unquiesce(self) -> None:
        """Ends quiescence; reactivates AI Buddy only if quiescence deactivated it."""
        if not self.quiescent:
            return
        self.quiescent = False
        try:
            lifecycle = self.runtime.invokeInspection("aiBuddy.debug.status@1")["lifecycle"]
            if lifecycle["state"] == "inactive" and lifecycle.get("deactivatedBy") == "quiescence":
                self._submit("reactivate", "aiBuddy.debug.lifecycle.change@1",
                             {"action": "activate", "by": "quiescence", "reason": "quiescence ended"})
        finally:
            self.executor.resume()
            self._take(("call", lambda: self._afterChange("quiescence ended")))

    def requestSave(self) -> None:
        """Requests a save on the serial worker; pending requests may share a generation."""
        self._take(("call", lambda: self._save(always=True)))

    def query(self, capabilityId: str, payload=None) -> Future:
        """Reads through inspection on the reader thread. A read made while a step
        runs is answered when that Job ends (inspections wait for the run lane)."""
        with self._cond:
            self._busy += 1
        future = self._reader.submit(self.runtime.invokeInspection, capabilityId, payload)
        future.add_done_callback(lambda _future: self._release())
        return future

    def developerJob(self, capabilityId: str, payload=None) -> Future:
        """Submits a developer intervention as a Job; the Future carries its result or error."""
        future: Future = Future()
        try:
            self._submit("developer", capabilityId, payload, future=future, context={"capabilityId": capabilityId})
        except Exception as error:  # noqa: BLE001 - refused submission (closed, foreign capability).
            future.set_exception(error)
        return future

    def holdAfterInferences(self, count: int = 1) -> None:
        """Stepping: the executor pauses after count more inferences were processed or
        failed; settle/continueExecution do not resume it, releaseHold() does."""
        with self._cond:
            self._holdAfterInferences = count

    def releaseHold(self) -> bool:
        """Resumes after holdAfterInferences paused the executor."""
        with self._cond:
            held, self._steppingHeld = self._steppingHeld, False
        if held:
            self.executor.resume()
        return held

    @property
    def partialOutputSoFar(self) -> str:
        """Text streamed so far by the running inference, if any."""
        return self.link.partialText() if self.link.runningInference is not None else ""

    @property
    def busy(self) -> bool:
        """Whether a Job (step or submitted) is running now."""
        return self.executor.snapshot()["current"] is not None

    def waitQuiet(self, timeout: float = 30.0) -> bool:
        """Waits until the executor has nothing to do now (idle, sleeping before a due
        time, paused or faulted) and everything it did has been mirrored."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self._quietLocked():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(remaining, PUBLICATION_RECHECK))
        return True

    def close(self, timeout: float = 30.0) -> None:
        """Stops mirroring (the executor itself is stopped by the host)."""
        if self._closed:
            return
        self._closed = True
        self.link.detach(self._onBatch)
        self._notes.put(("stop",))
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self._reader.shutdown(wait=False, cancel_futures=True)
        self._saver.shutdown(wait=False, cancel_futures=True)

    # -- internals: submission and notification ----------------------------------

    def _now(self) -> str:
        return self.runtime.clock.now().isoformat(timespec="seconds")

    def _take(self, note) -> None:
        with self._cond:
            self._busy += 1
        self._notes.put(note)

    def _release(self) -> None:
        with self._cond:
            self._busy -= 1
            self._cond.notify_all()

    def _submit(self, kind: str, capabilityId: str, payload, *, future: Future | None = None,
                context: dict | None = None):
        with self._cond:
            self._jobs += 1
        try:
            handle = self.executor.submit(capabilityId, payload)
        except BaseException:
            with self._cond:
                self._jobs -= 1
                self._cond.notify_all()
            raise
        handle.addDoneCallback(lambda done: self._onDone(kind, done, future, context))
        return handle

    def _onDone(self, kind: str, handle, future, context) -> None:
        """Worker thread: take note; quiescence pauses before the next selection."""
        if kind == "quiesce" and handle.state is JobState.SUCCEEDED:
            try:
                self.executor.pause()
            except Exception:  # noqa: BLE001 - stopping: nothing to pause.
                pass
        with self._cond:
            self._jobs -= 1
            self._busy += 1
        self._notes.put(("done", kind, handle, future, context))

    def _onBatch(self, batch: dict) -> None:
        """Worker thread, inside the Job: take note; stepping may request a pause."""
        if batch.get("capabilityId") == STEP_CAPABILITY and batch.get("outcome") == "returned":
            finished = any(event["kind"] == "processed" or (event["kind"] == "executed"
                           and event["result"].get("state") == "failed") for event in batch["events"])
            if finished:
                with self._cond:
                    hold = self._holdAfterInferences > 0
                    if hold:
                        self._holdAfterInferences -= 1
                        hold = self._holdAfterInferences == 0
                        self._steppingHeld = self._steppingHeld or hold
                if hold:
                    self.executor.pause()
        self._take(("batch", batch))

    def _interrupt(self, *, byInput: bool) -> bool:
        inferenceId = self.link.runningInference
        current = self.executor.snapshot()["current"]
        if inferenceId is None or current is None or current["capabilityId"] != STEP_CAPABILITY:
            return False
        # Queued before the cancellation lands, so they run before the next step.
        if byInput:
            self._submit("recordInterrupted", "aiBuddy.cycle.recordInterrupted@1",
                         {"inferenceId": inferenceId, "reason": "a new message arrived"},
                         context={"inferenceId": inferenceId})
        else:
            self._submit("hold", "aiBuddy.debug.breakpoint@1", {"action": "hold", "inferenceId": inferenceId},
                         context={"inferenceId": inferenceId})
        return self.executor.cancel(current["jobId"])

    def _quietLocked(self) -> bool:
        if self._busy > 0:
            return False
        snapshot = self.executor.snapshot()
        phase = snapshot["phase"]
        if phase in _STOPPED_PHASES:
            return snapshot["current"] is None  # own Jobs may wait in the queue
        if self._jobs > 0:
            return False
        if snapshot["current"] is not None or snapshot["queued"] or snapshot["stepPending"]:
            return False
        if phase == "sleeping" and snapshot["nextStepAt"] is not None:
            return datetime.fromisoformat(snapshot["nextStepAt"]) > self.runtime.clock.now()
        return phase in _QUIET_PHASES

    # -- mirror thread ------------------------------------------------------------

    def _mirror(self) -> None:
        while True:
            note = self._notes.get()
            if note[0] == "stop":
                return
            try:
                self._handle(note)
            except Exception as error:  # noqa: BLE001 - mirroring must never stop.
                try:
                    self.events.diagnostic(f"host adapter: {type(error).__name__}: {error}")
                except Exception:  # noqa: BLE001 - presentation failed too.
                    pass
            finally:
                self._release()

    def _handle(self, note) -> None:
        kind = note[0]
        if kind == "start":
            self._initialize()
        elif kind == "call":
            note[1]()
        elif kind == "saved":
            self._saveFinished(note[1])
        elif kind == "batch":
            batch = note[1]
            if batch.get("capabilityId") == STEP_CAPABILITY:
                self._stepBatch(batch)
            elif batch.get("jobId") is not None:
                self._jobBatches[batch["jobId"]] = batch
                while len(self._jobBatches) > 256:     # Jobs this adapter did not submit
                    self._jobBatches.pop(next(iter(self._jobBatches)))
        elif kind == "done":
            _kind, doneKind, handle, future, context = note
            self._jobDone(doneKind, handle, future, context, self._jobBatches.pop(handle.jobId, None))

    def _initialize(self) -> None:
        """First mirror work: the debugger state of this run, then undelivered communication."""
        debugger = self.runtime.invokeInspection("aiBuddy.debug.debugger.describe@1")
        self.debug.breakBeforeInference = debugger["breakpoints"]
        self.debug.held = debugger["held"]
        if debugger["pause"] is not None and not debugger["continued"]:
            self.debug.pausedInference = dict(debugger["pause"])
        status = self.runtime.invokeInspection("aiBuddy.debug.status@1")
        self._deliveredThrough = self._ackedThrough = status["outboxDelivered"]
        self._deliver(self.runtime.invokeInspection("aiBuddy.outbox.pending@1"), resend=True)

    def _publishedOutcome(self, jobId: str | None) -> tuple[str, dict | None]:
        """Waits until the step Job is published, then classifies it from the snapshot."""
        deadline = time.monotonic() + PUBLICATION_LIMIT
        while True:
            snapshot = self.executor.snapshot()
            current = snapshot["current"]
            if current is None or current["jobId"] != jobId:
                break
            if time.monotonic() > deadline or snapshot["unsafe"]:
                return "unknown", None
            with self._cond:
                self._cond.wait(PUBLICATION_RECHECK)
        fault = snapshot["lastFault"]
        if fault is not None and fault["jobId"] == jobId:
            return ("unsafe" if snapshot["unsafe"] else "failed"), fault
        return "published", None

    def _stepBatch(self, batch: dict) -> None:
        outcome, fault = self._publishedOutcome(batch.get("jobId"))
        events = batch["events"]
        if batch["outcome"] == "raised":
            self._showDiagnostics(events)
            if batch["errorType"] == "ExecutionCancelled":
                self.lastPartialOutput = self.link.partialText()
                return
            if outcome in ("failed", "unsafe") and fault is not None and self._handledFault != batch["jobId"]:
                self._handledFault = batch["jobId"]
                self.events.diagnostic(f"step ended {outcome}: {fault['reason']}; driver paused"
                                       + (" (/continue resumes)" if outcome == "failed" else ""))
            return
        if outcome != "published":
            self.events.diagnostic(f"step ended {outcome}"
                                   + ("" if fault is None else f": {fault['reason']}") + "; driver paused")
            return
        changed = False
        for event in events:
            changed = self._stepEvent(event) or changed
        if changed:
            self._save()

    def _stepEvent(self, event: dict) -> bool:
        """Mirrors one event of a published step. Returns whether state changed worth saving."""
        kind = event["kind"]
        if kind == "diagnostic":
            self.events.diagnostic(event["text"])
            return False
        if self._mirrorDebugger(event):
            return kind == "paused"
        if kind == "prepared":
            return self._prepared(event["result"])
        if kind == "executed":
            self.lastPartialOutput = event.get("partial", "")
            result = event["result"]
            if result["state"] == "failed":
                self.events.inferenceFinished(event["record"])
                self.events.diagnostic(f"inference {result['inferenceId']} failed: {result['error']}")
            return True
        if kind == "processed":
            self._processed(event)
            return True
        return False

    def _mirrorDebugger(self, event: dict) -> bool:
        kind = event["kind"]
        if kind == "paused":
            self.debug.pausedInference = dict(event["pause"])
            self.events.paused(dict(event["pause"]))
        elif kind == "pauseChanged":
            self.debug.pausedInference = dict(event["pause"])
            self.events.pauseChanged(dict(event["pause"]))
        elif kind == "breakpointCleared":
            had = self.debug.pausedInference is not None
            self.debug.pausedInference = None
            if had:
                self.events.breakpointCleared()
        elif kind == "breakpoints":
            self.debug.breakBeforeInference = event["enabled"]
        elif kind == "held":
            self.debug.held = event["held"]
        else:
            return False
        return True

    def _showDiagnostics(self, events: list) -> None:
        for event in events:
            if event["kind"] == "diagnostic":
                self.events.diagnostic(event["text"])

    def _prepared(self, prepared: dict) -> bool:
        for workId in prepared.get("expired", []):
            self.events.diagnostic(f"{workId} expired before it was started")
        if prepared.get("lifecycleChange"):
            change = prepared["lifecycleChange"]
            self.events.diagnostic(f"AI Buddy {change['from']} -> {change['to']} ({change['reason']})")
        if prepared.get("deterministic"):
            self.events.diagnostic(f"{prepared['workId']} advanced deterministically "
                                   f"({prepared['scheduling']['reason']}): {prepared['result']}")
            return True
        if prepared.get("idle"):
            return bool(prepared.get("expired") or prepared.get("established"))
        if not prepared.get("reoffered"):
            self.events.diagnostic(f"selected {prepared['workId']}: {prepared['scheduling']['reason']}")
        return True

    def _processed(self, event: dict) -> None:
        identifier = event["inferenceId"]
        self.events.inferenceFinished(event["record"])
        result = event["result"]
        if result.get("passive"):
            self.events.diagnostic(
                f"passive step {identifier}: {len(result['processedMemoryIds'])} reflections "
                f"{result['processedMemoryIds']}, reactions {result['reactionIds']}, candidates {result['candidateIds']}")
            ignored = [warning for warning in result.get("warnings", []) if warning.startswith("passive-")]
            if ignored:
                self.events.diagnostic(f"passive step {identifier} ignored: {', '.join(ignored)}")
            return
        for memoryId in result.get("rememberedIds", []):
            self.events.diagnostic(f"inference {identifier} established memory {memoryId}")
        for move in result.get("gameMoves", []):
            self.events.diagnostic(f"game move {move['op']} {move['cell']}: {move['outcome']}")
        if result.get("gameStatus") in ("won", "lost"):
            self.events.diagnostic(f"Minesweeper game {result['gameStatus']}")
        for started in result.get("startedActivities", []):
            verb = "established" if started["created"] else "already open as"
            self.events.diagnostic(f"activity {started['activity']} {verb} {started['workId']}")
        if result.get("lifecycleChange"):
            change = result["lifecycleChange"]
            self.events.diagnostic(f"AI Buddy {change['from']} -> {change['to']} ({change['reason']})")
        for change in result.get("ruleChanges", []):
            self.events.diagnostic(f"rule {change['action']}{'' if change['applied'] else ' rejected'}: {change['outcome']}")
        for item in result.get("disregarded", []):
            self.events.diagnostic(f"rule {item['ruleId']} disregarded for this step: {item['reason'] or 'no reason'}")
        if result.get("investigationId"):
            self.events.diagnostic(f"game lost; investigation established as {result['investigationId']}")
        if result.get("workState") == "continuing":
            queries = "; ".join(result.get("recalls", []))
            detail = f"requested recall ({queries}); " if queries else ""
            self.events.diagnostic(f"inference {identifier} {detail}undertaking continues")
        elif not result["communications"]:
            self.events.diagnostic(f"inference {identifier} concluded without communication")
        self._deliver(event.get("outbox", []))

    # -- delivery -------------------------------------------------------------------

    def _deliver(self, entries, *, resend: bool = False) -> None:
        """Speaks entries above the highest delivered id, then acknowledges them."""
        floor = self._ackedThrough if resend else self._deliveredThrough
        fresh = [entry for entry in entries if _outboxNumber(entry["id"]) > floor]
        for entry in fresh:
            self.events.speak(entry["text"])
        if fresh:
            self._deliveredThrough = max(self._deliveredThrough, _outboxNumber(fresh[-1]["id"]))
            self._acknowledge()

    def _acknowledge(self) -> None:
        if self._ackInFlight or self._deliveredThrough <= self._ackedThrough:
            return
        through = self._deliveredThrough
        try:
            self._submit("ack", "aiBuddy.outbox.acknowledge@1", {"throughId": f"o{through:06d}"},
                         context={"through": through})
        except Exception as error:  # noqa: BLE001 - stopping: delivered again after a restart.
            self.events.diagnostic(f"delivery not acknowledged ({type(error).__name__}); "
                                   "it is delivered again after a restart")
            return
        self._ackInFlight = True

    # -- own Jobs -------------------------------------------------------------------

    def _jobDone(self, kind: str, handle, future, context, batch) -> None:
        state = handle.state.value
        succeeded = handle.state is JobState.SUCCEEDED
        events = [] if batch is None else batch["events"]
        if succeeded:
            for event in events:
                if event["kind"] == "diagnostic":
                    self.events.diagnostic(event["text"])
                else:
                    self._mirrorDebugger(event)
        else:
            self._showDiagnostics(events)
        error = handle.error or RuntimeError(f"Job ended {state}")
        if kind == "ack":
            self._ackInFlight = False
            if succeeded:
                self._ackedThrough = max(self._ackedThrough, context["through"])
                self._acknowledge()
                if not self._ackInFlight:
                    self._save()
            else:
                self.events.diagnostic(f"acknowledge delivery ended {state}; it is delivered again after a restart")
            return
        if kind == "input":
            if not succeeded:
                self.events.diagnostic(f"receive input ended {state}: {type(error).__name__}: {error}")
                return
            result = handle.result
            self.events.received(context["text"], context["receivedAt"])
            how = "amends" if result["amended"] else "establishes"
            self.events.diagnostic(f"input recorded as {result['experienceId']}; {how} {result['workId']}")
            if result["supersededInferenceId"] is not None:
                self.events.diagnostic(
                    f"prepared inference {result['supersededInferenceId']} superseded by the new input")
            self._save()
            return
        if kind == "recordInterrupted":
            if succeeded:
                self.events.diagnostic(
                    f"inference {context['inferenceId']} cancelled for new input; "
                    f"{handle.result['partialCharacters']} characters of partial output kept as an interrupted step")
                self._save()
            else:
                self.events.diagnostic(f"record interrupted inference ended {state}: {error}")
            return
        if kind == "hold":
            if succeeded and handle.result["held"]:
                self.events.diagnostic(
                    f"inference {context['inferenceId']} interrupted; it remains prepared "
                    f"({len(self.lastPartialOutput)} characters of partial output not retained in state)")
            return
        if kind == "quiesce":
            if succeeded:
                self.quiescent = True
                self._afterChange("application quiescent: AI Buddy inactive, no processing")
            else:
                self.events.diagnostic(f"deactivate for quiescence ended {state}: {error}")
            return
        if kind == "reactivate":
            if not succeeded:
                self.events.diagnostic(f"reactivate after quiescence ended {state}: {error}")
            return
        if future is not None:
            if succeeded:
                future.set_result(handle.result)
            else:
                future.set_exception(error)
        if kind == "developer" and succeeded:
            self.events.diagnostic(f"developer intervention {context['capabilityId']} applied")
            self._save()
        elif kind == "breakpoint" and succeeded:
            self._save()

    def _afterChange(self, text: str) -> None:
        self.events.diagnostic(text)
        self._save()

    def _save(self, *, always: bool = False) -> None:
        if self._closed or not (always or self.saveAfterChanges):
            return
        if self._saveRunning:
            self._saveRequested = True
            return
        self._saveRunning = True
        self._saveRequested = False
        with self._cond:
            self._busy += 1  # transferred to the completion note, released by the mirror
        try:
            future = self._saver.submit(self.runtime.saveApplication)
        except Exception as error:  # noqa: BLE001 - shutdown may have closed the worker.
            self._saveRunning = False
            self._release()
            self.events.diagnostic(f"save failed: {type(error).__name__}: {error}")
            return
        future.add_done_callback(self._saveDone)

    def _saveDone(self, future: Future) -> None:
        with self._cond:
            if self._closed:
                self._saveRunning = False
                self._busy -= 1
                self._cond.notify_all()
            else:
                self._notes.put(("saved", future))

    def _saveFinished(self, future: Future) -> None:
        self._saveRunning = False
        try:
            bundle = future.result()
        except Exception as error:  # noqa: BLE001 - reported; the run decides what is possible.
            self.events.diagnostic(f"save failed: {type(error).__name__}: {error}")
        else:
            self.events.diagnostic(f"saved generation {bundle.generation}")
        if self._saveRequested:
            self._save(always=True)
