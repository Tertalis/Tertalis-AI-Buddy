# file: first-party/applications/aiBuddy/host/buddyLoop.py ; version: 21
"""Host adapter for an executor-driven AI Buddy run (application-execution step 6).

The platform ApplicationExecutor runs AI Buddy: its declared step
(aiBuddy.step@1) and the Jobs this adapter submits. The adapter keeps no AI
Buddy semantics and never runs a Job itself. It

- submits user input, developer interventions, breakpoint actions and
  delivery acknowledgements as Jobs (executor.submit);
- reads through invokeInspection, on a reader thread, so a caller is never
  blocked by a running inference (an inspection waits for the run lane);
- mirrors what happened into DriverEvents: each AI Buddy invocation
  publishes a batch to the run's HostLink, and the adapter acts on it only
  when the Job is known to have committed: for its own Jobs from the done
  callback (Succeeded with accepted authoritative state), for a step from
  AI Buddy's commit confirmation for exactly that batch (never inferred from
  the executor snapshot). An unconfirmed step batch is never presented, and
  nothing in it is spoken or acknowledged;
- starts from one consistent inspection (aiBuddy.host.start@1) and handles
  HostLink records strictly in sequence order;
- delivers deliberate communication on its own mirror thread, in id order
  with a contiguous watermark that advances per spoken entry, then submits
  aiBuddy.outbox.acknowledge@1 through the watermark (never through an entry
  whose delivery failed). One acknowledgement is in flight at a time;
  nothing at or below the watermark is delivered again in a run; after a
  restart unacknowledged entries are delivered again (at-least-once);
- interrupts by cancelling exactly the step Job that is streaming the
  inference, after queueing the work that must follow it;
- stands in executor pause for application quiescence (until G6).

Threads: done callbacks and HostLink listeners run on the executor worker
and only take note (and, for quiescence and stepping, request an executor
pause, which never blocks). DriverEvents callbacks run on the mirror thread.
Saves run serially on a separate worker, with repeated requests coalesced;
waiting for the run lane must not hold up mirroring or delivery.

Platform gap G-a (no host notification of step completion): correctness no
longer depends on it (commit confirmation above). Only waitQuiet, used by
tests and shutdown, re-checks the executor snapshot every PUBLICATION_RECHECK
seconds.
"""
from __future__ import annotations

from collections.abc import Callable
import queue
import json
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from backend.orchestration import JobState
from backend.save import ApplicationStore

__all__ = ["BuddyLoop", "DriverEvents", "STEP_CAPABILITY"]

STEP_CAPABILITY = "aiBuddy.step@1"
PUBLICATION_RECHECK = 0.002
_QUIET_PHASES = ("idle", "sleeping")
_STOPPED_PHASES = ("paused", "faulted", "stopping", "stopped", "unsafe")


@dataclass
class DriverEvents:
    """Output callbacks. speak receives deliberate communication only."""

    speak: Callable = lambda text: None
    diagnostic: Callable = lambda text: None
    paused: Callable = lambda inference: None
    inferenceFinished: Callable = lambda record: None
    received: Callable = lambda text, receivedAt: None
    breakpointCleared: Callable = lambda: None
    pauseChanged: Callable = lambda inference: None


class _DebugView:
    """Debugger flags as the host sees them (mirrored from AI Buddy's run-scoped state)."""

    def __init__(self, loop: "BuddyLoop") -> None:
        self._loop = loop
        self.breakBeforeInference = False
        self.breakOnRuleWork = False
        self.held = False
        self.pausedInference: dict | None = None

    @property
    def paused(self) -> bool:
        """Held by the developer, or the executor stopped on a step fault."""
        return self.held or self._loop.executor.phase == "faulted"


def _outboxNumber(identifier: str) -> int:
    return int(identifier[1:])


class ObservedStore(ApplicationStore):
    """Keep the pinned store's load result before the application load hook saves again."""
    loadEvidence = None

    def load(self, *, appPackId, applicationId):
        loaded = super().load(appPackId=appPackId, applicationId=applicationId)
        self.loadEvidence = {"loadedGeneration": loaded.bundle.generation,
                             "occupiedThroughAtLoad": loaded.durableGeneration,
                             "fallbackFrom": loaded.recoveredFromGeneration}
        return loaded


def _storageInventory(directory):
    """Explicit developer request only. Directory names and pointer claims do not validate bundles."""
    if directory is None:
        return {"available": False}
    report = {"available": True}
    try:
        with (directory / "current").open("rb") as stream:
            generation = json.loads(stream.read(16384))["generation"]
        report["pointerGeneration"] = generation if type(generation) is int and generation > 0 else None
    except (OSError, ValueError, TypeError, KeyError):
        report["pointerGeneration"] = None
    try:
        count = total = highest = 0
        for path in (directory / "generations").iterdir():
            if path.suffix != ".bundle" or not path.stem.isdecimal() or not path.is_file():
                continue
            n = int(path.stem)
            if n < 1 or path.name != f"{n:08d}.bundle":
                continue
            count += 1
            total += path.stat().st_size
            highest = max(highest, n)
        pointer = report["pointerGeneration"]
        report.update(generations=count, generationBytes=total, highestOccupied=highest,
                      occupiedAbovePointer=highest > pointer if pointer is not None else None)
    except (OSError, ValueError) as error:
        report.update(available=False, error=type(error).__name__)
    return report


def _forecast(samples, free, reserve):
    """Project full immutable generation allocation from recent successful adapter saves."""
    if len(samples) < 2 or samples[-1][0] <= samples[0][0]:
        return {"available": False, "reason": "need two timed bundle sizes"}
    intervals = len(samples) - 1
    seconds = (samples[-1][0] - samples[0][0]) / 1e9
    latest = samples[-1][1]
    growth = max(0, (latest - samples[0][1]) / intervals)
    report = {"available": True, "samples": len(samples), "windowSeconds": seconds,
              "bytesPerSecond": sum(size for _, size in samples[1:]) / seconds,
              "bundleGrowthPerSave": growth, "secondsToReserve": None}
    if free is not None and latest > 0:
        # n full saves at last size plus g*(1+...+n), leaving one more full generation.
        headroom = max(0, free - reserve - latest)
        linear = latest + 1.5 * growth
        n = 2 * headroom / (linear + (linear * linear + 2 * growth * headroom) ** 0.5)
        report.update(secondsToReserve=n * seconds / intervals, projectedSaves=int(n))
    return report


class BuddyLoop:
    """Host adapter: submissions, inspection reads and event mirroring for one AI Buddy run.

    Breakpoint actions may name the pause they were made against (pauseId,
    from pausedSnapshot or the paused event). A stale one completes its
    Future with AI Buddy's StaleBreakpoint instead of acting on another pause.
    """

    INTERRUPT_POLICIES = ("finish", "cancel")

    def __init__(self, runtime, *, events: DriverEvents | None = None, saveAfterChanges: bool = True,
                 interruptPolicy: str = "finish", start: bool = True, saveDirectory: Path | None = None,
                 loadEvidence: dict | None = None) -> None:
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
        self._steps: deque = deque()        # step batches in sequence order, presented when settled
        self._confirmed: dict[int, bool] = {}
        self._startSequence = 0             # records up to it are reflected in the start snapshot
        self._deliveredThrough = 0          # contiguous watermark: every id up to it was spoken
        self._undelivered: dict[int, dict] = {}
        self._ackedThrough = 0
        self._ackFailedThrough = 0          # a failed acknowledgement is retried only for newer delivery
        self._ackInFlight = False
        self._submitLock = threading.RLock()
        self._pendingInputs = 0
        self._lifecyclePending = 0
        self._inactive = True  # closed until the committed startup snapshot arrives
        self._resetProactiveThrough = 0
        self._userSequence = 0
        self._suppressedOutbox = set()
        self._compositionPending = 0
        self._composingUntil = None
        self._holdAfterInferences = 0
        self._steppingHeld = False
        self._closed = False
        self._watchStop = threading.Event()
        self._watchPending = None
        self._watchRetry = False
        self._watchStatus = "disabled"
        self._watchError = None
        self._watchThread = threading.Thread(target=self._watchPrompts, name="aiBuddyPromptWatch", daemon=True)
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aiBuddyRead")
        self._saver = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aiBuddySave")
        self._saveRunning = False
        self._saveRequested = False
        self._saveDirectory = saveDirectory
        self._recentProcessed = []
        self._saveObservation = None
        self._loadEvidence = loadEvidence
        self._samples = ()
        self._saveFailure = None
        self._saveOutcome = None
        self._saveCounts = {"completed": 0, "failed": 0, "merged": 0}
        accepted = getattr(runtime, "acceptedSaveBundle", None)
        self._startGeneration = accepted.generation if accepted else None
        if accepted and saveDirectory:
            try:
                self.link.lastBundleBytes = (saveDirectory / "generations" / f"{accepted.generation:08d}.bundle").stat().st_size
            except OSError:
                pass
        self._coalescedSaves = 0
        self._thread = threading.Thread(target=self._mirror, name="aiBuddyMirror", daemon=True)
        self._take(("start",))
        self.link.attach(self._onBatch)  # replays kept records in order, under the link lock
        if start:
            self.start()

    def start(self) -> None:
        """Starts the mirror thread (once)."""
        if not self._thread.is_alive() and not self._closed:
            self._thread.start()
            self._watchThread.start()

    def promptWatch(self, enabled=None):
        """Host-local developer setting, with no executor inspection or Job."""
        with self.link.watchLock:
            if enabled is not None:
                if type(enabled) is not bool:
                    raise ValueError("Prompt watch enabled must be boolean.")
                if enabled != self.link.watchEnabled:
                    self.link.watchEnabled = enabled
                    self.link.watchGeneration += 1
                    self._watchStatus = "waiting for stable files" if enabled else "disabled"
                    self._watchError = None
            return {"enabled": self.link.watchEnabled, "status": self._watchStatus,
                    "pending": self._watchPending is not None,
                    "saveBlocked": self.link.watchSaveBlocked, "error": self._watchError}

    def _watchPrompts(self):
        # Only the host thread polls. No inspection or executor Job merely
        # for an observation; one submitted reload per stable changed sample.
        sample = attempted = None
        since = 0.0
        while not self._watchStop.wait(0.35):
            identity, paths, accepted, enabled, generation, blocked = self.link.promptWatchPlan()
            with self.link.watchLock:
                pending = self._watchPending is not None
                if not enabled:
                    sample = attempted = None
                    continue
                if blocked:
                    self._watchStatus = "paused until saved-file reconciliation or manual reload"
                    sample = attempted = None
                    continue
                if pending:
                    continue
                if self._watchRetry:
                    sample = attempted = None
                    self._watchRetry = False
            observed = self.link.observePromptWatch(self.runtime.io, paths)
            key = (generation, paths, observed)
            now = time.monotonic()
            if key != sample:
                sample, since = key, now
                with self.link.watchLock:
                    if self.link.watchEnabled and self.link.watchGeneration == generation:
                        self._watchStatus = "waiting for stable files"
                        self._watchError = None
                continue
            if key == attempted or now - since < 0.75:
                continue
            if all(observed.get(path) == selection for path, selection in accepted.items()):
                attempted = key
                with self.link.watchLock:
                    if self.link.watchEnabled and self.link.watchGeneration == generation:
                        self._watchStatus = "watching; disk matches accepted snapshot"
                continue
            with self.link.watchLock:
                if (self._closed or not self.link.watchEnabled or self.link.watchGeneration != generation
                        or self.link.watchSaveBlocked or self._watchPending is not None):
                    continue
                attempted = key
                future = Future()
                self._watchPending = future
                self._watchStatus = "reload queued"
                try:
                    self._submit("promptWatch", "aiBuddy.host.promptWatch.reload@1",
                                 {"generation": generation, "expected": identity, "observations": observed},
                                 future=future)
                except Exception as error:
                    future.set_exception(error)
                future.add_done_callback(lambda done, generation=generation: self._watchDone(done, generation))

    def _watchDone(self, future, generation):
        with self.link.watchLock:
            self._watchPending = None
            if not self.link.watchEnabled or generation != self.link.watchGeneration:
                return
            try:
                result = future.result()
                self._watchStatus = result["status"]
                self._watchError = None
                if result["status"] in ("changed-again", "superseded"):
                    self._watchRetry = True
            except Exception as error:
                self._watchStatus = "reload failed; waiting for a file change"
                self._watchError = str(error)

    # -- requests (any thread) ---------------------------------------------------

    def submitInput(self, text: str, *, source: str = "terminal") -> None:
        """Submits one user message; its receipt time is taken now.

        Under the "cancel" policy a streaming inference is cancelled first; its
        partial output is recorded as an interrupted step before the message.
        """
        with self._submitLock:      # FIFO: each message with its own interruption record
            receivedAt = self._now()
            target = self._streamingStep() if self.interruptPolicy == "cancel" else None
            if target is not None:
                inferenceId, _jobId = target
                self._submit("recordInterrupted", "aiBuddy.cycle.recordInterrupted@1",
                             {"inferenceId": inferenceId, "reason": "a new message arrived", "ifPrepared": True},
                             context={"inferenceId": inferenceId})
            self._pendingInputs += 1
            try:
                self._submit("input", "aiBuddy.input.receive@1",
                             {"text": text, "receivedAt": receivedAt, "source": source},
                             context={"text": text, "receivedAt": receivedAt})
            except BaseException:
                self._pendingInputs -= 1
                raise
            if target is not None:
                # Everything that must follow is queued, so it runs before any next step.
                self.executor.cancel(target[1])

    def setComposition(self, clientId: str, active: bool) -> Future:
        """Publish draft presence only; block proactive delivery before its Job runs."""
        if type(clientId) is not str or not 1 <= len(clientId) <= 80 or type(active) is not bool:
            raise ValueError("Composition needs a clientId of 1-80 characters and boolean active.")
        future: Future = Future()
        with self._submitLock:
            self._compositionPending += 1
            if active:
                # Conservative until the serialized Job returns its authoritative lease.
                self._composingUntil = (datetime.fromisoformat(self._now()) + timedelta(seconds=45)).isoformat()
            try:
                self._submit("composition", "aiBuddy.input.composition@1", {"clientId": clientId, "active": active},
                             future=future)
            except BaseException:
                self._compositionPending -= 1
                raise
        return future

    def setBreakBeforeInference(self, enabled: bool) -> Future:
        """Breakpoint mode: pause before each inference (phase "prompt") and after
        the model answered, before anything is acted on (phase "output")."""
        return self._breakpoint({"action": "mode", "enabled": bool(enabled)})

    def setBreakOnRuleWork(self, enabled: bool) -> Future:
        """Rule breakpoints: pause before and after each inference that writes or
        reviews Minesweeper rules, even while breakpoint mode is off."""
        return self._breakpoint({"action": "rule-mode", "enabled": bool(enabled)})

    def replacePrompt(self, prompt: str, *, pauseId: str | None = None) -> Future:
        """Developer edit of the prompt of the inference paused at the breakpoint."""
        return self._breakpoint({"action": "replace-prompt", "text": prompt, "pauseId": pauseId})

    def replaceOutput(self, rawOutput: str, *, pauseId: str | None = None) -> Future:
        """Developer edit of the raw output of the inference paused after generation."""
        return self._breakpoint({"action": "replace-output", "text": rawOutput, "pauseId": pauseId})

    def continueExecution(self, *, pauseId: str | None = None, editedOutput: str | None = None,
                          editedPrompt: str | None = None, followUp: str | None = None) -> Future:
        """Continues from a breakpoint, a developer pause or a step fault.

        editedPrompt (prompt pause) replaces the prompt before it is sent;
        editedOutput (output pause) replaces the response before it is acted
        on; followUp (follow-up pause) is the message sent to the model, and
        an empty one returns to the response."""
        payload = {"action": "continue", "pauseId": pauseId}
        if editedOutput is not None:
            payload["editedOutput"] = editedOutput
        if editedPrompt is not None:
            payload["editedPrompt"] = editedPrompt
        if followUp is not None:
            payload["followUp"] = followUp
        future = self._breakpoint(payload)
        if self.executor.phase == "faulted" and not self.quiescent:
            self.executor.resume()
        return future

    def followUp(self, message: str | None = None, *, pauseId: str | None = None) -> Future:
        """At a response breakpoint: talk to the model about its response (e.g. ask why).
        Without a message, opens the follow-up breakpoint; with one, sends it at once.
        The reply is shown, never acted on unless used (useReply)."""
        return self._breakpoint({"action": "follow-up", "message": message, "pauseId": pauseId})

    def useReply(self, index: int | None = None, *, pauseId: str | None = None) -> Future:
        """Makes a follow-up reply (default: the last) the response to act on."""
        return self._breakpoint({"action": "use-reply", "index": index, "pauseId": pauseId})

    def acceptAnyway(self, *, pauseId: str | None = None, editedOutput: str | None = None) -> Future:
        """Processes an invalid response without the format check (lenient reading)."""
        return self._breakpoint({"action": "accept", "pauseId": pauseId, "editedOutput": editedOutput})

    def retryOutput(self, *, pauseId: str | None = None) -> Future:
        """Explicitly retry invalid generation with the same frozen prompt/contract."""
        return self._breakpoint({"action": "retry", "pauseId": pauseId})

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
        def inspect():
            result = self.runtime.invokeInspection(capabilityId, payload)
            if capabilityId == "aiBuddy.debug.budget@1":
                accepted = self.runtime.acceptedSaveBundle
                observation = self._saveObservation
                result = {**result, "applicationId": self.runtime.applicationRun.application.applicationId,
                          "load": self._loadEvidence, "acceptedAtAdapterStart": self._startGeneration,
                          "acceptedGeneration": accepted.generation if accepted else None,
                          "lastSuccessfulSave": observation[0] if observation else None,
                          "lastFailure": self._saveFailure, "lastOutcome": self._saveOutcome,
                          "saveCounts": dict(self._saveCounts), "running": self._saveRunning,
                          "followUpQueued": self._saveRequested, "mergedPending": self._coalescedSaves,
                          "forecast": _forecast(self._samples, result["freeBytes"], result["reserveBytes"]),
                          "inventory": _storageInventory(self._saveDirectory)}
            if capabilityId == "aiBuddy.debug.trail@1" and result.get("inferenceId"):
                observation = self._saveObservation
                if observation:
                    saved, processed = observation
                    result = {**result, "save": {**saved, "processedBeforeRequest":
                              True if result["inferenceId"] in processed else None}}
            return result

        future = self._reader.submit(inspect)
        future.add_done_callback(lambda _future: self._release())
        return future

    def developerJob(self, capabilityId: str, payload=None) -> Future:
        """Submits a developer intervention as a Job; the Future carries its result or error."""
        future: Future = Future()
        try:
            kind = "laboratory" if capabilityId.startswith("aiBuddy.debug.laboratory.") else "developer"
            self._submit(kind, capabilityId, payload, future=future, context={"capabilityId": capabilityId})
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
        self.promptWatch(False)
        self._watchStop.set()
        if self._watchThread.is_alive():
            self._watchThread.join(timeout)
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
        if capabilityId != "aiBuddy.debug.lifecycle.change@1":
            return self._enqueue(kind, capabilityId, payload, future, context)
        # Keep lifecycle enqueue and callback registration ordered across callers.
        # This lock is reentrant for deactivation from a speech callback.
        with self._submitLock:
            self._lifecyclePending += 1
            try:
                return self._enqueue(kind, capabilityId, payload, future, context)
            except BaseException:
                self._lifecyclePending -= 1
                raise

    def _enqueue(self, kind, capabilityId, payload, future, context):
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

    def _streamingStep(self) -> tuple[str, str] | None:
        """(inferenceId, jobId) of the step Job streaming an inference now, or None."""
        streaming = self.link.streaming
        current = self.executor.snapshot()["current"]
        if streaming is None or current is None or current["capabilityId"] != STEP_CAPABILITY:
            return None
        inferenceId, jobId = streaming
        if jobId is None or jobId != current["jobId"]:
            return None
        return inferenceId, jobId

    def _interrupt(self, *, byInput: bool = False) -> bool:
        with self._submitLock:
            target = self._streamingStep()
            if target is None:
                return False
            inferenceId, jobId = target
            # Queued before the cancellation lands, so it runs before the next step.
            self._submit("hold", "aiBuddy.debug.breakpoint@1", {"action": "hold", "inferenceId": inferenceId},
                         context={"inferenceId": inferenceId})
            return self.executor.cancel(jobId)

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
            if batch.get("kind") == "confirmation":
                self._confirmed[batch["token"]] = batch["committed"]
            elif batch.get("capabilityId") == STEP_CAPABILITY:
                self._steps.append(batch)
                if "token" in batch:
                    self._confirmLater()
            elif batch.get("jobId") is not None:
                self._jobBatches[batch["jobId"]] = batch
                while len(self._jobBatches) > 256:     # Jobs this adapter did not submit
                    self._jobBatches.pop(next(iter(self._jobBatches)))
            self._presentSteps()
        elif kind == "done":
            _kind, doneKind, handle, future, context = note
            self._jobDone(doneKind, handle, future, context, self._jobBatches.pop(handle.jobId, None))
        self._deliverPending()

    def _confirmLater(self) -> None:
        """Lets the confirmation of a pending step be published even if no further step runs.
        The next step does the same and may well come first; either way it is exact."""
        with self._cond:
            self._busy += 1
        try:
            future = self._reader.submit(self.runtime.invokeInspection, "aiBuddy.host.confirm@1")
        except RuntimeError:            # closed
            self._release()
            return
        future.add_done_callback(lambda _future: self._release())

    def _initialize(self) -> None:
        """First mirror work: one consistent view of this run's debugger and undelivered communication."""
        start = self.runtime.invokeInspection("aiBuddy.host.start@1")
        self._startSequence = start["sequence"]
        debugger = start["debugger"]
        self.debug.breakBeforeInference = debugger["breakpoints"]
        self.debug.breakOnRuleWork = debugger.get("ruleBreakpoints", False)
        self.debug.held = debugger["held"]
        if debugger["pause"] is not None and not debugger["continued"]:
            self.debug.pausedInference = dict(debugger["pause"])
            self.events.paused(dict(debugger["pause"]))
        self._deliveredThrough = self._ackedThrough = start["delivered"]
        self._userSequence = start.get("userSequence", 0)
        self._inactive = start["inactive"]
        with self._submitLock:
            if not self._compositionPending:
                self._composingUntil = start.get("composingUntil")
        self._remember(start["pending"])

    def _presentSteps(self) -> None:
        """Presents step batches in order, each once its outcome is settled."""
        while self._steps:
            batch = self._steps[0]
            if "token" in batch:
                if batch["token"] not in self._confirmed:
                    return                      # wait: nothing later overtakes it
                committed = self._confirmed.pop(batch["token"])
            else:
                committed = batch["outcome"] == "returned"
            self._steps.popleft()
            self._stepBatch(batch, committed)

    def _stepBatch(self, batch: dict, committed: bool) -> None:
        events = batch["events"]
        early = batch["sequence"] <= self._startSequence   # already reflected in the start snapshot
        if batch["outcome"] == "raised":
            self._showDiagnostics(events)
            if batch["errorType"] == "ExecutionCancelled":
                self.lastPartialOutput = self.link.partialText()
            elif not early:
                self.events.diagnostic(f"step ended failed: {batch['error']}; driver paused (/continue resumes)")
            return
        if not committed:
            # Cancelled (or failed) after the step returned: none of it happened.
            self.lastPartialOutput = self.link.partialText()
            if any(event["kind"] != "diagnostic" for event in events):
                self.events.diagnostic("a step was cancelled before it committed; its results were discarded")
            return
        changed = False
        for event in events:
            if early and event["kind"] not in ("diagnostic", "prepared", "executed", "processed"):
                continue                        # debugger state comes from the start snapshot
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
        elif kind == "ruleBreakpoints":
            self.debug.breakOnRuleWork = event["enabled"]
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
        self._recentProcessed = [*self._recentProcessed[-127:], identifier]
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
        self._remember(event.get("outbox", []))

    # -- delivery -------------------------------------------------------------------

    def _remember(self, entries) -> None:
        """Keeps committed entries above the watermark until they are spoken."""
        for entry in entries:
            number = _outboxNumber(entry["id"])
            if number > self._deliveredThrough:
                self._undelivered.setdefault(number, entry)

    def _deliverPending(self) -> None:
        """Speaks the next contiguous entries; the watermark advances per spoken entry.
        A failed delivery stops here and is retried after the next note."""
        while self._deliveredThrough + 1 in self._undelivered:
            entry = self._undelivered[self._deliveredThrough + 1]
            with self._submitLock:
                if self._lifecyclePending or self._inactive or self.quiescent:
                    break
                proactive = "conversationUserSequence" in entry
                if proactive and self._pendingInputs:
                    break  # user input has priority even before its receipt Job runs
                suppressed = entry.get("suppressed") or (proactive and (
                    entry["conversationUserSequence"] != self._userSequence
                    or self._deliveredThrough + 1 <= self._resetProactiveThrough))
                if proactive and not suppressed and (self._compositionPending or (self._composingUntil and
                        datetime.fromisoformat(self._now()) < datetime.fromisoformat(self._composingUntil))):
                    break
                try:
                    if not suppressed:
                        self.events.speak(entry["text"])
                except Exception as error:  # noqa: BLE001 - retried; never acknowledged.
                    self.events.diagnostic(f"delivery of {entry['id']} failed ({type(error).__name__}: {error}); "
                                           "it is retried")
                    break
                if suppressed:
                    self._suppressedOutbox.add(entry["id"])
                del self._undelivered[self._deliveredThrough + 1]
                self._deliveredThrough += 1
        self._acknowledge()

    def _acknowledge(self) -> None:
        if self._ackInFlight or self._deliveredThrough <= max(self._ackedThrough, self._ackFailedThrough):
            return
        through = self._deliveredThrough
        try:
            payload = {"throughId": f"o{through:06d}"}
            skipped = sorted(item for item in self._suppressedOutbox if _outboxNumber(item) <= through)
            if skipped:
                payload["suppressedIds"] = skipped
            self._submit("ack", "aiBuddy.outbox.acknowledge@1", payload,
                         context={"through": through})
        except Exception as error:  # noqa: BLE001 - stopping: delivered again after a restart.
            self._ackFailedThrough = through
            self.events.diagnostic(f"delivery not acknowledged ({type(error).__name__}); "
                                   "it is delivered again after a restart")
            return
        self._ackInFlight = True

    # -- own Jobs -------------------------------------------------------------------

    def _jobDone(self, kind: str, handle, future, context, batch) -> None:
        state = handle.state.value
        succeeded = handle.state is JobState.SUCCEEDED and handle.authoritativeStateAccepted
        if kind in ("quiesce", "reactivate") or (
                kind == "developer" and context["capabilityId"] == "aiBuddy.debug.lifecycle.change@1"):
            with self._submitLock:
                self._lifecyclePending -= 1
                if succeeded:
                    self._inactive = handle.result["state"] == "inactive"
                    self._resetProactiveThrough = max(
                        self._resetProactiveThrough, handle.result.get("resetProactiveThrough", 0))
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
        if kind == "composition":
            with self._submitLock:
                self._compositionPending -= 1
                if succeeded:
                    self._composingUntil = handle.result["composingUntil"]
        if kind == "ack":
            self._ackInFlight = False
            if succeeded:
                self._ackedThrough = max(self._ackedThrough, context["through"])
                self._suppressedOutbox = {item for item in self._suppressedOutbox if _outboxNumber(item) > self._ackedThrough}
                self._acknowledge()
                if not self._ackInFlight:
                    self._save()
            else:
                self._ackFailedThrough = max(self._ackFailedThrough, context["through"])
                self.events.diagnostic(f"acknowledge delivery ended {state}; it is delivered again after a restart")
            return
        if kind == "input":
            with self._submitLock:
                self._pendingInputs -= 1
                if succeeded:
                    self._userSequence = max(self._userSequence, handle.result.get("userSequence", 0))
            if not succeeded:
                self.events.diagnostic(f"receive input ended {state}: {type(error).__name__}: {error}")
                return
            result = handle.result
            self.events.received(context["text"], context["receivedAt"])
            how = "amends" if result["amended"] else "establishes"
            self.events.diagnostic(f"input recorded as {result['experienceId']}; {how} {result['workId']}")
            if result["supersededInferenceId"] is not None:
                self.events.diagnostic(
                    f"inference {result['supersededInferenceId']} superseded by the new input")
            self._save()
            return
        if kind == "recordInterrupted":
            if succeeded and not handle.result["recorded"]:
                self.events.diagnostic(f"inference {context['inferenceId']} was not interrupted: it had already "
                                       f"ended ({handle.result['state']}); the message follows it")
            elif succeeded:
                self.events.diagnostic(
                    f"inference {context['inferenceId']} cancelled for new input; "
                    f"{handle.result['partialCharacters']} characters of partial output kept as an interrupted step")
                self._save()
            else:
                self.events.diagnostic(f"record interrupted inference ended {state}: {error}")
            return
        if kind == "hold":
            if succeeded and handle.result.get("followUp"):
                self.events.diagnostic(f"follow-up about {context['inferenceId']} interrupted; your message is kept "
                                       "at the follow-up breakpoint")
            elif succeeded and handle.result["held"]:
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
        if kind == "developer" and succeeded and context["capabilityId"] in (
                "aiBuddy.debug.prompt.reload@1", "aiBuddy.debug.prompt.composer.reconcileSave@1"):
            with self.link.watchLock:
                self.link.watchSaveBlocked = False
        if succeeded and ((kind == "promptWatch" and handle.result.get("status") == "accepted")
                          or (kind == "developer" and context["capabilityId"] in (
                              "aiBuddy.debug.prompt.reload@1", "aiBuddy.debug.prompt.composer.apply@1",
                              "aiBuddy.debug.prompt.composer.reconcileSave@1"))):
            # One completion read resolves marker evidence even with no later
            # inference or user read. Never poll the lane for file observation.
            if not self._closed:
                self.query("aiBuddy.debug.prompt.describe@1")
        if future is not None:
            if succeeded:
                future.set_result(handle.result)
            else:
                future.set_exception(error)
        if kind == "developer" and succeeded:
            self.events.diagnostic(f"developer intervention {context['capabilityId']} applied")
            self._save()
        elif kind == "promptWatch":
            if succeeded and handle.result.get("status") == "accepted":
                if handle.result.get("changed"):
                    self.events.diagnostic("Prompt watch: reloaded configuration")
                    self._save()
            elif not succeeded:
                self.events.diagnostic(f"Prompt watch reload failed: {error}")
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
            self._coalescedSaves += 1
            self._saveCounts["merged"] += 1
            return
        self._saveRunning = True
        self._saveRequested = False
        with self._cond:
            self._busy += 1  # transferred to the completion note, released by the mirror
        try:
            # Snapshot only facts mirrored before dispatch. Later completions can race this save.
            self._savingEvidence = (tuple(self._recentProcessed), self._ackedThrough)
            future = self._saver.submit(self._timedSave, time.monotonic_ns())
        except Exception as error:  # noqa: BLE001 - shutdown may have closed the worker.
            self._saveRunning = False
            self._release()
            self._recordSaveFailure(error)
            self.events.diagnostic(f"save failed: {type(error).__name__}: {error}")
            return
        future.add_done_callback(self._saveDone)

    def _recordSaveFailure(self, error):
        self._saveOutcome = "failed"
        self._saveCounts["failed"] += 1
        self._saveFailure = {"at": datetime.now().astimezone().isoformat(),
                             "type": type(error).__name__, "message": str(error)[:512]}

    def _timedSave(self, queued):
        """Measure the existing save including lane wait. Never serialize the bundle a second time."""
        started = time.monotonic_ns()
        # Pinned runtime acquires this same RLock on entry to saveApplication.
        # Never acquire a foreign/non-reentrant lock or bypass the public save path.
        lane = getattr(self.runtime, "_lane", None)
        waitMs = None
        if type(lane) is type(threading.RLock()):
            with lane:
                waitMs = (time.monotonic_ns() - started) / 1e6
                bundle = self.runtime.saveApplication()
        else:
            bundle = self.runtime.saveApplication()
        elapsedMs = (time.monotonic_ns() - started) / 1_000_000
        size = None
        if self._saveDirectory is not None:
            # Read-only observation of the pinned store layout. Failure cannot fail a save.
            try:
                path = self._saveDirectory / "generations" / f"{bundle.generation:08d}.bundle"
                size = path.stat().st_size
            except OSError:
                pass
        return bundle.generation, elapsedMs, size, waitMs, (started - queued) / 1e6, time.monotonic_ns()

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
        coalesced = self._coalescedSaves
        self._coalescedSaves = 0
        try:
            generation, elapsedMs, size, waitMs, queueMs, finished = future.result()
        except Exception as error:  # noqa: BLE001 - reported; the run decides what is possible.
            self._recordSaveFailure(error)
            self.events.diagnostic(f"save failed: {type(error).__name__}: {error}")
        else:
            self._saveCounts["completed"] += 1
            self._saveOutcome = "saved"
            if size is not None:
                self.link.lastBundleBytes = size
                self._samples = (*self._samples[-31:], (finished, size))
            else:
                self._samples = ()
            processed, acknowledged = self._savingEvidence
            self._saveObservation = ({
                "basis": "last successful adapter save observed this run", "generation": generation,
                "observedAt": datetime.now().astimezone().isoformat(), "laneWaitMs": waitMs, "queueMs": queueMs,
                "elapsedMs": round(elapsedMs, 1), "bytes": size, "acknowledgedThroughBeforeRequest": acknowledged,
                "scope": "Ordering only. Up to 128 recent completions. Bundle contents were not inspected.",
            }, processed)
            byteCount = "unknown" if size is None else str(size)
            self.events.diagnostic(f"saved generation {generation} in {elapsedMs:.1f} ms including lane wait, "
                                   f"bytes={byteCount}, requests folded into follow-up={coalesced}")
        if self._saveRequested:
            self._save(always=True)
