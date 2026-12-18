# file: tests/first_party/applications/aiBuddy/conftest.py ; version: 11
"""Shared AI Buddy test harness: RuntimeHost with a ManualClock, AI Buddy and a scripted stub provider.

AI Buddy runs executor-driven: the platform executor runs its step and the
Jobs the host adapter submits on its own worker. settle() waits until the
executor has nothing to do now and the adapter has mirrored everything.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.packs.runtime import ManualActivationPlan, PackResolver
from backend.runtime import RuntimeHost
from backend.runtime.clock import ManualClock
from backend.save import ApplicationStore

REPO_ROOT = Path(__file__).resolve().parents[4]
APP_ROOT = REPO_ROOT / "first-party" / "applications" / "aiBuddy"
PLAN = ManualActivationPlan(packIds=("test.stubProvider", "aiBuddy"))
FRONTEND_PLAN = ManualActivationPlan(packIds=("test.stubProvider", "aiBuddy", "frontend.kit", "frontend.host"))
FRONTEND_ROOTS = (REPO_ROOT / "first-party" / "frontendKit", REPO_ROOT / "first-party" / "frontendHost")
DRIVER_ROOT = REPO_ROOT / "first-party" / "llmDrivers" / "llamaCpp"

_STUB_PROVIDER = '''
import json, time
from backend.llm.llmTypes import LlmExecutionProfile, LlmStreamEvent

class StubProvider:
    def __init__(self, config):
        self.responses = list(config.get("responses", []))
        self.log = config["log"]
        self.measure = config.get("measure", False)

    def estimateInputTokens(self, query):
        # Synthetic model with per-request framing for packing fixtures.
        return 17 + len(query.payload.encode("utf-8"))

    def getExecutionProfile(self, *, model, providerOptions):
        return LlmExecutionProfile(contextWindowTokens=8192, tokenEstimator=self if self.measure else None)

    def stream(self, request):
        with open(self.log, "a", encoding="utf-8") as handle:
            payload = request.query.payload
            if isinstance(payload, bytes):  # tertalis.llm.messages@1: a JSON message list
                payload = json.loads(payload.decode("utf-8"))
            handle.write(json.dumps({"formatId": request.query.formatId, "prompt": payload}) + "\\n")
        item = self.responses.pop(0) if self.responses else "<thinking>Consider the current situation.</thinking><say>default</say>"
        if isinstance(item, dict) and item.get("fail"):
            raise LookupError(item["fail"])
        if isinstance(item, dict) and item.get("block"):
            yield LlmStreamEvent(eventType="delta", text="partial thought")
            deadline = time.monotonic() + 5
            while not request.cancellationSignal.requested and time.monotonic() < deadline:
                time.sleep(0.01)
            raise OSError("stub transport stopped")
        metadata = item.get("metadata", {}) if isinstance(item, dict) else {}
        if isinstance(item, dict):
            if item.get("metadataFirst"):
                yield LlmStreamEvent(eventType="delta", metadata={"model": "stub"})
            if item.get("reasoning"):
                yield LlmStreamEvent(eventType="delta", metadata={"llamaCppReasoning": {"content": item["reasoning"]}})
            item = item.get("text", "")
        for piece in (item[: len(item) // 2], item[len(item) // 2:]):
            if piece:
                yield LlmStreamEvent(eventType="delta", text=piece)
        yield LlmStreamEvent(eventType="completed", metadata=metadata)

def onLoad(ctx):
    ctx.llm.registerProvider("stub", StubProvider(ctx.config["stubProvider"]))
'''


def _loadDriverModule():
    """Imports host/buddyLoop.py the way run.py does."""
    path = APP_ROOT / "host" / "buddyLoop.py"
    spec = importlib.util.spec_from_file_location("aiBuddyHostLoop", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


driverModule = _loadDriverModule()


def _loadBridgeModule():
    """Imports host/frontendBridge.py the way run.py does."""
    path = APP_ROOT / "host" / "frontendBridge.py"
    spec = importlib.util.spec_from_file_location("aiBuddyFrontendBridge", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bridgeModule = _loadBridgeModule()


def _loadManagedModule():
    """Imports host/llamaManaged.py the way run.py does."""
    path = APP_ROOT / "host" / "llamaManaged.py"
    spec = importlib.util.spec_from_file_location("aiBuddyLlamaManaged", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


managedModule = _loadManagedModule()


def _scriptedResponse(text):
    """Readable action fixtures emit the new wire contract; verbatim fixtures test errors."""
    if text.lstrip().startswith("<thinking>"):
        return text
    text = re.sub(r"<think>.*?(?:</think>|\Z)", "", text, flags=re.DOTALL | re.IGNORECASE)
    names = ("say|recall|remember|continue|intend|choose|stop|rest|activity|rule|revise|reorder|retire|disregard|react"
             "|candidate|reveal|flag|unflag|apply|norule")
    actions = re.compile(r"<(?P<tag>" + names + r")>.*?</(?P=tag)>|<(?:" + names + r")\s*/>", re.DOTALL | re.IGNORECASE)
    commands = [match[0] for match in actions.finditer(text)]
    thought = actions.sub("", text).strip() or "Consider recent experiences, input and possible actions."
    return "<thinking>" + thought + "</thinking>" + "".join(commands)


@pytest.fixture
def scriptResponse():
    return _scriptedResponse


def _loadPackModule():
    """Imports the AppPack CodeEntry for its pure functions (e.g. the game engine)."""
    path = APP_ROOT / "pack" / "codeEntry.py"
    spec = importlib.util.spec_from_file_location("aiBuddyPackForTests", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


packModule = _loadPackModule()


class Harness:
    """One RuntimeHost with AI Buddy and a scripted stub provider."""

    def __init__(self, tmp_path: Path, responses, *, applicationId: str | None = None,
                 memory: dict | None = None, settings: dict | None = None,
                 interruptPolicy: str = "finish", frontend: bool = False, llama: dict | None = None,
                 promptPackRoot: Path | None = None, measure: bool = False) -> None:
        """llama: a managed llama.cpp catalog; the platform-managed server replaces the stub provider
        (process and HTTP must then be faked by the test, see test_checkpointH.py)."""
        stubRoot = tmp_path / "stub"
        packDir = stubRoot / "stubProvider"
        if not packDir.exists():
            packDir.mkdir(parents=True)
            (packDir / "manifest.json").write_text(json.dumps({
                "packId": "test.stubProvider", "kind": "modPack", "version": "0.0.0",
                "codeEntries": [{"id": "provider", "source": "codeEntry.py"}]}), encoding="utf-8")
            (packDir / "codeEntry.py").write_text(_STUB_PROVIDER, encoding="utf-8", newline="\n")
        self.log = tmp_path / "provider-log.jsonl"
        self.store = ApplicationStore(tmp_path / "saves")
        if promptPackRoot is None:
            promptPackRoot = tmp_path / "default-buddy-pack"
            if not promptPackRoot.exists():
                # Saved developer settings must not change the default test contract.
                # Reuse this copy across harness restarts within the same test.
                shutil.copytree(APP_ROOT / "pack", promptPackRoot,
                                ignore=shutil.ignore_patterns("*.local.*", "__pycache__"))
        self.managed = None if llama is None else managedModule.ManagedLlama(llama, appPackRoot=promptPackRoot)
        self.manualClock = ManualClock(datetime(2026, 11, 24, 21, 0, 0, tzinfo=timezone(timedelta(hours=1))))
        self.host = RuntimeHost(applicationStore=self.store, clock=self.manualClock,
                                packResolver=PackResolver(roots=(stubRoot, promptPackRoot, *FRONTEND_ROOTS, DRIVER_ROOT)),
                                **({} if self.managed is None else {"providerComposers": (self.managed.composer,)}))
        self.host.start()
        self.closed = False
        aiBuddy = {"providerName": "stub" if llama is None else "llama.cpp", "proactive": {"enabled": False}}
        if memory is not None:
            aiBuddy["memory"] = memory
        aiBuddy.update(settings or {})
        scripted = []
        for response in responses:
            if isinstance(response, str):
                response = _scriptedResponse(response)
            elif isinstance(response, dict) and "text" in response and not response.get("verbatim"):
                response = {**response, "text": _scriptedResponse(response["text"])}
            scripted.append(response)
        config = {"aiBuddy": aiBuddy,
                  "stubProvider": {"responses": scripted, "log": str(self.log), "measure": measure}}
        plan = FRONTEND_PLAN if frontend else PLAN
        if llama is not None:
            plan = ManualActivationPlan(packIds=("llmDrivers.llamaCpp", *plan.packIds[1:]))
            config["llamaCpp"] = llama
        if frontend:
            config["frontendHost"] = {"title": "AI Buddy", "main": {"packId": "aiBuddy", "codeEntryId": "ui"}}
        if applicationId is None:
            self.runtime = self.host.createApplication(appPackId="aiBuddy", plan=plan, config=config)
        else:
            self.runtime = self.host.loadApplication(appPackId="aiBuddy", applicationId=applicationId,
                                                     plan=plan, config=config)
        self._queueHeld = False
        self.spoken: list[str] = []
        self.diagnostics: list[str] = []
        self.pauses: list[dict] = []
        self.outputPauses: list[dict] = []
        self.finished: list[dict] = []
        events = driverModule.DriverEvents(
            speak=self.spoken.append, diagnostic=self.diagnostics.append,
            paused=self._paused, inferenceFinished=self.finished.append)
        self.driver = driverModule.BuddyLoop(self.runtime, events=events, interruptPolicy=interruptPolicy,
                                               start=False)
        self.channel = self.bridge = None
        if frontend:
            # Obtained by AI Buddy's onApplicationRun hook, read from its HostLink.
            self.channel = self.driver.link.service("channel")
            self.bridge = bridgeModule.FrontendBridge(self.driver, self.channel)
            self.driver.events = self.bridge.wrap(self.driver.events)
        self.driver.start()

    def _paused(self, info: dict) -> None:
        """Records breakpoint pauses: prompt phase in pauses, response phase in outputPauses."""
        (self.outputPauses if info.get("phase") == "output" else self.pauses).append(info)

    def continueRun(self) -> None:
        """Continues and settles, passing through response pauses, up to the next prompt pause or idle."""
        self.driver.continueExecution()
        self.settle()
        while (self.driver.debug.pausedInference or {}).get("phase") == "output":
            assert not self.driver.debug.pausedInference.get("formatError"), "Response format invalid; repair or explicitly retry."
            self.driver.continueExecution()
            self.settle()

    @property
    def now(self) -> datetime:
        return self.manualClock.now()

    def clock(self) -> str:
        """Test-controlled wall clock (the host's ManualClock); advance() moves it."""
        return self.now.isoformat(timespec="seconds")

    def advance(self, seconds: float) -> None:
        """Moves the host clock; a step due by then runs (settle to wait for it)."""
        self.manualClock.advance(seconds)

    @property
    def state(self):
        return self.runtime.applicationRun.application.committedState

    def holdQueue(self) -> None:
        """Pauses the executor so the next submissions queue up together (as one batch of
        commands); the next settle resumes it, and the queued Jobs run in order before any step."""
        if not self._queueHeld:
            self._queueHeld = True
            self.runtime.executor.pause()

    def settle(self, timeout: float = 15.0) -> None:
        """Releases a queue or stepping hold, then waits until the executor has nothing to do
        now (idle, sleeping before a due time, paused or faulted) and all is mirrored."""
        if self._queueHeld:
            self._queueHeld = False
            self.runtime.executor.resume()
        self.driver.releaseHold()
        assert self.driver.waitQuiet(timeout), f"driver did not settle: {self.runtime.executor.snapshot()}"

    def stepInferences(self, count: int = 1) -> None:
        """Lets the executor run until count inferences are processed, then holds it there.
        Register before submitting the work that leads to them; the next settle releases it."""
        self.driver.holdAfterInferences(count)

    def providerPrompts(self) -> list[str]:
        if not self.log.exists():
            return []
        return [json.loads(line)["prompt"] for line in self.log.read_text(encoding="utf-8").splitlines()]

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.driver.close()
            self.host.stop()

    def run(self, *messages: str) -> None:
        """Submits messages one at a time, settling after each."""
        for message in messages:
            self.driver.submitInput(message)
            self.settle()

    def developer(self, capabilityId: str, payload=None):
        """Runs a developer intervention through the driver and returns its result."""
        future = self.driver.developerJob(capabilityId, payload)
        self.settle()
        return future.result(timeout=5)

    def work(self, workId: str) -> dict:
        return self.read("aiBuddy.debug.record.describe@1", {"id": workId})

    def read(self, capabilityId: str, payload=None):
        """Reads through inspection (waits for a running Job; tests read when settled)."""
        return self.runtime.invokeInspection(capabilityId, payload)




@pytest.fixture
def makeHarness(tmp_path: Path):
    """Returns a factory for harnesses sharing one tmp_path (and save root)."""
    created: list[Harness] = []

    def factory(responses, **kwargs) -> Harness:
        harness = Harness(tmp_path, responses, **kwargs)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.close()


@pytest.fixture
def engine():
    """The AppPack module, for deterministic Minesweeper computations in tests."""
    return packModule
