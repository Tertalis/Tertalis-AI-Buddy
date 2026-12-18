# file: first-party/applications/aiBuddy/pack/codeEntry.py ; version: 34
"""AI Buddy AppPack CodeEntry (materialization Checkpoints A to H, rule-based Minesweeper).

All AI Buddy state lives in the Application's committed Value System root
under ``aibuddy/``, so it is saved and restored by the platform SaveBundle
mechanism. Every mutating capability is intended to run as one Tertalis Job:
its writes become authoritative only when the Job commits.

State layout (schema aibuddy.state@5):
    aibuddy/meta                       schema, creation time, migrations
    aibuddy/lifecycle                  active / resting / inactive, notices
    aibuddy/personality                authoritative personality
    aibuddy/experiences/<eNNNNNN>      almost-literal experiences
    aibuddy/memories/<mNNNNNN>         deliberate memories, with origin
    aibuddy/situation/<sNNNNNN>        State / Important State information
    aibuddy/work/open                  ids of non-terminal things to do
    aibuddy/work/<wNNNNNN>             one thing to do and its working information
    aibuddy/inferences/<iNNNNNN>       diagnostic inference record
    aibuddy/outbox/<oNNNNNN>           one deliberate outgoing communication
    aibuddy/games/<gNNNNNN>            one Minesweeper game, independent of inference;
                                       play "rules" or "free", lostBy (board before a fatal rule move)
    aibuddy/rules/<rNNNNNN>            one rule: an ordered, scoped instruction; a Minesweeper
                                       rule for rule-based play also has its parsed definition
    aibuddy/passive/cursor             how far passive memory processing has reviewed
    aibuddy/outbox/delivered           highest delivered outbox number
    aibuddy/debug                      debugger state of one ApplicationRun (run-scoped)
    aibuddy/host/committed             commit evidence of the last step that changed state
    aibuddy/host/prompt-committed      content revision/digest; activation run and token
    aibuddy/conversation               versioned proactive episode/count/deadlines
    aibuddy/conversation-user-sequence  actual user-participation sequence
    (each collection also has a "sequence" counter)

Execution (application-execution step 6): the AppPack declares the step
aiBuddy.step@1 and the platform executor runs it. One step runs one phase
(process a generated inference, execute a prepared one, or prepare) and
returns "now", "idle" (also at a breakpoint) or "at" the next due time.
Input, interventions, breakpoint actions and delivery acknowledgements are
Jobs the host submits. Delivery itself is the host's: the step never marks
anything delivered.

The debugger state is saved like any other value but means something only
for the ApplicationRun it names: a new run ignores and replaces it
(breakpoints as configured by aiBuddy.breakpointsAtStart, no pause). Pause
ids contain the run id, so a pause id from an earlier run is always stale.

HostLink is the in-memory, never saved, run-scoped connection to the host
adapter: invocations publish what they did as batches, the running
inference streams its partial output there, and the launcher reads the
frontend services the onApplicationRun hook obtained.

Commit evidence: a step that changed state also writes a token (run id and
batch token) to aibuddy/host/committed in its own Job. The next AI Buddy
invocation of the run (a Job or an inspection; all of them are serialized
by the run lane, after the step's Job committed or rolled back) compares the
committed token with the pending one and publishes a confirmation. So the
host acts on a step's batch only when it is known to be committed.
Prompt reload uses separate committed marker evidence: content revision
and digest survive saved-instance restart; activation run and token
uniquely distinguish even a provenance-only candidate from prior state.

Things to do are undertakings of an activity. Eligibility (may it advance
now?) is decided separately from selection (which eligible one advances?).
Both are deterministic here and their reasons are recorded. Inference may
be asked to choose through a Choice undertaking.

Personal memory material is experiences plus memories. Diagnostic records
are not retrieved as memory but are reachable through provenance.
Capabilities under ``aiBuddy.debug.`` are developer interventions; nothing
produced by inference is ever mapped to them.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import shutil
import string
import time
import unicodedata
from pathlib import Path

import json5
import math
import sys
import random
import re
import threading
from collections import deque
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from backend.application.executionScope import currentExecutionScope
from backend.llm.executionSessions import FreshContext
from backend.llm.llmTypes import LlmQuery
from backend.llm.structuredMessages import LlmMessage, LlmMessages
from backend.orchestration.cancellation import ExecutionCancelled
from backend.values import MISSING

STATE_SCHEMA = "aibuddy.state@7"
LEGACY_RESULT_CONTRACT = "aibuddy.result.tags@6"
RESULT_CONTRACT = "aibuddy.result.tags@7"
RETRIEVAL_METHOD = "aibuddy.retrieval.lexical@1"
SCHEDULING_POLICY = "aibuddy.scheduling.tiers@1"

_META = "aibuddy/meta"
_PERSONALITY = "aibuddy/personality"
_LIFECYCLE = "aibuddy/lifecycle"
_LLM = "aibuddy/llm"
_PASSIVE_COVERAGE = "aibuddy/passive/coverage"
_PASSIVE_CURSOR = "aibuddy/passive/cursor"
_SEQUENCES = {
    "experience": ("aibuddy/experiences/sequence", "aibuddy/experiences", "e"),
    "memory": ("aibuddy/memories/sequence", "aibuddy/memories", "m"),
    "situation": ("aibuddy/situation/sequence", "aibuddy/situation", "s"),
    "work": ("aibuddy/work/sequence", "aibuddy/work", "w"),
    "inference": ("aibuddy/inferences/sequence", "aibuddy/inferences", "i"),
    "outbox": ("aibuddy/outbox/sequence", "aibuddy/outbox", "o"),
    "game": ("aibuddy/games/sequence", "aibuddy/games", "g"),
    "rule": ("aibuddy/rules/sequence", "aibuddy/rules", "r"),
}
_WORK_OPEN = "aibuddy/work/open"
_OUTBOX_DELIVERED = "aibuddy/outbox/delivered"
_DEBUG = "aibuddy/debug"
_PENDING_ERROR_ACK = "aibuddy/pending-error-ack"
_HOST_COMMITTED = "aibuddy/host/committed"
_PROMPT_COMMITTED = "aibuddy/host/prompt-committed"
_PROACTIVE = "aibuddy/conversation"
_USER_SEQUENCE = "aibuddy/conversation-user-sequence"
_COMPOSITION = "aibuddy/composition"
_COMPOSITION_LEASE_SECONDS = 45
STEP_CAPABILITY = "aiBuddy.step@1"

_MEMORY_DEFAULTS = {"recentLimit": 4, "automaticLimit": 5, "recallLimit": 5, "maxContinuations": 4}
_DEFAULT_TIME_PRESSURE = [
    {"afterSeconds": 3, "phrase": "thinking.pressure.review"},
    {"afterSeconds": 30, "phrase": "thinking.pressure.focus"},
    {"afterSeconds": 120, "phrase": "thinking.pressure.conclude"},
]
_STATE_LIMIT = 3
_ACTIVITY_DEFAULTS = {"maxSteps": 100, "maxIdleSteps": 3, "movesPerStep": 3, "stepsInPrompt": 3,
                      "investigateLosses": 1, "appliesPerStep": 1}
_RULE_SCOPES = ("general", "minesweeper", "user-input", "task")
_PASSIVE_DEFAULTS = {"batchSize": 20, "maxCandidates": 3, "candidateLifetimeSeconds": 86400}
_MINESWEEPER_DEFAULTS = {"width": 9, "height": 9, "mines": 10}
# How new games are played: "rules" (each move applies a rule) or "free" (direct moves).
_MINESWEEPER_PLAY = ("rules", "free")
_MINESWEEPER_OPTIONS = {"play": "rules", "newGameAfterReview": True}
_LIFECYCLE_HISTORY_LIMIT = 50

# Activities: how an undertaking is processed and which category it belongs to.
# "passive" processing may run while AI Buddy is inactive or resting; it must
# never express anything or activate AI Buddy.
ACTIVITIES = {
    "initiate-conversation": {"strategy": "inference", "category": "conversation", "passive": False},
    "process-user-input": {"strategy": "inference", "category": "user-input", "passive": False},
    "task": {"strategy": "inference", "category": "task", "passive": False},
    "recheck": {"strategy": "inference", "category": "task", "passive": False},
    "choice": {"strategy": "inference", "category": "choice", "passive": False},
    "minesweeper": {"strategy": "inference", "category": "activity", "passive": False},
    "investigation": {"strategy": "inference", "category": "task", "passive": False},
    "reaction": {"strategy": "inference", "category": "task", "passive": False},
    "memory-processing": {"strategy": "inference", "category": "passive", "passive": True},
    "salient-subjects": {"strategy": "inference", "category": "passive", "passive": True},
    "periodic-check": {"strategy": "deterministic", "category": "periodic", "passive": True},
}
_ESTABLISHABLE_ACTIVITIES = ("minesweeper",)  # by AI Buddy with <activity>
_PERIODIC_ACTIVITIES = ("minesweeper", "memory-processing", "salient-subjects")
_PASSIVE_INFERENCE = ("memory-processing", "salient-subjects")
_TERMINAL = {"completed", "abandoned", "expired", "failed"}
_TIER_NAMES = ("interrupt directive", "user input", "important", "normal", "optional")

_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE)
_ACTION_TAGS = ("say", "recall", "remember", "continue", "intend", "choose", "stop", "rest", "activity",
                "rule", "revise", "reorder", "retire", "disregard", "react", "candidate", "apply", "norule")
_EMPTY_ACTIONS = ("continue", "stop", "rest", "norule")  # actions that may be written without content
_GAME_OPS = re.compile(r"<(reveal|flag|unflag)>(.*?)</\1>", re.DOTALL | re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small state helpers
# ---------------------------------------------------------------------------

_TEXT_ROLES = ("builtPrompt", "prompt", "submittedPrompt", "generatedOutput", "rawOutput")
_INFERENCE_PREFIX = _SEQUENCES["inference"][1] + "/i"


def _textContainers(record):
    yield record, _TEXT_ROLES
    for attempt in record.get("rejectedAttempts", []):
        yield attempt, _TEXT_ROLES
        for turn in attempt.get("followUp", []):
            yield turn, ("content",)
    for turn in record.get("followUp", []):
        yield turn, ("content",)


def _copyRoles(record):
    # Only clone objects that can own references. Never change the live event or a stored revision.
    def clone(row):
        result = dict(row)
        if "followUp" in row:
            result["followUp"] = [dict(turn) for turn in row["followUp"]]
        return result

    result = clone(record)
    if "rejectedAttempts" in record:
        result["rejectedAttempts"] = [clone(row) for row in record["rejectedAttempts"]]
    return result


def _compactInference(record):
    """Intern equal text in this revision only. Keep unique strings inline."""
    counts = {}
    for row, fields in _textContainers(record):
        for field in fields:
            text = row.get(field)
            if isinstance(text, str):
                counts[text] = counts.get(text, 0) + 1
    pool = [text for text, count in counts.items() if count > 1]
    if not pool:
        return record
    indexes = {text: i for i, text in enumerate(pool)}
    result = _copyRoles(record)
    result["textPool"] = {"version": 1, "values": pool}
    for row, fields in _textContainers(result):
        for field in fields:
            text = row.get(field)
            if isinstance(text, str) and text in indexes:
                row[field] = {"ref": indexes[text]}
    return result


def _expandInference(record):
    if "textPool" not in record:
        return record
    result = _copyRoles(record)
    pool = result.pop("textPool")
    if not isinstance(pool, dict) or pool.get("version") != 1 or not isinstance(pool.get("values"), list):
        raise ValueError("Unsupported inference text pool.")
    values = pool["values"]
    for row, fields in _textContainers(result):
        for field in fields:
            ref = row.get(field)
            if ref is None or isinstance(ref, str):
                continue
            index = ref.get("ref") if isinstance(ref, dict) else None
            if (type(index) is not int or set(ref) != {"ref"} or not 0 <= index < len(values)
                    or not isinstance(values[index], str)):
                raise ValueError(f"Invalid inference reference for {field}.")
            row[field] = values[index]
    return result


def _pressure():
    """One disk observation per invocation, shared by scheduling and phase checks."""
    ctx = _INVOCATION.get()
    if not isinstance(ctx, _GuardedContext):
        return False
    if ctx.pressure is None:
        reserve, root = ctx.link.budgetPolicy
        free = None
        if root and (reserve or ctx.inspection):
            try:
                free = shutil.disk_usage(root).free
            except (OSError, ValueError):
                pass
        size = ctx.link.lastBundleBytes
        threshold = reserve + size
        ctx.pressure = {"reserveBytes": reserve, "freeBytes": free, "lastBundleBytes": size,
                        "optionalHeld": bool(reserve and (free is None or free <= threshold))}
    return ctx.pressure["optionalHeld"]


def describeBudget(ctx, payload):
    """Run-local counters. The adapter adds storage observations outside the application lane."""
    _pressure()
    return {**ctx.pressure, "activity": dict(ctx.link.activity), "runId": ctx.link.applicationRunId,
            "sequences": {kind: _load(ctx.memory, spec[0], 0) for kind, spec in _SEQUENCES.items()},
            "acknowledgedThrough": _load(ctx.memory, _OUTBOX_DELIVERED, 0)}


def _load(view, address, default=None):
    """Loads one value, mapping an absent value to default."""
    value = view.load(address)
    ctx = _INVOCATION.get()
    if isinstance(ctx, _GuardedContext):
        ctx.cost["logicalReads"] += 1
        if isinstance(value, dict) and address.startswith(("aibuddy/experiences/e", "aibuddy/memories/m")):
            ctx.cost["materialTextBytesRead"] += len(value.get("text", "").encode("utf-8", errors="replace"))
    if value is MISSING:
        return default
    if isinstance(value, dict) and address.startswith(_INFERENCE_PREFIX):
        return _expandInference(value)
    return value


def _managedModels(ctx) -> tuple[str, ...] | None:
    """Model names of the platform-managed llama.cpp catalog, or None in external mode.

    The launcher passes the host-approved catalog as ctx.config["llamaCpp"]
    unchanged (the platform rejects any difference), so its model names are
    exactly the selectors AI Buddy has been granted.
    """
    llama = ctx.config.get("llamaCpp")
    if not isinstance(llama, dict) or llama.get("manageServer") is not True:
        return None
    models = llama.get("models")
    return tuple(models) if isinstance(models, dict) else ()


def _defaultModel(ctx, models: tuple[str, ...]) -> str | None:
    default = ctx.config["llamaCpp"].get("defaultModel")
    return default if default in models else (models[0] if models else None)


def _selectedModel(ctx, view) -> str | None:
    """Managed: the model chosen in AI Buddy state if still configured, else the default.

    External: the configured aiBuddy.model (usually None: the server's own model).
    """
    models = _managedModels(ctx)
    if models is None:
        return _settings(ctx)["model"]
    chosen = (_load(view, _LLM, {}) or {}).get("model")
    return chosen if chosen in models else _defaultModel(ctx, models)


def _ensureModel(ctx, providerName: str, model: str) -> None:
    """Managed: loads the model on the platform-managed server, or keeps it (no-op when loaded).

    Only an idle server can switch; the platform refuses immediately when busy
    or when an earlier request left its state unknown (known limitation: then
    only an AI Buddy restart helps).
    """
    ctx.llm.transitionProfile(ctx.llm.profile(providerName=providerName, model=model))


def _itemAddress(kind: str, number: int) -> tuple[str, str]:
    """Returns (identifier, address) for one sequenced record."""
    _sequence, base, prefix = _SEQUENCES[kind]
    identifier = f"{prefix}{number:06d}"
    return identifier, f"{base}/{identifier}"


def _addressOf(identifier: str) -> str:
    """Maps a record identifier back to its address."""
    if type(identifier) is not str or not re.fullmatch(r"[a-z](?:[0-9]{6}|[1-9][0-9]{6,})", identifier):
        raise ValueError(f"Invalid AI Buddy record identifier: {identifier!r}.")
    for _sequence, base, prefix in _SEQUENCES.values():
        if identifier[0] == prefix:
            return f"{base}/{identifier}"
    raise ValueError(f"Unknown AI Buddy record identifier: {identifier!r}.")


def _allocate(transaction, kind: str) -> tuple[str, str]:
    """Allocates the next identifier of one record kind inside transaction."""
    sequenceAddress = _SEQUENCES[kind][0]
    number = _load(transaction, sequenceAddress, 0) + 1
    transaction.set(sequenceAddress, number)
    return _itemAddress(kind, number)


# The invocation Context of the running AI Buddy capability or hook, for its
# clock; and the event list of the running invocation, for its HostLink batch.
_INVOCATION: ContextVar = ContextVar("aiBuddyInvocation", default=None)
_JOURNAL: ContextVar = ContextVar("aiBuddyJournal", default=None)
_ACTIVE: ContextVar = ContextVar("aiBuddyActiveInvocation", default=None)
# A draft render uses its own snapshot for both helper wording and the
# renderer, without mutating HostLink or publishing a configuration.
_PROMPT_RENDER_OVERRIDE: ContextVar = ContextVar("aiBuddyPromptRenderOverride", default=None)


def _now(payload) -> str:
    """Returns a payload-supplied time (tests), else the time of the invocation's clock.

    Outside any invocation (pure functions called directly) it is local time.
    """
    if isinstance(payload, dict) and type(payload.get("now")) is str:
        return payload["now"]
    ctx = _INVOCATION.get()
    if ctx is not None:
        return ctx.clock.now().isoformat(timespec="seconds")
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _note(kind: str, **data) -> None:
    """Records one event for the host in the running invocation's batch (if any)."""
    journal = _JOURNAL.get()
    if journal is not None:
        journal.append({"kind": kind, **data})


def _diagnostic(text: str) -> None:
    """Records one diagnostic line for the host."""
    _note("diagnostic", text=text)


def _parseTime(value: str) -> datetime:
    """Parses an ISO-8601 time; naive values are treated as UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _secondsBetween(earlier: str, later: str) -> float:
    """Returns elapsed seconds from earlier to later."""
    return (_parseTime(later) - _parseTime(earlier)).total_seconds()


def _shift(value: str, seconds: float) -> str:
    """Returns value shifted by seconds, keeping its offset."""
    return (_parseTime(value) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _sha256(text: str) -> str:
    """Returns the hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _requirePayload(payload, *keys):
    """Requires a dict payload containing the named keys."""
    if not isinstance(payload, dict):
        raise TypeError("AI Buddy capability payload must be an object.")
    missing = [key for key in keys if key not in payload]
    if missing:
        raise ValueError(f"AI Buddy capability payload is missing: {', '.join(missing)}.")
    return payload


def _settings(ctx) -> dict:
    """Returns AI Buddy runtime configuration with defaults."""
    raw = ctx.config.get("aiBuddy", {})
    if not isinstance(raw, dict):
        raise TypeError("aiBuddy configuration must be an object.")
    providerName = raw.get("providerName", "llama.cpp")
    if type(providerName) is not str or not providerName:
        raise ValueError("aiBuddy.providerName must be a non-empty string.")
    model = raw.get("model")
    if model is not None and (type(model) is not str or not model):
        raise ValueError("aiBuddy.model must be a non-empty string or null.")
    providerOptions = raw.get("providerOptions", {})
    if not isinstance(providerOptions, dict):
        raise TypeError("aiBuddy.providerOptions must be an object.")
    providerOptions = dict(providerOptions)
    nativeReasoning = raw.get("nativeReasoning", "off")
    if nativeReasoning not in ("off", "preserve"):
        raise ValueError("aiBuddy.nativeReasoning must be off or preserve.")
    if nativeReasoning == "off" and providerName == "llama.cpp":
        kwargs = dict(providerOptions.get("chatTemplateKwargs") or {})
        if (providerOptions.get("reasoningEffort", "none") != "none" or kwargs.get("enable_thinking") is True
                or kwargs.get("reasoning_effort", "none") != "none"):
            raise ValueError("Native reasoning options conflict with aiBuddy.nativeReasoning=off; use preserve to retain them.")
        # One request authority, consistent with the existing provider contract.
        kwargs.pop("reasoning_effort", None)
        kwargs["enable_thinking"] = False
        providerOptions.update(reasoningEffort="none", chatTemplateKwargs=kwargs)
    memory = dict(_MEMORY_DEFAULTS)
    rawMemory = raw.get("memory", {})
    if not isinstance(rawMemory, dict):
        raise TypeError("aiBuddy.memory must be an object.")
    for key, value in rawMemory.items():
        if key not in _MEMORY_DEFAULTS:
            raise ValueError(f"Unknown aiBuddy.memory setting {key!r}.")
        if type(value) is not int or value < 0:
            raise ValueError(f"aiBuddy.memory.{key} must be a non-negative integer.")
        memory[key] = value
    pressure = raw.get("timePressure")
    if pressure is None:
        pressure = [{"afterSeconds": item["afterSeconds"], "text": _phrase(item["phrase"], p0="{seconds}")}
                    for item in _DEFAULT_TIME_PRESSURE]
    if not isinstance(pressure, list) or not all(
            isinstance(item, dict) and isinstance(item.get("afterSeconds"), (int, float))
            and type(item.get("text")) is str for item in pressure):
        raise ValueError("aiBuddy.timePressure must be a list of {afterSeconds, text}.")
    pressureCategories = raw.get("timePressureCategories", ["user-input"])
    periodic = raw.get("periodic", [])
    if not isinstance(periodic, list) or not all(
            isinstance(item, dict) and type(item.get("name")) is str and item["name"]
            and isinstance(item.get("everySeconds"), (int, float)) and item["everySeconds"] > 0
            for item in periodic):
        raise ValueError("aiBuddy.periodic must be a list of {name, everySeconds}.")
    for entry in periodic:
        if entry.get("establishes") not in (None, *_PERIODIC_ACTIVITIES):
            raise ValueError(f"aiBuddy.periodic {entry['name']!r} establishes an unknown activity.")
    activity = dict(_ACTIVITY_DEFAULTS)
    for key, value in raw.get("activity", {}).items():
        if key not in _ACTIVITY_DEFAULTS or type(value) is not int or value < (0 if key == "investigateLosses" else 1):
            raise ValueError(f"Invalid aiBuddy.activity setting {key!r}.")
        activity[key] = value
    minesweeper = {**_MINESWEEPER_DEFAULTS, **_MINESWEEPER_OPTIONS}
    for key, value in raw.get("minesweeper", {}).items():
        if key == "play":
            valid = value in _MINESWEEPER_PLAY
        elif key == "newGameAfterReview":
            valid = type(value) is bool
        else:
            valid = key in _MINESWEEPER_DEFAULTS and type(value) is int and value >= 1
        if not valid:
            raise ValueError(f"Invalid aiBuddy.minesweeper setting {key!r}.")
        minesweeper[key] = value
    passive = dict(_PASSIVE_DEFAULTS)
    for key, value in raw.get("passive", {}).items():
        if key not in _PASSIVE_DEFAULTS or type(value) is not int or value < (0 if key == "candidateLifetimeSeconds" else 1):
            raise ValueError(f"Invalid aiBuddy.passive setting {key!r}.")
        passive[key] = value
    lifetime = raw.get("intentionLifetimeSeconds")
    if lifetime is not None and (not isinstance(lifetime, (int, float)) or lifetime <= 0):
        raise ValueError("aiBuddy.intentionLifetimeSeconds must be positive or null.")
    breakpointsAtStart = raw.get("breakpointsAtStart", False)
    if type(breakpointsAtStart) is not bool:
        raise ValueError("aiBuddy.breakpointsAtStart must be true or false.")
    ruleBreakpointsAtStart = raw.get("ruleBreakpointsAtStart", True)
    if type(ruleBreakpointsAtStart) is not bool:
        raise ValueError("aiBuddy.ruleBreakpointsAtStart must be true or false.")
    return {"providerName": providerName, "model": model, "providerOptions": providerOptions,
            "nativeReasoning": nativeReasoning,
            "memory": memory, "timePressure": sorted(pressure, key=lambda item: item["afterSeconds"]),
            "timePressureCategories": list(pressureCategories), "periodic": periodic,
            "intentionLifetimeSeconds": lifetime, "activity": activity, "minesweeper": minesweeper,
            "passive": passive, "breakpointsAtStart": breakpointsAtStart,
            "ruleBreakpointsAtStart": ruleBreakpointsAtStart,
            "proactive": _proactiveSettings(ctx, raw)}


def _proactiveSettings(ctx, raw):
    policy = _json5Object(ctx.io.readText(ctx.packRoot / "conversation.json5"), "conversation.json5")
    if set(policy) != {"enabled", "initialDelaySeconds", "intervalSeconds", "maxInitiations"}:
        raise ValueError("conversation.json5 must define exactly the conversation policy settings.")
    overrides = raw.get("proactive", {})
    if not isinstance(overrides, dict) or set(overrides) - set(policy):
        raise ValueError("aiBuddy.proactive must contain only known conversation settings.")
    policy.update(overrides)
    if type(policy.get("enabled")) is not bool:
        raise ValueError("aiBuddy.proactive.enabled must be boolean.")
    for key in ("initialDelaySeconds", "intervalSeconds"):
        if type(policy.get(key)) not in (int, float) or not 0 < policy[key] <= 86400:
            raise ValueError(f"aiBuddy.proactive.{key} must be positive and at most 86400.")
    if type(policy.get("maxInitiations")) is not int or not 1 <= policy["maxInitiations"] <= 20:
        raise ValueError("aiBuddy.proactive.maxInitiations must be an integer from 1 to 20.")
    return policy


def _resetConversation(transaction, now):
    """New user participation or an explicit wake ends the old quiet episode."""
    for work in _openWork(transaction):
        if work["kind"] != "initiate-conversation":
            continue
        last = _lastInference(transaction, work)
        _supersede(transaction, last, "conversation-reset", now)
        _closeWork(transaction, work, state="abandoned", reason="conversation-superseded", at=now)
    transaction.set(_PROACTIVE, None)


def _compositionUntil(view, now):
    """Transient per-browser leases; a saved lease from another run is inert."""
    ctx = _INVOCATION.get()
    stored = _load(view, _COMPOSITION, {})
    if ctx is None or stored.get("applicationRunId") != ctx.identity.applicationRunId:
        return None
    times = [at for at in [*stored.get("clients", {}).values(), stored.get("resumeAt")]
             if at and _secondsBetween(now, at) > 0]
    return max(times, key=_parseTime) if times else None


def receiveComposition(ctx, payload):
    """Composition is presence, never user speech, an experience or participation."""
    payload = _requirePayload(payload, "clientId", "active")
    clientId, active = payload["clientId"], payload["active"]
    if type(clientId) is not str or not 1 <= len(clientId) <= 80 or type(active) is not bool:
        raise ValueError("Composition needs a clientId of 1-80 characters and boolean active.")
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    stored = _load(transaction, _COMPOSITION, {})
    sameRun = stored.get("applicationRunId") == ctx.identity.applicationRunId
    clients = {key: at for key, at in stored.get("clients", {}).items()
               if sameRun and _secondsBetween(now, at) > 0}
    if active:
        if clientId not in clients and len(clients) >= 64:
            raise ValueError("Too many concurrent composition clients.")
        clients[clientId] = _shift(now, _COMPOSITION_LEASE_SECONDS)
    else:
        clients.pop(clientId, None)
    grace = _settings(ctx)["proactive"]["initialDelaySeconds"]
    transaction.set(_COMPOSITION, {"applicationRunId": ctx.identity.applicationRunId,
                                 "clients": clients,
                                 "resumeAt": None if active else _shift(now, grace)})
    transaction.commit()
    return {"composingUntil": _compositionUntil(ctx.memory, now)}


def _conversationCycle(transaction, policy, now, decision):
    """Last scheduling fallback. Returns whether persistent state changed."""
    if not policy["enabled"] or _lifecycle(transaction)["state"] != "active" or _pressure():
        return False
    episode = _load(transaction, _PROACTIVE)
    ctx = _INVOCATION.get()
    if (episode and episode["state"] == "waiting" and episode.get("compositionRunId")
            and episode["compositionRunId"] != ctx.identity.applicationRunId):
        episode = {**episode, "nextAt": None, "compositionRunId": None}
        transaction.set(_PROACTIVE, episode)
    composingUntil = _compositionUntil(transaction, now)
    if composingUntil:
        deadline = max((composingUntil, episode.get("earliestNextAt") or composingUntil), key=_parseTime) if episode else composingUntil
        if episode and episode["state"] == "waiting" and episode.get("nextAt") != deadline:
            transaction.set(_PROACTIVE, {**episode, "nextAt": deadline,
                                         "compositionRunId": ctx.identity.applicationRunId})
            return True
        return False
    if decision["selected"] is not None:
        work = _work(transaction, decision["selected"])
        if work["kind"] != "initiate-conversation" and episode and episode.get("nextAt"):
            transaction.set(_PROACTIVE, {**episode, "nextAt": None})
            return True
        return False
    if episode is None:
        episode = {"format": "aibuddy.conversation@1", "userSequence": _load(transaction, _USER_SEQUENCE, 0),
                   "createdAt": now, "state": "waiting", "delivered": 0, "history": [], "workId": None,
                   "nextAt": _shift(now, policy["initialDelaySeconds"]), "limit": policy["maxInitiations"],
                   "intervalSeconds": policy["intervalSeconds"]}
        transaction.set(_PROACTIVE, episode)
        return True
    if episode["state"] == "exhausted":
        _setLifecycle(transaction, _lifecycle(transaction), "resting", now=now,
                      by="orchestration", reason="unanswered conversation finished")
        return True
    if episode["state"] != "waiting":
        return False
    if not episode.get("nextAt"):
        deadline = _shift(now, policy["initialDelaySeconds"])
        if episode.get("earliestNextAt") and _parseTime(episode["earliestNextAt"]) > _parseTime(deadline):
            deadline = episode["earliestNextAt"]
        transaction.set(_PROACTIVE, {**episode, "nextAt": deadline})
        return True
    if _secondsBetween(episode["nextAt"], now) < 0:
        return False
    # Hold even the first initiation behind ordinary committed speech.
    if _load(transaction, _OUTBOX_DELIVERED, 0) < _load(transaction, _SEQUENCES["outbox"][0], 0):
        transaction.set(_PROACTIVE, {**episode, "nextAt": None})
        return True
    ordinal = episode["delivered"] + 1
    workId = _newWork(transaction, kind="initiate-conversation", now=now, optional=True,
                      origin={"by": "idle-conversation"}, extra={"conversation": {
                          "userSequence": episode["userSequence"], "ordinal": ordinal,
                          "limit": episode["limit"], "history": episode["history"],
                          "historyIds": episode.get("historyIds", [])}})
    transaction.set(_PROACTIVE, {**episode, "state": "thinking", "workId": workId, "nextAt": None})
    return True


def _finishConversation(transaction, now):
    """Finish delivery once, then either schedule a follow-up or request rest."""
    episode = _load(transaction, _PROACTIVE)
    if not episode or episode["state"] != "delivery":
        return
    if _load(transaction, _OUTBOX_DELIVERED, 0) < episode["through"]:
        return
    count = episode["delivered"] + 1
    exhausted = episode["restAfter"] or count >= episode["limit"]
    transaction.set(_PROACTIVE, {**episode, "delivered": count,
                                 "state": "exhausted" if exhausted else "waiting",
                                 "earliestNextAt": _shift(now, episode["intervalSeconds"]),
                                 "nextAt": None if exhausted else _shift(now, episode["intervalSeconds"])})
    if exhausted and _lifecycle(transaction)["state"] == "active" and evaluateSchedule(transaction, now)["selected"] is None:
        _setLifecycle(transaction, _lifecycle(transaction), "resting", now=now,
                      by="orchestration", reason="unanswered conversation finished")


# ---------------------------------------------------------------------------
# Things to do
# ---------------------------------------------------------------------------

def _workDefaults(work: dict) -> dict:
    """Fills fields absent from records written by earlier schema versions."""
    kind = work["kind"]
    defaults = {
        "category": ACTIVITIES.get(kind, {}).get("category", "task"),
        "purpose": None,
        "origin": {"by": "user-input"} if kind == "process-user-input" else {"by": "unknown"},
        "important": False,
        "optional": False,
        "interrupt": False,
        "dependsOn": [],
        "notBefore": None,
        "expiresAt": None,
        "inputExperienceIds": [],
        "inferenceIds": [],
        "steps": [],
        "shownMemoryIds": [],
        "continuations": 0,
        "activeProcessingNs": 0,
        "startedAt": None,
        "lastAdvancedAt": None,
        "amendments": [],
        "amendmentSequence": len(work.get("amendments", [])),
        "supersessionsSinceProgress": 0,
    }
    if "inputDispositions" not in work:
        defaults["inputDispositions"] = {key: {"state": "unknown"} for key in work.get("inputExperienceIds", [])}
    return {**defaults, **work}


def _work(view, workId: str) -> dict:
    """Loads one thing to do with defaults applied."""
    return _workDefaults(_load(view, _addressOf(workId)))


def _openWork(view) -> list[dict]:
    """Returns open things to do in establishment order."""
    return [_work(view, workId) for workId in _load(view, _WORK_OPEN, [])]


def _lastInference(view, work):
    """Returns the latest inference record of work, or None."""
    return _load(view, _addressOf(work["inferenceIds"][-1])) if work["inferenceIds"] else None


def _newWork(transaction, *, kind: str, now: str, origin: dict, purpose: str | None = None,
             important: bool = False, optional: bool = False, dependsOn=(), notBefore: str | None = None,
             expiresAt: str | None = None, inputExperienceIds=(), extra: dict | None = None) -> str:
    """Establishes one pending thing to do (the Queue directive)."""
    if kind not in ACTIVITIES:
        raise ValueError(f"Unknown activity {kind!r}.")
    for dependency in dependsOn:
        if _load(transaction, _addressOf(dependency)) is None:
            raise ValueError(f"Unknown dependency {dependency!r}.")
    workId, address = _allocate(transaction, "work")
    inputExperienceIds = list(inputExperienceIds)
    transaction.set(address, _workDefaults({
        "id": workId, "kind": kind, "state": "pending", "createdAt": now, "origin": origin,
        "purpose": purpose, "important": important, "optional": optional,
        "dependsOn": list(dependsOn), "notBefore": notBefore, "expiresAt": expiresAt,
        "inputDispositions": {key: {"state": "pending"} for key in inputExperienceIds},
        "inputExperienceIds": inputExperienceIds, **(extra or {}),
    }))
    transaction.set(_WORK_OPEN, [*_load(transaction, _WORK_OPEN, []), workId])
    return workId


def _closeWork(transaction, work, *, state, reason, at=None):
    """Ends one thing to do and removes it from the open index."""
    if work["inputExperienceIds"]:
        dispositions = dict(work["inputDispositions"])
        for key in work["inputExperienceIds"]:
            if dispositions.get(key, {}).get("state") == "pending":
                dispositions[key] = {"state": state, "reason": reason}
        work = {**work, "inputDispositions": dispositions}
    transaction.set(_addressOf(work["id"]), {**work, "state": state, "endedReason": reason,
                                             "endedAt": at or _now({})})
    transaction.set(_WORK_OPEN, [item for item in _load(transaction, _WORK_OPEN, []) if item != work["id"]])


def _scheduleEntry(view, now, lifecycle, work):
    """Apply the same gates to new work and resumed inference phases."""
    entry = {"id": work["id"], "kind": work["kind"], "purpose": work["purpose"], "state": work["state"]}
    reason = None
    if work["state"] == "suspended":
        reason = "suspended"
    elif work["startedAt"] is None and work["expiresAt"] and _secondsBetween(work["expiresAt"], now) >= 0:
        reason = "expired"
    else:
        for dependency in work["dependsOn"]:
            state = _load(view, _addressOf(dependency))["state"]
            if state != "completed":
                reason = f"waiting for {dependency} ({state})"
                break
        if reason is None and work["notBefore"] and _secondsBetween(now, work["notBefore"]) > 0:
            reason = f"scheduled for {work['notBefore']}"
    if reason is None:
        if work["interrupt"]:
            tier = 0
        elif work["category"] == "user-input":
            tier = 1
        elif work["important"]:
            tier = 2
        elif work["optional"]:
            tier = 4
        else:
            tier = 3
        passive = ACTIVITIES[work["kind"]]["passive"]
        if work["kind"] == "initiate-conversation" and (lifecycle != "active" or _compositionUntil(view, now)):
            reason = "Conversation initiation requires active Buddy without a composing user"
        elif lifecycle == "inactive" and not passive:
            reason = "AI Buddy is inactive"
        elif lifecycle == "resting" and not passive and tier == 4:
            reason = "AI Buddy is resting; optional work waits"
    discretionary = work["optional"] or work["kind"] == "periodic-check"
    if reason is None and work.get("reviewRequired"):
        reason = "review required after memory revision"
    if reason is None and discretionary and not work["important"] and not work["interrupt"] and _pressure():
        # Complete already generated effects. A prepared call can wait without losing its frozen prompt.
        last = _lastInference(view, work)
        if not last or last["state"] != "generated":
            reason = "optional work held for disk reserve"
    if reason is None:
        entry.update({"eligible": True, "tier": tier, "tierName": _TIER_NAMES[tier],
                      "lastAdvancedAt": work["lastAdvancedAt"],
                      "passive": ACTIVITIES[work["kind"]]["passive"]})
    else:
        entry.update({"eligible": False, "reason": reason})
    return entry


def evaluateSchedule(view, now: str) -> dict:
    """Decides eligibility and selection for all open things to do.

    Returns {"policy", "now", "lifecycle", "candidates", "selected", "reason",
    "expire"}. Each candidate records whether it is eligible and why not, and
    eligible candidates record their tier. Selection: lowest tier first;
    within a tier the least recently advanced (never advanced first), then
    oldest. While AI Buddy is inactive only passive work is eligible; while
    it rests, optional non-passive work waits.
    """
    lifecycle = _lifecycle(view)["state"]
    candidates = []
    expire = []
    for work in _openWork(view):
        entry = _scheduleEntry(view, now, lifecycle, work)
        if entry.get("reason") == "expired":
            expire.append(work["id"])
        candidates.append(entry)
    eligible = [entry for entry in candidates if entry["eligible"]]
    eligible.sort(key=lambda entry: (entry["kind"] == "initiate-conversation", entry["tier"], entry["lastAdvancedAt"] is not None,
                                     entry["lastAdvancedAt"] or "", _itemNumber(entry)))
    selected = eligible[0]["id"] if eligible else None
    reason = None
    if selected is not None:
        first = eligible[0]
        others = [entry["id"] for entry in eligible[1:]]
        reason = f"{first['tierName']}; " + (
            "least recently advanced of its tier" if any(entry["tier"] == first["tier"] for entry in eligible[1:])
            else "highest eligible tier") + (f"; also eligible: {', '.join(others)}" if others else "")
    return {"policy": SCHEDULING_POLICY, "now": now, "lifecycle": lifecycle, "candidates": candidates,
            "selected": selected, "reason": reason, "expire": expire}


# ---------------------------------------------------------------------------
# Minesweeper engine (deterministic; game state is independent of inference)
# ---------------------------------------------------------------------------

def _neighbours(row: int, column: int, height: int, width: int):
    """Yields the in-bounds neighbours of a 1-based cell."""
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if (dr or dc) and 1 <= row + dr <= height and 1 <= column + dc <= width:
                yield row + dr, column + dc


def placeMines(width: int, height: int, mines: int, seed: int, row: int, column: int) -> list[list[int]]:
    """Places mines deterministically, keeping the first revealed cell safe.

    The first cell and its neighbours are kept free when the board allows;
    otherwise only the first cell is. Returns sorted 1-based [row, column].
    """
    cells = [(r, c) for r in range(1, height + 1) for c in range(1, width + 1)]
    protected = {(row, column), *_neighbours(row, column, height, width)}
    candidates = [cell for cell in cells if cell not in protected]
    if len(candidates) < mines:
        candidates = [cell for cell in cells if cell != (row, column)]
    chosen = random.Random(f"{seed}:{row}:{column}").sample(candidates, mines)
    return sorted([r, c] for r, c in chosen)


def newGame(*, gameId: str, width: int, height: int, mines: int, seed: int, now: str, workId: str | None,
            play: str = "free") -> dict:
    """Returns a new game record with every cell hidden.

    play is "rules" (every move applies one of AI Buddy's rules) or "free".
    """
    if mines >= width * height:
        raise ValueError("A Minesweeper game needs fewer mines than cells.")
    if play not in _MINESWEEPER_PLAY:
        raise ValueError(f"Unknown Minesweeper play {play!r}.")
    return {"id": gameId, "width": width, "height": height, "mineCount": mines, "seed": seed,
            "mines": None, "visible": ["#" * width for _ in range(height)], "status": "in-progress",
            "moves": [], "startedAt": now, "endedAt": None, "workIds": [workId] if workId else [],
            "play": play}


def _count(game: dict, row: int, column: int, mines: set) -> int:
    return sum((r, c) in mines for r, c in _neighbours(row, column, game["height"], game["width"]))


def applyMove(game: dict, op: str, row: int, column: int, *, now: str, by: str) -> tuple[dict, str]:
    """Applies one operation and returns (updated game, outcome).

    Illegal operations change nothing except the move history; their outcome
    says why. Operations on an ended game are illegal.
    """
    def finish(updated, outcome):
        move = {"op": op, "row": row, "column": column, "outcome": outcome, "at": now, "by": by}
        return {**updated, "moves": [*game["moves"], move]}, outcome

    if game["status"] != "in-progress":
        return finish(game, f"illegal: the game is already {game['status']}")
    if not (1 <= row <= game["height"] and 1 <= column <= game["width"]):
        return finish(game, f"illegal: row {row}, column {column} is outside the {game['height']}x{game['width']} board")
    grid = [list(line) for line in game["visible"]]
    cell = grid[row - 1][column - 1]
    if op == "flag":
        if cell != "#":
            return finish(game, "illegal: only a hidden cell can be flagged")
        grid[row - 1][column - 1] = "F"
        return finish({**game, "visible": ["".join(line) for line in grid]}, "flagged")
    if op == "unflag":
        if cell != "F":
            return finish(game, "illegal: the cell is not flagged")
        grid[row - 1][column - 1] = "#"
        return finish({**game, "visible": ["".join(line) for line in grid]}, "unflagged")
    if op != "reveal":
        return finish(game, f"illegal: unknown operation {op!r}")
    if cell == "F":
        return finish(game, "illegal: the cell is flagged; unflag it first")
    if cell != "#":
        return finish(game, "illegal: the cell is already revealed")

    minesList = game["mines"] or placeMines(game["width"], game["height"], game["mineCount"], game["seed"], row, column)
    mines = {(r, c) for r, c in minesList}
    updated = {**game, "mines": minesList}
    if (row, column) in mines:
        grid[row - 1][column - 1] = "*"
        updated.update(visible=["".join(line) for line in grid], status="lost", endedAt=now)
        return finish(updated, "hit a mine: the game is lost")
    revealed = 0
    pending = [(row, column)]
    while pending:
        r, c = pending.pop()
        if grid[r - 1][c - 1] != "#":
            continue
        count = _count(game, r, c, mines)
        grid[r - 1][c - 1] = "." if count == 0 else str(count)
        revealed += 1
        if count == 0:
            pending.extend(cell for cell in _neighbours(r, c, game["height"], game["width"])
                           if grid[cell[0] - 1][cell[1] - 1] == "#")
    updated["visible"] = ["".join(line) for line in grid]
    hiddenSafe = sum(1 for r in range(1, game["height"] + 1) for c in range(1, game["width"] + 1)
                     if updated["visible"][r - 1][c - 1] in "#F" and (r, c) not in mines)
    shown = updated["visible"][row - 1][column - 1]
    outcome = f"revealed {revealed} cell{'s' if revealed != 1 else ''}" + (
        f" (this cell shows {shown})" if shown != "." else " (this cell has no neighbouring mines)")
    if hiddenSafe == 0:
        updated.update(status="won", endedAt=now)
        outcome += "; every safe cell is revealed: the game is won"
    return finish(updated, outcome)


def renderBoard(game: dict, *, showMines: bool = False) -> list[str]:
    """Renders the visible board with 1-based row and column numbers."""
    width = game["width"]
    mines = {(r, c) for r, c in (game["mines"] or [])} if showMines else set()
    header = "     " + " ".join(f"{c:>2}" for c in range(1, width + 1))
    lines = [header]
    for r in range(1, game["height"] + 1):
        cells = []
        for c in range(1, width + 1):
            value = game["visible"][r - 1][c - 1]
            if showMines and value in "#F" and (r, c) in mines:
                value = "M" if value == "#" else "F!"
            cells.append(f"{value:>2}")
        lines.append(f"{r:>3}  " + " ".join(cells))
    return lines


def _parseCell(text: str) -> tuple[int, int] | None:
    """Parses "row,column" (or "row column") into 1-based integers."""
    numbers = re.findall(r"\d+", text)
    return (int(numbers[0]), int(numbers[1])) if len(numbers) == 2 else None


def _currentGame(view) -> dict | None:
    """Returns the game in progress, if any (one ongoing game at a time)."""
    last = _load(view, _SEQUENCES["game"][0], 0)
    game = _load(view, _itemAddress("game", last)[1]) if last else None
    return game if game is not None and game["status"] == "in-progress" else None


def _gameSummary(game: dict) -> str:
    flags = sum((line.count("F") for line in game["visible"]))
    return _phrase(
        "gameSummary.minesweeper_game_p0_p1_x_p2_p3_mines_p4_moves_so_far_p5",
        p0=game["id"],
        p1=game["height"],
        p2=game["width"],
        p3=game["mineCount"],
        p4=len(game["moves"]),
        p5=flags,
        p6=game["startedAt"],
    )


def _gamePlay(game: dict | None) -> str | None:
    """How a game is played: "rules" (every move applies a rule) or "free" (direct moves).

    Games saved before rule-based play have no "play" field and stay free.
    """
    return None if game is None else game.get("play", "free")


# ---------------------------------------------------------------------------
# Minesweeper rule definitions (written pattern rules; matching is diagnostic only)
#
# During rule-based play the model itself decides which rule applies and
# where. The engine parses and stores definitions and executes the move a
# rule names; it never searches the board for the model. The matcher below
# only records, for the developer, whether the named rule's pattern really
# was on the board at that cell. That evidence is never put into a prompt.
# ---------------------------------------------------------------------------

_PATTERN_SYMBOLS = frozenset("#F.12345678n?-oRM")
_PATTERN_MAX_SIZE = 7
_RULE_NAME_LIMIT = 60
_RULE_WHY_LIMIT = 400
_RULE_CONDITIONS = {"all-hidden": "every cell is hidden"}
_RULE_KEYS = ("name", "why", "when", "action", "symmetry", "pattern")


class RuleDefinitionError(ValueError):
    """A written Minesweeper rule cannot be used; the message says why.

    The message is the prompt phrase "ruleDefinition.<code>" (the model reads
    it in the next prompt), so its wording lives in prompt-parts.json5.
    """

    def __init__(self, code: str, **values):
        self.code = code
        self.values = values
        super().__init__(_phrase(f"ruleDefinition.{code}", **values))


def parseRuleDefinition(text: str, *, allowConditions: bool = False) -> dict:
    """Parses a written Minesweeper rule.

    Format (one "key: value" per line; the pattern rows follow "pattern:"):
        name: corner one
        why: the centre 1 has only one hidden neighbour
        action: flag
        symmetry: all
        pattern:
          ...
          .11
          .1M

    Returns {"name", "why", "action", "symmetry", "grid"}, or, for developer
    rules only (allowConditions), {"name", "why", "action", "condition"}.
    Raises RuleDefinitionError with a reason a model can act on.
    """
    if type(text) is not str or not text.strip():
        raise RuleDefinitionError("empty")
    fields: dict[str, str] = {}
    grid: list[str] = []
    inPattern = False
    for raw in text.strip().splitlines():
        line = raw.strip()
        if not line or set(line) <= {"`"}:
            continue
        match = re.match(r"([A-Za-z]+)\s*:\s*(.*)\Z", line)
        if match and match.group(1).lower() in _RULE_KEYS:
            key, value = match.group(1).lower(), match.group(2).strip()
            if key in fields:
                raise RuleDefinitionError("given_twice_p0", p0=key)
            fields[key] = value
            inPattern = key == "pattern"
            if inPattern and value:
                grid.append(re.sub(r"\s+", "", value))
            continue
        if match:
            raise RuleDefinitionError("unknown_field_p0", p0=match.group(1))
        if not inPattern:
            raise RuleDefinitionError("cannot_read_p0", p0=line)
        grid.append(re.sub(r"\s+", "", line))

    name = fields.get("name", "")
    if not name:
        raise RuleDefinitionError("needs_name")
    if len(name) > _RULE_NAME_LIMIT:
        raise RuleDefinitionError("name_too_long_p0", p0=_RULE_NAME_LIMIT)
    why = fields.get("why", "")
    if len(why) > _RULE_WHY_LIMIT:
        raise RuleDefinitionError("why_too_long_p0", p0=_RULE_WHY_LIMIT)
    actionWords = fields.get("action", "").lower().split()
    action = actionWords[0] if actionWords else None
    if action not in (None, "reveal", "flag"):
        raise RuleDefinitionError("bad_action")

    if "when" in fields:
        if not allowConditions:
            raise RuleDefinitionError("conditions_reserved")
        if "pattern" in fields or grid:
            raise RuleDefinitionError("condition_and_pattern")
        condition = fields["when"].lower()
        condition = next((key for key, words in _RULE_CONDITIONS.items() if condition in (key, words)), None)
        if condition is None:
            raise RuleDefinitionError("unknown_condition_p0", p0=", ".join(_RULE_CONDITIONS))
        if action not in (None, "reveal"):
            raise RuleDefinitionError("condition_reveal_only")
        return {"name": name, "why": why, "action": "reveal", "condition": condition}

    if not grid:
        raise RuleDefinitionError("needs_pattern")
    if len(grid) > _PATTERN_MAX_SIZE or any(not 1 <= len(row) <= _PATTERN_MAX_SIZE for row in grid):
        raise RuleDefinitionError("pattern_size_p0", p0=_PATTERN_MAX_SIZE)
    if len({len(row) for row in grid}) != 1:
        raise RuleDefinitionError("uneven_rows")
    unknown = sorted({symbol for row in grid for symbol in row} - _PATTERN_SYMBOLS)
    if unknown:
        raise RuleDefinitionError("unknown_symbols_p0", p0=" ".join(unknown))
    targets = {symbol for row in grid for symbol in row if symbol in "RM"}
    if not targets:
        raise RuleDefinitionError("needs_target")
    if len(targets) > 1:
        raise RuleDefinitionError("one_target_kind")
    implied = "reveal" if targets == {"R"} else "flag"
    if action is not None and action != implied:
        raise RuleDefinitionError("action_mismatch_p0_p1", p0=action, p1=targets.pop())
    symmetry = fields.get("symmetry", "all").lower() or "all"
    symmetry = {"yes": "all", "any": "all", "no": "none", "exact": "none"}.get(symmetry, symmetry)
    if symmetry not in ("all", "none"):
        raise RuleDefinitionError("bad_symmetry")
    return {"name": name, "why": why, "action": implied, "symmetry": symmetry, "grid": grid}


def ruleDefinitionText(definition: dict) -> str:
    """The canonical written form of a definition (what parseRuleDefinition reads back)."""
    lines = [f"name: {definition['name']}"]
    if definition.get("why"):
        lines.append(f"why: {definition['why']}")
    if definition.get("condition"):
        lines += [f"when: {_RULE_CONDITIONS[definition['condition']]}", f"action: {definition['action']}"]
        return "\n".join(lines)
    lines += [f"action: {definition['action']}", f"symmetry: {definition['symmetry']}", "pattern:"]
    return "\n".join(lines + list(definition["grid"]))


def _ruleTitle(rule: dict) -> str:
    definition = rule.get("definition")
    return definition["name"] if definition else rule["id"]


def _rotate(grid: list[str]) -> list[str]:
    """Rotates a pattern a quarter turn clockwise."""
    height = len(grid)
    return ["".join(grid[height - 1 - r][c] for r in range(height)) for c in range(len(grid[0]))]


def patternVariants(definition: dict) -> list[list[str]]:
    """The distinct orientations a pattern rule matches in."""
    grid = list(definition["grid"])
    if definition.get("symmetry") == "none":
        return [grid]
    variants = []
    for start in (grid, [row[::-1] for row in grid]):
        current = start
        for _turn in range(4):
            if current not in variants:
                variants.append(current)
            current = _rotate(current)
    return variants


def _symbolMatches(symbol: str, value: str | None) -> bool:
    """value is a visible board cell, or None outside the board."""
    if symbol == "?":
        return True
    if value is None:
        return symbol == "-"
    if symbol == "-":
        return False
    if symbol in "#RM":
        return value == "#"
    if symbol == "n":
        return value in "12345678"
    if symbol == "o":
        return value == "." or value in "12345678"
    return value == symbol


def ruleTargets(definition: dict, visible: list[str]) -> set[tuple[int, int]]:
    """Cells (1-based) where the rule's target lies wherever its pattern is on the board.

    Developer diagnostics only: never offered to the model.
    """
    height, width = len(visible), len(visible[0]) if visible else 0
    if definition.get("condition") == "all-hidden":
        if all(set(line) <= {"#"} for line in visible):
            return {(r, c) for r in range(1, height + 1) for c in range(1, width + 1)}
        return set()
    targets = set()
    for grid in patternVariants(definition):
        rows, columns = len(grid), len(grid[0])
        for top in range(2 - rows, height + 1):
            for left in range(2 - columns, width + 1):
                found = []
                for dr, line in enumerate(grid):
                    for dc, symbol in enumerate(line):
                        r, c = top + dr, left + dc
                        value = visible[r - 1][c - 1] if 1 <= r <= height and 1 <= c <= width else None
                        if not _symbolMatches(symbol, value):
                            break
                        if symbol in "RM":
                            found.append((r, c))
                    else:
                        continue
                    break
                else:
                    targets.update(found)
    return targets


def _randomHiddenCell(game: dict) -> tuple[int, int] | None:
    """A deterministic pseudo-random hidden cell (for a rule whose cell is chosen at random)."""
    hidden = [(r, c) for r in range(1, game["height"] + 1) for c in range(1, game["width"] + 1)
              if game["visible"][r - 1][c - 1] == "#"]
    if not hidden:
        return None
    return random.Random(f"{game['seed']}:random:{len(game['moves'])}").choice(hidden)


# ---------------------------------------------------------------------------
# Rules (ordered, scoped instructions; protected unless editable)
# ---------------------------------------------------------------------------


def _rules(view, *, includeRetired: bool = False) -> list[dict]:
    """Returns rules in order (then identifier)."""
    rules = _collection(view, "rule")
    if not includeRetired:
        rules = [rule for rule in rules if rule["active"]]
    return sorted(rules, key=lambda rule: (rule["order"], _itemNumber(rule)))


def _ruleScopes(work: dict, gameAvailable: bool) -> list[str]:
    """Returns the rule scopes that apply to one step of an undertaking."""
    scopes = ["general", work["category"]]
    if work["kind"] in ("minesweeper", "investigation") or gameAvailable:
        scopes.append("minesweeper")
    return scopes


def _ruleScopeFor(work: dict) -> str:
    """Returns the scope given to a rule AI Buddy establishes in this undertaking."""
    return "minesweeper" if work["kind"] in ("minesweeper", "investigation") else "general"


def _newRule(
    transaction, *, text: str, scope: str, editable: bool, origin: dict, now: str, order: float | None = None,
    definition: dict | None = None,
) -> str:
    """Establishes one rule; without an order it goes after the rules of its scope.

    A Minesweeper rule for rule-based play carries its parsed definition; its
    text is then the canonical written form of that definition.
    """
    if scope not in _RULE_SCOPES:
        raise ValueError(f"Unknown rule scope {scope!r}; expected one of {', '.join(_RULE_SCOPES)}.")
    if definition is not None:
        text = ruleDefinitionText(definition)
    if type(text) is not str or not text.strip():
        raise ValueError("A rule needs text.")
    if order is None:
        orders = [rule["order"] for rule in _rules(transaction) if rule["scope"] == scope]
        order = (max(orders) if orders else 0) + 10
    ruleId, address = _allocate(transaction, "rule")
    record = {
        "id": ruleId,
        "text": text.strip(),
        "scope": scope,
        "order": order,
        "editable": editable,
        "active": True,
        "createdAt": now,
        "origin": origin,
        "revisions": [],
    }
    if definition is not None:
        record["definition"] = definition
    transaction.set(address, record)
    return ruleId


def _looksLikeDefinition(text) -> bool:
    """Developer text in the minesweeper scope is a definition when it has a pattern or condition line."""
    return type(text) is str and re.search(r"(?im)^\s*(pattern|when)\s*:", text) is not None


def _playRules(view) -> list[dict]:
    """Active Minesweeper rules that rule-based play can apply (those with a definition), in order."""
    return [rule for rule in _rules(view) if rule["scope"] == "minesweeper" and rule.get("definition")]


def _orderBetween(displayed: list[dict], moving: dict, position: int) -> float:
    """Returns an order value placing moving at 1-based position among displayed.

    Only the moved rule gets a new value, so no other rule (protected or
    not) is modified by a reorder.
    """
    others = [rule for rule in displayed if rule["id"] != moving["id"]]
    position = max(1, min(position, len(others) + 1))
    before = others[position - 2]["order"] if position >= 2 else None
    after = others[position - 1]["order"] if position - 1 < len(others) else None
    if before is None and after is None:
        return moving["order"]
    if before is None:
        return after - 10
    if after is None:
        return before + 10
    return (before + after) / 2


def _numbered(text: str) -> tuple[int, str] | None:
    """Parses "N: rest" (or "N rest") into (N, rest)."""
    match = re.match(r"\s*(\d+)\s*[:.)-]?\s*(.*)\Z", text, re.DOTALL)
    return (int(match.group(1)), match.group(2).strip()) if match else None


def _seedRules(ctx, transaction, now: str, *, base: bool = False) -> list[str]:
    """Establishes the AppPack's initial developer rules (protected unless marked editable).

    Plain text entries are seeded when an instance is created (or migrated to
    rules). An entry with "definition" (lines of a written Minesweeper rule)
    is a base rule for rule-based play with a stable "baseId"; base=True seeds
    those that are missing, when a rules game is first prepared. A base rule
    is seeded once per instance: an existing rule with its baseId, retired or
    not, is never recreated.
    """
    path = ctx.packRoot / "rules.json"
    if not path.exists():
        return []
    entries = ctx.io.readJson(path).get("rules")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError('pack rules.json must be {"rules": [{"text": ..., "scope": ..., "editable": ...}, ...]}.')
    existing = {rule["origin"].get("baseId") for rule in _rules(transaction, includeRetired=True)}
    created = []
    for entry in entries:
        baseId = entry.get("baseId")
        if ("definition" in entry) != base:
            continue
        if base:
            if type(baseId) is not str or not baseId:
                raise ValueError("pack rules.json: a rule with a definition needs a baseId.")
            if baseId in existing:
                continue
            lines = entry["definition"]
            text = "\n".join(lines) if isinstance(lines, list) else lines
            try:
                definition = parseRuleDefinition(text, allowConditions=True)
            except RuleDefinitionError as error:
                raise ValueError(f"pack rules.json: base rule {baseId!r}: {error}.") from error
            created.append(
                _newRule(
                    transaction,
                    text="",
                    scope=entry.get("scope", "minesweeper"),
                    editable=bool(entry.get("editable", False)),
                    origin={"by": "developer", "source": "pack rules.json", "baseId": baseId},
                    now=now,
                    definition=definition,
                )
            )
            existing.add(baseId)
            continue
        created.append(
            _newRule(
                transaction,
                text=entry["text"],
                scope=entry.get("scope", "general"),
                editable=bool(entry.get("editable", False)),
                origin={"by": "developer", "source": "pack rules.json"},
                now=now,
            )
        )
    return created


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def _lifecycle(view) -> dict:
    """Returns the lifecycle record, defaulting to active."""
    return _load(view, _LIFECYCLE) or {
        "state": "active",
        "since": None,
        "reason": None,
        "history": [],
        "notices": [],
        "lastSeenAt": None,
    }


def _setLifecycle(transaction, record: dict, state: str, *, now: str, by: str, reason: str) -> dict:
    """Records one lifecycle transition and returns the updated record."""
    entry = {"from": record["state"], "to": state, "at": now, "by": by, "reason": reason}
    updated = {
        **record,
        "state": state,
        "since": now,
        "reason": reason,
        "changedBy": by,
        "history": [*record.get("history", []), entry][-_LIFECYCLE_HISTORY_LIMIT:],
    }
    transaction.set(_LIFECYCLE, updated)
    return updated


def _duration(seconds: float) -> str:
    """Renders an approximate duration for a prompt."""
    seconds = max(0.0, seconds)
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            value = round(seconds / size, 1)
            value = int(value) if value == int(value) else value
            return _phrase("duration.p0_p1_p2", p0=value, p1=unit, p2="s" if value != 1 else "")
    return _phrase("duration.p0_second_p1", p0=int(seconds), p1="s" if int(seconds) != 1 else "")


def _noticeLines(notices: list[dict], now: str) -> list[str]:
    """Renders pending lifecycle notices (activation, restart) for one prompt."""
    lines = []
    for notice in notices:
        if notice["kind"] == "activation":
            since = notice.get("inactiveSince")
            if since:
                lines.append(
                    _phrase(
                        "noticeLines.you_became_active_at_p0_after_being_inactive_since_p1_p",
                        p0=notice["at"],
                        p1=since,
                        p2=_duration(_secondsBetween(since, notice["at"])),
                    )
                )
            else:
                lines.append(_phrase("noticeLines.you_became_active_at_p0", p0=notice["at"]))
        elif notice["kind"] == "restart":
            last = notice.get("lastSeenAt")
            if last:
                lines.append(
                    _phrase(
                        "noticeLines.the_application_was_not_running_from_about_p0_until_it_",
                        p0=last,
                        p1=_duration(_secondsBetween(last, now)),
                    )
                )
            else:
                lines.append(_phrase("noticeLines.the_application_has_restarted"))
    return lines


# ---------------------------------------------------------------------------
# Memory material and retrieval
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    """
a about above after again all am an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers herself
him himself his how i if in into is it its itself just me more most my myself no nor not now of off on once only
or other our ours ourselves out over own same she should so some such than that the their theirs them themselves
then there these they this those through to too under until up very was we were what when where which while who
whom why will with would you your yours yourself yourselves
""".split()
)


def _terms(text: str) -> set[str]:
    """Returns the lowercase content terms of text."""
    return {word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in _STOPWORDS and len(word) > 1}


def _collection(view, kind: str) -> list[dict]:
    """Returns all records of one sequenced collection, oldest first."""
    return [_load(view, _itemAddress(kind, number)[1]) for number in range(1, _load(view, _SEQUENCES[kind][0], 0) + 1)]


# The m ID names the immutable note. Revisions and source links live outside personal search.
_KNOWLEDGE = "aibuddy/understanding/sequence"
_GUARDS = "aibuddy/understanding/guards"
_PROPOSAL = "@stance/1 "
_MATERIAL_ID = re.compile(r"[em](?:[0-9]{6}|[1-9][0-9]{6,})")


def _stancePath(key):
    if not isinstance(key, str) or not key.startswith("m") or not _MATERIAL_ID.fullmatch(key):
        raise ValueError("A stance requires a memory ID.")
    return "aibuddy/understanding/" + key


def _version(view, key):
    return _load(view, _stancePath(key) + "/head", 0) if key.startswith("m") else 0


def _stance(view, key, revision=None):
    if revision is None:
        revision = _version(view, key)
    if revision:
        return _load(view, _stancePath(key) + f"/r{revision}")
    note = _load(view, _addressOf(key))
    if not note:
        raise ValueError("Unknown memory.")
    return {"id": key, "revision": 0, "serial": 0, "operation": "legacy", "status": "unclassified",
            "text": note["text"], "learnedAt": note.get("establishedAt"), "subject": None,
            "relation": None, "roots": [], "ancestryIncomplete": True, "actor": "unknown"}


def _shownMaterial(record):
    shown = (record.get("rendering") or {}).get("shown", {})
    return list(dict.fromkeys(key for ids in shown.values() for key in ids
                              if isinstance(key, str) and _MATERIAL_ID.fullmatch(key)))


def _lineage(view, keys):
    """Deduplicate possible source roots. A shared context does not establish support."""
    roots, visited = set(), set()
    queue = deque(keys)
    incomplete = not keys
    while queue and len(visited) < 128:
        key = queue.popleft()
        if key in visited:
            continue
        visited.add(key)
        item = _load(view, _addressOf(key))
        if not item:
            incomplete = True
        elif item["kind"] == "user-message":
            roots.add(key)
        elif key.startswith("m"):
            stance = _stance(view, key)
            roots.update(stance["roots"])
            incomplete |= stance["ancestryIncomplete"]
        else:
            record = _load(view, _addressOf(item["inferenceId"])) if item.get("inferenceId") else None
            parents = (record or {}).get("inputs", {}).get("experienceIds", [])
            queue.extend(parents)
            # Speech is derived. Its inputs alone cannot prove its full ancestry.
            incomplete = True
    return sorted(roots)[:128], bool(queue or incomplete or len(roots) > 128)


def _appendStance(tx, key, values):
    prior = _version(tx, key)
    revision = prior + 1
    serial = _load(tx, _KNOWLEDGE, 0) + 1
    row = {**values, "id": key, "revision": revision, "previous": prior, "serial": serial}
    path = _stancePath(key)
    tx.set(path + f"/r{revision}", row)
    tx.set(path + "/head", revision)
    tx.set(_KNOWLEDGE, serial)
    if row["operation"] != "form" and _indexEnabled():
        marker = _INDEX_TIP + "revision"
        tx.set(marker, _chain(_load(tx, marker), row))
    return row


def _actor(record):
    if not record:
        return "developer"
    if record.get("generatedOutput") != record.get("rawOutput") or any(
            edit["kind"] in ("output-replaced", "use-reply") for edit in record.get("interventions", [])):
        return "developer-edited"
    return "buddy"


def _formNote(tx, note, record=None, proposal=None):
    key = note["id"]
    proposal = proposal or {}
    origin = note["origin"]
    actor = _actor(record)
    available = _shownMaterial(record) if record else []
    edited = bool(record and record.get("builtPrompt") != record.get("submittedPrompt"))
    context = [] if edited else origin.get("sourceIds", origin.get("sourceExperienceIds", []))
    cited = proposal.get("citations", [])
    basis = [ref["id"] for ref in cited] or [k for k in context if k in available]
    roots, incomplete = _lineage(tx, basis)
    if record is None:
        roots, incomplete = [key], False
    contribution = {"version": 1, "id": key, "actor": actor, "inferenceId": origin.get("inferenceId"),
                    "sourceKind": origin["by"], "promptEdited": edited, "contextIds": context,
                    "citations": cited, "support": "unassessed", "textSha256": _sha256(note["text"])}
    tx.set(_stancePath(key) + "/contribution", contribution)
    _appendMaterial(tx, _addressOf(key), note)
    first = _appendStance(tx, key, {
        "operation": "form", "actor": actor, "learnedAt": note["establishedAt"], "text": note["text"],
        "interpretation": proposal.get("kind", "reflection" if note["kind"] == "processed" else "note"),
        "status": proposal.get("status", "unclassified"), "subject": proposal.get("subject"),
        "relation": proposal.get("relation"), "roots": roots, "ancestryIncomplete": incomplete or edited,
        "sourceIds": basis, "target": proposal.get("target"), "reason": proposal.get("reason"),
    })
    if proposal:
        guards = dict(_load(tx, _GUARDS, {}))
        guards[key] = {key: first["revision"]}
        tx.set(_GUARDS, guards)
    return first


def _stanceLabel(row):
    fields = [row["id"] + " r" + str(row["revision"]), row["operation"], row["status"], row["actor"]]
    if row.get("subject"):
        fields.extend([row["subject"], row["relation"]])
    if row.get("effectiveAt"):
        fields.append("from " + row["effectiveAt"])
    if row.get("alternatives"):
        return " | ".join(fields) + " | conflicting accounts: " + " / ".join(row["alternatives"])
    if row["status"] == "withdrawn":
        return " | ".join(fields) + " | previous claim withdrawn"
    return " | ".join(fields) + " | " + row["text"]


def _guardedMaterial(view, material, *, guards=None):
    """Annotate copies only. Never change historical source wording or its identity."""
    if guards is None:
        guards = _load(view, _GUARDS, {})
    cache = {}
    result = []
    for item in material:
        key = item["id"]
        labels = guards.get(key, {})
        if labels:
            for target in labels:
                if target not in cache:
                    cache[target] = _stanceLabel(_stance(view, target))
            notice = "Review before relying on this historical material. " + " / ".join(cache[t] for t in labels)
            item = {**item, "guard": notice}
            if key in labels:
                row = _stance(view, key)
                if row["status"] != "withdrawn" and (row["text"] != item["text"] or row.get("alternatives")):
                    item["searchText"] = item["text"] + " " + " ".join(row.get("alternatives", [row["text"]]))
        result.append(item)
    return result


def _dependencies(tx, target, previous, current):
    """Find potential derivatives using recorded exposure. Never infer identity from names."""
    children = {}
    def connect(parents, child):
        for parent in parents:
            children.setdefault(parent, set()).add(child)

    # Legacy notes may have no contribution. Include any recorded primary context.
    for note in _collection(tx, "memory"):
        origin = note.get("origin", {})
        connect(origin.get("sourceIds", origin.get("sourceExperienceIds", [])), note["id"])
        if _version(tx, note["id"]):
            connect(_stance(tx, note["id"]).get("sourceIds", []), note["id"])
    for n in range(1, _load(tx, _SEQUENCES["inference"][0], 0) + 1):
        record = _load(tx, _itemAddress("inference", n)[1])
        if not record or record["state"] != "completed":
            continue
        parents = _shownMaterial(record) + [record["workId"]]
        siblings = record.get("rememberedIds", []) + record.get("processedMemoryIds", [])
        connect(parents + siblings, record["id"])
        for field in ("intendedWorkIds", "reactionIds", "candidateIds", "startedActivities"):
            for child in record.get(field, []):
                connect(siblings, child)
        for field in ("rememberedIds", "processedMemoryIds", "intendedWorkIds", "reactionIds", "candidateIds", "startedActivities"):
            for child in record.get(field, []):
                connect(parents, child)
        for outbox in record.get("outboxIds", []):
            entry = _load(tx, _addressOf(outbox))
            if entry and entry.get("experienceId"):
                connect(parents + siblings, entry["experienceId"])
    original = _load(tx, _addressOf(target))
    origin = original.get("origin", {})
    sources = set(previous.get("sourceIds", [])) | set(origin.get("sourceIds", origin.get("sourceExperienceIds", [])))
    affected = {target}
    queue = deque([target])
    while queue:
        for child in children.get(queue.popleft(), ()):
            if child not in affected:
                affected.add(child)
                queue.append(child)
    if affected.intersection(current.get("sourceIds", [])) and current["operation"] not in ("dispute", "identify"):
        raise ValueError("A derivative cannot independently correct its own basis.")
    guards = dict(_load(tx, _GUARDS, {}))
    # Refresh the warning on every previously linked source on a subsequent revision.
    sources.update(k for k, labels in guards.items() if target in labels)
    for key in affected | sources:
        guards[key] = {**guards.get(key, {}), target: current["revision"]}
    tx.set(_GUARDS, guards)
    held, superseded = [], []
    for work in _openWork(tx):
        last = _lastInference(tx, work)
        origin = work.get("origin", {})
        involved = work["id"] in affected or bool(set(origin.get("sourceIds", [])) & affected)
        involved |= bool(affected.intersection(work.get("inferenceIds", [])))
        involved |= bool(affected.intersection(work.get("conversation", {}).get("historyIds", [])))
        # Rebuild any saved prompt before use. A correction can affect ranking even for a hidden row.
        obsolete = _supersede(tx, last, target + "-revised", current["learnedAt"])
        if obsolete:
            superseded.append(obsolete)
        if (involved or set(work.get("dependsOn", [])) & affected) and work["category"] != "user-input":
            pending = {**work.get("reviewRequired", {}), target: current["revision"]}
            tx.set(_addressOf(work["id"]), {**work, "reviewRequired": pending})
            held.append(work["id"])
    return {"affected": sorted(affected), "heldWorkIds": held, "superseded": superseded}


def _revise(tx, payload, now, *, actor="developer", proposedBy=None):
    key = payload["id"]
    path = _stancePath(key)
    previous = _stance(tx, key)
    if type(payload["expectedRevision"]) is not int or previous["revision"] != payload["expectedRevision"]:
        raise ValueError("Stale stance revision. Inspect the current memory first.")
    op = payload["operation"]
    if op not in ("correct", "change", "dispute", "withdraw", "resolve", "identify"):
        raise ValueError("Unknown revision operation.")
    reason = payload.get("reason")
    text = payload.get("text") if op not in ("withdraw", "identify") else previous["text"]
    if not all(isinstance(s, str) and s.strip() for s in (text, reason)):
        raise ValueError("Provide nonempty text and a reason.")
    effective = payload.get("effectiveAt")
    if op == "change":
        if not isinstance(effective, str) or _parseTime(effective) > _parseTime(now):
            raise ValueError("A change requires its past or present effectiveAt.")
    elif effective is not None:
        raise ValueError("Only a change takes effectiveAt.")
    subject, relation = previous.get("subject"), previous.get("relation")
    if op == "identify":
        subject, relation = payload.get("subject"), payload.get("relation")
        if not all(isinstance(v, str) and v.strip() for v in (subject, relation)):
            raise ValueError("Identify requires a subject and relation.")
    if op == "resolve" and previous["status"] != "contested":
        raise ValueError("Only a contested position can be resolved.")
    sources = payload.get("sourceIds", [])
    if not isinstance(sources, list) or len(sources) > 32:
        raise ValueError("Use up to 32 source IDs.")
    for source in sources:
        if (not isinstance(source, str) or not _MATERIAL_ID.fullmatch(source) or source == key
                or not _load(tx, _addressOf(source))):
            raise ValueError("Unknown or circular source.")
    roots, incomplete = _lineage(tx, sources)
    status = {"dispute": "contested", "withdraw": "withdrawn", "identify": previous["status"]}.get(op, "provisional")
    row = {
        "operation": op, "actor": actor, "learnedAt": now, "effectiveAt": effective,
        "text": text, "reason": reason, "subject": subject, "relation": relation,
        "interpretation": "counter-report" if op == "dispute" else previous.get("interpretation", "note"),
        "status": status, "proposedBy": proposedBy, "sourceIds": sources,
        "sourceRevisions": {source: _version(tx, source) for source in sources},
        "roots": roots, "ancestryIncomplete": incomplete or not sources,
    }
    if op == "identify":
        if sources:
            raise ValueError("Identify only changes the subject and relation.")
        row.update(sourceRevisions=previous.get("sourceRevisions", {}),
                   roots=previous["roots"], ancestryIncomplete=previous["ancestryIncomplete"],
                   effectiveAt=previous.get("effectiveAt"),
                   sourceIds=previous.get("sourceIds", []))
        if previous.get("alternatives"):
            row["alternatives"] = previous["alternatives"]
    if op == "dispute":
        row["roots"] = sorted(set(roots) | set(previous["roots"]))[:128]
        row["ancestryIncomplete"] |= previous["ancestryIncomplete"] or len(set(roots) | set(previous["roots"])) > 128
        row["alternatives"] = list(dict.fromkeys([*previous.get("alternatives", []), previous["text"], text]))
    row = _appendStance(tx, key, row)
    effects = _dependencies(tx, key, previous, row)
    tx.set(path + f'/effects{row["revision"]}', effects)
    return {"revision": row, **effects}


def reviseMemory(ctx, payload):
    payload = _requirePayload(payload, "id", "operation", "expectedRevision", "reason")
    tx = ctx.memory.openTransaction()
    result = _revise(tx, payload, _now(payload))
    tx.commit()
    for attempt in result["superseded"]:
        _clearPauseOf(ctx, attempt)
    return result


def describeStance(ctx, payload):
    payload = _requirePayload(payload, "id")
    key = payload["id"]
    path = _stancePath(key)
    view = ctx.memory
    known = payload.get("knownThrough", _load(view, _KNOWLEDGE, 0))
    if type(known) is not int or known < 0:
        raise ValueError("Use a nonnegative knowledge sequence.")
    effective = _parseTime(payload["effectiveAt"]) if payload.get("effectiveAt") else None
    learned = _parseTime(payload["knownAt"]) if payload.get("knownAt") else None
    version = _version(view, key)
    first = _stance(view, key, 1 if version else 0)
    if first["operation"] != "form":
        first = _stance(view, key, 0)
    history = [first] + [_stance(view, key, n) for n in range(first["revision"] + 1, version + 1)]
    history = [row for row in history if row["serial"] <= known and (
        learned is None or row.get("learnedAt") and _parseTime(row["learnedAt"]) <= learned)]
    selected = None
    for row in history:
        if effective and row.get("effectiveAt") and _parseTime(row["effectiveAt"]) > effective:
            continue
        selected = row
    if not selected:
        return {"id": key, "asOf": None, "history": []}
    return {"id": key, "knownThrough": known, "asOf": selected, "history": history,
            "contribution": _load(view, path + "/contribution"),
            "effects": _load(view, path + f'/effects{selected["revision"]}'),
            "basisNote": "Roots may share testimony. Citation validity does not establish support."}


class _PromptCapacityError(ValueError):
    """The full rendered prompt breached the application character limit."""


def _finishMemoryPrompt(view, work, material, prompt, rendering, inputs):
    """Expose identifiers only for text present through a rendered source. Keep frozen rows for validation."""
    inputs["knownThrough"] = _load(view, _KNOWLEDGE, 0)
    byId = material if isinstance(material, _DirectMaterial) else {row["id"]: row for row in material}
    shown = _shownMaterial({"rendering": rendering})
    guards = _load(view, _GUARDS, {})
    notices = {}
    for key in [work["id"], *shown, *work.get("inputExperienceIds", []), *work.get("candidateIds", []),
                *work.get("dependsOn", [])]:
        notices.update(guards.get(key, {}))
    for key in work.get("conversation", {}).get("historyIds", []):
        notices.update(guards.get(key, {}))
    if "openPurposes" in rendering["shown"]:
        for pending in _openWork(view):
            if pending.get("purpose") and not ACTIVITIES[pending["kind"]]["passive"]:
                notices.update(guards.get(pending["id"], {}))
    if work.get("recheckOf"):
        prior = _work(view, work["recheckOf"])
        for key in [*prior["inputExperienceIds"], *prior["inferenceIds"]]:
            notices.update(guards.get(key, {}))
    for step in work.get("steps", []):
        notices.update(guards.get(step.get("inferenceId"), {}))
        for intended in step.get("intended", []):
            notices.update(guards.get(intended["workId"], {}))
        for key in step.get("rememberedIds", []):
            notices.update(guards.get(key, {}))
    if notices:
        rendering = {**rendering, "revisionNotices": list(notices)}
        prompt += "\n\nRevisions affecting historical context. Recheck old conclusions and plans.\n"
        prompt += "\n".join(_stanceLabel(_stance(view, target)) for target in notices)
    ctx = _INVOCATION.get()
    if (ctx is not None and ctx.link.proposals and "remember" in rendering["offeredActions"]
            and not inputs.get("backfill")):
        refs, lines = {}, []
        for key in shown:
            item = byId.get(key)
            if not item or not item["text"] or item["text"] not in prompt:
                continue
            revision = _version(view, key)
            refs[key] = {"revision": revision, "sha256": _sha256(item["text"])}
            lines.append(f'{key} r{revision} ' + json.dumps(item["text"][:100], ensure_ascii=False))
            if len(refs) == 24:
                break
        if refs:
            scope = _sha256(ctx.link.applicationRunId + work["id"] + prompt)[:20]
            appendix = (
                "\n\nOptional memory format inside remember. Plain notes still work. "
                'For an attributed interpretation use @stance/1 {"scope":"' + scope +
                '","text":"claim","subject":"specific referent","relation":"property","kind":"inference",'
                '"status":"suspected","sources":["' + next(iter(refs)) + '"]}. '
                "Kind may be report or inference. Status may be reported, suspected or uncertain. "
                "To challenge a visible memory also include target (its m ID) and reason. "
                "Keep competing accounts open. Never merge by name. Source excerpts follow.\n" + "\n".join(lines))
            if len(prompt + appendix) <= _MAX_PROMPT_CHARS:
                prompt += appendix
                inputs["proposal"] = {"version": 1, "scope": scope, "refs": refs}
    if len(prompt) > _MAX_PROMPT_CHARS:
        raise _PromptCapacityError("Revision context exceeds the prompt limit.")
    return prompt, rendering, inputs


def _validateProposal(tx, record, text):
    offer = record["inputs"].get("proposal")
    if (not offer or offer.get("version") != 1 or not record.get("submittedPrompt")
            or record.get("submittedPrompt") != record.get("builtPrompt")
            or record.get("submittedPromptSha256") != _sha256(record["submittedPrompt"])):
        raise ValueError("unverified-submission")
    value = json.loads(text[len(_PROPOSAL):])
    required = {"scope", "text", "subject", "relation", "kind", "status", "sources"}
    if (not isinstance(value, dict) or not required <= value.keys()
            or value.keys() - required - {"target", "reason"} or value["scope"] != offer["scope"]):
        raise ValueError("invalid-scope-or-fields")
    if not all(isinstance(value[k], str) and value[k].strip() for k in ("text", "subject", "relation")):
        raise ValueError("missing-claim")
    if value["kind"] not in ("inference", "report") or value["status"] not in ("suspected", "reported", "uncertain"):
        raise ValueError("invalid-classification")
    sources = value["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= 24:
        raise ValueError("missing-sources")
    target = value.get("target")
    if "target" in value and (not isinstance(target, str) or not target.startswith("m")
                              or not isinstance(value.get("reason"), str) or not value["reason"].strip()
                              or target in sources):
        raise ValueError("invalid-correction")
    citations = []
    for index, source in enumerate([*sources, *([target] if target else [])]):
        key = source.get("id") if isinstance(source, dict) else source
        if not isinstance(key, str) or key not in offer["refs"] or key not in _shownMaterial(record):
            raise ValueError("source-not-visible")
        ref = offer["refs"][key]
        item = _load(tx, _addressOf(key))
        if not item or _version(tx, key) != ref["revision"] or _sha256(item["text"]) != ref["sha256"]:
            raise ValueError("stale-source")
        if key == target:
            if index != len(sources):
                raise ValueError("self-citation")
            previous = _stance(tx, key)
            if any(previous.get(k) != value[k] for k in ("subject", "relation")):
                raise ValueError("different-referent")
            value["expectedRevision"] = ref["revision"]
            continue
        citation = {"id": key, **ref}
        if isinstance(source, dict):
            start, end = source.get("start"), source.get("end")
            if (set(source) != {"id", "start", "end"} or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(item["text"])):
                raise ValueError("invalid-span")
            citation.update(start=start, end=end)
        citations.append(citation)
    value["citations"] = citations
    return value


def _rememberNotes(tx, record, texts, now, origin, warnings):
    ids, decisions, challenges = [], [], []
    for index, text in enumerate(texts):
        proposal = None
        if text.startswith(_PROPOSAL) and "knownThrough" in record["inputs"]:
            try:
                proposal = _validateProposal(tx, record, text)
                if proposal.get("target") and proposal["target"] in challenges:
                    raise ValueError("duplicate-target")
            except (ValueError, RecursionError) as error:
                warnings.append("stance-proposal-rejected")
                decisions.append({"index": index, "outcome": "rejected", "reason": str(error)[:160]})
                continue
            text = proposal["text"]
        key, _ = _allocate(tx, "memory")
        kind = "processed" if origin["by"] == "passive-processing" else "deliberate"
        note = {"id": key, "kind": kind, "text": text, "establishedAt": now, "origin": origin}
        _formNote(tx, note, record, proposal)
        ids.append(key)
        decision = {"index": index, "outcome": "stored", "id": key, "actor": _actor(record)}
        if proposal and proposal.get("target"):
            challenges.append(proposal["target"])
            decision["challenge"] = {"id": proposal["target"], "expectedRevision": proposal["expectedRevision"],
                                     "operation": "dispute", "reason": proposal["reason"], "text": text,
                                     "sourceIds": [ref["id"] for ref in proposal["citations"]]}
        decisions.append(decision)
    return ids, decisions


def _commitChallenges(tx, decisions, now):
    for decision in decisions:
        if "challenge" in decision:
            _revise(tx, decision["challenge"], now, actor=decision["actor"], proposedBy=decision["id"])


def _memoryMaterial(view) -> list[dict]:
    """Returns all retrievable memory material: experiences, then memories."""
    return _guardedMaterial(view, _collection(view, "experience") + _collection(view, "memory"))


def _workOf(item: dict) -> str | None:
    """Returns the thing to do whose processing produced item, if any."""
    return item.get("workId") or item.get("origin", {}).get("workId")


def _orderKey(item: dict) -> tuple[str, str]:
    """Orders material by its own time, then identifier."""
    return (item.get("receivedAt") or item.get("at") or item.get("establishedAt") or "", item["id"])


_RECEIPT_BYTES = 4096
_SELECTION_POLICY = "aiBuddy.lexical.selection@1"


def _evidenceBytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


# Derived postings live only in a HostLink. These three optional chain tips
# are written with their source records and roll back in the same transaction.
_INDEX_TIP = "aibuddy/retrieval/tip/"
_INDEX_KINDS = {"e": "experience", "m": "memory"}


def _chain(previous, value):
    return hashlib.sha256(_evidenceBytes([previous, value])).hexdigest()


def _indexEnabled():
    ctx = _INVOCATION.get()
    return isinstance(ctx, _GuardedContext) and ctx.link.indexedRetrieval and not ctx.inspection


def _appendMaterial(tx, address, row):
    tx.set(address, row)
    if _indexEnabled():
        path = _INDEX_TIP + row["id"][0]
        tx.set(path, _chain(_load(tx, path), _appendIdentity(row)))


def _featureBytes(item):
    return _evidenceBytes([_orderKey(item), item.get("searchText", item["text"]), _workOf(item), _ownReflection(item)])


class _SplitFingerprint:
    """Append experiences and notes independently without hashing old text again."""

    def __init__(self):
        self.through = {"e": 0, "m": 0}
        self.hashes = {k: hashlib.sha256() for k in _INDEX_KINDS}
        self.revised = False

    def add(self, item):
        key = item["id"]
        kind = key[0]
        if int(key[1:]) != self.through[kind] + 1:
            raise ValueError("Non-contiguous retrieval corpus.")
        self.hashes[kind].update(_featureBytes(item))
        self.through[kind] += 1
        self.revised |= "searchText" in item

    def receipt(self):
        combined = "".join(self.hashes[k].hexdigest() for k in ("e", "m"))
        return {"format": "split@1", "through": dict(self.through), "size": sum(self.through.values()),
                "sha256": _sha256(combined), **({"revised": True} if self.revised else {})}


class _LexicalIndex:
    """Only tokens, ordering and exclusion keys survive a query. Never retain a state view."""

    def __init__(self):
        self.fingerprint = _SplitFingerprint()
        self.byWork = {}
        self.postings = {}
        self.order = {}
        self.tips = {}
        self.epoch = None
        self.evidence = {"postingsVisited": 0}

    def __len__(self):
        return len(self.order)

    def add(self, item, tokenize=_terms):
        self.fingerprint.add(item)
        self.addPostings(item, tokenize)

    def addPostings(self, item, tokenize):
        key = item["id"]
        self.order[key] = _orderKey(item)
        self.byWork.setdefault(_workOf(item), []).append(key)
        for term in tokenize(item.get("searchText", item["text"])):
            self.postings.setdefault(term, []).append(key)

    def rank(self, terms):
        weights, scores = {}, {}
        visits = 0
        for term in sorted(terms & self.postings.keys()):
            rows = self.postings[term]
            weight = weights[term] = math.log(1 + len(self) / len(rows))
            visits += len(rows)
            for key in rows:
                scores[key] = scores.get(key, 0) + weight
        ranked = [(score, self.order[key], key) for key, score in scores.items()]
        ranked.sort(key=lambda row: (row[0], row[1][0], row[2][0], int(row[2][1:])), reverse=True)
        return (ranked, weights), visits


def _refreshIndex(view, prior):
    """The caller owns prior exclusively. An interrupted or divergent extension is discarded."""
    end = {k: _load(view, _SEQUENCES[kind][0], 0) for k, kind in _INDEX_KINDS.items()}
    tips = {k: _load(view, _INDEX_TIP + k) for k in end}
    epoch = _load(view, _INDEX_TIP + "revision")
    reason = "cold"
    if prior is not None:
        start = prior.fingerprint.through
        if prior.epoch != epoch:
            reason = "revision"
        elif any(end[k] < start[k] for k in end):
            reason = "rollback"
        elif any(end[k] == start[k] and prior.tips[k] != tips[k] for k in end):
            reason = "branch"
        else:
            reason = "extend" if start != end else "reuse"
    reads = 0
    while True:
        verify = reason in ("reuse", "extend")
        index = prior if verify else _LexicalIndex()
        guards = _load(view, _GUARDS, {}) if reason != "reuse" else {}
        for k, kind in _INDEX_KINDS.items():
            first = index.fingerprint.through[k] + 1
            tip = index.tips.get(k)
            for number in range(first, end[k] + 1):
                key, path = _itemAddress(kind, number)
                item = _load(view, path)
                reads += 1
                if not item or item.get("id") != key:
                    raise ValueError("Missing or mismatched retrieval source " + key)
                if verify:
                    tip = _chain(tip, _appendIdentity(item))
                if key in guards.get(key, {}):
                    item = _guardedMaterial(view, [item], guards=guards)[0]
                index.add(item)
            if verify and tip != tips[k]:
                reason = "branch"
                prior = None
                break
        else:
            index.tips, index.epoch = tips, epoch
            index.evidence = {"mode": reason, "rowsRead": reads, "terms": len(index.postings),
                              "postingsVisited": 0}
            return index


def _appendIdentity(item):
    # Delivery acknowledgements update a communication in place.
    return [_orderKey(item), item["text"], _workOf(item), _ownReflection(item)]


def _activeMaterial(view):
    if not _indexEnabled():
        return _memoryMaterial(view)
    ctx = _INVOCATION.get()
    # Lease the mutable cache. A concurrent reader can only take a separate
    # index. A late return is checked against the next transaction's tips.
    with ctx.link.indexLock:
        ctx.indexGeneration = ctx.link.indexGeneration
        prior, ctx.link.lexicalIndex = ctx.link.lexicalIndex, None
    ctx.lexicalIndex = _refreshIndex(view, prior)
    return ctx.lexicalIndex


class _DirectMaterial(dict):
    """Per-render row cache. Re-read delivery state and correction guards from this view."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.guards = _load(view, _GUARDS, {})

    def __missing__(self, key):
        if not _MATERIAL_ID.fullmatch(key):
            raise KeyError(key)
        item = _load(self.view, _addressOf(key))
        if not item or item.get("id") != key:
            raise KeyError(key)
        self[key] = _guardedMaterial(self.view, [item], guards=self.guards)[0]
        return self[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def _sameWork(material, workId):
    if isinstance(material, _LexicalIndex):
        return material.byWork.get(workId, [])
    return [item["id"] for item in material if _workOf(item) == workId]


def _rank(material, query):
    """Same lexical weights for all readers. Fix accumulation order across Python hash seeds."""
    terms = _terms(query)
    if isinstance(material, _LexicalIndex):
        ranked, visits = material.rank(terms)
        material.evidence["postingsVisited"] += visits
        return ranked
    if not terms:
        return [], {}
    frequency = {}
    documents = []
    for item in material:
        shared = sorted(terms & _terms(item.get("searchText", item["text"])))
        if shared:
            documents.append((item, shared))
        for term in shared:
            frequency[term] = frequency.get(term, 0) + 1
    weights = {term: math.log(1 + len(material) / count) for term, count in frequency.items()}
    ranked = [(sum(weights[term] for term in shared), _orderKey(item), item["id"]) for item, shared in documents]
    ranked.sort(key=lambda row: (row[0], row[1][0], row[2][0], int(row[2][1:])), reverse=True)
    return ranked, weights


def _hits(ranked, limit):
    return [{"id": key, "score": round(score, 4)} for score, _, key in ranked[:max(0, limit)]]


def retrieve(material: list[dict], query: str, *, limit: int, exclude=()) -> list[dict]:
    """Shared rare terms, breaking ties by descending timestamp then ID."""
    if limit <= 0:
        return []
    ranked, _ = _rank(material, query)
    excluded = set(exclude)
    return _hits([row for row in ranked if row[2] not in excluded], limit)


def _cohort(material, *, split=False):
    """Fingerprint ranking and exclusion features only. Delivery status can legitimately change later."""
    if isinstance(material, _LexicalIndex):
        return material.fingerprint.receipt()
    if split:
        fingerprint = _SplitFingerprint()
        for item in material:
            fingerprint.add(item)
        return fingerprint.receipt()
    digest = hashlib.sha256()
    cutoff = {"e": 0, "m": 0}
    for item in material:
        key = item["id"]
        cutoff[key[0]] = max(cutoff[key[0]], int(key[1:]))
        digest.update(_featureBytes(item))
    return {"through": cutoff, "size": len(material), "sha256": digest.hexdigest(),
            **({"revised": True} if any("searchText" in item for item in material) else {})}


def _select(material, query, limit, groups, *, target=None, ranking=None, tokenize=_terms, sample=None):
    """Assign one filter reason per source, in policy order, before applying the rank cutoff."""
    ranked, weights = _rank(material, query) if ranking is None else ranking
    rejected = {}
    counts = {}
    for reason, keys in groups:
        for key in keys:
            if key not in rejected:
                rejected[key] = reason
                counts[reason] = counts.get(reason, 0) + 1
    eligible = [row for row in ranked if row[2] not in rejected]
    results = _hits(eligible, limit)
    if sample is not None:
        position = 0
        for score, order, key in ranked[:20]:
            if key not in rejected:
                position += 1
            sample.append({"id": key, "score": score, "tieKey": list(order),
                           "eligibleRank": None if key in rejected else position,
                           "reason": rejected.get(key, "selected" if position <= limit else "below-limit")})
    counts["no-shared-term"] = len(material) - len(rejected) - len(eligible)
    counts["below-limit"] = len(eligible) - len(results)
    counts["selected"] = len(results)
    boundary = _hits(eligible[len(results):], 1)
    summary = {"limit": limit, "counts": counts, "firstOutside": boundary[0] if boundary else None,
               "filtersSha256": hashlib.sha256(_evidenceBytes(rejected)).hexdigest(),
               "querySha256": _sha256(query),
               "lastInside": results[-1] if results else None}
    detail = {}
    if target:
        rank = next((n for n, row in enumerate(eligible, 1) if row[2] == target), None)
        reason = rejected.get(target) or ("no-shared-term" if rank is None else
                                          "selected" if rank <= limit else "below-limit")
        item = next(item for item in material if item["id"] == target)
        shared = sorted(weights.keys() & tokenize(item.get("searchText", item["text"])))
        detail = {"reason": reason, "eligibleRank": rank, "tieKey": list(_orderKey(item)),
                  "lexicalScore": sum(weights[t] for t in shared),
                  "terms": [{"term": t[:80], "weight": weights[t]} for t in shared[:12]],
                  "termsTruncated": len(shared) > 12 or any(len(t) > 80 for t in shared[:12])}
    # Explicit recall distinguishes no matches from matches already exposed.
    further = any(rejected.get(key) in ("earlier-shown", "in-rendering") for _, _, key in ranked)
    return results, summary, detail, further


def _unicodeTerms(text):
    folded = unicodedata.normalize("NFC", text.casefold())
    return {term for term in re.findall(r"[^\W_]+", folded) if term not in _STOPWORDS and len(term) > 1}


def _postingsRank(material, terms, tokenize):
    """Cold, request-local index. No references or postings survive the inspection."""
    start = time.perf_counter_ns()
    index = _LexicalIndex()
    for item in material:
        index.addPostings(item, tokenize)
    built = time.perf_counter_ns()
    ranking, visits = index.rank(terms)
    return ranking, {"buildNs": built - start, "lookupNs": time.perf_counter_ns() - built,
                     "documents": len(material), "terms": len(index.postings), "postingsVisited": visits}


def _contextRanking(view, work, now, options, byId, groups, candidate):
    """Laboratory only. All paths refer to this observation, never to a cached instance."""
    started = time.perf_counter_ns()
    excluded = {key for _, keys in groups for key in keys}
    lexical, weights = candidate
    workCues, workTerms = [], set()
    if options["workCues"]:
        lifecycle = _lifecycle(view)["state"]
        for pending in reversed(_openWork(view)):
            if (pending["id"] == work["id"] or not pending.get("purpose") or pending.get("reviewRequired")
                    or ACTIVITIES[pending["kind"]]["passive"]
                    or not _scheduleEntry(view, now, lifecycle, pending)["eligible"]):
                continue
            terms = _unicodeTerms(pending["purpose"][:512])
            if terms:
                workTerms.update(terms)
                workCues.append({"id": pending["id"], "terms": sorted(terms)})
            if len(workCues) == 3:
                break
    workRank = _postingsRank(byId.values(), workTerms, _unicodeTerms)[0][0] if workTerms else []
    paths, beyond = {}, set()
    for channel, ranking in (("query", lexical), ("work", workRank)):
        rank = 0
        for score, _, key in ranking:
            if key in excluded:
                continue
            rank += 1
            if rank > 20:
                beyond.add(key)
                continue
            path = {"channel": channel, "rank": rank, "rawScore": score}
            if channel == "work":
                row = byId[key]
                matched = workTerms & _unicodeTerms(row.get("searchText", row["text"]))
                path["terms"] = sorted(matched)
                path["workIds"] = [cue["id"] for cue in workCues if matched.intersection(cue["terms"])]
            paths.setdefault(key, []).append(path)

    def position(key):
        stamp = _orderKey(byId[key])[0]
        return stamp, key[0], int(key[1:])

    def score(key):
        return sum(1 / (60 + path["rank"]) for path in paths[key])

    def stance(key):
        return _stance(view, key) if key.startswith("m") else {}

    seeds, links, overflow, displaced = [], 0, 0, set()
    if options["associations"] and paths:
        seeds = sorted(paths, key=lambda k: (score(k), *position(k)), reverse=True)[:5]
        heads = {key: stance(key) for key in seeds}
        # Scan the current heads once. Retain at most four neighbours per seed.
        neighbours = {key: [] for key in seeds}
        for key in byId:
            if key in excluded:
                continue
            other = stance(key)
            if other.get("status") == "withdrawn":
                continue
            for seed, head in heads.items():
                if key == seed or head.get("status") == "withdrawn":
                    continue
                if key in head.get("sourceIds", []):
                    edge = "source"
                elif seed in other.get("sourceIds", []):
                    edge = "derived-context"
                elif head.get("subject") and head["subject"] == other.get("subject"):
                    edge = "same-subject"
                else:
                    continue
                bucket = neighbours[seed]
                bucket.append((position(key), key, edge))
                if len(bucket) > 4:
                    dropped = min(bucket)
                    displaced.add(dropped[1])
                    bucket.remove(dropped)
                    overflow += 1
        linked = set()
        for seed in seeds:
            for _, key, edge in sorted(neighbours[seed], reverse=True):
                if key in linked:
                    continue
                linked.add(key)
                links += 1
                paths.setdefault(key, []).append({"channel": "association", "rank": links,
                                                  "from": seed, "edge": edge})
    details = {}
    for key in paths:
        stamp = position(key)[0]
        try:
            age = _secondsBetween(stamp, now)
        except (ValueError, TypeError, OverflowError):
            age = None
        boost = 0.0
        if options["recency"] and age is not None and age >= 0:
            boost = 0.2 * 2 ** (-age / 86400)
        details[key] = {"id": key, "paths": paths[key], "ageSeconds": age, "recencyBoost": boost,
                        "score": score(key) * (1 + boost)}

    ordered = sorted(paths, key=lambda k: (details[k]["score"], *position(k)), reverse=True)
    first, repeated, seen = [], [], set()
    for key in ordered:
        roots = []
        if options["diversity"]:
            head = stance(key)
            details[key]["ancestryIncomplete"] = head.get("ancestryIncomplete", byId[key]["kind"] != "user-message")
            if byId[key]["kind"] == "user-message":
                roots = [key]
            elif head and not head["ancestryIncomplete"] and head["status"] not in ("contested", "withdrawn"):
                roots = head["roots"]
        defer = bool(roots) and seen.issuperset(roots)
        (repeated if defer else first).append(key)
        seen.update(roots)
        details[key].update(rootsConsidered=roots, deferredForSharedRoots=defer)
    final = first + repeated
    outside = sorted(beyond.difference(paths))
    fanout = sorted(displaced.difference(paths, beyond))
    ranked = [(details[key]["score"], _orderKey(byId[key]), key) for key in final]
    return (ranked, weights), [*groups, ("outside-shortlist", outside), ("association-limit", fanout)], {
        "workCues": workCues, "seeds": seeds, "linked": links, "discardedEdges": overflow,
        "candidates": [details[key] for key in final], "elapsedNs": time.perf_counter_ns() - started,
    }


_CONTEXT_FLAGS = ("associations", "recency", "workCues", "diversity")


def _comparisonOptions(value):
    if type(value) is not dict or set(value) - {"aliases", "cue", "targetId", "maxCharacters", *_CONTEXT_FLAGS}:
        raise ValueError("Unknown retrieval comparison option.")
    flags = {name: value.get(name, False) for name in _CONTEXT_FLAGS}
    if any(type(flag) is not bool for flag in flags.values()):
        raise ValueError("Context retrieval switches must be boolean.")
    aliases, cue = value.get("aliases", {}), value.get("cue", "")
    if (type(aliases) is not dict or len(aliases) > 32 or type(cue) is not str or len(cue) > 512
            or any(type(k) is not str or type(v) is not str or not 1 <= len(k) <= 80 or len(v) > 256
                   or len(_unicodeTerms(k)) != 1 or not _unicodeTerms(v) for k, v in aliases.items())):
        raise ValueError("Use up to 32 single-term aliases with expansion text and a cue up to 512 characters.")
    if "targetId" in value and (type(value["targetId"]) is not str or not _MATERIAL_ID.fullmatch(value["targetId"])):
        raise ValueError("Use an experience or memory ID for targetId.")
    cap = value.get("maxCharacters", _MAX_PROMPT_CHARS)
    if type(cap) is not int or not 1 <= cap <= _MAX_PROMPT_CHARS:
        raise ValueError("Invalid comparison prompt character budget.")
    return {**flags, "aliases": aliases, "cue": cue, "targetId": value.get("targetId"), "maxCharacters": cap}


def _compareRetrieval(study, view, material, query, work, baseline, compose):
    """Use one gathered cohort and one real prompt builder for both alternatives."""
    prompt, rendering, inputs = baseline
    limit = inputs["selectionReceipt"]["limit"]
    groups = _selectionGroups(material, inputs, work["id"], "automatic")
    options = study["options"]
    target = options["targetId"]
    byId = {item["id"]: item for item in material}
    if target and target not in byId:
        raise ValueError("Target is outside this comparison corpus.")
    start = time.perf_counter_ns()
    oracle = _rank(material, query)
    scanNs = time.perf_counter_ns() - start
    indexed, cost = _postingsRank(material, _terms(query), _terms)
    # Check every score and tie, even entries below the visible cutoff.
    if indexed != oracle:
        raise ValueError("Lexical index disagrees with the scan. Comparison cancelled.")
    del oracle
    baselineSample, trialSample = [], []
    hits, summary, why, _ = _select(material, query, limit, groups, target=target,
                                     ranking=indexed, sample=baselineSample)
    if hits != inputs["automaticRetrieval"]["results"]:
        raise ValueError("Baseline failed to reproduce the actual selection.")
    terms = _unicodeTerms(query)
    added = _unicodeTerms(options["cue"])
    for key, expansion in options["aliases"].items():
        if terms & _unicodeTerms(key):
            added.update(_unicodeTerms(expansion))
    candidate, candidateCost = _postingsRank(material, terms | added, _unicodeTerms)
    context = None
    if any(options[name] for name in _CONTEXT_FLAGS):
        candidate, groups, context = _contextRanking(view, work, inputs["currentTime"], options, byId, groups, candidate)
    alternate, altSummary, altWhy, _ = _select(material, query, limit, groups, target=target,
                                               ranking=candidate, tokenize=_unicodeTerms, sample=trialSample)
    altSummary.pop("querySha256")
    altSummary["termsSha256"] = _sha256(json.dumps(sorted(terms | added), ensure_ascii=False))
    method = "laboratory.unicode-postings@1"
    if context is not None:
        method = "laboratory.context@1"
        counts = altSummary["counts"]
        counts["no-channel-match"] = counts.pop("no-shared-term")
        if altWhy.get("reason") == "no-shared-term":
            altWhy["reason"] = "no-channel-match"
        if target:
            altWhy["context"] = next((row for row in context["candidates"] if row["id"] == target), None)
    trial = list(alternate)
    cap = options["maxCharacters"]
    budget = study.get("budget")
    baselineTokens = budget.count(prompt) if budget else None
    trialTokens = None
    # Preserve the full renderer output, including mandatory revision notices.
    # Bound re-renders without assuming template length is monotone in the number of hits.
    for _ in range(65):
        try:
            other = compose(trial, method, {"method": method, "phase": "automatic", **altSummary,
                                           "omittedForBudget": len(alternate) - len(trial),
                                           "corpus": inputs["selectionReceipt"]["corpus"]})
        except _PromptCapacityError:
            if not trial:
                raise
            if budget:
                budget.report["attempts"].append({"hits": len(trial), "reason": "renderer-limit"})
        else:
            charactersFit = len(other[0]) <= cap
            trialTokens = budget.count(other[0]) if budget and (charactersFit or not trial) else None
            fits = charactersFit and (not budget or trialTokens <= budget.limit)
            if budget:
                budget.report["attempts"].append({
                    "hits": len(trial), "characters": len(other[0]), "inputTokens": trialTokens,
                    "digest": _sha256(other[0]), "revisionNotices": other[1].get("revisionNotices", []),
                    "reason": "fits" if fits else "character-limit" if not charactersFit else "input-limit"})
            if fits or not trial:
                break
        if budget and (len(budget.counts) >= 15 or len(budget.report["attempts"]) >= 64):
            # Leave one provider call for mandatory context. Never claim maximal packing.
            budget.report["skippedPrefixes"] = len(trial) - 1
            trial.clear()
        else:
            trial.pop()
    else:
        raise ValueError("Comparison exceeded 64 budget reductions. Increase the character budget.")

    def explain(rows, accepted, result, stats, detail, sample, ranking):
        selected = [hit["id"] for hit in accepted]
        shown = result[1]["shown"]
        rendered = shown.get("memories", [])
        return {"topMatches": sample, "moreMatches": len(ranking[0]) - len(sample),
                "rankedSelection": rows, "counts": stats["counts"], "firstOutside": stats["firstOutside"],
                "omittedForBudget": [hit["id"] for hit in rows[len(selected):]],
                "notRenderedByComposer": [key for key in selected if key not in rendered],
                "renderedMemories": rendered, "revisionNotices": result[1].get("revisionNotices", []),
                "target": detail, "targetRoutes": [name for name, ids in shown.items() if target and target in ids],
                "characters": len(result[0]), "utf8Bytes": len(result[0].encode("utf-8")),
                "promptSha256": _sha256(result[0])}

    study["rendered"] = other
    study["report"] = {
        "query": query, "expandedTerms": sorted(added - terms), "options": options, "context": context,
        "corpus": inputs["selectionReceipt"]["corpus"], "knownThrough": inputs["knownThrough"],
        "scanNs": scanNs, "lexicalPostings": cost, "lexicalParity": True, "unicodePostings": candidateCost,
        "baseline": explain(hits, hits, baseline, summary, why, baselineSample, indexed),
        "challenger": explain(alternate, trial, other, altSummary, altWhy, trialSample, candidate),
        "fitsBudget": fits,
        "modelTokens": trialTokens, "tokenCountStatus": "Preview does not invoke a tokenizer or provider.",
    }
    if budget:
        report = study["report"]
        report["tokenBudget"] = budget.report
        report["tokenCountStatus"] = "Provider input-token estimate for each complete rendered prompt."
        for name, count in (("baseline", baselineTokens), ("challenger", trialTokens)):
            report[name].update(inputTokens=count, remainingInput=budget.limit - count,
                                fitsTokens=count <= budget.limit)



def _selectionGroups(material, inputs, workId, phase, shown=(), inPrompt=()):
    if phase == "associated":
        return [("primary", inputs["materialIds"])]
    groups = [("input", inputs.get("experienceIds", [])),
              ("same-work", _sameWork(material, workId))]
    if phase == "automatic":
        return groups + [("latest", inputs["experienceSnapshot"]["selectedIds"])]
    return groups + [("earlier-shown", shown), ("in-rendering", inPrompt)]


def _prepareSelection(material, query, limit, inputs, workId, phase):
    candidates = [item for item in material if not _ownReflection(item)] if phase == "associated" else material
    groups = _selectionGroups(candidates, inputs, workId, phase)
    hits, summary, _, _ = _select(candidates, query, limit, groups)
    receipt = {"phase": phase, "policy": _SELECTION_POLICY, "method": RETRIEVAL_METHOD,
               "corpus": _cohort(material), **summary, "truncated": False,
               "selfOutputsExcluded": len(material) - len(candidates)}
    if len(query) <= 2048 and len(_evidenceBytes({**receipt, "query": query})) <= _RECEIPT_BYTES:
        receipt["query"] = query
    else:
        receipt["truncated"] = True
    return hits, receipt


def _recallExposure(inputs, rendering):
    if rendering is None:
        return set(inputs.get("recentIds", [])) | {
            hit["id"] for hit in inputs.get("automaticRetrieval", {}).get("results", [])}
    return {key for source in ("recent", "memories", "latestExperiences")
            for key in rendering["shown"].get(source, [])}


def _recallSelection(material, work, inference, queries, limit, available):
    """Share one result-time cohort and a fixed evidence allowance across all recall requests."""
    inputs = inference["inputs"]
    rendering = inference.get("rendering")
    shown = list(work["shownMemoryIds"])
    if not queries:
        return [], shown, None
    inPrompt = _recallExposure(inputs, rendering)
    receipt = {"phase": "recall", "policy": _SELECTION_POLICY, "method": RETRIEVAL_METHOD,
               "corpus": _cohort(material) if available else None,
               "available": available, "requests": [], "truncated": False}
    if available:
        if len(shown) <= 192 and len(_evidenceBytes(shown)) <= 2048:
            receipt["earlierShown"] = list(shown)
        else:
            receipt["truncated"] = True
    recalls = []
    for query in queries:
        results, outcome = [], "not-available"
        if available:
            groups = _selectionGroups(material, inputs, work["id"], "recall", shown, inPrompt)
            results, summary, _, further = _select(material, query, limit, groups)
            outcome = "found" if results else ("no-further" if further else "no-match")
            if rendering is None:
                shown.extend(hit["id"] for hit in results)
            if len(receipt["requests"]) == len(recalls):
                receipt["requests"].append(summary)
                if len(_evidenceBytes(receipt)) > _RECEIPT_BYTES:
                    receipt["requests"].pop()
                    receipt["truncated"] = True
        recalls.append({"query": query, "method": RETRIEVAL_METHOD, "results": results, "outcome": outcome})
    return recalls, shown, receipt


def describeMaterial(item: dict) -> str:
    """Renders one memory item with its orientation for a prompt."""
    if item.get("guard"):
        return item["guard"] + "\nHistorical record: " + describeMaterial({**item, "guard": None})
    if item["kind"] == "user-message":
        return _phrase("describeMaterial.p0_the_user_said_p1", p0=item["receivedAt"], p1=item["text"])
    if item["kind"] == "communication":
        if item.get("deliveryState") in ("pending", "suppressed"):
            return _phrase("conversation.undelivered", p0=item["at"], p1=item["deliveryState"], p2=item["text"])
        return _phrase("describeMaterial.p0_you_said_p1", p0=item["at"], p1=item["text"])
    if item.get("origin", {}).get("by") == "developer":
        return _phrase(
            "describeMaterial.p0_noted_for_you_by_the_developer_p1", p0=item["establishedAt"], p1=item["text"]
        )
    if item["kind"] == "processed":
        return _phrase(
            "describeMaterial.p0_a_conclusion_you_reached_while_reflecting_p1",
            p0=item["establishedAt"],
            p1=item["text"],
        )
    return _phrase("describeMaterial.p0_you_decided_to_remember_p1", p0=item["establishedAt"], p1=item["text"])


# ---------------------------------------------------------------------------
# Prompt construction and result interpretation
# ---------------------------------------------------------------------------


def _originPhrase(work: dict) -> str:
    """Describes who established an undertaking."""
    by = work["origin"].get("by")
    if by == "ai-buddy":
        return _phrase("originPhrase.you_decided_earlier_to_do_this")
    if by == "developer":
        return _phrase("originPhrase.the_developer_asked_you_to_do_this")
    return _phrase("originPhrase.this_was_established_for_you")


def _playRuleRow(rule: dict, number: int, showProtection: bool) -> dict:
    """One numbered rule of rule-based play: its name, then its definition, indented.

    Protection is shown only where rules can be changed (rule writing, loss
    review); in a play step it does not help choose a rule.
    """
    definition = rule["definition"]
    protection = "" if rule["editable"] or not showProtection else _phrase("rules.protected")
    body = ruleDefinitionText(definition).splitlines()[1:]
    if definition.get("condition"):
        body.append(_phrase("rulePlay.random_cell_p0", p0=number))
    return {"number": number, "text": "\n".join([definition["name"] + protection, *("   " + line for line in body)]),
            "protection": ""}


def _ruleMoveLines(moves: list[dict]) -> list[str]:
    """Recent moves of a rules game, naming the rule each move applied."""
    lines = []
    for move in moves:
        who = "you" if move["by"] == "ai-buddy" else move["by"]
        if move.get("ruleName"):
            lines.append(_phrase("rulePlay.move_p0_p1_p2_p3_p4_p5", p0=move["op"], p1=move["row"], p2=move["column"],
                                 p3=move["ruleName"], p4=who, p5=move["outcome"]))
        else:
            lines.append(_phrase("situationLines.p0_p1_p2_p3_p4", p0=move["op"], p1=move["row"], p2=move["column"],
                                 p3=who, p4=move["outcome"]))
    return lines


def _rulePlaySituation(work: dict, related: dict) -> list[str]:
    """Situation of rule-based play: a play step, a rule-writing step or the review of a loss."""
    rulePlay = related["rulePlay"]
    if rulePlay["phase"] == "review":
        game = related["investigatedGame"]
        lost = game.get("lostBy")
        if lost and lost.get("ruleName"):
            lines = [_phrase("rulePlay.lost_p0_p1_p2_p3_p4", p0=game["id"], p1=lost["ruleName"], p2=lost["row"],
                             p3=lost["column"], p4=lost["op"])]
        elif lost:
            lines = [_phrase("rulePlay.lost_without_rule_p0_p1_p2", p0=game["id"], p1=lost["row"], p2=lost["column"])]
        else:
            lines = [_phrase("situationLines.you_lost_minesweeper_game_p0", p0=game["id"]) + "."]
        if lost:
            before = {**game, "visible": lost["visibleBefore"]}
            lines += [_phrase("rulePlay.board_before_loss"), *renderBoard(before)]
            marked = [list(line) for line in lost["visibleBefore"]]
            marked[lost["row"] - 1][lost["column"] - 1] = "*"
            lines += [_phrase("rulePlay.board_with_mines"),
                      *renderBoard({**before, "visible": ["".join(line) for line in marked]}, showMines=True)]
            if lost.get("ruleText"):
                lines += [_phrase("rulePlay.rule_applied"), *("   " + line for line in lost["ruleText"].splitlines())]
            if lost.get("thinking"):
                lines.append(_phrase("rulePlay.thinking_then_p0", p0=lost["thinking"]))
        else:
            lines += [_phrase("situationLines.investigate_the_reasoning_or_rule_that_led_to_it_the_ga"),
                      *renderBoard(game, showMines=True)]
        lines += [_phrase("rulePlay.review"), _phrase("rulePlay.legend"), _phrase("rulePlay.format")]
        if rulePlay.get("newGameAfterReview"):
            lines.append(_phrase("rulePlay.new_game_after_review"))
        return lines

    game = related["game"]
    lines = [
        _phrase("rulePlay.playing"),  # who started the game does not help choose a rule
        _gameSummary(game) + ".",
        _phrase("situationLines.rules_revealing_a_cell_uncovers_it_a_number_shows_how_m"),
    ]
    if rulePlay["phase"] == "write-rule":
        lines += [_phrase("rulePlay.no_rule_fits_p0", p0=rulePlay.get("noRuleReason") or _phrase("rulePlay.no_reason")),
                  _phrase("rulePlay.write_rule"), _phrase("rulePlay.format")]
    else:
        lines.append(_phrase("rulePlay.how_to_play"))
    lines += [_phrase("rulePlay.legend"),
              _phrase("situationLines.board_hidden_f_flagged_no_neighbouring_mines_digits_cou"), *renderBoard(game)]
    moves = game["moves"][-8:]
    if moves:
        lines.append(_phrase("situationLines.most_recent_moves_oldest_first"))
        lines.extend(_ruleMoveLines(moves))
    if work["purpose"]:
        lines.append(_phrase("situationLines.note_p0", p0=work["purpose"]))
    return lines


def _situationLines(work: dict, byId: dict, related: dict) -> list[str]:
    """Describes what this undertaking is about."""
    kind = work["kind"]
    lines = [_phrase("situationLines.situation")]
    if related.get("rulePlay") is not None:
        return lines + _rulePlaySituation(work, related)
    if kind == "process-user-input":
        messages = [byId[identifier] for identifier in work["inputExperienceIds"]]
        lateIds = {item["experienceId"] for item in work["amendments"] if item.get("afterStart")}
        if len(messages) == 1:
            lines.append(
                _phrase(
                    "situationLines.you_have_received_a_message_from_the_user_received_p0", p0=messages[0]["receivedAt"]
                )
            )
        else:
            lines.append(
                _phrase("situationLines.you_have_received_p0_messages_from_the_user_in_order", p0=len(messages))
            )
        for message in messages:
            if len(messages) > 1:
                note = (
                    _phrase("situationLines.it_arrived_while_you_were_already_working_on_this")
                    if message["id"] in lateIds
                    else ""
                )
                lines.append(_phrase("situationLines.received_p0_p1", p0=message["receivedAt"], p1=note))
            lines += ["<message>", message["text"], "</message>"]
    elif kind == "initiate-conversation":
        conversation = work["conversation"]
        lines += [_phrase("conversation.context", p0=conversation["ordinal"], p1=conversation["limit"]),
                  _phrase("conversation.guidance")]
        for text in conversation["history"]:
            lines.append(_phrase("conversation.previous", p0=text))
        if conversation["ordinal"] >= conversation["limit"]:
            lines.append(_phrase("conversation.closing"))
    elif kind == "recheck":
        original = related["original"]
        lines.append(
            _phrase(
                "situationLines.earlier_finished_p0_you_handled_something_reconsider_wh",
                p0=original.get("endedAt", "earlier"),
            )
        )
        for identifier in original["inputExperienceIds"]:
            lines.append(_phrase("situationLines.p0", p0=describeMaterial(byId[identifier])))
        for step in original["steps"]:
            for text in step.get("communications", []):
                lines.append(_phrase("situationLines.you_said_p0", p0=text))
        finalThinking = next(
            (step.get("thinking") for step in reversed(original["steps"]) if step.get("thinking")), None
        )
        if finalThinking:
            lines.append(_phrase("situationLines.your_final_thinking_then_p0", p0=finalThinking))
        if work["purpose"]:
            lines.append(_phrase("situationLines.focus_p0", p0=work["purpose"]))
        lines.append(_phrase("situationLines.if_you_find_a_problem_you_may_tell_the_user_finding_not"))
    elif kind == "choice":
        lines.append(_phrase("situationLines.choose_which_of_these_undertakings_to_do_next"))
        for number, candidate in enumerate(related["candidates"], start=1):
            lines.append(
                _phrase(
                    "situationLines.p0_p1_p2",
                    p0=number,
                    p1=candidate["purpose"] or candidate["kind"],
                    p2=_originPhrase(candidate).lower(),
                )
            )
        if work["purpose"]:
            lines.append(_phrase("situationLines.consideration_p0", p0=work["purpose"]))
        lines.append(_phrase("situationLines.write_choose_number_choose_for_your_choice_or_choose_no"))
    elif kind == "minesweeper":
        game = related["game"]
        lines += [
            _phrase("situationLines.you_are_playing_minesweeper_p0", p0=_originPhrase(work).lower()),
            _gameSummary(game) + ".",
            _phrase("situationLines.rules_revealing_a_cell_uncovers_it_a_number_shows_how_m"),
            _phrase("situationLines.board_hidden_f_flagged_no_neighbouring_mines_digits_cou"),
            *renderBoard(game),
        ]
        moves = game["moves"][-8:]
        if moves:
            lines.append(_phrase("situationLines.most_recent_moves_oldest_first"))
            lines.extend(
                (
                    _phrase(
                        "situationLines.p0_p1_p2_p3_p4",
                        p0=move["op"],
                        p1=move["row"],
                        p2=move["column"],
                        p3="you" if move["by"] == "ai-buddy" else move["by"],
                        p4=move["outcome"],
                    )
                    for move in moves
                )
            )
        if work["purpose"]:
            lines.append(_phrase("situationLines.note_p0", p0=work["purpose"]))
    elif kind == "reaction":
        lines.append(
            _phrase("situationLines.while_reflecting_in_the_background_p0_you_noted_this_to", p0=work["createdAt"])
        )
        lines.append(work["purpose"] or _phrase("situationLines.nothing_recorded"))
        lines.append(_phrase("situationLines.decide_whether_and_how_to_act_on_it_doing_nothing_is_al"))
    elif kind == "investigation":
        game = related["investigatedGame"]
        losing = next((move for move in reversed(game["moves"]) if move["outcome"].startswith("hit a mine")), None)
        lines.append(
            _phrase("situationLines.you_lost_minesweeper_game_p0", p0=game["id"])
            + (
                _phrase("situationLines.when_you_revealed_p0_p1", p0=losing["row"], p1=losing["column"])
                if losing
                else "."
            )
        )
        lines.append(_phrase("situationLines.investigate_the_reasoning_or_rule_that_led_to_it_the_ga"))
        lines.extend(renderBoard(game, showMines=True))
        lines.append(_phrase("situationLines.the_last_moves_oldest_first"))
        lines.extend(
            (
                _phrase(
                    "situationLines.p0_p1_p2_p3", p0=move["op"], p1=move["row"], p2=move["column"], p3=move["outcome"]
                )
                for move in game["moves"][-8:]
            )
        )
        lines.append(_phrase("situationLines.if_you_find_a_reliable_lesson_establish_it_as_a_rule_or"))
    else:
        lines.append(_phrase("situationLines.p0_2", p0=_originPhrase(work)))
        lines.append(work["purpose"] or _phrase("situationLines.no_purpose_recorded"))
    return lines


def _stepLines(steps: list[dict], byId: dict, limit: int | None = None) -> list[str]:
    """Renders the working information of an undertaking.

    With a limit, only the most recent steps are shown and the omission is
    stated; long activities keep their state in the game record instead.
    """
    if not steps:
        return []
    lines = ["", _phrase("stepLines.you_are_already_working_on_this_what_happened_so_far_in")]
    first = 1
    if limit is not None and len(steps) > limit:
        first = len(steps) - limit + 1
        lines.append(_phrase("stepLines.p0_earlier_steps_are_not_shown", p0=first - 1))
    for number, step in enumerate(steps[first - 1 :], start=first):
        if step.get("kind") == "interrupted":
            lines.append(
                _phrase(
                    "stepLines.step_p0_interrupted_p1_incomplete_nothing_in_it_was_act", p0=number, p1=step["reason"]
                )
            )
            if step.get("partialOutput"):
                lines.append(_phrase("stepLines.your_partial_output_p0", p0=step["partialOutput"]))
            continue
        if step.get("kind") == "amended":
            lines.append(
                _phrase(
                    "stepLines.step_p0_the_purpose_was_changed_by_p1_to_p2",
                    p0=number,
                    p1=step["by"],
                    p2=step["purpose"],
                )
            )
            continue
        lines.append(_phrase("stepLines.step_p0", p0=number))
        if step.get("thinking"):
            lines.append(_phrase("stepLines.your_thinking_p0", p0=step["thinking"]))
        for text in step.get("communications", []):
            lines.append(_phrase("stepLines.you_said_to_the_user_p0", p0=text))
        for memoryId in step.get("rememberedIds", []):
            lines.append(_phrase("stepLines.you_stored_a_memory_p0", p0=(describeMaterial(byId[memoryId]) if byId[memoryId].get("guard") else byId[memoryId]["text"])))
        for intended in step.get("intended", []):
            lines.append(_phrase("stepLines.you_set_yourself_something_to_do_later_p0", p0=intended["purpose"]))
        for move in step.get("gameMoves", []):
            if move.get("ruleName") or move.get("op") == "apply":
                where = _phrase("stepLines.p0_p1", p0=move["row"], p1=move["column"]) if move.get("row") else "-"
                lines.append(_phrase("stepLines.you_applied_rule_p0_at_p1_p2_p3", p0=move.get("ruleName") or
                                     move.get("cell", "?"), p1=where, p2=move["op"], p3=move["outcome"]))
                continue
            where = (
                _phrase("stepLines.p0_p1", p0=move["row"], p1=move["column"])
                if move.get("row")
                else repr(move.get("cell"))
            )
            lines.append(_phrase("stepLines.you_played_p0_p1_p2", p0=move["op"], p1=where, p2=move["outcome"]))
        if step.get("noRule") is not None:
            lines.append(_phrase("stepLines.no_rule_fits_p0", p0=step["noRule"] or _phrase("rulePlay.no_reason")))
        if step.get("rested"):
            lines.append(_phrase("stepLines.you_chose_to_rest"))
        for change in step.get("ruleChanges", []):
            lines.append(_phrase("stepLines.rule_change_p0_p1", p0=change["action"], p1=change["outcome"]))
        for item in step.get("disregarded", []):
            lines.append(
                _phrase(
                    "stepLines.you_disregarded_a_rule_for_that_step_p0_p1",
                    p0=item["text"],
                    p1=item["reason"] or "no reason given",
                )
            )
        for reason in step.get("continueReasons", []):
            lines.append(_phrase("stepLines.you_chose_to_keep_thinking_p0", p0=": " + reason if reason else ""))
        for recall in step.get("recalls", []):
            lines.append(_phrase("stepLines.you_tried_to_recall_p0", p0=recall["query"]))
            if recall["outcome"] == "found":
                lines.extend(
                    (_phrase("stepLines.p0", p0=describeMaterial(byId[item["id"]])) for item in recall["results"])
                )
            elif recall["outcome"] == "no-further":
                lines.append(_phrase("stepLines.no_further_memories_were_found_beyond_those_already_sho"))
            elif recall["outcome"] == "not-available":
                lines.append(_phrase("stepLines.searching_was_not_available_at_that_point"))
            else:
                lines.append(_phrase("stepLines.no_memories_were_found_for_this"))
    return lines


def _timeLines(work: dict, now: str, settings: dict, byId: dict) -> tuple[list[str], str | None]:
    """Describes elapsed and active processing time, with configured pressure."""
    if work["startedAt"] is None or not work["steps"]:
        return ([], None)
    activeSeconds = round(work["activeProcessingNs"] / 1000000000.0, 1)
    lines = [
        "",
        _phrase(
            "timeLines.you_started_on_this_at_p0_time_spent_thinking_about_it_", p0=work["startedAt"], p1=activeSeconds
        ),
    ]
    if work["inputExperienceIds"]:
        first = byId[work["inputExperienceIds"][0]]["receivedAt"]
        lines.append(
            _phrase(
                "timeLines.the_first_message_arrived_p0_seconds_ago", p0=round(max(0.0, _secondsBetween(first, now)))
            )
        )
    pressure = None
    if work["category"] in settings["timePressureCategories"]:
        for level in settings["timePressure"]:
            if activeSeconds >= level["afterSeconds"]:
                pressure = level["text"].replace("{seconds}", str(activeSeconds))
    if pressure:
        lines.append(pressure)
    return (lines, pressure)


_PHRASE_FIELDS = {
    "personality.heading": [],
    "personality.characteristics": [],
    "personality.style": ["p0"],
    "list.item": ["p0"],
    "activity.summary": ["p0"],
    "activity.board": [],
    "rules.protected": [],
    "gameSummary.minesweeper_game_p0_p1_x_p2_p3_mines_p4_moves_so_far_p5": ["p0", "p1", "p2", "p3", "p4", "p5", "p6"],
    "duration.p0_p1_p2": ["p0", "p1", "p2"],
    "duration.p0_second_p1": ["p0", "p1"],
    "noticeLines.you_became_active_at_p0_after_being_inactive_since_p1_p": ["p0", "p1", "p2"],
    "noticeLines.you_became_active_at_p0": ["p0"],
    "noticeLines.the_application_was_not_running_from_about_p0_until_it_": ["p0", "p1"],
    "noticeLines.the_application_has_restarted": [],
    "describeMaterial.p0_the_user_said_p1": ["p0", "p1"],
    "describeMaterial.p0_you_said_p1": ["p0", "p1"],
    "describeMaterial.p0_noted_for_you_by_the_developer_p1": ["p0", "p1"],
    "describeMaterial.p0_a_conclusion_you_reached_while_reflecting_p1": ["p0", "p1"],
    "describeMaterial.p0_you_decided_to_remember_p1": ["p0", "p1"],
    "originPhrase.you_decided_earlier_to_do_this": [],
    "originPhrase.the_developer_asked_you_to_do_this": [],
    "originPhrase.this_was_established_for_you": [],
    "situationLines.situation": [],
    "situationLines.you_have_received_a_message_from_the_user_received_p0": ["p0"],
    "situationLines.you_have_received_p0_messages_from_the_user_in_order": ["p0"],
    "situationLines.it_arrived_while_you_were_already_working_on_this": [],
    "situationLines.received_p0_p1": ["p0", "p1"],
    "situationLines.earlier_finished_p0_you_handled_something_reconsider_wh": ["p0"],
    "situationLines.p0": ["p0"],
    "situationLines.you_said_p0": ["p0"],
    "situationLines.your_final_thinking_then_p0": ["p0"],
    "situationLines.focus_p0": ["p0"],
    "situationLines.if_you_find_a_problem_you_may_tell_the_user_finding_not": [],
    "situationLines.choose_which_of_these_undertakings_to_do_next": [],
    "situationLines.p0_p1_p2": ["p0", "p1", "p2"],
    "situationLines.consideration_p0": ["p0"],
    "situationLines.write_choose_number_choose_for_your_choice_or_choose_no": [],
    "situationLines.you_are_playing_minesweeper_p0": ["p0"],
    "situationLines.rules_revealing_a_cell_uncovers_it_a_number_shows_how_m": [],
    "situationLines.board_hidden_f_flagged_no_neighbouring_mines_digits_cou": [],
    "situationLines.most_recent_moves_oldest_first": [],
    "situationLines.p0_p1_p2_p3_p4": ["p0", "p1", "p2", "p3", "p4"],
    "situationLines.note_p0": ["p0"],
    "situationLines.while_reflecting_in_the_background_p0_you_noted_this_to": ["p0"],
    "situationLines.nothing_recorded": [],
    "situationLines.decide_whether_and_how_to_act_on_it_doing_nothing_is_al": [],
    "situationLines.you_lost_minesweeper_game_p0": ["p0"],
    "situationLines.when_you_revealed_p0_p1": ["p0", "p1"],
    "situationLines.investigate_the_reasoning_or_rule_that_led_to_it_the_ga": [],
    "situationLines.the_last_moves_oldest_first": [],
    "situationLines.p0_p1_p2_p3": ["p0", "p1", "p2", "p3"],
    "situationLines.if_you_find_a_reliable_lesson_establish_it_as_a_rule_or": [],
    "situationLines.p0_2": ["p0"],
    "situationLines.no_purpose_recorded": [],
    "stepLines.you_are_already_working_on_this_what_happened_so_far_in": [],
    "stepLines.p0_earlier_steps_are_not_shown": ["p0"],
    "stepLines.step_p0_interrupted_p1_incomplete_nothing_in_it_was_act": ["p0", "p1"],
    "stepLines.your_partial_output_p0": ["p0"],
    "stepLines.step_p0_the_purpose_was_changed_by_p1_to_p2": ["p0", "p1", "p2"],
    "stepLines.step_p0": ["p0"],
    "stepLines.your_thinking_p0": ["p0"],
    "stepLines.you_said_to_the_user_p0": ["p0"],
    "stepLines.you_stored_a_memory_p0": ["p0"],
    "stepLines.you_set_yourself_something_to_do_later_p0": ["p0"],
    "stepLines.p0_p1": ["p0", "p1"],
    "stepLines.you_played_p0_p1_p2": ["p0", "p1", "p2"],
    "stepLines.you_chose_to_rest": [],
    "stepLines.rule_change_p0_p1": ["p0", "p1"],
    "stepLines.you_disregarded_a_rule_for_that_step_p0_p1": ["p0", "p1"],
    "stepLines.you_chose_to_keep_thinking_p0": ["p0"],
    "stepLines.you_tried_to_recall_p0": ["p0"],
    "stepLines.p0": ["p0"],
    "stepLines.no_further_memories_were_found_beyond_those_already_sho": [],
    "stepLines.searching_was_not_available_at_that_point": [],
    "stepLines.no_memories_were_found_for_this": [],
    "timeLines.you_started_on_this_at_p0_time_spent_thinking_about_it_": ["p0", "p1"],
    "timeLines.the_first_message_arrived_p0_seconds_ago": ["p0"],
}

# Application-specific prompt composition. This stays in the AppPack CodeEntry:
# it knows Buddy's context sources, facts, actions and evidence contracts.
PROMPT_FORMAT = "aibuddy.prompt-template@2"
LEGACY_RENDER_CONTRACT = "aibuddy.prompt-render@1"
RENDER_CONTRACT = "aibuddy.prompt-render@2"
_PHRASE_FIELDS.update({
    "thinking.protocol": [], "thinking.pressure.review": ["p0"], "thinking.pressure.focus": ["p0"],
    "thinking.pressure.conclude": ["p0"], "thinking.latest.snapshot": ["p0"],
    "thinking.latest.first": [], "thinking.latest.changed": ["p0"], "thinking.latest.none": [],
    "thinking.latest.disabled": [], "thinking.latest.limited": ["p0", "p1"],
    "thinking.latest.current": ["p0", "p1"], "thinking.latest.previous": ["p0", "p1"],
    "thinking.latest.material": ["p0", "p1"], "thinking.latest.unsupplied": [],
    "conversation.context": ["p0", "p1"], "conversation.guidance": [],
    "conversation.previous": ["p0"], "conversation.closing": [],
    "conversation.undelivered": ["p0", "p1", "p2"],
    "rulePlay.playing": [], "rulePlay.how_to_play": [], "rulePlay.legend": [], "rulePlay.format": [],
    "rulePlay.random_cell_p0": ["p0"], "rulePlay.move_p0_p1_p2_p3_p4_p5": ["p0", "p1", "p2", "p3", "p4", "p5"],
    "rulePlay.no_rule_fits_p0": ["p0"], "rulePlay.write_rule": [],
    "rulePlay.lost_p0_p1_p2_p3_p4": ["p0", "p1", "p2", "p3", "p4"],
    "rulePlay.lost_without_rule_p0_p1_p2": ["p0", "p1", "p2"],
    "rulePlay.board_before_loss": [], "rulePlay.board_with_mines": [], "rulePlay.rule_applied": [],
    "rulePlay.thinking_then_p0": ["p0"], "rulePlay.review": [], "rulePlay.new_game_after_review": [],
    "stepLines.you_applied_rule_p0_at_p1_p2_p3": ["p0", "p1", "p2", "p3"], "stepLines.no_rule_fits_p0": ["p0"],
    "rulePlay.no_reason": [],
    "applyRefused.no_such_rule_p0": ["p0"], "applyRefused.rule_unavailable_p0": ["p0"],
    "applyRefused.no_hidden_cell": [], "applyRefused.needs_cell_p0": ["p0"],
    **{f"ruleDefinition.{code}": re.findall(r"(?<=_)p\d", code) for code in (
        "empty", "given_twice_p0", "unknown_field_p0", "cannot_read_p0", "needs_name", "name_too_long_p0",
        "why_too_long_p0", "bad_action", "conditions_reserved", "condition_and_pattern", "unknown_condition_p0",
        "condition_reveal_only", "needs_pattern", "pattern_size_p0", "uneven_rows", "unknown_symbols_p0",
        "needs_target", "one_target_kind", "action_mismatch_p0_p1", "bad_symmetry")},
})
_PROMPT_SOURCES = frozenset(
    (
        "personality",
        "lifecycle",
        "activity",
        "importantState",
        "relevantState",
        "recent",
        "memories",
        "rules",
        "situation",
        "previousSteps",
        "timePressure",
        "material",
        "associated",
        "openPurposes",
        "thinkingProtocol",
        "latestExperiences",
    )
)
_PROMPT_SCALARS = frozenset(("name", "summary", "now", "movesPerStep", "appliesPerStep", "ruleScope", "maxCandidates",
                             "style"))
_PROMPT_FACTS = frozenset(
    (
        "hasPersonalMemories",
        "retrievalEnabled",
        "isActivity",
        "isChoice",
        "canRecall",
        "hasSteps",
        "hasRules",
        "hasStyle",
        "canStartActivity",
        "minesweeperRules",
        "playsByRules",
        "writesPatternRules",
    )
)
_ROW_FIELDS = frozenset(("text", "number", "protection"))
_FORMATTER = string.Formatter()
_MAX_PROMPT_CHARS = 1_000_000
_MAX_PROMPT_NODES = 10_000


def _formatFields(text: str) -> set[str]:
    fields = set()
    for _literal, field, spec, conversion in _FORMATTER.parse(text):
        if field is not None:
            if not field.isidentifier() or spec or conversion:
                raise ValueError(f"Unsupported placeholder {{{field}}}; use simple names only.")
            fields.add(field)
    return fields


def _json5Object(text: str, source: str) -> dict:
    try:
        if len(text) > _MAX_PROMPT_CHARS:
            raise ValueError("file exceeds 1,000,000 characters")
        value = json5.loads(text, allow_duplicate_keys=False, consume_trailing=True)
        if not isinstance(value, dict):
            raise ValueError("root must be an object")
        json.dumps(value, allow_nan=False)
        return value
    except (ValueError, TypeError) as error:
        raise ValueError(f"{source}: {error}") from error


class _PromptBundle:
    """One validated snapshot of Buddy templates, parts and helper wording."""

    def __init__(self, templates: dict, parts: dict, phrases: dict, source: str):
        self.source = source
        self.revision = None
        self.applicationRunId = None
        self.activationToken = None
        self.diskBundle = None
        self.savedOverrides = {key: {} for key in ("templates", "parts", "phrases")}
        self.composerOverrides = {key: {} for key in ("templates", "parts", "phrases")}
        # Detach all input objects. Rendering never mutates the resulting snapshot.
        self.templates, self.parts, self.phrases = json.loads(json.dumps([templates, parts, phrases], allow_nan=False))
        self.digest = _sha256(
            json.dumps([self.templates, self.parts, self.phrases], sort_keys=True, ensure_ascii=False)
        )
        try:
            if set(self.templates) != {"active", "memory-processing", "salient-subjects"}:
                raise ValueError("templates must define active, memory-processing and salient-subjects")
            if not all(isinstance(value, dict) for value in (self.templates, self.parts, self.phrases)):
                raise ValueError("parts and phrases must be objects")
            if set(self.phrases) != set(_PHRASE_FIELDS):
                raise ValueError("phrases must retain the supported helper wording identifiers")
            for name, value in self.phrases.items():
                if type(value) is not str or _formatFields(value) != set(_PHRASE_FIELDS[name]):
                    raise ValueError(f"phrases.{name}: retain placeholders {_PHRASE_FIELDS[name]}")
            self._validationNodes = 0
            for name, node in self.parts.items():
                if not isinstance(name, str) or not name:
                    raise ValueError("part identifiers must be nonempty strings")
                self._validate(node, (name,), 0)
            for name, node in self.templates.items():
                self._validate(node, (f"templates.{name}",), 0)
        except (ValueError, TypeError) as error:
            raise ValueError(f"{source}: {error}") from error

    def _validate(self, node, chain: tuple, depth: int) -> None:
        self._validationNodes += 1
        if depth > 32 or self._validationNodes > _MAX_PROMPT_NODES:
            raise ValueError(f"{' -> '.join(chain)}: reference expansion exceeds limits")
        if isinstance(node, str):
            if "\0" in node or len(node) > _MAX_PROMPT_CHARS or _formatFields(node) - _PROMPT_SCALARS:
                raise ValueError(f"{' -> '.join(chain)}: invalid text or scalar placeholder")
            return
        if isinstance(node, list):
            for child in node:
                self._validate(child, chain, depth + 1)
            return
        if not isinstance(node, dict):
            raise ValueError(f"{' -> '.join(chain)}: expected text, array or node object")
        if set(node) == {"ref"}:
            name = node["ref"]
            if not isinstance(name, str) or name not in self.parts or name in chain:
                raise ValueError(f"{' -> '.join(chain)}: unknown/cyclic ref {name!r}")
            self._validate(self.parts[name], (*chain, name), depth + 1)
        elif set(node) == {"data"}:
            if node["data"] not in _PROMPT_SOURCES or node["data"] == "rules":
                raise ValueError(f"{' -> '.join(chain)}: unknown data source {node['data']!r}")
        elif "items" in node and set(node) <= {"items", "format", "heading", "empty", "separator"}:
            if node["items"] not in _PROMPT_SOURCES or type(node.get("format")) is not str:
                raise ValueError(f"{' -> '.join(chain)}: items requires a known source and format")
            fields = _formatFields(node["format"])
            if node["items"] == "situation":
                raise ValueError(f"{' -> '.join(chain)}: situation must use a data node")
            required = {"text", "number", "protection"} if node["items"] == "rules" else {"text"}
            allowed = _ROW_FIELDS if node["items"] == "rules" else {"text"}
            if fields - allowed or not required <= fields:
                raise ValueError(f"{' -> '.join(chain)}: item format must contain {sorted(required)}")
            if type(node.get("separator", "\n")) is not str:
                raise ValueError(f"{' -> '.join(chain)}: separator must be text")
            for name in ("heading", "empty"):
                if name in node:
                    self._validate(node[name], chain, depth + 1)
        elif "if" in node and set(node) <= {"if", "then", "else"} and "then" in node:
            if node["if"] not in _PROMPT_FACTS:
                raise ValueError(f"{' -> '.join(chain)}: unknown fact {node['if']!r}")
            self._validate(node["then"], chain, depth + 1)
            self._validate(node.get("else", []), chain, depth + 1)
        elif set(node) == {"action", "text"}:
            actions = node["action"] if isinstance(node["action"], list) else [node["action"]]
            if not actions or any(
                type(action) is not str or action not in (*_ACTION_TAGS, "reveal", "flag", "unflag")
                for action in actions
            ):
                raise ValueError(f"{' -> '.join(chain)}: unknown action")

            # Action text cannot hide context/action nodes behind an omitted action.
            def wording(value):
                if isinstance(value, str):
                    self._validate(value, chain, depth + 1)
                elif isinstance(value, list):
                    for child in value:
                        wording(child)
                else:
                    raise ValueError(f"{' -> '.join(chain)}: action text must be text or text lines")

            wording(node["text"])
        else:
            raise ValueError(f"{' -> '.join(chain)}: unknown or mixed node properties {list(node)}")

    def render(self, root: str, context: dict, *, trace=False) -> tuple[str, dict]:
        """Render twice so action prerequisites work regardless of section order."""
        sources = context["sources"]
        eligible = set(context["eligible"])
        required = ({"situation"} if root == "active" else {"material"}) | {"thinkingProtocol", "latestExperiences"}
        available = set()
        evidence = {}
        for emitActions in (False, True):
            used = set()
            sections = []
            composition = []
            offered = set()

            def record(kind, **fields):
                entry = {"kind": kind, **fields}
                if trace and emitActions:
                    composition.append(entry)
                return entry
            chars = nodes = 0

            def checked(text):
                nonlocal chars
                chars += len(text)
                if chars > _MAX_PROMPT_CHARS:
                    raise _PromptCapacityError("expanded prompt exceeds 1,000,000 characters")
                return text

            def use(source):
                if source in used and source in ("rules", "situation"):
                    raise ValueError(f"ambiguous repeated numbered/context source: {source}")
                used.add(source)

            def visit(node, depth=0):
                nonlocal nodes
                nodes += 1
                if depth > 32 or nodes > _MAX_PROMPT_NODES:
                    raise ValueError("prompt expansion exceeds limits")
                if isinstance(node, str):
                    return checked(node.format_map(context["scalars"]))
                if isinstance(node, list):
                    return "\n".join(text for child in node if (text := visit(child, depth + 1)))
                if "ref" in node:
                    name = node["ref"]
                    role = getattr(self, "configurationSources", {}).get("definitionSources", {}).get("parts", {}).get(name)
                    entry = record("part", name=name, definitionSource=role)
                    text = visit(self.parts[name], depth + 1)
                    entry["emitted"] = bool(text)
                    if text:
                        sections.append(name)
                    return text
                if "if" in node:
                    branch = "then" if context["facts"][node["if"]] else "else"
                    record("condition", fact=node["if"], branch=branch)
                    return visit(node.get(branch, []), depth + 1)
                if "action" in node:
                    actions = set(node["action"] if isinstance(node["action"], list) else [node["action"]])
                    entry = record("action", actions=sorted(actions))
                    if not emitActions or not actions <= eligible:
                        entry["omission"] = "ineligible"
                        return ""
                    prerequisites = set()
                    if actions & {"revise", "reorder", "retire", "disregard"}:
                        prerequisites.add("rules")
                    if actions & {"choose", "reveal", "flag", "unflag"}:
                        prerequisites.add(
                            "situation" if context["facts"]["isActivity"] or "choose" in actions else "activity"
                        )
                    if actions & {"apply"}:
                        prerequisites.add("rules")
                    if actions & {"apply", "norule"}:
                        prerequisites.add("situation")
                    if not prerequisites <= available:
                        entry.update(omission="missing-prerequisites", missingSources=sorted(prerequisites - available))
                        return ""
                    text = visit(node["text"], depth + 1)
                    if text.strip():
                        offered.update(actions)
                    else:
                        entry["omission"] = "empty-wording"
                    return text
                source = node.get("data", node.get("items"))
                entry = record("source", name=source, mode="data" if "data" in node else "items")
                rows = [dict(row, text=row["reference"]) if row.get("referenceSource") in available else row
                        for row in sources[source]["rows"]]
                if "data" in node:
                    text = checked("\n".join(row["text"] for row in rows))
                    entry["rows"] = len(rows)
                    entry["emitted"] = bool(text)
                    if text:
                        use(source)
                    else:
                        entry["omission"] = "empty-source"
                    return text
                entry["rows"] = len(rows)
                if not rows:
                    if source == "material":
                        use(source)  # an explicitly empty passive batch is still observed
                        entry["observedEmptyBatch"] = True
                        return visit(node.get("empty", node.get("heading", [])), depth + 1)
                    entry["omission"] = "empty-source"
                    return visit(node.get("empty", []), depth + 1)
                if source == "situation" and "items" in node:
                    raise ValueError("situation is a structured block; render it with data, not items")
                if source == "rules" and "protection" not in _formatFields(node["format"]):
                    raise ValueError("numbered rules must retain their protection marker")
                use(source)
                entry["emitted"] = True
                body = checked(node.get("separator", "\n").join(node["format"].format_map(row) for row in rows))
                heading = visit(node.get("heading", []), depth + 1)
                return "\n".join(value for value in (heading, body) if value)

            try:
                template = self.templates[root]
                text = "\n\n".join(
                    value for node in (template if isinstance(template, list) else [template]) if (value := visit(node))
                )
                if len(text) > _MAX_PROMPT_CHARS:
                    raise _PromptCapacityError("expanded prompt exceeds 1,000,000 characters")
                if not required <= used:
                    raise ValueError(f"{root} must render its {sorted(required)} context")
                if emitActions and not offered:
                    raise ValueError(f"{root} must offer at least one eligible action")
                if emitActions and context["facts"]["isChoice"] and "choose" not in offered:
                    raise ValueError("choice must render its candidates and offer choose")
            except (ValueError, KeyError) as error:
                errorType = _PromptCapacityError if isinstance(error, _PromptCapacityError) else ValueError
                raise errorType(f"{self.source}: templates.{root}: {error}") from error
            available = used
            evidence = {
                "contract": RENDER_CONTRACT,
                "root": root,
                "configurationSha256": self.digest,
                "sections": list(dict.fromkeys(sections)),
                "sources": sorted(used),
                "eligibleActions": sorted(eligible),
                "offeredActions": sorted(offered),
                "shown": {source: sources[source].get("ids", []) for source in sorted(used)},
            }
        if trace:
            evidence.update(
                composition=composition,
                unshownSources={name: "not-rendered" if sources[name]["rows"] else "empty"
                                for name in sorted(set(sources) - used)},
                omittedEligibleActions=sorted(eligible - offered),
                rootDefinitionSource=getattr(self, "configurationSources", {}).get("definitionSources", {}).get("templates", {}).get(root),
            )
        if self.revision is not None:
            evidence.update(configurationRevision=self.revision, configurationRunId=self.applicationRunId)
        return text, evidence


def _loadPromptBundle(ctx=None, *, editorEnabled=None, editorReplacement=None) -> _PromptBundle:
    """Load selected/default-or-local files, then hand and editor overlays.

    Standalone helpers deliberately use committed defaults. Runtime discovery
    uses managed I/O observations, distinguishing a missing optional file from
    an unreadable or malformed existing file.
    """
    base = Path(__file__).resolve().parent if ctx is None else ctx.packRoot
    config = {} if ctx is None else ctx.config.get("aiBuddy", {})
    if not isinstance(config, dict):
        raise ValueError("aiBuddy configuration must be an object")
    if editorEnabled is None:
        editorEnabled = config.get("promptEditorEnabled", True)
    if type(editorEnabled) is not bool:
        raise ValueError("aiBuddy.promptEditorEnabled must be a bool")
    paths = {}
    watchPaths = set()
    watchInputs = {}
    watchSelections = {}
    resolvedPaths = {}
    fileTextSha256 = {}
    definitions = {"templates": {}, "parts": {}, "phrases": {}}
    masked = {key: [] for key in definitions}

    def optional(name):
        path = base / name
        watchPaths.add(str(path))
        if ctx is None:
            return None
        observed = ctx.io.observeFile(path)
        watchSelections[str(path)] = {key: observed.get(key) for key in ("path", "state")}
        if observed["state"] == "missing":
            watchInputs[str(path)] = {**watchSelections[str(path)], "contentSha256": None}
        if observed["state"] == "missing":
            return None
        if observed["state"] != "file":
            raise ValueError(f"{path}: expected a regular file")
        return path

    def choose(setting, local, default=None):
        if setting in config and (default is not None or config[setting] is not None):
            selected = config[setting]
            if type(selected) is not str or not selected:
                raise ValueError(f"aiBuddy.{setting} must be a nonempty file path string")
            path = Path(selected)
            return path if path.is_absolute() else base / path
        if default is not None:
            watchPaths.add(str(base / default))
        return optional(local) or (base / default if default is not None else None)

    def read(role, path):
        paths[role] = str(path)
        watchPaths.add(str(path))
        if role == "editor" and editorReplacement is not None:
            text = editorReplacement
            resolvedPaths[role] = str(path)
        elif ctx is None:
            text = path.read_text(encoding="utf-8")
            resolvedPaths[role] = str(path.resolve())
        else:
            observed = ctx.io.readObservedText(path)
            text = observed["value"]
            resolvedPaths[role] = observed["observation"]["path"]
            watchInputs[str(path)] = {key: observed["observation"].get(key)
                                      for key in ("path", "state", "contentSha256")}
        fileTextSha256[role] = _sha256(text)
        return _json5Object(text, str(path))

    def readBase(role, path, groups):
        value = read(role, path)
        keys = {"format", *groups}
        if set(value) != keys or value.get("format") != PROMPT_FORMAT:
            raise ValueError(f"{path}: expected {PROMPT_FORMAT} and properties {sorted(keys)}")
        if any(not isinstance(value[key], dict) for key in groups):
            raise ValueError(f"{path}: templates, parts and phrases must be objects")
        for key in groups:
            definitions[key].update(dict.fromkeys(value[key], role))
        return value

    template = readBase("template", choose("promptTemplate", "prompt-template.local.json5", "prompt-template.json5"),
                        ("templates",))
    parts = readBase("parts", choose("promptParts", "prompt-parts.local.json5", "prompt-parts.json5"),
                     ("parts", "phrases"))

    def overlay(role, path):
        if path is None:
            return
        value = read(role, path)
        if value.get("format") not in (PROMPT_FORMAT, "aibuddy.prompt-template@1") or set(value) - {
            "format", "templates", "parts", "phrases"
        }:
            raise ValueError(f"{path}: invalid prompt override format/properties")
        for key in definitions:
            changes = value.get(key, {})
            if not isinstance(changes, dict):
                raise ValueError(f"{path}: overrides.{key} must be an object")
            target = template if key == "templates" else parts
            if role == "editor":
                masked[key] = sorted(set(changes) & set(target[key]))
            target[key].update(changes)
            definitions[key].update(dict.fromkeys(changes, role))
        return value

    overlay("override", choose("promptOverrides", "prompt-overrides.local.json5"))
    saved = None
    if editorEnabled:
        saved = overlay("editor", base / "prompt-editor.local.json5" if editorReplacement is not None
                        else optional("prompt-editor.local.json5"))
    bundle = _PromptBundle(template["templates"], parts["parts"], parts["phrases"], "; ".join(paths.values()))
    bundle.configurationSources = {
        "files": paths, "resolvedFiles": resolvedPaths, "fileTextSha256": fileTextSha256,
        "definitionSources": definitions, "editorEnabled": editorEnabled,
        "editorMasks": masked,
        "watchPaths": sorted(watchPaths),
        "composerMasks": {key: [] for key in definitions},
        "composerOverrides": {key: [] for key in definitions},
    }
    bundle.watchInputs = watchInputs
    bundle.watchSelections = watchSelections
    if saved is not None:
        bundle.savedOverrides = {key: copy.deepcopy(saved.get(key, {})) for key in definitions}
    return bundle


def _validatePromptCandidate(bundle):
    """Probe representative render contexts before live activation.

    These synthetic contexts never invoke Buddy or consume state. They exercise
    mandatory context and eligible-action validation, including a choice and
    passive roots. Real render validation remains authoritative for later state.
    """
    common = {"say", "remember", "intend", "rule"}
    probes = [
        ("task", common | {"rest", "recall", "continue", "activity"}, {"canRecall", "canStartActivity"}, False),
        ("task with rules", common | {"rest", "disregard", "revise", "reorder", "retire"},
         {"hasRules", "hasSteps", "hasPersonalMemories", "retrievalEnabled", "hasStyle"}, True),
        ("user input with game", common | {"rest", "reveal", "flag", "unflag", "continue", "recall"},
         {"canRecall"}, True),
        ("choice", common | {"choose"}, {"isChoice"}, False),
        ("proactive conversation", {"say", "remember", "rest", "recall", "continue"}, {"canRecall"}, False),
        ("free play", common | {"reveal", "flag", "unflag", "stop", "disregard", "revise", "reorder", "retire"},
         {"isActivity", "hasRules"}, True),
        ("rule play", {"say", "remember", "intend", "stop", "apply", "norule"},
         {"isActivity", "minesweeperRules", "playsByRules", "hasRules"}, True),
        ("rule play without rules", {"say", "remember", "intend", "stop", "norule"},
         {"isActivity", "minesweeperRules", "playsByRules"}, False),
        ("rule writing", {"say", "remember", "intend", "stop", "rule", "revise", "retire"},
         {"isActivity", "minesweeperRules", "writesPatternRules", "hasRules"}, True),
        ("memory-processing", {"remember", "react"}, set(), False),
        ("memory-processing", {"remember", "react"}, set(), True),
        ("salient-subjects", {"remember", "candidate"}, set(), False),
        ("salient-subjects", {"remember", "candidate"}, set(), True),
    ]
    scalars = dict.fromkeys(_PROMPT_SCALARS, "probe")
    scalars.update(movesPerStep=1, appliesPerStep=1, maxCandidates=1)
    for name, eligible, facts, populated in probes:
        root = name if name in _PASSIVE_ALLOWED else "active"
        sources = {key: _source() for key in _PROMPT_SOURCES}
        sources["thinkingProtocol"] = _source([bundle.phrases["thinking.protocol"]])
        sources["latestExperiences"] = _source([bundle.phrases["thinking.latest.unsupplied"]])
        sources["personality"] = _source([bundle.phrases["personality.heading"], "probe personality"])
        if root == "active":
            sources["situation"] = _source(["probe situation"])
            if populated:
                for key in ("lifecycle", "importantState", "relevantState", "recent", "timePressure"):
                    sources[key] = _source(["probe"])
            if "hasSteps" in facts:
                sources["previousSteps"] = _source(["probe step"])
            if "hasPersonalMemories" in facts and "retrievalEnabled" in facts:
                sources["memories"] = _source(["probe memory"])
            if name == "user input with game":
                sources["activity"] = _source(["probe game board"])
            if "hasRules" in facts:
                sources["rules"] = _source([{"text": "probe rule", "number": 1, "protection": ""},
                                            {"text": "probe protected rule", "number": 2,
                                             "protection": bundle.phrases["rules.protected"]}])
        elif populated:
            for key in ("material", "associated", "openPurposes"):
                sources[key] = _source(["probe"])
        try:
            bundle.render(root, {"scalars": scalars, "sources": sources, "eligible": eligible,
                                 "facts": {key: key in facts for key in _PROMPT_FACTS}})
        except ValueError as error:
            raise ValueError(f"Prompt candidate failed the {name} render probe: {error}") from error


def _promptIdentity(bundle):
    return {"configurationSha256": bundle.digest, "revision": bundle.revision,
            "applicationRunId": bundle.applicationRunId, "activationToken": bundle.activationToken}


def _describePromptBundle(bundle):
    return {**_promptIdentity(bundle), **copy.deepcopy(bundle.configurationSources)}


def _diskPromptBundle(bundle):
    return bundle.diskBundle if bundle.diskBundle is not None else bundle


def _promptDefinitions(bundle):
    return {"templates": bundle.templates, "parts": bundle.parts, "phrases": bundle.phrases}


def _composePromptBundle(disk, overrides):
    """Build the effective configuration from accepted disk definitions and a run-local patch."""
    groups = ("templates", "parts", "phrases")
    if not isinstance(overrides, dict) or set(overrides) - set(groups):
        raise ValueError("Composer overrides must contain only templates, parts and phrases.")
    if any(not isinstance(value, dict) for value in overrides.values()):
        raise ValueError("Composer override groups must be objects of named definitions.")
    if not any(overrides.values()):
        return disk
    patch = {key: copy.deepcopy(overrides.get(key, {})) for key in groups}
    # Browser submissions are also limited by the existing transport. Keep a
    # bound for other developer callers and cumulative unsaved definitions.
    if len(json.dumps(patch, ensure_ascii=False, allow_nan=False)) > _MAX_PROMPT_CHARS:
        raise ValueError("Composer override exceeds prompt configuration limits.")
    definitions = copy.deepcopy(_promptDefinitions(disk))
    metadata = copy.deepcopy(disk.configurationSources)
    for group in groups:
        changes = patch[group]
        metadata["composerMasks"][group] = sorted(set(changes) & set(definitions[group]))
        metadata["composerOverrides"][group] = sorted(changes)
        definitions[group].update(changes)
        metadata["definitionSources"][group].update(dict.fromkeys(changes, "composer"))
    candidate = _PromptBundle(**definitions, source=disk.source + "; run-local composer overrides")
    candidate.configurationSources = metadata
    candidate.diskBundle = disk
    candidate.composerOverrides = patch
    return candidate


def describePromptComposer(ctx, payload):
    """Inspect accepted disk and active unsaved layers; does not reread files."""
    active = _promptBundle()
    disk = _diskPromptBundle(active)
    return {
        "identity": _promptIdentity(active), "activeConfiguration": _describePromptBundle(active),
        "diskConfiguration": {"configurationSha256": disk.digest, **copy.deepcopy(disk.configurationSources)},
        "diskDefinitions": copy.deepcopy(_promptDefinitions(disk)),
        "appliedOverrides": copy.deepcopy(active.composerOverrides),
        "savedOverrides": copy.deepcopy(disk.savedOverrides),
        "editorFile": _editorDiskStatus(ctx, disk),
        "facts": sorted(_PROMPT_FACTS), "dataSources": sorted(_PROMPT_SOURCES - {"rules"}),
        "openWork": _previewWorkList(ctx.memory),
    }


def parsePromptDefinition(ctx, payload):
    """Parse a single advanced JSON5 definition; editing/activation remain separate."""
    payload = _requirePayload(payload, "text")
    if set(payload) != {"text"} or type(payload["text"]) is not str:
        raise ValueError("Only a JSON5 definition text may be passed.")
    text = payload["text"]
    if len(text) > _MAX_PROMPT_CHARS:
        raise ValueError("JSON5 definition exceeds prompt configuration limits.")
    try:
        value = json5.loads(text, allow_duplicate_keys=False, consume_trailing=True)
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError) as error:
        raise ValueError(f"Invalid JSON5 definition: {error}") from error
    return {"value": value}


def _requirePromptIdentity(active, expected):
    identity = _promptIdentity(active)
    if (not isinstance(expected, dict) or set(expected) != set(identity)
            or any(type(expected[key]) is not type(value) or expected[key] != value for key, value in identity.items())):
        raise ValueError("Active prompt configuration changed. Rebase or discard the draft and load active.")


def _composerRequest(ctx, payload, *, preview=False):
    payload = _requirePayload(payload, "expected", "overrides")
    if set(payload) - ({"expected", "overrides", "workId"} if preview else {"expected", "overrides"}):
        raise ValueError("Unexpected composer request fields.")
    active = _promptBundle()
    _requirePromptIdentity(active, payload["expected"])
    return active, payload


def describePromptConfiguration(ctx, payload):
    """Read the actual active run-local configuration, not files under edit."""
    return _describePromptBundle(_promptBundle())


def _promptMarker(link, bundle):
    # A revision identifies effective content, not a transaction attempt.
    # Provenance-only changes may share it; a stale marker must not approve
    # a subsequently aborted attempt to publish another candidate.
    return {"applicationRunId": link.applicationRunId, "revision": bundle.revision,
            "configurationSha256": bundle.digest, "token": link.reserveToken()}


def _establishPromptRevision(ctx, link):
    """Initialize from restored committed evidence, before the executor runs."""
    bundle = link.promptBundle
    previous = _load(ctx.memory, _PROMPT_COMMITTED)
    if previous is None:
        bundle.revision = 1
    else:
        bundle.revision = previous["revision"] + (previous["configurationSha256"] != bundle.digest)
    bundle.applicationRunId = link.applicationRunId
    marker = _promptMarker(link, bundle)
    bundle.activationToken = marker["token"]
    transaction = ctx.memory.openTransaction()
    transaction.set(_PROMPT_COMMITTED, marker)
    transaction.commit()


def _stagePromptCandidate(ctx, candidate, *, alreadyValidated=False):
    """Validate and stage only changes; HostLink resolves the outer Job commit."""
    link = _LINKS[ctx.identity.codeEntryInstanceId]
    old = link.promptBundle
    if not alreadyValidated:
        _validatePromptCandidate(candidate)
    if candidate.digest == old.digest and candidate.configurationSources == old.configurationSources:
        return _describePromptBundle(old)
    # candidate can be a previously accepted disk snapshot (reset); do not
    # change its identity in place while it is still reachable from old.
    candidate = copy.copy(candidate)
    candidate.revision = old.revision + (candidate.digest != old.digest)
    candidate.applicationRunId = link.applicationRunId
    marker = _promptMarker(link, candidate)
    candidate.activationToken = marker["token"]
    transaction = ctx.memory.openTransaction()
    transaction.set(_PROMPT_COMMITTED, marker)
    transaction.commit()
    link.pendingPrompt = (marker, candidate)
    return _describePromptBundle(candidate)


def reloadPromptConfiguration(ctx, payload):
    """Stage a validated replacement in the executor lane; activate on Job commit."""
    if ctx.inspection:
        raise RuntimeError("Prompt reload requires a developer Job.")
    payload = {} if payload is None else _requirePayload(payload)
    if set(payload) - {"editorEnabled", "discardComposer", "expected"}:
        raise ValueError("Unexpected prompt reload fields.")
    old = _promptBundle()
    editorEnabled = payload.get("editorEnabled", old.configurationSources["editorEnabled"])
    discard = payload.get("discardComposer", False)
    if type(editorEnabled) is not bool or type(discard) is not bool:
        raise ValueError("editorEnabled and discardComposer must be bools.")
    if discard:
        _requirePromptIdentity(old, payload.get("expected"))
    elif "expected" in payload:
        raise ValueError("expected is only used when explicitly discarding applied composer edits.")
    disk = _loadPromptBundle(ctx, editorEnabled=editorEnabled)
    candidate = _composePromptBundle(disk, {} if discard else old.composerOverrides)
    return _stagePromptCandidate(ctx, candidate)


def _observePromptWatch(io, paths):
    """Bounded, exact-byte observation shared by host watcher and reload Job."""
    observations = {}
    for path in paths:
        try:
            observed = io.observeFile(path, contentHash=True)
            if not isinstance(observed, dict):
                observed = observed.snapshot()
            observations[path] = {key: observed.get(key) for key in ("path", "state", "contentSha256")}
        except Exception as error:
            observations[path] = {"state": "error", "error": str(error)}
    return observations


def watchReloadPromptConfiguration(ctx, payload):
    """A debounced host observation is only a request, never activation authority."""
    if ctx.inspection:
        raise RuntimeError("Prompt watch reload requires a developer Job.")
    payload = _requirePayload(payload, "generation", "expected", "observations")
    if set(payload) != {"generation", "expected", "observations"}:
        raise ValueError("Unexpected watch reload fields.")
    link = _LINKS[ctx.identity.codeEntryInstanceId]
    old = _promptBundle()
    paths = old.configurationSources["watchPaths"]
    with link.watchLock:
        if not link.watchEnabled or link.watchGeneration != payload["generation"] or link.watchSaveBlocked:
            return {"status": "superseded"}
    if _promptIdentity(old) != payload["expected"]:
        return {"status": "superseded"}
    snapshot = payload["observations"]
    if not isinstance(snapshot, dict) or set(snapshot) != set(paths):
        raise ValueError("Prompt watch observation does not match configured paths.")
    if _observePromptWatch(ctx.io, paths) != snapshot:
        return {"status": "changed-again"}
    disk = _loadPromptBundle(ctx, editorEnabled=old.configurationSources["editorEnabled"])
    # Ensure the parsed file bytes correspond to the same observation, even
    # if a file was replaced and restored during the candidate read.
    metadata = disk.configurationSources
    for path, selection in disk.watchSelections.items():
        if any(snapshot.get(path, {}).get(key) != value for key, value in selection.items()):
            return {"status": "changed-again"}
    for role, path in metadata["files"].items():
        evidence = snapshot.get(path, {})
        if (evidence.get("state") != "file" or evidence.get("path") != metadata["resolvedFiles"][role]
                or evidence.get("contentSha256") != metadata["fileTextSha256"][role]):
            return {"status": "changed-again"}
    candidate = _composePromptBundle(disk, old.composerOverrides)
    _validatePromptCandidate(candidate)
    if _observePromptWatch(ctx.io, paths) != snapshot:
        return {"status": "changed-again"}
    with link.watchLock:
        if not link.watchEnabled or link.watchGeneration != payload["generation"] or link.watchSaveBlocked:
            return {"status": "superseded"}
        # Once staging begins, the existing Job commit governs activation;
        # disabling afterwards does not revoke a running accepted Job.
        active = _stagePromptCandidate(ctx, candidate, alreadyValidated=True)
    return {"status": "accepted", "changed": active["activationToken"] != old.activationToken,
            "activeConfiguration": active}


def _editorPath(ctx):
    return ctx.packRoot / "prompt-editor.local.json5"


def _editorDiskStatus(ctx, disk):
    """Observe the fixed editor file without reading/activating its definitions."""
    path = _editorPath(ctx)
    accepted = disk.configurationSources["fileTextSha256"].get("editor")
    try:
        observation = ctx.io.observeFile(path, contentHash=True)
    except Exception as error:
        return {"path": str(path), "state": "unavailable", "error": str(error),
                "acceptedSha256": accepted, "observedSha256": None, "matchesAccepted": False}
    digest = observation.get("contentSha256")
    state = observation["state"]
    safePath = Path(observation["path"]) == path
    return {"path": str(path), "state": state, "acceptedSha256": accepted,
            "observedSha256": digest, "matchesAccepted": safePath and
            ((state == "missing" and accepted is None) or (state == "file" and digest == accepted)),
            "safePath": safePath}


def _requireEditorWritable(ctx, disk):
    if not disk.configurationSources["editorEnabled"]:
        raise ValueError("Saved editor layer is disabled. Enable it and reload before saving.")
    path = _editorPath(ctx)
    status = _editorDiskStatus(ctx, disk)
    if not status.get("safePath") or status["state"] not in ("file", "missing"):
        raise ValueError("Fixed editor file is not a regular unaliased file. Refusing to write.")
    if any(Path(source) == path for role, source in disk.configurationSources["resolvedFiles"].items()
           if role != "editor"):
        raise ValueError("Fixed editor file also supplies a base or hand-authored override. Refusing to write.")
    if not status["matchesAccepted"]:
        raise ValueError("Prompt editor file changed since the accepted disk snapshot. Reload before saving.")
    return path


def _sameDisk(a, b):
    return a.digest == b.digest and a.configurationSources == b.configurationSources


def _sameLowerFiles(a, b):
    # Compare file identities, not effective roles: an editor reset naturally
    # changes which role supplies a definition.
    return all({k: v for k, v in a.configurationSources[field].items() if k != "editor"}
               == {k: v for k, v in b.configurationSources[field].items() if k != "editor"}
               for field in ("files", "resolvedFiles", "fileTextSha256"))


def savePromptComposer(ctx, payload):
    """Stage only fixed editor file I/O, never a Value System marker or activation.

    The platform commits the Job's Value System before staged persistent I/O.
    Combining that commit with the prompt marker would falsely publish a saved
    candidate on an I/O failure. Reconciliation is a separate Job.
    """
    if ctx.inspection:
        raise RuntimeError("Prompt Composer Save requires a developer Job.")
    payload = _requirePayload(payload, "expected", "mode")
    mode = payload["mode"]
    if mode not in ("save", "resetDefinition", "resetAll"):
        raise ValueError("Unknown prompt editor save mode.")
    required = {"expected", "mode", "group", "name"} if mode == "resetDefinition" else {"expected", "mode"}
    if set(payload) != required:
        raise ValueError("Unexpected prompt editor save fields.")
    active = _promptBundle()
    _requirePromptIdentity(active, payload["expected"])
    disk = _diskPromptBundle(active)
    path = _requireEditorWritable(ctx, disk)
    observed = _loadPromptBundle(ctx, editorEnabled=True)
    if not _sameDisk(observed, disk):
        raise ValueError("Prompt files changed since the accepted disk snapshot. Reload before saving.")
    saved = copy.deepcopy(observed.savedOverrides)
    if mode == "save":
        persisted = copy.deepcopy(active.composerOverrides)
        if not any(persisted.values()):
            raise ValueError("No applied composer edits to save.")
        for group, values in persisted.items():
            saved[group].update(values)
    elif mode == "resetAll":
        if not any(saved.values()):
            raise ValueError("No saved editor definitions to clear.")
        saved = {key: {} for key in saved}
    else:
        group, name = payload["group"], payload["name"]
        if type(group) is not str or group not in saved or type(name) is not str or name not in saved[group]:
            raise ValueError("Select an existing saved editor definition to reset.")
        del saved[group][name]
    text = json.dumps({"format": PROMPT_FORMAT, **saved}, ensure_ascii=False, indent=2, sort_keys=True,
                      allow_nan=False) + "\n"
    if len(text) > _MAX_PROMPT_CHARS:
        raise ValueError("Saved editor overlay exceeds prompt configuration limits.")
    hypothetical = _loadPromptBundle(ctx, editorEnabled=True, editorReplacement=text)
    if not _sameLowerFiles(hypothetical, disk):
        raise ValueError("Lower prompt files changed during Save. Reload before saving.")
    _validatePromptCandidate(hypothetical)  # restart also needs a valid disk-only snapshot
    remaining = {} if mode == "save" else active.composerOverrides
    _validatePromptCandidate(_composePromptBundle(hypothetical, remaining))
    # Last observation prior to staging. Managed I/O has no compare-and-swap
    # at publication, so external concurrent edits remain an inherent race.
    if not _sameDisk(_loadPromptBundle(ctx, editorEnabled=True), disk):
        raise ValueError("Prompt files changed during Save. Reload before saving.")
    _requireEditorWritable(ctx, disk)
    link = _LINKS[ctx.identity.codeEntryInstanceId]
    with link.watchLock:
        link.watchSaveBlocked = True
    ctx.io.writeTextAtomic(path, text)
    # ManagedIoTransaction writes UTF-8 text with native newline translation.
    return {"editorSha256": _sha256(text.replace("\n", os.linesep)), "mode": mode}


def reconcilePromptComposerSave(ctx, payload):
    """Activate the exact successfully saved file after separately verifying it."""
    if ctx.inspection:
        raise RuntimeError("Prompt Composer reconciliation requires a developer Job.")
    payload = _requirePayload(payload, "expected", "editorSha256", "mode")
    if set(payload) != {"expected", "editorSha256", "mode"} or payload["mode"] not in ("save", "resetDefinition", "resetAll"):
        raise ValueError("Unexpected prompt editor reconciliation fields.")
    active = _promptBundle()
    _requirePromptIdentity(active, payload["expected"])
    disk = _diskPromptBundle(active)
    if not disk.configurationSources["editorEnabled"]:
        raise ValueError("Saved editor layer is disabled. Reload explicitly.")
    observed = _loadPromptBundle(ctx, editorEnabled=True)
    if (not _sameLowerFiles(observed, disk) or
            observed.configurationSources["fileTextSha256"].get("editor") != payload["editorSha256"]):
        raise ValueError("Prompt files changed after Save. Reload explicitly; saved file may differ.")
    _requireEditorWritable(ctx, observed)
    remaining = copy.deepcopy(active.composerOverrides)
    if payload["mode"] == "save":
        if any(observed.savedOverrides[group].get(name) != value
               for group, values in remaining.items() for name, value in values.items()):
            raise ValueError("Saved editor definitions no longer match the applied edits. Reload explicitly.")
        remaining = {}
    return _stagePromptCandidate(ctx, _composePromptBundle(observed, remaining))


def applyPromptComposer(ctx, payload):
    """Apply a browser draft without writing any files; stale active/file identities refuse."""
    if ctx.inspection:
        raise RuntimeError("Prompt Composer Apply requires a developer Job.")
    active, payload = _composerRequest(ctx, payload)
    disk = _diskPromptBundle(active)
    observed = _loadPromptBundle(ctx, editorEnabled=disk.configurationSources["editorEnabled"])
    if not _sameDisk(observed, disk):
        raise ValueError("Prompt files changed since the accepted disk snapshot. Reload disk before Apply.")
    candidate = _composePromptBundle(observed, payload["overrides"])
    return _stagePromptCandidate(ctx, candidate)


@functools.lru_cache(maxsize=1)
def _standalonePromptBundle():
    """Default wording for pure helper calls outside a running Application."""
    return _loadPromptBundle()


def _promptBundle():
    draft = _PROMPT_RENDER_OVERRIDE.get()
    if draft is not None:
        return draft
    ctx = _INVOCATION.get()
    link = None if ctx is None else _LINKS.get(ctx.identity.codeEntryInstanceId)
    return link.promptBundle if link is not None else _standalonePromptBundle()


def _phrase(identifier: str, **values) -> str:
    bundle = _promptBundle()
    return bundle.phrases[identifier].format_map(values)


def _source(rows=(), ids=()):
    return {"rows": [{"text": row} if isinstance(row, str) else row for row in rows], "ids": list(ids)}


def _latestExperiences(view, work: dict, limit: int, *, materialIds=(), stepsInPrompt=None) -> dict:
    """One stable experience snapshot, with references instead of duplicate text."""
    cutoff = _load(view, _SEQUENCES["experience"][0], 0)
    previous = _lastInference(view, work)
    prior = None if previous is None else previous.get("inputs", {}).get("experienceSnapshot", {}).get("cutoff")
    selected = [_load(view, _itemAddress("experience", n)[1])
                for n in range(max(1, cutoff - limit + 1), cutoff + 1)]
    changed = max(0, cutoff - prior) if prior is not None else 0
    rows = [_phrase("thinking.latest.snapshot", p0=cutoff)]
    rows.append(_phrase("thinking.latest.first") if prior is None else
                _phrase("thinking.latest.changed", p0=changed) if changed else _phrase("thinking.latest.none"))
    if not limit:
        rows.append(_phrase("thinking.latest.disabled"))
    elif cutoff > limit:
        rows.append(_phrase("thinking.latest.limited", p0=len(selected), p1=cutoff))
    visibleSteps = work["steps"][-stepsInPrompt:] if stepsInPrompt else work["steps"]
    stepInferences = {step.get("inferenceId") for step in visibleSteps}
    for item in _guardedMaterial(view, selected):
        row = {"text": describeMaterial(item)}
        at = item.get("at", item.get("receivedAt"))
        if item["id"] in work["inputExperienceIds"]:
            row.update(reference=_phrase("thinking.latest.current", p0=item["id"], p1=at), referenceSource="situation")
        elif item["id"] in materialIds:
            row.update(reference=_phrase("thinking.latest.material", p0=item["id"], p1=at), referenceSource="material")
        elif item.get("inferenceId") in stepInferences:
            row.update(reference=_phrase("thinking.latest.previous", p0=item["id"], p1=at), referenceSource="previousSteps")
        rows.append(row)
    ids = [item["id"] for item in selected]
    return {"source": _source(rows, ids), "evidence": {"cutoff": cutoff, "previousCutoff": prior,
            "latestId": _itemAddress("experience", cutoff)[0] if cutoff else None, "selectedIds": ids,
            "newIds": [identifier for identifier in ids if prior is not None and int(identifier[1:]) > prior],
            "newCount": changed, "limit": limit, "limited": cutoff > limit}}


def _activeContext(
    *,
    personality,
    now,
    work,
    byId,
    related,
    recent,
    relevant,
    storedCount,
    importantState,
    relevantState,
    allowContinue,
    timeLines,
    notices,
    movesPerStep,
    stepsInPrompt,
    canStartActivity,
    rules,
    ruleScope,
    retrievalEnabled=True,
    latestExperiences=None,
    appliesPerStep=1,
):
    game = related.get("game")
    rulePlay = related.get("rulePlay")
    isActivity = work["kind"] == "minesweeper"
    gameAvailable = (game is not None and _gamePlay(game) == "free"
                     and work["kind"] in ("minesweeper", "process-user-input"))
    eligible = {"say", "remember", "intend", "rule"}
    if work["kind"] == "choice":
        eligible.add("choose")
    if gameAvailable:
        eligible.update(("reveal", "flag", "unflag"))
    if isActivity:
        eligible.add("stop")
    elif work["kind"] != "choice":
        eligible.add("rest")
    if canStartActivity:
        eligible.add("activity")
    if rules:
        eligible.update(("disregard", "revise", "reorder", "retire"))
    if allowContinue and not isActivity:
        eligible.update(("recall", "continue"))
    if work["kind"] == "initiate-conversation":
        eligible.intersection_update({"say", "remember", "recall", "continue", "rest"})
    if rulePlay is not None:
        # Rule-based play: play steps only apply rules; rules change only in rule work.
        eligible.difference_update(("rule", "disregard", "revise", "reorder", "retire", "reveal", "flag", "unflag"))
        if rulePlay["phase"] == "play":
            eligible.update(("apply", "norule") if rules else ("norule",))
        else:
            eligible.add("rule")
            if rules:
                eligible.update(("revise", "retire"))
        if rulePlay.get("newGameAfterReview"):
            eligible.discard("activity")  # the next game starts by itself
    sources = {name: _source() for name in _PROMPT_SOURCES}
    sources["thinkingProtocol"] = _source([_phrase("thinking.protocol")])
    sources["latestExperiences"] = (latestExperiences or {"source": _source([_phrase("thinking.latest.unsupplied")])})["source"]
    personalityLines = [_phrase("personality.heading"), personality["summary"]]
    if personality.get("stableCharacteristics"):
        personalityLines += [
            _phrase("personality.characteristics"),
            *[_phrase("list.item", p0=item) for item in personality["stableCharacteristics"]],
        ]
    if personality.get("communicationStyle"):
        personalityLines.append(_phrase("personality.style", p0=personality["communicationStyle"]))
    sources["personality"] = _source(personalityLines)
    sources["lifecycle"] = _source(
        _noticeLines(list(notices), now),
        [number for number, notice in enumerate(notices) if notice["kind"] in ("activation", "restart")],
    )
    if game is not None and not isActivity:
        activity = [_phrase("activity.summary", p0=_gameSummary(game))]
        if gameAvailable:
            activity += [_phrase("activity.board"), *renderBoard(game)]
        sources["activity"] = _source(activity, [game["id"]])
    for name, items in (("importantState", importantState), ("relevantState", relevantState)):
        sources[name] = _source([item["text"] for item in items], [item["id"] for item in items])
    for name, items in (("recent", recent), ("memories", relevant)):
        sources[name] = _source([describeMaterial(item) for item in items], [item["id"] for item in items])
    sources["rules"] = _source(
        [
            _playRuleRow(rule, number, rulePlay["phase"] != "play") if rulePlay is not None else
            {
                "number": number,
                "text": rule["text"],
                "protection": "" if rule["editable"] else _phrase("rules.protected"),
            }
            for number, rule in enumerate(rules, 1)
        ],
        [rule["id"] for rule in rules],
    )
    sources["situation"] = _source(
        _situationLines(work, byId, related),
        work["candidateIds"] if work["kind"] == "choice" else work["inputExperienceIds"],
    )
    visibleSteps = work["steps"][-stepsInPrompt:] if isActivity and stepsInPrompt else work["steps"]
    recalledIds = list(
        dict.fromkeys(
            hit["id"]
            for step in visibleSteps
            for recall in step.get("recalls", [])
            for hit in recall.get("results", [])
        )
    )
    sources["previousSteps"] = _source(
        _stepLines(work["steps"], byId, stepsInPrompt if isActivity else None), recalledIds
    )
    sources["timePressure"] = _source(timeLines)
    return {
        "scalars": {
            "name": personality["name"],
            "summary": personality["summary"],
            "now": now,
            "movesPerStep": movesPerStep,
            "appliesPerStep": appliesPerStep,
            "ruleScope": ruleScope,
            "maxCandidates": 0,
            "style": personality.get("communicationStyle", ""),
        },
        "facts": {
            "hasPersonalMemories": storedCount != 0,
            "retrievalEnabled": retrievalEnabled,
            "isActivity": isActivity,
            "isChoice": work["kind"] == "choice",
            "canRecall": allowContinue,
            "hasSteps": bool(work["steps"]),
            "hasRules": bool(rules),
            "hasStyle": bool(personality.get("communicationStyle")),
            "canStartActivity": canStartActivity,
            "minesweeperRules": rulePlay is not None,
            "playsByRules": rulePlay is not None and rulePlay["phase"] == "play",
            "writesPatternRules": rulePlay is not None and rulePlay["phase"] != "play",
        },
        "eligible": sorted(eligible),
        "sources": sources,
    }


def buildPrompt(
    *,
    personality: dict,
    now: str,
    work: dict,
    byId: dict,
    related: dict,
    recent=(),
    relevant=(),
    storedCount: int = 0,
    importantState=(),
    relevantState=(),
    allowContinue: bool = True,
    timeLines=(),
    notices=(),
    movesPerStep: int = 3,
    stepsInPrompt: int | None = None,
    canStartActivity: bool = False,
    rules=(),
    ruleScope: str = "general",
    retrievalEnabled=True,
    latestExperiences=None,
    appliesPerStep: int = 1,
    trace=False,
):
    """Build text and evidence using the current run's ordered active template."""
    arguments = dict(locals())
    arguments.pop("trace")
    context = _activeContext(**arguments)
    return _promptBundle().render("active", context, trace=trace)


def buildPassivePrompt(
    *,
    personality: dict,
    now: str,
    kind: str,
    items: list[dict],
    associated: list[dict],
    openPurposes: list[str],
    settings: dict,
    latestExperiences=None,
    trace=False,
):
    """Render the selected passive root without granting active processing actions."""
    sources = {name: _source() for name in _PROMPT_SOURCES}
    sources["thinkingProtocol"] = _source([_phrase("thinking.protocol")])
    sources["latestExperiences"] = (latestExperiences or {"source": _source([_phrase("thinking.latest.unsupplied")])})["source"]
    sources["personality"] = _source([_phrase("personality.heading"), personality["summary"]])
    for name, material in (("material", items), ("associated", associated)):
        sources[name] = _source([describeMaterial(item) for item in material], [item["id"] for item in material])
    sources["openPurposes"] = _source(openPurposes)
    facts = dict.fromkeys(_PROMPT_FACTS, False)
    return _promptBundle().render(
        kind,
        {
            "scalars": {
                "name": personality["name"],
                "summary": personality["summary"],
                "now": now,
                "movesPerStep": 0,
                "appliesPerStep": 0,
                "ruleScope": "general",
                "maxCandidates": settings["passive"]["maxCandidates"],
                "style": personality.get("communicationStyle", ""),
            },
            "facts": facts,
            "eligible": _PASSIVE_ALLOWED[kind],
            "sources": sources,
        },
        trace=trace,
    )


class ThinkingFormatError(ValueError):
    """The explicit-thought frame is invalid; no part of the output may act."""


def interpretResult(rawText: str, *, contract: str = RESULT_CONTRACT) -> dict:
    """Validate the leading explicit thought before interpreting any commands."""
    if contract == LEGACY_RESULT_CONTRACT:
        return _interpretActions(rawText, contract)
    if contract != RESULT_CONTRACT:
        raise ValueError(f"Unsupported AI Buddy result contract: {contract!r}.")
    framed = rawText.lstrip()
    if not framed.startswith("<thinking>"):
        raise ThinkingFormatError("Response must start with <thinking> before any command or other text.")
    closing = framed.rfind("</thinking>", len("<thinking>"))
    if closing < 0:
        raise ThinkingFormatError("The leading <thinking> block is not closed.")
    thought = framed[len("<thinking>"):closing].strip()
    suffix = framed[closing + len("</thinking>"):]
    if not thought:
        raise ThinkingFormatError("The leading thinking block must not be empty.")
    result = _interpretActions("", contract)
    remaining = suffix.strip()
    nativeArtifacts = False
    actionParts = []
    while remaining:
        native = _THINK.match(remaining)
        if native is not None:
            if not native.group().lower().endswith("</think>"):
                raise ThinkingFormatError("Unclosed native reasoning artifact after the thinking block.")
            nativeArtifacts = True
            remaining = remaining[native.end():].lstrip()
            continue
        opening = re.match(r"<([a-z]+)(\s*/)?\s*>", remaining, re.IGNORECASE)
        if opening is None:
            raise ThinkingFormatError("Only closed action commands may follow the thinking block.")
        tag = opening[1].lower()
        if tag not in (*_ACTION_TAGS, "reveal", "flag", "unflag"):
            raise ThinkingFormatError(f"Unknown action tag after thinking: {tag}.")
        if opening[2]:
            value, end = "", opening.end()
        else:
            closingTag = re.search(rf"</{tag}>", remaining[opening.end():], re.IGNORECASE)
            if closingTag is None:
                raise ThinkingFormatError(f"Unclosed action command after thinking: {tag}.")
            value = remaining[opening.end():opening.end() + closingTag.start()].strip()
            end = opening.end() + closingTag.end()
        # A command's content is data: never search it for another executable tag.
        if tag in ("reveal", "flag", "unflag"):
            result["gameMoves"].append({"op": tag, "cell": value})
        elif value or tag in _EMPTY_ACTIONS:
            result[{"say": "communications", "recall": "recalls"}.get(tag, tag)].append(value)
        actionParts.append(remaining[:end])
        remaining = remaining[end:].lstrip()
    result["unparsedOutput"] = ""
    result["nativeReasoningArtifacts"] = nativeArtifacts
    result["thinking"] = thought
    result["actionText"] = "\n".join(actionParts)
    return result


def _interpretActions(rawText: str, contract: str) -> dict:
    """Interprets raw inference text under the provisional action-tag contract.

    Only closed action tags outside <think> reasoning are actions. Everything
    else is retained as thinking. Unclosed tags are never acted on; they are
    reported as warnings. <continue>, <stop> and <rest> may be empty. Game
    moves keep their textual order across <reveal>, <flag> and <unflag>.
    """
    remainder = _THINK.sub("", rawText)
    actions = {}
    warnings = []
    gameMoves = [
        {"op": match.group(1).lower(), "cell": match.group(2).strip()} for match in _GAME_OPS.finditer(remainder)
    ]
    remainder = _GAME_OPS.sub("", remainder)
    for tag in ("reveal", "flag", "unflag"):
        if re.search(rf"<{tag}>", remainder, re.IGNORECASE):
            warnings.append(f"unclosed-{tag}-ignored")
    for tag in _ACTION_TAGS:
        pattern = re.compile(rf"<{tag}>(.*?)</{tag}>|<{tag}\s*/>", re.DOTALL | re.IGNORECASE)
        found = [(match.group(1) or "").strip() for match in pattern.finditer(remainder)]
        actions[tag] = found if tag in _EMPTY_ACTIONS else [text for text in found if text]
        remainder = pattern.sub("", remainder)
        if re.search(rf"<{tag}>", remainder, re.IGNORECASE):
            warnings.append(f"unclosed-{tag}-ignored")
    return {
        "contract": contract,
        "communications": actions["say"],
        "recalls": actions["recall"],
        "remember": actions["remember"],
        "continue": actions["continue"],
        "intend": actions["intend"],
        "choose": actions["choose"],
        "stop": actions["stop"],
        "rest": actions["rest"],
        "activity": actions["activity"],
        "rule": actions["rule"],
        "revise": actions["revise"],
        "reorder": actions["reorder"],
        "retire": actions["retire"],
        "disregard": actions["disregard"],
        "react": actions["react"],
        "candidate": actions["candidate"],
        "apply": actions["apply"],
        "norule": actions["norule"],
        "gameMoves": gameMoves,
        "thinking": remainder.strip(),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Passive processing (may run while inactive; never expresses or activates)
# ---------------------------------------------------------------------------


def _itemNumber(item: dict) -> int:
    return int(item["id"][1:])


_REVIEW_KINDS = ("experience", "memory")


def _reviewKind(key):
    return "experience" if key.startswith("e") else "memory"


def _ownReflection(item):
    origin = item.get("origin", {})
    return (item["kind"] == "processed" and origin.get("by") == "passive-processing"
            and origin.get("activity") == "memory-processing" and bool(origin.get("inferenceId")))


def _reviewState(view):
    return _load(view, _PASSIVE_COVERAGE) or {
        "version": 1, "through": dict.fromkeys(_REVIEW_KINDS, 0), "unknownIds": [], "nextKind": "experience",
    }


def _confirmedCursor(state):
    cursor = dict(state["through"])
    for key in state["unknownIds"]:
        kind = _reviewKind(key)
        cursor[kind] = min(cursor[kind], int(key[1:]) - 1)
    return cursor


def _reviewBatch(material, state, limit, backfill):
    """Alternate FIFO streams, lending unused capacity to the other stream."""
    queues = {kind: [] for kind in _REVIEW_KINDS}
    gaps = set(state["unknownIds"]) if backfill else set()
    for item in material:
        kind = _reviewKind(item["id"])
        pending = item["id"] in gaps if backfill else _itemNumber(item) > state["through"][kind]
        if pending and not _ownReflection(item) and len(queues[kind]) < limit:
            queues[kind].append(item)
    streams = {kind: iter(queue) for kind, queue in queues.items()}
    turn = state["nextKind"]
    items = []
    while len(items) < limit:
        other = "memory" if turn == "experience" else "experience"
        item = next(streams[turn], None)
        if item is None:
            item = next(streams[other], None)
            if item is None:
                break
        else:
            turn = other
        items.append(item)
    return items, turn


def _reviewEvidence(view, inference):
    """Only credit identifiable primary rows in an intact submission. No claim about model attention."""
    inputs = inference.get("inputs") or {}
    selected = inputs.get("materialIds", [])
    submitted = inference.get("submittedPrompt")
    shown = (inference.get("rendering") or {}).get("shown", {})
    intact = bool(submitted and submitted == inference.get("builtPrompt"))
    if intact and "submittedPromptSha256" in inference:
        intact = inference["submittedPromptSha256"] == _sha256(submitted)

    def verified(key, source):
        if not intact or key not in shown.get(source, []):
            return False
        item = _load(view, _addressOf(key))
        return bool(item and item.get("text") and item["text"] in submitted)

    reviewed = [key for key in selected if verified(key, "material")]
    return {
        "purpose": inference["purpose"], "backfill": inputs.get("backfill", False),
        "reviewedIds": reviewed, "unknownIds": [key for key in selected if key not in reviewed],
        "associatedIds": [key for key in inputs.get("associatedIds", []) if verified(key, "associated")],
        "submissionMatchesBuild": intact,
    }


def _storeReview(transaction, state):
    cursor = _confirmedCursor(state)
    transaction.set(_PASSIVE_COVERAGE, state)
    transaction.set(_PASSIVE_CURSOR, cursor)
    return cursor


def _restoreReview(transaction):
    """One-time repair of old high-water marks. Never schedule work on restore."""
    legacy = _load(transaction, _PASSIVE_CURSOR)
    if legacy is None or _load(transaction, _PASSIVE_COVERAGE) is not None:
        return
    reviewed = set()
    for n in range(1, _load(transaction, _SEQUENCES["inference"][0], 0) + 1):
        record = _load(transaction, _itemAddress("inference", n)[1])
        if record and record.get("purpose") == "memory-processing" and record.get("state") == "completed":
            reviewed.update(_reviewEvidence(transaction, record)["reviewedIds"])
    state = _reviewState(transaction)
    state["legacyCursor"] = legacy
    for kind in _REVIEW_KINDS:
        end = min(legacy[kind], _load(transaction, _SEQUENCES[kind][0], 0))
        state["through"][kind] = end
        for n in range(1, end + 1):
            key, address = _itemAddress(kind, n)
            if key not in reviewed and not (kind == "memory" and _ownReflection(_load(transaction, address))):
                state["unknownIds"].append(key)
    _storeReview(transaction, state)


def _commitReview(transaction, inference, evidence, processedIds):
    """Advance selection separately from confirmed coverage. Only step past contiguous own outputs."""
    inputs = inference["inputs"]
    state = _reviewState(transaction)
    gaps = set(state["unknownIds"])
    gaps.update(evidence["unknownIds"])
    gaps.difference_update(evidence["reviewedIds"])
    through = dict(state["through"])
    if not evidence["backfill"]:
        for key in inputs.get("materialIds", []):
            kind = _reviewKind(key)
            number = int(key[1:])
            # Even a sparse frozen batch from an older build cannot confer credit on skipped rows.
            for n in range(through[kind] + 1, number):
                skipped, address = _itemAddress(kind, n)
                if kind != "memory" or not _ownReflection(_load(transaction, address)):
                    gaps.add(skipped)
            through[kind] = max(through[kind], number)
        state = {**state, "nextKind": inputs.get("nextKind", state["nextKind"])}
    last = _load(transaction, _SEQUENCES["memory"][0], 0)
    while through["memory"] < last:
        item = _load(transaction, _itemAddress("memory", through["memory"] + 1)[1])
        if not _ownReflection(item):
            break
        through["memory"] += 1
    state = {**state, "through": through, "unknownIds": sorted(gaps, key=lambda key: (key[0], int(key[1:])))}
    evidence["selfExemptIds"] = list(processedIds)
    evidence["cursorAfter"] = _storeReview(transaction, state)


def describePassiveCoverage(ctx, payload):
    """Read-only preview from committed material. An in-flight batch may already own these rows."""
    state = _reviewState(ctx.memory)
    material = _memoryMaterial(ctx.memory)
    limit = _settings(ctx)["passive"]["batchSize"]

    def preview(backfill):
        items, _ = _reviewBatch(material, state, limit, backfill)
        return [item["id"] for item in items]

    return {
        "purpose": "memory-processing", "confirmed": _confirmedCursor(state), "through": state["through"],
        "legacyCursor": state.get("legacyCursor"), "nextKind": state["nextKind"],
        "unknownCount": len(state["unknownIds"]), "nextIds": preview(False), "backfillIds": preview(True),
        "backfillPolicy": "One review only. No actions, memories or reactions.",
    }


def _renderPassiveStep(view, work: dict, settings: dict, now: str, *, trace=False):
    """Gather and render a passive step from the supplied state, without mutation."""
    material = _memoryMaterial(view)
    batchSize = settings["passive"]["batchSize"]
    inputs = {"passive": True, "currentTime": now}
    associated = []
    openPurposes = []
    if work["kind"] == "memory-processing":
        state = _reviewState(view)
        backfill = work.get("backfill", False)
        items, turn = _reviewBatch(material, state, batchSize, backfill)
        if not items:
            return None
        associatedHits, inputs["selectionReceipt"] = _prepareSelection(
            material, " ".join(item["text"] for item in items), settings["memory"]["automaticLimit"],
            {"materialIds": [item["id"] for item in items]}, work["id"], "associated")
        byId = {item["id"]: item for item in material}
        associated = [byId[hit["id"]] for hit in associatedHits]
        inputs.update(cursorFrom=_confirmedCursor(state), throughFrom=state["through"], nextKind=turn,
                      backfill=backfill, associatedIds=[item["id"] for item in associated])
    else:
        items = sorted(material, key=lambda row: (_orderKey(row)[0], row["id"][0], _itemNumber(row)))[-batchSize:]
        openPurposes = [
            item["purpose"]
            for item in _openWork(view)
            if item["purpose"] and not ACTIVITIES[item["kind"]]["passive"]
        ]
    inputs["materialIds"] = [item["id"] for item in items]
    latest = _latestExperiences(view, work, settings["memory"]["recentLimit"], materialIds=inputs["materialIds"])
    inputs["experienceSnapshot"] = latest["evidence"]
    prompt, rendering = buildPassivePrompt(
        personality=_load(view, _PERSONALITY),
        now=now,
        kind=work["kind"],
        items=items,
        associated=associated,
        openPurposes=openPurposes,
        settings=settings,
        latestExperiences=latest,
        trace=trace,
    )
    return _finishMemoryPrompt(view, work, material, prompt, rendering, inputs)


def _preparePassive(transaction, work: dict, settings: dict, now: str, schedulingRecord: dict, lifecycle: dict):
    """Prepares a passive step. Lifecycle notices are left for the next active prompt."""
    rendered = _renderPassiveStep(transaction, work, settings, now)
    if rendered is None:
        _closeWork(
            transaction,
            {**work, "startedAt": work["startedAt"] or now, "lastAdvancedAt": now},
            state="completed",
            reason="nothing-to-process",
            at=now,
        )
        transaction.set(_LIFECYCLE, {**lifecycle, "lastSeenAt": now})
        transaction.commit()
        return {
            "deterministic": True,
            "workId": work["id"],
            "result": {"nothingToProcess": True},
            "scheduling": schedulingRecord,
            "expired": [],
        }
    prompt, rendering, inputs = rendered
    inferenceId, inferenceAddress = _allocate(transaction, "inference")
    transaction.set(
        inferenceAddress,
        {
            "id": inferenceId,
            "workId": work["id"],
            "purpose": work["kind"],
            "continuation": 0,
            "state": "prepared",
            "preparedAt": now,
            "amendmentSequence": work["amendmentSequence"],
            "resultContract": RESULT_CONTRACT,
            "builtPrompt": prompt,
            "prompt": prompt,
            "scheduling": schedulingRecord,
            "inputs": inputs,
            "rendering": rendering,
            "interventions": [],
        },
    )
    transaction.set(
        _addressOf(work["id"]),
        {
            **work,
            "state": "in-progress",
            "interrupt": False,
            "startedAt": work["startedAt"] or now,
            "lastAdvancedAt": now,
            "inferenceIds": [*work["inferenceIds"], inferenceId],
        },
    )
    transaction.set(_LIFECYCLE, {**lifecycle, "lastSeenAt": now})
    transaction.commit()
    return {
        "inferenceId": inferenceId,
        "workId": work["id"],
        "prompt": prompt,
        "reoffered": False,
        "scheduling": schedulingRecord,
        "passive": True,
    }


# ---------------------------------------------------------------------------
# Capabilities: input and the processing cycle
# ---------------------------------------------------------------------------


def _supersede(transaction, record, cause, now):
    """Retain the obsolete attempt and undo its unsubmitted notice reservation exactly once."""
    if not record or record["state"] not in ("prepared", "generated"):
        return None
    if record.get("formatError"):
        transaction.set(_PENDING_ERROR_ACK, record["id"])
    restored = []
    if record["state"] == "prepared" and not record.get("rejectedAttempts"):
        shown = (record.get("rendering") or {}).get("shown", {}).get("lifecycle", [])
        restored = [notice for i, notice in enumerate(record.get("inputs", {}).get("notices", [])) if i in shown]
        if restored:
            lifecycle = _lifecycle(transaction)
            transaction.set(_LIFECYCLE, {**lifecycle, "notices": [*restored, *lifecycle["notices"]]})
    transaction.set(_addressOf(record["id"]), {
        **record, "state": "superseded", "supersededBy": cause, "supersededAt": now,
        "supersededFrom": record["state"], "requeuedNoticeCount": len(restored),
    })
    return record["id"]


def receiveInput(ctx, payload):
    """Records one user message and establishes or amends work to process it.

    Coalesce pending input. A generated answer has no effects yet, so it too
    must yield to the amendment. Already processed steps remain authoritative.
    """
    payload = _requirePayload(payload, "text")
    text = payload["text"]
    if type(text) is not str:
        raise TypeError("User input text must be a string.")
    receivedAt = payload.get("receivedAt") or _now(payload)
    for pending in _openWork(ctx.memory):
        if pending["kind"] == "initiate-conversation":
            last = _lastInference(ctx.memory, pending)
            if last:
                _clearPauseOf(ctx, last["id"])
    transaction = ctx.memory.openTransaction()
    _resetConversation(transaction, receivedAt)
    userSequence = _load(transaction, _USER_SEQUENCE, 0) + 1
    transaction.set(_USER_SEQUENCE, userSequence)
    experienceId, experienceAddress = _allocate(transaction, "experience")
    _appendMaterial(
        transaction, experienceAddress,
        {
            "id": experienceId,
            "kind": "user-message",
            "text": text,
            "receivedAt": receivedAt,
            "source": payload.get("source", "unknown"),
            "sourceRecorded": "source" in payload,
        },
    )
    target = next(
        (
            work
            for work in _openWork(transaction)
            if work["category"] == "user-input" and work["state"] in ("pending", "in-progress")
        ),
        None,
    )
    if target is None:
        workId = _newWork(
            transaction,
            kind="process-user-input",
            now=receivedAt,
            origin={"by": "user-input"},
            inputExperienceIds=[experienceId],
        )
        transaction.commit()
        return {"experienceId": experienceId, "workId": workId, "amended": False, "supersededInferenceId": None,
                "userSequence": userSequence}

    last = _lastInference(transaction, target)
    superseded = _supersede(transaction, last, experienceId, receivedAt)
    stalled = target["supersessionsSinceProgress"] + int(superseded is not None)
    if superseded and stalled >= 3:
        _diagnostic(f"{target['id']}: {stalled} attempts displaced since last progress, coalescing input")
    transaction.set(
        _addressOf(target["id"]),
        {
            **target,
            "inputExperienceIds": [*target["inputExperienceIds"], experienceId],
            "amendmentSequence": target["amendmentSequence"] + 1,
            "inputDispositions": {**target["inputDispositions"], experienceId: {"state": "pending"}},
            "supersessionsSinceProgress": stalled,
            "amendments": [
                *target["amendments"],
                {"experienceId": experienceId, "at": receivedAt, "afterStart": bool(target["steps"])},
            ],
        },
    )
    transaction.commit()
    if superseded is not None:
        _clearPauseOf(ctx, superseded)
    return {"experienceId": experienceId, "workId": target["id"], "amended": True, "supersededInferenceId": superseded,
            "userSequence": userSequence}


def _ensurePeriodic(transaction, settings, now: str) -> list[str]:
    """Establishes a due instance of each configured periodic check that has none."""
    created = []
    openNames = {work.get("periodicName") for work in _openWork(transaction) if work["kind"] == "periodic-check"}
    for definition in settings["periodic"]:
        if definition["name"] not in openNames:
            created.append(
                _newWork(
                    transaction,
                    kind="periodic-check",
                    now=now,
                    origin={"by": "periodic"},
                    purpose=f"periodic check {definition['name']}",
                    important=bool(definition.get("important")),
                    notBefore=now,
                    extra={
                        "periodicName": definition["name"],
                        "everySeconds": definition["everySeconds"],
                        "establishes": definition.get("establishes"),
                    },
                )
            )
    return created


def _establishActivity(
    transaction, kind: str, *, now: str, origin: dict, important: bool = False, params: dict | None = None
) -> tuple[str, bool]:
    """Establishes an activity undertaking unless one is already open.

    Returns (workId, created). Multiplicity is limited to one open
    undertaking per activity; asking again for an important one marks the
    existing undertaking important.
    """
    existing = next((work for work in _openWork(transaction) if work["kind"] == kind), None)
    if existing is not None:
        if important and not existing["important"]:
            transaction.set(_addressOf(existing["id"]), {**existing, "important": True})
        return existing["id"], False
    workId = _newWork(
        transaction,
        kind=kind,
        now=now,
        origin=origin,
        important=important,
        optional=not important,
        extra={"gameParams": params or {}},
    )
    return workId, True


def _runDeterministic(transaction, work: dict, now: str) -> dict:
    """Advances one deterministic undertaking. Returns its step result."""
    if work["kind"] != "periodic-check":
        raise RuntimeError(f"No deterministic handler for {work['kind']!r}.")
    lateSeconds = round(max(0.0, _secondsBetween(work["notBefore"], now)), 1) if work["notBefore"] else 0.0
    result = {"check": work.get("periodicName"), "dueAt": work["notBefore"], "ranAt": now, "lateSeconds": lateSeconds}
    establishes = work.get("establishes")
    if establishes:
        existing = next((item for item in _openWork(transaction) if item["kind"] == establishes), None)
        if existing is None:
            workId, _created = _establishActivity(
                transaction, establishes, now=now, origin={"by": "periodic", "periodicWorkId": work["id"]}
            )
            result["established"] = workId
        elif ACTIVITIES[establishes]["passive"]:
            result["alreadyOpen"] = existing["id"]
        elif not existing["important"]:
            transaction.set(
                _addressOf(existing["id"]),
                {
                    **existing,
                    "important": True,
                    "escalations": [*existing.get("escalations", []), {"at": now, "by": work["id"]}],
                },
            )
            result["escalated"] = existing["id"]
        else:
            result["alreadyImportant"] = existing["id"]
    step = {"kind": "deterministic", "at": now, "result": result}
    finished = {**work, "startedAt": work["startedAt"] or now, "lastAdvancedAt": now, "steps": [*work["steps"], step]}
    _closeWork(transaction, finished, state="completed", reason="deterministic-completion", at=now)
    nextId = _newWork(
        transaction,
        kind="periodic-check",
        now=now,
        origin={"by": "periodic"},
        purpose=work["purpose"],
        important=work["important"],
        notBefore=_shift(now, work["everySeconds"]),
        extra={
            "periodicName": work.get("periodicName"),
            "everySeconds": work["everySeconds"],
            "establishes": work.get("establishes"),
            "previousId": work["id"],
        },
    )
    return {**result, "nextId": nextId}


def _rulePlayContext(view, work, game, settings):
    # Rule-based play: a play step applies a rule, a rule-writing step writes one,
    # and the review of a lost game revises them. Writing and review are "rule work".
    rulePlay = None
    if work["kind"] == "minesweeper" and _gamePlay(game) == "rules":
        rulePlay = {"phase": work.get("rulePhase", "play"), "noRuleReason": work.get("noRuleReason")}
    elif work["kind"] == "investigation" and _gamePlay(_load(view, _addressOf(work["investigates"]))) == "rules":
        rulePlay = {"phase": "review", "newGameAfterReview": settings["minesweeper"]["newGameAfterReview"]}
    return rulePlay


def _renderActiveStep(view, work, settings, now, lifecycle, game, rulePlay, *, trace=False, study=None, scan=None):
    """Gather and render the active step without changing the state view."""
    memorySettings = settings["memory"]
    personality = _load(view, _PERSONALITY)
    # Explicit token packing runs as a Job but still uses an isolated preview overlay.
    material = scan if scan is not None else (_memoryMaterial(view) if trace else _activeMaterial(view))
    indexed = isinstance(material, _LexicalIndex)
    byId = _DirectMaterial(view) if indexed else {item["id"]: item for item in material}
    related = {}
    queryParts = []
    if work["kind"] == "process-user-input":
        queryParts = [byId[identifier]["text"] for identifier in work["inputExperienceIds"]]
    elif work["kind"] == "recheck":
        related["original"] = _work(view, work["recheckOf"])
        queryParts = [byId[identifier]["text"] for identifier in related["original"]["inputExperienceIds"]]
    elif work["kind"] == "choice":
        related["candidates"] = [_work(view, identifier) for identifier in work["candidateIds"]]
        queryParts = [candidate["purpose"] or "" for candidate in related["candidates"]]
    elif work["kind"] == "minesweeper":
        queryParts = ["minesweeper game"]
    elif work["kind"] == "investigation":
        related["investigatedGame"] = _load(view, _addressOf(work["investigates"]))
        queryParts = ["minesweeper game lost"]
    if game is not None:
        related["game"] = game
    if rulePlay is not None:
        related["rulePlay"] = rulePlay
    ruleWork = rulePlay is not None and rulePlay["phase"] in ("write-rule", "review")
    if work["purpose"]:
        queryParts.append(work["purpose"])
    query = " ".join(queryParts)

    ownOutput = set(_sameWork(material, work["id"]))
    latest = _latestExperiences(view, work, memorySettings["recentLimit"],
                                stepsInPrompt=settings["activity"]["stepsInPrompt"] if work["kind"] == "minesweeper" else None)
    recent = [byId[identifier] for identifier in latest["evidence"]["selectedIds"]
              if identifier not in set(work["inputExperienceIds"]) | ownOutput]
    relevantHits, receipt = _prepareSelection(
        material, query, memorySettings["automaticLimit"],
        {"experienceIds": work["inputExperienceIds"], "experienceSnapshot": latest["evidence"]},
        work["id"], "automatic")
    storedCount = len(material) - len(work["inputExperienceIds"]) - len(ownOutput)

    situation = [item for item in _collection(view, "situation") if item["active"]]
    importantState = [item for item in situation if item["important"]]
    stateHits = retrieve([item for item in situation if not item["important"]], query, limit=_STATE_LIMIT)
    situationById = {item["id"]: item for item in situation}
    relevantState = [situationById[hit["id"]] for hit in stateHits]

    allowContinue = work["continuations"] < memorySettings["maxContinuations"] and work["kind"] != "choice"
    timeLines, pressure = _timeLines(work, now, settings, byId)
    notices = list(lifecycle.get("notices", []))
    canStartActivity = work["kind"] != "minesweeper" and not any(
        item["kind"] == "minesweeper" for item in _openWork(view)
    )
    gameMovesAvailable = (game is not None and _gamePlay(game) == "free"
                          and work["kind"] in ("minesweeper", "process-user-input"))
    if rulePlay is not None:
        scopes = ["minesweeper"]
        rules = _playRules(view)
        ruleScope = "minesweeper"
    else:
        scopes = _ruleScopes(work, gameMovesAvailable)
        rules = [rule for rule in _rules(view) if rule["scope"] in scopes]
        ruleScope = _ruleScopeFor(work)
    arguments = dict(
        personality=personality,
        now=now,
        work=work,
        byId=byId,
        related=related,
        recent=recent,
        storedCount=storedCount,
        importantState=importantState,
        relevantState=relevantState,
        allowContinue=allowContinue,
        timeLines=timeLines,
        notices=notices,
        movesPerStep=settings["activity"]["movesPerStep"],
        appliesPerStep=settings["activity"]["appliesPerStep"],
        stepsInPrompt=settings["activity"]["stepsInPrompt"],
        canStartActivity=canStartActivity,
        rules=rules,
        ruleScope=ruleScope,
        retrievalEnabled=memorySettings["automaticLimit"] > 0,
        latestExperiences=latest,
        trace=trace,
    )
    inputs = {
        "personality": True,
        "experienceSnapshot": latest["evidence"],
        "currentTime": now,
        "experienceIds": list(work["inputExperienceIds"]),
        "recentIds": [item["id"] for item in recent],
        "storedMemoryCount": storedCount,
        "importantStateIds": [item["id"] for item in importantState],
        "stateRetrieval": stateHits,
        "stepCount": len(work["steps"]),
        "recallOffered": allowContinue,
        "activeProcessingSeconds": round(work["activeProcessingNs"] / 1e9, 3),
        "timePressure": pressure,
        "notices": notices,
        "gameId": game["id"] if game is not None else None,
        "gameMovesAvailable": gameMovesAvailable,
        "ruleIds": [rule["id"] for rule in rules],
        "ruleScopes": scopes,
        "ruleScope": ruleScope,
        "rulePlay": rulePlay,
        "ruleWork": ruleWork,
    }

    def compose(hits, method, selection):
        prompt, rendering = buildPrompt(**arguments, relevant=[byId[hit["id"]] for hit in hits])
        evidence = {**inputs, "selectionReceipt": selection,
                    "automaticRetrieval": {"method": method, "results": hits}}
        return _finishMemoryPrompt(view, work, byId if indexed else material, prompt, rendering, evidence)

    baseline = compose(relevantHits, RETRIEVAL_METHOD, receipt)
    if indexed:
        evidence = {**material.evidence, "directRows": len(byId)}
        ctx = _INVOCATION.get()
        if ctx.link.indexedRetrieval == "verify":
            corpus = _memoryMaterial(view)
            reference = _renderActiveStep(view, work, settings, now, lifecycle, game, rulePlay, trace=trace, scan=corpus)
            # Corpus fingerprints use different encodings. Compare the rendered
            # result, all other inputs and the full filter and cutoff evidence.
            def projection(result):
                source = result[2]
                ranking = source["selectionReceipt"]
                return result[:2], {k: v for k, v in source.items() if k != "selectionReceipt"}, {
                    k: v for k, v in ranking.items() if k not in ("corpus", "query", "truncated")}
            equal = (_cohort(corpus, split=True) == receipt["corpus"]
                     and projection(baseline) == projection(reference))
            evidence["verification"] = "matched" if equal else "scan-fallback"
            if not equal:
                ctx.lexicalIndex = None
                baseline = reference
        baseline[2]["retrievalIndex"] = evidence
    if study is not None:
        _compareRetrieval(study, view, material, query, work, baseline, compose)
    return baseline


def _matchesAttempt(work, record):
    """Legacy records can lack a sequence. Compare any surviving frozen membership as well."""
    if not work["inferenceIds"] or work["inferenceIds"][-1] != record["id"]:
        return False
    if record.get("amendmentSequence", work["amendmentSequence"]) != work["amendmentSequence"]:
        return False
    frozen = record.get("inputs", {}).get("experienceIds")
    if frozen is None and work["inputExperienceIds"]:
        # Without a known cutoff a legacy user attempt cannot discharge any pending input.
        return False
    return frozen is None or frozen == work["inputExperienceIds"]


def _canResume(view, record, now):
    """The same eligibility policy applies before dispatch, follow-up and effects."""
    work = _work(view, record["workId"])
    if work["state"] != "in-progress" or not _matchesAttempt(work, record):
        return False
    return (work["id"] in _load(view, _WORK_OPEN, [])
            and _scheduleEntry(view, now, _lifecycle(view)["state"], work)["eligible"])


def _requireCurrent(view, record, now):
    if not _canResume(view, record, now):
        raise StaleBreakpoint(f"{record['id']} no longer belongs to eligible current work.")


def _reofferedInference(view, now):
    """Select the frozen record at the same boundary as preparation."""
    for work in _openWork(view):
        last = _lastInference(view, work)
        if last is not None and last["state"] in ("prepared", "generated") and _canResume(view, last, now):
            return last
    return None


def prepareCycle(ctx, payload):
    """Applies scheduling and prepares the next step of the selected undertaking.

    An inference already prepared but not executed, or generated but not
    processed, is offered again unchanged. Expired unstarted work is closed. A deterministic undertaking
    is advanced immediately within this Job; an inference undertaking gets a
    freshly built prompt and a prepared inference record, which is not run.
    """
    now = _now(payload)
    last = _reofferedInference(ctx.memory, now)
    if last is not None:
        if last["state"] == "prepared":
            return {"inferenceId": last["id"], "workId": last["workId"], "prompt": last["prompt"], "reoffered": True}
        return {
            "inferenceId": last["id"],
            "workId": last["workId"],
            "rawOutput": last["rawOutput"],
            "generated": True,
            "reoffered": True,
        }

    settings = _settings(ctx)
    transaction = ctx.memory.openTransaction()
    lifecycle = _lifecycle(transaction)
    established = _ensurePeriodic(transaction, settings, now)
    decision = evaluateSchedule(transaction, now)
    for workId in decision["expire"]:
        _closeWork(transaction, _work(transaction, workId), state="expired", reason="expired-unstarted", at=now)
    conversationChanged = _conversationCycle(transaction, settings["proactive"], now, decision)
    if conversationChanged:
        lifecycle = _lifecycle(transaction)
        decision = evaluateSchedule(transaction, now)
    if decision["selected"] is None:
        if established or decision["expire"] or conversationChanged:
            transaction.set(_LIFECYCLE, {**lifecycle, "lastSeenAt": now})
            transaction.commit()
        else:
            transaction.abort()  # a check that changed nothing writes nothing (also not lastSeenAt)
        return {
            "idle": True,
            "expired": decision["expire"],
            "established": established,
            "lifecycle": lifecycle["state"],
        }

    work = _work(transaction, decision["selected"])
    schedulingRecord = {
        "policy": decision["policy"],
        "selected": decision["selected"],
        "reason": decision["reason"],
        "lifecycle": decision["lifecycle"],
        "candidates": decision["candidates"],
    }
    if ACTIVITIES[work["kind"]]["strategy"] == "deterministic":
        result = _runDeterministic(transaction, work, now)
        transaction.set(_LIFECYCLE, {**lifecycle, "lastSeenAt": now})
        transaction.commit()
        return {
            "deterministic": True,
            "workId": work["id"],
            "result": result,
            "scheduling": schedulingRecord,
            "expired": decision["expire"],
        }

    if work["kind"] in _PASSIVE_INFERENCE:
        return _preparePassive(transaction, work, settings, now, schedulingRecord, lifecycle)

    lifecycleChange = None
    if lifecycle["state"] == "resting" and not ACTIVITIES[work["kind"]]["passive"]:
        lifecycle = _setLifecycle(
            transaction, lifecycle, "active", now=now, by="orchestration", reason=f"work {work['id']} selected"
        )
        lifecycleChange = {"from": "resting", "to": "active", "reason": lifecycle["reason"]}

    game = _currentGame(transaction)
    if work["kind"] == "minesweeper":
        if game is None:
            params = {
                **settings["minesweeper"],
                **{
                    key: value
                    for key, value in work.get("gameParams", {}).items()
                    if key in ("width", "height", "mines", "play")
                },
            }
            gameId, gameAddress = _allocate(transaction, "game")
            seed = work.get("gameParams", {}).get("seed")
            if seed is None:
                seed = int(_sha256(f"{gameId}:{now}")[:8], 16)
            game = newGame(
                gameId=gameId,
                width=params["width"],
                height=params["height"],
                mines=params["mines"],
                seed=seed,
                now=now,
                workId=work["id"],
                play=params["play"],
            )
            transaction.set(gameAddress, game)
        elif work["id"] not in game["workIds"]:
            game = {**game, "workIds": [*game["workIds"], work["id"]]}
            transaction.set(_addressOf(game["id"]), game)
        work = {**work, "gameId": game["id"]}

    rulePlay = _rulePlayContext(transaction, work, game, settings)
    if rulePlay is not None:
        _seedRules(ctx, transaction, now, base=True)
    prompt, rendering, inputs = _renderActiveStep(transaction, work, settings, now, lifecycle, game, rulePlay)
    notices = inputs["notices"]
    consumed = set(rendering["shown"].get("lifecycle", []))
    work = {
        **work,
        "shownMemoryIds": list(dict.fromkeys([*work["shownMemoryIds"], *rendering["shown"].get("previousSteps", [])])),
    }
    transaction.set(
        _LIFECYCLE,
        {
            **lifecycle,
            "notices": [notice for number, notice in enumerate(notices) if number not in consumed],
            "lastSeenAt": now,
        },
    )

    inferenceId, inferenceAddress = _allocate(transaction, "inference")
    transaction.set(
        inferenceAddress,
        {
            "id": inferenceId,
            "workId": work["id"],
            "purpose": ("write-rule" if rulePlay is not None and rulePlay["phase"] == "write-rule"
                        else work["kind"] if not work["steps"] else "continuation"),
            "continuation": len(work["steps"]),
            "state": "prepared",
            "preparedAt": now,
            "amendmentSequence": work["amendmentSequence"],
            "resultContract": RESULT_CONTRACT,
            "builtPrompt": prompt,
            "rendering": rendering,
            "prompt": prompt,
            "scheduling": schedulingRecord,
            "inputs": inputs,
            "interventions": [],
        },
    )
    transaction.set(
        _addressOf(work["id"]),
        {
            **work,
            "state": "in-progress",
            "interrupt": False,
            "startedAt": work["startedAt"] or now,
            "lastAdvancedAt": now,
            "inferenceIds": [*work["inferenceIds"], inferenceId],
        },
    )
    transaction.commit()
    return {
        "inferenceId": inferenceId,
        "workId": work["id"],
        "prompt": prompt,
        "reoffered": False,
        "scheduling": schedulingRecord,
        "lifecycleChange": lifecycleChange,
    }


def previewPrompt(ctx, payload):
    """Inspect an existing frozen prompt or render selected open work, without preparing it."""
    payload = {} if payload is None else _requirePayload(payload)
    if set(payload) - {"workId"}:
        raise ValueError("Only workId may be passed to prompt preview.")
    return _previewPrompt(ctx, payload.get("workId"))


def previewPromptComposer(ctx, payload):
    """Validate a draft and freshly render actual committed context with it."""
    return _previewComposerRequest(ctx, payload)


def _previewComposerRequest(ctx, payload, *, hypothetical=None, study=None):
    active, payload = _composerRequest(ctx, payload, preview=True)
    candidate = _composePromptBundle(_diskPromptBundle(active), payload["overrides"])
    _validatePromptCandidate(candidate)
    # Even an empty patch may point at a previously active disk bundle;
    # the candidate is not the active identity and must not claim revision.
    candidate = copy.copy(candidate)
    candidate.revision = None
    candidate.applicationRunId = None
    candidate.activationToken = None
    token = _PROMPT_RENDER_OVERRIDE.set(candidate)
    try:
        return _previewPrompt(ctx, payload.get("workId"), draft=candidate, active=active,
                              hypothetical=hypothetical, study=study)
    finally:
        _PROMPT_RENDER_OVERRIDE.reset(token)


def _previewWorkList(view):
    return [{key: work[key] for key in ("id", "kind", "state", "purpose")} for work in _openWork(view)]


class _InputPreview:
    """Overlay one hypothetical experience and its work on a read-only committed view."""

    def __init__(self, view, text, now):
        self._view = view
        self._values = {}
        sequence = _SEQUENCES["experience"][0]
        number = _load(view, sequence, 0) + 1
        identifier, address = _itemAddress("experience", number)
        self._values[sequence] = number
        self._values[address] = {"id": identifier, "kind": "user-message", "text": text,
                                 "receivedAt": now, "source": "laboratory"}
        work = next((item for item in _openWork(view) if item["category"] == "user-input"
                     and item["state"] in ("pending", "in-progress")), None)
        if work is None:
            sequence = _SEQUENCES["work"][0]
            number = _load(view, sequence, 0) + 1
            workId, _ = _itemAddress("work", number)
            self._values[sequence] = number
            self._values[_WORK_OPEN] = [*_load(view, _WORK_OPEN, []), workId]
            work = _workDefaults({"id": workId, "kind": "process-user-input", "state": "pending", "createdAt": now})
        else:
            work = {**work, "amendments": [*work["amendments"],
                    {"experienceId": identifier, "at": now, "afterStart": bool(work["steps"])}]}
        self.workId = work["id"]
        self._values[_addressOf(self.workId)] = {**work, "inputExperienceIds": [*work["inputExperienceIds"], identifier]}

    def load(self, address):
        if address in self._values:
            return self._values[address]
        return self._view.load(address)


def _previewPrompt(ctx, workId, *, draft=None, active=None, hypothetical=None, fresh=False, study=None):
    if workId is not None and (type(workId) is not str or not workId):
        raise ValueError("workId must identify open work.")
    view = ctx.memory
    now = _now({})
    if hypothetical is not None:
        view = _InputPreview(view, hypothetical, now)
        workId = view.workId
    workList = _openWork(view)
    base = {
        "observedAt": now,
        "activeConfiguration": _describePromptBundle(_promptBundle() if active is None else active),
        "openWork": _previewWorkList(view),
        "modelTokens": None,
        "tokenCountStatus": "unavailable: preview does not call a model or tokenizer",
    }

    if draft is not None:
        base["draftConfiguration"] = _describePromptBundle(draft)
        base["validation"] = "passed representative render probes"

    def textResult(prompt, rendering, **fields):
        return {**base, "available": True, **fields, "prompt": prompt,
                "promptSha256": _sha256(prompt), "characters": len(prompt), "rendering": rendering}

    # Default follows prepareCycle's frozen-record preference. Explicit workId
    # instead asks what a hypothetical fresh rendering of that work looks like.
    if workId is None:
        last = _reofferedInference(view, now)
        if last is not None and draft is None and not fresh:
            prompt = last.get("submittedPrompt", last["prompt"]) if last["state"] == "generated" else last["prompt"]
            return textResult(
                prompt, last.get("rendering"), mode="frozen", workId=last["workId"], inferenceId=last["id"],
                inferenceState=last["state"], preparedAt=last["preparedAt"],
                renderedPromptSha256=_sha256(last.get("builtPrompt", prompt)),
                promptEdited=prompt != last.get("builtPrompt", prompt),
                note="Recorded prompt and original renderer evidence/permissions, not rendered again. "
                     "That evidence describes the built prompt, not any developer edits. "
                     "Detailed composition trace is only available for fresh preview.",
            )
        workId = last["workId"] if last is not None else evaluateSchedule(view, now)["selected"]
        if workId is None:
            return {**base, "available": False, "reason": "No eligible existing work to preview. "
                    "Preview does not establish periodic or proactive work."}
    work = next((work for work in workList if work["id"] == workId), None)
    if work is None:
        raise ValueError(f"No open work {workId!r}.")
    base.update(workId=workId, workKind=work["kind"])
    if ACTIVITIES[work["kind"]]["strategy"] == "deterministic":
        return {**base, "available": False, "reason": "This work is deterministic; it has no prompt."}

    settings = _settings(ctx)
    if work["kind"] in _PASSIVE_INFERENCE:
        if study is not None:
            raise ValueError("Compare automatic retrieval on active work or a hypothetical message.")
        rendered = _renderPassiveStep(view, work, settings, now, trace=True)
        if rendered is None:
            return {**base, "available": False, "reason": "No unprocessed material; this work has no prompt now."}
    else:
        game = _currentGame(view)
        if work["kind"] == "minesweeper" and game is None:
            return {**base, "available": False, "reason": "The game is not yet materialized; preview does not create games."}
        rulePlay = _rulePlayContext(view, work, game, settings)
        rendered = _renderActiveStep(view, work, settings, now, _lifecycle(view), game, rulePlay, trace=True, study=study)

    prompt, rendering, inputs = rendered
    return textResult(prompt, rendering, mode="draft-current-state" if draft is not None else "fresh-current-state",
                      inputs=inputs,
                      note="Hypothetical fresh rendering of committed state at observation time. "
                           "No scheduling transitions, rule seeding, notice or cursor consumption, "
                           "or new inference. Actual later preparation may differ.")


def replacePrompt(ctx, payload):
    """Developer intervention: replaces the prompt of a prepared inference."""
    payload = _requirePayload(payload, "inferenceId", "prompt")
    prompt = payload["prompt"]
    if type(prompt) is not str or not prompt:
        raise ValueError("Replacement prompt must be a non-empty string.")
    address = _addressOf(payload["inferenceId"])
    inference = _load(ctx.memory, address)
    if inference is None or inference["state"] != "prepared":
        raise RuntimeError("Only a prepared inference prompt can be replaced.")
    transaction = ctx.memory.openTransaction()
    transaction.set(
        address,
        {
            **inference,
            "prompt": prompt,
            "interventions": [
                *inference["interventions"],
                {
                    "kind": "prompt-replaced",
                    "exposureAfterEdit": "unverified",
                    "originalNoticeIndexes": (inference.get("rendering") or {}).get("shown", {}).get("lifecycle", []),
                    "by": "developer",
                    "at": _now(payload),
                    "previousSha256": _sha256(inference["prompt"]),
                    "newSha256": _sha256(prompt),
                },
            ],
        },
    )
    transaction.commit()
    return {"inferenceId": inference["id"], "promptSha256": _sha256(prompt)}


def replaceOutput(ctx, payload):
    """Developer intervention: replaces the raw output of a generated inference before processing."""
    payload = _requirePayload(payload, "inferenceId", "rawOutput")
    rawOutput = payload["rawOutput"]
    if type(rawOutput) is not str:
        raise TypeError("Replacement output must be a string.")
    address = _addressOf(payload["inferenceId"])
    inference = _load(ctx.memory, address)
    if inference is None or inference["state"] != "generated":
        raise RuntimeError("Only the output of a generated, unprocessed inference can be replaced.")
    transaction = ctx.memory.openTransaction()
    transaction.set(
        address,
        {
            **inference,
            "rawOutput": rawOutput,
        "formatError": None,
        "formatErrorOutputSha256": None,
            "interventions": [
                *inference["interventions"],
                {
                    "kind": "output-replaced",
                    "by": "developer",
                    "at": _now(payload),
                    "previousSha256": _sha256(inference["rawOutput"]),
                    "newSha256": _sha256(rawOutput),
                },
            ],
        },
    )
    transaction.commit()
    return {"inferenceId": inference["id"], "outputSha256": _sha256(rawOutput)}


def recordInterrupted(ctx, payload):
    """Records an inference cancelled to rebuild the prompt, keeping partial output.

    The inference becomes "interrupted" and its partial output is added to
    the undertaking's working information as an incomplete step. Nothing in
    partial output is acted on. The undertaking stays in progress.
    """
    payload = _requirePayload(payload, "inferenceId", "reason")
    address = _addressOf(payload["inferenceId"])
    inference = _load(ctx.memory, address)
    if inference is None or inference["state"] != "prepared":
        if payload.get("ifPrepared") is True:
            # The cancellation came too late: the inference completed (or failed) on its own.
            return {
                "inferenceId": payload["inferenceId"],
                "recorded": False,
                "state": None if inference is None else inference["state"],
            }
        raise RuntimeError("Only a prepared (cancelled) inference can be recorded as interrupted.")
    partial = payload.get("partialOutput")
    if partial is None:
        link = _LINKS.get(ctx.identity.codeEntryInstanceId)
        partial = "" if link is None else link.partialText(inference["id"])
    if type(partial) is not str:
        raise TypeError("partialOutput must be a string.")
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    transaction.set(
        address,
        {
            **inference,
            "state": "interrupted",
            "interruptedAt": now,
            "interruptReason": payload["reason"],
            "partialOutput": partial,
            "submittedPrompt": inference["prompt"],
        },
    )
    work = _work(transaction, inference["workId"])
    step = {
        "kind": "interrupted",
        "inferenceId": inference["id"],
        "at": now,
        "reason": payload["reason"],
        "partialOutput": partial.strip() if inference.get("resultContract") == RESULT_CONTRACT else _THINK.sub("", partial).strip(),
        "thinkingIncomplete": inference.get("resultContract") == RESULT_CONTRACT,
    }
    transaction.set(_addressOf(work["id"]), {**work, "steps": [*work["steps"], step]})
    transaction.commit()
    _clearPauseOf(ctx, inference["id"])
    return {"inferenceId": inference["id"], "workId": work["id"], "partialCharacters": len(partial), "recorded": True}


def _inferenceFailure(error, inference, *, stage, model, provider):
    """Project bounded execution evidence without adapter payloads or launch arguments."""
    from backend.llm.errors import LlmExecutionConflictError

    rendering = inference.get("rendering", {})
    details = {"stage": stage, "inferenceId": inference["id"], "provider": provider,
               "model": model, "promptCharacters": len(inference["prompt"]),
               "promptSha256": _sha256(inference["prompt"]),
               "configurationRevision": rendering.get("configurationRevision"),
               "configurationSha256": rendering.get("configurationSha256")}
    if isinstance(error, LlmExecutionConflictError):
        conflict = error.conflict
        snapshot = conflict.snapshot
        details["executionConflict"] = {
            "reason": conflict.reason.value, "state": snapshot.state.value,
            "operations": snapshot.operations, "retainedContexts": snapshot.retainedContexts,
            "exclusive": snapshot.exclusive, "hasResidency": snapshot.residency is not None,
        }
    message = f"{type(error).__qualname__}: {error}; execution diagnostics: {json.dumps(details, sort_keys=True)}"
    return message, details


def executeInference(ctx, payload):
    """Runs one prepared inference and records its raw output, unprocessed.

    The output is committed in state "generated"; nothing in it is acted on
    until the step processes it, so a developer can inspect or edit it
    in between, and a restart in between resumes processing without asking
    the model again.

    Cancellation propagates, so the Job aborts and the inference stays
    prepared. Other provider failures are recorded as a failed inference
    and failed thing to do instead of failing the Job, so the record of
    what was attempted survives.

    Streamed text fragments go to the run's HostLink as they arrive (and,
    when payload carries a list under "partialOutput", to that list too); the
    host reads them while the inference runs, and they survive a cancelled Job.
    """
    payload = _requirePayload(payload, "inferenceId")
    address = _addressOf(payload["inferenceId"])
    inference = _load(ctx.memory, address)
    if inference is None or inference["state"] != "prepared":
        raise RuntimeError("Only a prepared inference can be executed.")
    _requireCurrent(ctx.memory, inference, _now(payload))
    settings = _settings(ctx)
    prompt = inference["prompt"]
    partial = payload.get("partialOutput")
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    firstGenerationNs = None
    firstGenerationKind = None
    generationStartedNs = None
    nativeObserved = False

    def observe(event):
        """Copies streamed fragments to the HostLink and a caller-owned sink."""
        nonlocal firstGenerationNs, firstGenerationKind, nativeObserved
        if event.eventType == "delta":
            reasoning = event.metadata.get("llamaCppReasoning")
            reasoningText = reasoning.get("content") if isinstance(reasoning, Mapping) else None
            nativeObserved = nativeObserved or bool(reasoningText)
            if firstGenerationNs is None and (event.text or reasoningText):
                firstGenerationNs = max(0, time.monotonic_ns() - generationStartedNs)
                firstGenerationKind = "reasoning" if reasoningText else "content"
            if link is not None:
                link.appendPartial(event.text)
            if isinstance(partial, list):
                partial.append(event.text)

    startedAt = _now(payload)
    model = _selectedModel(ctx, ctx.memory)
    managed = _managedModels(ctx) is not None
    if managed:
        llama = ctx.config.get("llamaCpp", {})
        modelConfig = llama.get("models", {}).get(model, {})
        if settings["nativeReasoning"] == "off" and modelConfig.get("serverReasoning", llama.get("serverReasoning")) == "on":
            raise ValueError("Selected model explicitly enables server reasoning; change that policy or use nativeReasoning=preserve.")
        # A server that cannot provide the model is not this inference's failure:
        # the Job fails, the inference stays prepared, and the loop pauses with the reason.
        try:
            _ensureModel(ctx, settings["providerName"], model)
        except ExecutionCancelled:
            raise
        except Exception as error:
            message, _details = _inferenceFailure(error, inference, stage="ensure-model", model=model,
                                                provider=settings["providerName"])
            raise RuntimeError(f"The model server cannot provide {model!r}: {message}") from error
    if link is not None:
        scope = currentExecutionScope()
        link.beginInference(inference["id"], None if scope is None else scope.jobId)
    try:
        generationStartedNs = time.monotonic_ns()
        result = ctx.llm.run(
            providerName=settings["providerName"],
            model=model,
            providerOptions=settings["providerOptions"],
            query=LlmQuery(formatId="text/plain", payload=prompt),
            streamObserver=observe,
            **({"context": FreshContext()} if managed else {}),
        )
    except ExecutionCancelled:
        raise
    except Exception as error:  # noqa: BLE001 - provider failure is information, not a crash.
        message, details = _inferenceFailure(error, inference, stage="llm-run", model=model,
                                             provider=settings["providerName"])
        transaction = ctx.memory.openTransaction()
        transaction.set(
            address,
            {
                **inference,
                "state": "failed",
                "startedAt": startedAt,
                "submittedPrompt": prompt,
                "provider": settings["providerName"],
                "model": model,
                "error": message,
                "errorDiagnostics": details,
            },
        )
        _closeWork(transaction, _work(transaction, inference["workId"]), state="failed", reason="inference-failed")
        if _work(transaction, inference["workId"])["kind"] == "initiate-conversation":
            episode = _load(transaction, _PROACTIVE)
            transaction.set(_PROACTIVE, {**episode, "state": "exhausted", "nextAt": None})
        transaction.commit()
        return {"inferenceId": inference["id"], "state": "failed", "workState": "failed", "error": message}
    finally:
        if link is not None:
            link.endInference()

    generatedAt = _now({})
    native = result.providerMetadata.get("llamaCppReasoning", {})
    nativeObserved = nativeObserved or bool(native.get("content") if isinstance(native, Mapping) else None)
    if inference.get("resultContract") == RESULT_CONTRACT:
        nativeObserved = nativeObserved or bool(_THINK.match(result.rawText.lstrip()))
        try:
            nativeObserved = nativeObserved or interpretResult(result.rawText)["nativeReasoningArtifacts"]
        except ThinkingFormatError:
            pass  # The processing phase owns format errors and pauses, not transport.
    else:
        nativeObserved = nativeObserved or bool(_THINK.search(result.rawText))
    if nativeObserved and settings["nativeReasoning"] == "off":
        _diagnostic("provider-native reasoning was observed despite the off request; model/server support is not confirmed")
    transaction = ctx.memory.openTransaction()
    transaction.set(
        address,
        {
            **inference,
            "state": "generated",
            "startedAt": startedAt,
            "generatedAt": generatedAt,
            "submittedPrompt": prompt,
            "submittedPromptSha256": _sha256(prompt),
            "replayOptions": _replayOptions(settings["providerOptions"]),
            "provider": settings["providerName"],
            "model": model,
            "generatedOutput": result.rawText,
            "rawOutput": result.rawText,
            "timing": result.timingSnapshot(),
            "metrics": _inferenceMetrics(result.providerMetadata, firstGenerationNs, firstGenerationKind),
            "nativeReasoning": {"policy": settings["nativeReasoning"], "observed": nativeObserved},
        },
    )
    transaction.commit()
    return {
        "inferenceId": inference["id"],
        "state": "generated",
        "rawOutput": result.rawText,
        "durationNs": result.durationNs,
    }


def _inferenceMetrics(metadata, firstGenerationNs, firstGenerationKind) -> dict:
    """Keep only numeric generation evidence, never private provider reasoning."""

    def number(value, *, positive=False):
        try:
            return type(value) in (int, float) and math.isfinite(value) and (value > 0 if positive else value >= 0)
        except OverflowError:
            return False

    timing = metadata.get("timings", {}) if isinstance(metadata, Mapping) else {}
    if not isinstance(timing, Mapping):
        timing = {}
    tokens = timing.get("predicted_n")
    tokens = tokens if type(tokens) is int and 0 <= tokens <= 2**63 - 1 else None
    generationMs = timing.get("predicted_ms")
    generationMs = generationMs if number(generationMs, positive=True) else None
    speed = source = None
    if tokens is not None and generationMs is not None:
        try:
            speed = tokens * 1000 / generationMs
        except OverflowError:
            speed = None
        source = "llama.cpp.timings.predicted_n/predicted_ms"
    elif number(timing.get("predicted_per_second")):
        speed = timing["predicted_per_second"]
        source = "llama.cpp.timings.predicted_per_second"
    if speed is not None and not number(speed):
        speed = source = None
    return {
        "contract": "aibuddy.inference-metrics@1",
        "firstGenerationNs": firstGenerationNs,
        "firstGenerationKind": firstGenerationKind,
        "latencySource": "llm-invocation-to-first-observed-generation",
        "tokensPerSecond": speed,
        "throughputSource": source,
        "generatedTokens": tokens,
        "generationMs": generationMs,
    }


def _applyRule(transaction, game: dict, text: str, shownRuleIds: list, *, now: str, inferenceId: str,
               thinking: str) -> tuple[dict, dict]:
    """Applies "N: row,column" (rule N as numbered in the prompt) to the game.

    The move the rule names is made where the model said, without checking
    that the rule's pattern is there; whether it was is recorded only as
    developer evidence (ruleMatched). A loss records the board as it was
    before the move, for the review. Returns (game, step move entry).
    """
    parsed = _numbered(text)

    def refused(reason, rule=None):
        entry = {"op": rule["definition"]["action"] if rule and rule.get("definition") else "apply", "cell": text,
                 "row": None, "column": None, "outcome": f"illegal: {reason}"}
        if rule is not None:
            entry.update(ruleId=rule["id"], ruleName=_ruleTitle(rule), rule=parsed[0])
        return game, entry

    if parsed is None or not 1 <= parsed[0] <= len(shownRuleIds):
        named = text.split(":")[0].strip()
        return refused(_phrase("applyRefused.no_such_rule_p0", p0=named))
    rule = _load(transaction, _addressOf(shownRuleIds[parsed[0] - 1]))
    if rule is None or not rule["active"] or not rule.get("definition"):
        return refused(_phrase("applyRefused.rule_unavailable_p0", p0=parsed[0]))
    definition = rule["definition"]
    if definition.get("condition"):
        cell = _randomHiddenCell(game)
        if cell is None:
            return refused(_phrase("applyRefused.no_hidden_cell"), rule)
    else:
        cell = _parseCell(parsed[1])
        if cell is None:
            return refused(_phrase("applyRefused.needs_cell_p0", p0=parsed[0]), rule)
    matched = cell in ruleTargets(definition, game["visible"])
    before = list(game["visible"])
    game, outcome = applyMove(game, definition["action"], cell[0], cell[1], now=now, by="ai-buddy")
    game["moves"][-1].update(inferenceId=inferenceId, ruleId=rule["id"], ruleName=definition["name"],
                             ruleMatched=matched)
    if game["status"] == "lost" and outcome.startswith("hit a mine"):
        game["lostBy"] = {"row": cell[0], "column": cell[1], "op": definition["action"], "ruleId": rule["id"],
                          "ruleName": definition["name"], "ruleText": rule["text"], "visibleBefore": before,
                          "thinking": thinking, "inferenceId": inferenceId}
    return game, {"op": definition["action"], "cell": text, "row": cell[0], "column": cell[1], "outcome": outcome,
                  "rule": parsed[0], "ruleId": rule["id"], "ruleName": definition["name"], "ruleMatched": matched}


def _filterOfferedActions(inference, kind, interpretation, warnings):
    """Apply the historical offer restrictions to a parsed result, without executing it."""
    proactive = kind == "initiate-conversation"
    if proactive:
        for action in _ACTION_TAGS:
            if action not in ("say", "remember", "recall", "continue", "rest") and interpretation[action]:
                warnings.append(f"{action}-not-offered-ignored")
                interpretation[action] = []
        interpretation["gameMoves"] = []
    rendering = inference.get("rendering")
    if rendering is not None:
        if rendering.get("contract") not in (RENDER_CONTRACT, LEGACY_RENDER_CONTRACT):
            raise RuntimeError("Unsupported prompt rendering evidence contract.")
        offered = set(rendering["offeredActions"])
        passive = kind in _PASSIVE_INFERENCE
        for action in _ACTION_TAGS:
            # Preserve the passive handler's existing diagnostics for active-only tags.
            if passive and action not in _PASSIVE_ALLOWED[kind]:
                continue
            if not passive and action in ("react", "candidate"):
                continue  # existing active/passive check provides the precise warning
            if action in ("recall", "continue") and not inference["inputs"].get("recallOffered", True):
                continue  # retain unavailable-recall evidence and continuation-limit reason
            key = {"say": "communications", "recall": "recalls"}.get(action, action)
            if interpretation[key] and action not in offered:
                warnings.append(f"{action}-not-offered-ignored")
                interpretation[key] = []
        if not passive:
            rejected = [move for move in interpretation["gameMoves"] if move["op"] not in offered]
            if rejected:
                warnings.append("game-action-not-offered-ignored")
                if not inference["inputs"].get("gameMovesAvailable"):
                    warnings.append("game-action-not-available-ignored")
            interpretation["gameMoves"] = [move for move in interpretation["gameMoves"] if move["op"] in offered]


def processInference(ctx, payload):
    """Processes the raw output of a generated inference: the actions in it.

    Requested recalls run here and are stored as working information; a
    recall or <continue> keeps the undertaking going with a fresh prompt.
    <intend> establishes separate later work without switching to it.
    The output processed is rawOutput, which a developer may have replaced;
    the model's own text stays in generatedOutput.
    """
    payload = _requirePayload(payload, "inferenceId")
    address = _addressOf(payload["inferenceId"])
    inference = _load(ctx.memory, address)
    if inference is None or inference["state"] != "generated":
        raise RuntimeError("Only a generated inference can be processed.")
    _requireCurrent(ctx.memory, inference, _now(payload))
    settings = _settings(ctx)
    rawText = inference["rawOutput"]
    durationNs = inference["timing"].get("durationNs", 0)
    try:
        if inference.get("acceptedUnchecked"):
            # The developer accepted an invalid response: closed known actions anywhere are acted on.
            interpretation = _interpretActions(rawText, inference.get("resultContract", LEGACY_RESULT_CONTRACT))
            interpretation["warnings"].append("accepted-without-format-check")
        else:
            interpretation = interpretResult(rawText, contract=inference.get("resultContract", LEGACY_RESULT_CONTRACT))
    except ThinkingFormatError as error:
        digest = _sha256(rawText)
        if inference.get("formatErrorOutputSha256") != digest:
            transaction = ctx.memory.openTransaction()
            transaction.set(address, {**inference, "formatError": str(error), "formatErrorOutputSha256": digest})
            transaction.commit()
        _diagnostic(f"output format error in {inference['id']}: {error}; edit the response or retry generation")
        _pauseAt(ctx, _debugState(ctx, ctx.memory), inference, "output")
        return {"inferenceId": inference["id"], "state": "generated", "formatInvalid": True, "error": str(error)}
    endedAt = _now(payload)
    memorySettings = settings["memory"]
    transaction = ctx.memory.openTransaction()
    # No other Job interleaves with effect staging on this application lane.
    _requireCurrent(transaction, inference, endedAt)
    work = _work(transaction, inference["workId"])
    warnings = list(interpretation["warnings"])
    proactive = work["kind"] == "initiate-conversation"
    rendering = inference.get("rendering")
    _filterOfferedActions(inference, work["kind"], interpretation, warnings)
    if work["kind"] in _PASSIVE_INFERENCE:
        return _processPassive(
            transaction, address, inference, work, interpretation, warnings, settings, endedAt, durationNs
        )
    for key in ("react", "candidate"):
        if interpretation[key]:
            warnings.append(f"{key}-only-in-passive-processing-ignored")

    continueAvailable = (
        inference["inputs"].get("recallOffered", True) and work["continuations"] < memorySettings["maxContinuations"]
    )
    material = _activeMaterial(transaction) if continueAvailable and interpretation["recalls"] else []
    recalls, shown, recallReceipt = _recallSelection(
        material, work, inference, interpretation["recalls"], memorySettings["recallLimit"], continueAvailable)

    recallIndex = dict(material.evidence) if isinstance(material, _LexicalIndex) else None
    if recallIndex is not None and _INVOCATION.get().link.indexedRetrieval == "verify":
        corpus = _memoryMaterial(transaction)
        reference = _recallSelection(corpus, work, inference, interpretation["recalls"],
                                     memorySettings["recallLimit"], continueAvailable)
        if (recalls, shown) == reference[:2] and _cohort(corpus, split=True) == recallReceipt["corpus"]:
            recallIndex["verification"] = "matched"
        else:
            _INVOCATION.get().lexicalIndex = None
            recalls, shown, recallReceipt = reference
            recallIndex["verification"] = "scan-fallback"

    sourceIds = list(inference["inputs"].get("experienceIds", []))
    rememberedIds, decisions = _rememberNotes(transaction, inference, interpretation["remember"], endedAt, {
        "by": "ai-buddy", "inferenceId": inference["id"], "workId": work["id"], "sourceExperienceIds": sourceIds,
    }, warnings)

    intended = []
    lifetime = settings["intentionLifetimeSeconds"]
    for text in interpretation["intend"]:
        intendedId = _newWork(
            transaction,
            kind="task",
            now=endedAt,
            purpose=text,
            origin={"by": "ai-buddy", "inferenceId": inference["id"], "workId": work["id"]},
            expiresAt=_shift(endedAt, lifetime) if lifetime else None,
        )
        intended.append({"workId": intendedId, "purpose": text})

    chosen = None
    if interpretation["choose"]:
        if work["kind"] != "choice":
            warnings.append("choose-not-applicable-ignored")
        else:
            selection = interpretation["choose"][0].strip()
            candidates = work["candidateIds"] if rendering is None else rendering["shown"].get("situation", [])
            if selection.isdigit() and 1 <= int(selection) <= len(candidates):
                chosen = candidates[int(selection) - 1]
                target = _work(transaction, chosen)
                if target["state"] in _TERMINAL:
                    warnings.append("choice-target-already-ended")
                    chosen = None
                else:
                    transaction.set(_addressOf(chosen), {**target, "interrupt": True, "chosenBy": work["id"]})
            else:
                warnings.append("choice-invalid-ignored")

    gameMoves = []
    game = _currentGame(transaction)
    movesAvailable = (
        bool(inference["inputs"].get("gameMovesAvailable"))
        and game is not None
        and game["id"] == inference["inputs"].get("gameId")
    )
    if interpretation["gameMoves"]:
        if not movesAvailable:
            warnings.append("game-action-not-available-ignored")
        else:
            limit = settings["activity"]["movesPerStep"]
            for index, requested in enumerate(interpretation["gameMoves"]):
                if index >= limit:
                    warnings.append("moves-beyond-limit-ignored")
                    break
                if game["status"] != "in-progress":
                    warnings.append("moves-after-game-end-ignored")
                    break
                cell = _parseCell(requested["cell"])
                if cell is None:
                    gameMoves.append(
                        {
                            "op": requested["op"],
                            "cell": requested["cell"],
                            "row": None,
                            "column": None,
                            "outcome": "illegal: no row,column could be read",
                        }
                    )
                    continue
                game, outcome = applyMove(game, requested["op"], cell[0], cell[1], now=endedAt, by="ai-buddy")
                game["moves"][-1]["inferenceId"] = inference["id"]
                gameMoves.append(
                    {
                        "op": requested["op"],
                        "cell": requested["cell"],
                        "row": cell[0],
                        "column": cell[1],
                        "outcome": outcome,
                    }
                )
            transaction.set(_addressOf(game["id"]), game)

    rulePlay = inference["inputs"].get("rulePlay")
    rulePhase = None if rulePlay is None else rulePlay["phase"]
    writesDefinitions = bool(inference["inputs"].get("ruleWork"))
    noRule = None
    if rulePhase == "play":
        shownRuleIds = (inference["inputs"].get("ruleIds", []) if rendering is None
                        else rendering["shown"].get("rules", []))
        playable = game is not None and game["id"] == inference["inputs"].get("gameId")
        if interpretation["apply"] and not playable:
            warnings.append("apply-game-not-available-ignored")
        elif interpretation["apply"]:
            for index, text in enumerate(interpretation["apply"]):
                if index >= settings["activity"]["appliesPerStep"]:
                    warnings.append("applies-beyond-limit-ignored")
                    break
                if game["status"] != "in-progress":
                    warnings.append("moves-after-game-end-ignored")
                    break
                game, move = _applyRule(transaction, game, text, shownRuleIds, now=endedAt,
                                        inferenceId=inference["id"], thinking=interpretation["thinking"])
                gameMoves.append(move)
            transaction.set(_addressOf(game["id"]), game)
        if interpretation["norule"]:
            if gameMoves:
                warnings.append("norule-with-apply-ignored")
            else:
                noRule = interpretation["norule"][0]

    investigationId = None
    if (
        game is not None
        and game["status"] == "lost"
        and settings["activity"]["investigateLosses"]
        and any(move["outcome"].startswith("hit a mine") for move in gameMoves)
    ):
        investigationId = _newWork(
            transaction,
            kind="investigation",
            now=endedAt,
            purpose=f"investigate the loss of game {game['id']}",
            origin={"by": "orchestration", "gameId": game["id"], "inferenceId": inference["id"]},
            extra={"investigates": game["id"]},
        )

    ruleChanges = []
    disregarded = []
    displayedIds = inference["inputs"].get("ruleIds", []) if rendering is None else rendering["shown"].get("rules", [])
    displayed = [_load(transaction, _addressOf(ruleId)) for ruleId in displayedIds]

    def resolveRule(text, action):
        """Maps "N: rest" to the Nth rule shown in this inference's prompt."""
        parsed = _numbered(text)
        if parsed is None or not 1 <= parsed[0] <= len(displayed):
            warnings.append("rule-reference-invalid-ignored")
            ruleChanges.append(
                {"action": action, "ruleId": None, "applied": False, "outcome": f"no rule matches {text!r}"}
            )
            return None, None
        if displayed[parsed[0] - 1] is None:
            warnings.append("rule-reference-no-longer-exists-ignored")
            return None, None
        return displayed[parsed[0] - 1], parsed[1]

    for text in interpretation["disregard"]:
        rule, reason = resolveRule(text, "disregard")
        if rule is not None:
            disregarded.append({"ruleId": rule["id"], "text": rule["text"], "reason": reason})
    for action in ("revise", "reorder", "retire"):
        for text in interpretation[action]:
            rule, rest = resolveRule(text, action)
            if rule is None:
                continue
            current = _load(transaction, _addressOf(rule["id"]))
            if not current["editable"]:
                warnings.append("rule-protected-change-rejected")
                ruleChanges.append(
                    {
                        "action": action,
                        "ruleId": current["id"],
                        "applied": False,
                        "outcome": f"rule {current['id']} is protected; {action} rejected",
                    }
                )
                continue
            revision = {"at": endedAt, "by": "ai-buddy", "inferenceId": inference["id"], "action": action}
            if action == "revise" and rest and (writesDefinitions or current.get("definition")):
                try:
                    definition = parseRuleDefinition(rest)
                except RuleDefinitionError as error:
                    warnings.append("rule-definition-invalid-ignored")
                    ruleChanges.append({"action": action, "ruleId": current["id"], "applied": False,
                                        "outcome": f"rule '{_ruleTitle(current)}' was not revised: {error}"})
                    continue
                updated = {
                    **current,
                    "definition": definition,
                    "text": ruleDefinitionText(definition),
                    "revisions": [*current["revisions"], {**revision, "previousText": current["text"]}],
                }
                outcome = f"rule '{_ruleTitle(current)}' revised; it is now '{definition['name']}'"
            elif action == "revise":
                if not rest:
                    warnings.append("rule-revision-empty-ignored")
                    continue
                updated = {
                    **current,
                    "text": rest,
                    "revisions": [*current["revisions"], {**revision, "previousText": current["text"]}],
                }
                outcome = f"rule {current['id']} now reads: {rest}"
            elif action == "reorder":
                target = _numbered(rest)
                if target is None:
                    warnings.append("rule-reorder-invalid-ignored")
                    continue
                updated = {
                    **current,
                    "order": _orderBetween(displayed, current, target[0]),
                    "revisions": [*current["revisions"], {**revision, "previousOrder": current["order"]}],
                }
                outcome = f"rule {current['id']} moved to position {target[0]}"
            else:
                updated = {
                    **current,
                    "active": False,
                    "retiredAt": endedAt,
                    "retiredReason": rest,
                    "revisions": [*current["revisions"], {**revision, "reason": rest}],
                }
                outcome = f"rule {current['id']} retired"
            transaction.set(_addressOf(current["id"]), updated)
            ruleChanges.append({"action": action, "ruleId": current["id"], "applied": True, "outcome": outcome})
    for text in interpretation["rule"]:
        origin = {
            "by": "ai-buddy",
            "inferenceId": inference["id"],
            "workId": work["id"],
            "sourceExperienceIds": sourceIds,
        }
        if work.get("investigates"):
            origin["investigates"] = work["investigates"]
        definition = None
        if writesDefinitions:
            try:
                definition = parseRuleDefinition(text)
            except RuleDefinitionError as error:
                warnings.append("rule-definition-invalid-ignored")
                ruleChanges.append({"action": "establish", "ruleId": None, "applied": False,
                                    "outcome": f"rule not established: {error}"})
                continue
        ruleId = _newRule(
            transaction,
            text=text,
            scope=inference["inputs"].get("ruleScope", "general"),
            editable=True,
            origin=origin,
            now=endedAt,
            definition=definition,
        )
        described = f"'{definition['name']}'" if definition else text
        ruleChanges.append(
            {"action": "establish", "ruleId": ruleId, "applied": True, "outcome": f"new rule {ruleId}: {described}"}
        )

    lifecycleChange = None
    if interpretation["rest"] and not proactive:
        if work["kind"] in ("minesweeper", "choice"):
            warnings.append("rest-not-applicable-ignored")
        else:
            current = _lifecycle(transaction)
            if current["state"] == "active":
                reason = interpretation["rest"][0] or "nothing to do"
                _setLifecycle(transaction, current, "resting", now=endedAt, by="ai-buddy", reason=reason)
                lifecycleChange = {"from": "active", "to": "resting", "reason": reason}

    startedActivities = []
    for name in interpretation["activity"]:
        name = name.strip().lower()
        if name not in _ESTABLISHABLE_ACTIVITIES:
            warnings.append("activity-unknown-ignored")
            continue
        activityId, created = _establishActivity(
            transaction,
            name,
            now=endedAt,
            origin={"by": "ai-buddy", "inferenceId": inference["id"], "workId": work["id"]},
        )
        startedActivities.append({"activity": name, "workId": activityId, "created": created})

    stopped = bool(interpretation["stop"])
    if stopped and work["kind"] != "minesweeper":
        warnings.append("stop-not-applicable-ignored")
        stopped = False

    deliveries = []
    for text in interpretation["communications"]:
        experienceId, experienceAddress = _allocate(transaction, "experience")
        _appendMaterial(
            transaction, experienceAddress,
            {
                "id": experienceId,
                "kind": "communication",
                "text": text,
                "at": endedAt,
                "inferenceId": inference["id"],
                "workId": work["id"],
                "deliveryState": "pending",
            },
        )
        outboxId, outboxAddress = _allocate(transaction, "outbox")
        transaction.set(
            outboxAddress,
            {
                "id": outboxId,
                "text": text,
                "at": endedAt,
                "inferenceId": inference["id"],
                "experienceId": experienceId,
                **({"conversationUserSequence": work["conversation"]["userSequence"],
                    "conversationWorkId": work["id"]} if proactive else {}),
            },
        )
        deliveries.append(outboxId)

    step = {
        "inferenceId": inference["id"],
        "at": endedAt,
        "thinking": interpretation["thinking"],
        "communications": interpretation["communications"],
        "rememberedIds": rememberedIds,
        "recalls": recalls,
        "continueReasons": interpretation["continue"],
        "intended": intended,
        "chosen": chosen,
        "gameMoves": gameMoves,
        "rested": lifecycleChange is not None,
        "startedActivities": startedActivities,
        "stopped": stopped,
        "ruleChanges": ruleChanges,
        "disregarded": disregarded,
        "investigationId": investigationId,
        **({"rulePhase": rulePhase} if rulePhase is not None else {}),
        **({"noRule": noRule} if noRule is not None else {}),
    }
    updated = {
        **work,
        "steps": [*work["steps"], step],
        "shownMemoryIds": shown,
        "supersessionsSinceProgress": 0,
        "activeProcessingNs": work["activeProcessingNs"] + durationNs,
    }
    if work["category"] == "user-input":
        dispositions = dict(work["inputDispositions"])
        for identifier in sourceIds:
            if dispositions.get(identifier, {}).get("state") != "processed":
                dispositions[identifier] = {
                    "state": "processed", "inferenceId": inference["id"],
                    "attempt": 1 + len(inference.get("rejectedAttempts", [])),
                    "promptEdited": inference.get("builtPrompt") != inference.get("submittedPrompt"),
                    "speechRequested": bool(deliveries),
                }
        updated["inputDispositions"] = dispositions
    gameStatus = None
    if work["kind"] == "minesweeper":
        activitySettings = settings["activity"]
        if rulePhase == "write-rule":
            progressed = any(change["applied"] and change["action"] in ("establish", "revise")
                             for change in ruleChanges)
        else:
            progressed = any(not move["outcome"].startswith("illegal") for move in gameMoves)
        if noRule is not None:
            idleSteps = work.get("idleSteps", 0)  # handing over to rule writing is neither progress nor idling
        else:
            idleSteps = 0 if progressed else work.get("idleSteps", 0) + 1
        if rulePhase == "play" and noRule is not None:
            updated.update(rulePhase="write-rule", noRuleReason=noRule)
        elif rulePhase == "write-rule":
            updated.update(rulePhase="play", noRuleReason=None)
        gameStatus = _load(transaction, _addressOf(work["gameId"]))["status"]
        if gameStatus in ("won", "lost"):
            reason = f"game-{gameStatus}"
        elif stopped:
            reason = "stopped-by-ai-buddy"
        elif idleSteps >= activitySettings["maxIdleSteps"]:
            reason = "no-progress"
        elif len(updated["steps"]) >= activitySettings["maxSteps"]:
            reason = "step-limit"
        else:
            reason = None
        updated["idleSteps"] = idleSteps
        if reason is None:
            transaction.set(_addressOf(work["id"]), updated)
            workState = "continuing"
        else:
            _closeWork(transaction, updated, state="completed", reason=reason, at=endedAt)
            workState = "completed"
    else:
        wantsMore = bool(recalls) or bool(interpretation["continue"])
        continuing = (wantsMore and continueAvailable and work["kind"] != "choice"
                      and not (proactive and (deliveries or interpretation["rest"])))
        if wantsMore and not continuing:
            warnings.append("continuation-not-available-ignored")
        if continuing:
            transaction.set(_addressOf(work["id"]), {**updated, "continuations": work["continuations"] + 1})
            workState = "continuing"
        else:
            reason = "continuation-limit" if wantsMore else "inference-concluded"
            _closeWork(transaction, updated, state="completed", reason=reason, at=endedAt)
            workState = "completed"

    nextGameWorkId = None
    if rulePhase == "review" and workState == "completed" and settings["minesweeper"]["newGameAfterReview"]:
        lostGame = _load(transaction, _addressOf(work["investigates"]))
        previousWork = _work(transaction, lostGame["workIds"][-1]) if lostGame["workIds"] else None
        nextGameWorkId, _created = _establishActivity(
            transaction,
            "minesweeper",
            now=endedAt,
            origin={"by": "orchestration", "afterReview": work["id"], "previousGameId": lostGame["id"]},
            important=bool(previousWork and previousWork["important"]),
            params={"width": lostGame["width"], "height": lostGame["height"], "mines": lostGame["mineCount"],
                    "play": "rules"},
        )

    if proactive and workState == "completed":
        episode = _load(transaction, _PROACTIVE)
        if deliveries:
            transaction.set(_PROACTIVE, {**episode, "state": "delivery",
                                         "through": int(deliveries[-1][1:]),
                                         "history": [*episode["history"], "\n".join(interpretation["communications"])],
                                         "historyIds": [*episode.get("historyIds", []), inference["id"]],
                                         "restAfter": bool(interpretation["rest"])})
        else:
            transaction.set(_PROACTIVE, {**episode, "state": "exhausted", "nextAt": None})
            _setLifecycle(transaction, _lifecycle(transaction), "resting", now=endedAt,
                          by="orchestration", reason="no conversational initiation")

    transaction.set(
        address,
        {
            **inference,
            "state": "completed",
            "endedAt": endedAt,
            "interpretation": {**interpretation, "warnings": warnings},
            "recalls": recalls,
            **({"recallReceipt": recallReceipt} if recalls else {}),
            **({"recallIndex": recallIndex} if recallIndex is not None else {}),
            "rememberedIds": rememberedIds,
            "memoryDecisions": decisions,
            "intendedWorkIds": [item["workId"] for item in intended],
            "chosenWorkId": chosen,
            "gameMoves": gameMoves,
            "startedActivities": [item["workId"] for item in startedActivities],
            "lifecycleChange": lifecycleChange,
            "ruleChanges": ruleChanges,
            "disregarded": disregarded,
            "investigationId": investigationId,
            "outboxIds": deliveries,
            **({"noRule": noRule} if noRule is not None else {}),
            **({"nextGameWorkId": nextGameWorkId} if nextGameWorkId else {}),
        },
    )
    _commitChallenges(transaction, decisions, endedAt)
    transaction.commit()
    return {
        "inferenceId": inference["id"],
        "state": "completed",
        "workId": work["id"],
        "workState": workState,
        "communications": interpretation["communications"],
        "recalls": [recall["query"] for recall in recalls],
        "rememberedIds": rememberedIds,
        "intendedWorkIds": [item["workId"] for item in intended],
        "chosenWorkId": chosen,
        "gameMoves": gameMoves,
        "gameStatus": gameStatus,
        "startedActivities": startedActivities,
        "lifecycleChange": lifecycleChange,
        "ruleChanges": ruleChanges,
        "disregarded": disregarded,
        "investigationId": investigationId,
        "noRule": noRule,
        "nextGameWorkId": nextGameWorkId,
        "durationNs": durationNs,
    }


_PASSIVE_ALLOWED = {"memory-processing": ("remember", "react"), "salient-subjects": ("remember", "candidate")}
_PASSIVE_IGNORED = (
    "communications",
    "recalls",
    "continue",
    "intend",
    "choose",
    "stop",
    "rest",
    "activity",
    "rule",
    "revise",
    "reorder",
    "retire",
    "disregard",
    "gameMoves",
    "react",
    "candidate",
    "remember",
    "apply",
    "norule",
)


def _processPassive(transaction, address, inference, work, interpretation, warnings, settings, endedAt, durationNs):
    """Applies the allowed results of a passive step; everything else is ignored and warned.

    Passive results never become experiences or speech. Processed memories
    are retrievable like other memories; reactions are the only way a
    passive step asks for active attention, and they wait while AI Buddy is
    inactive.
    """
    coverage = _reviewEvidence(transaction, inference)
    # Backfill samples the ordinary prompt and preserves its interpretation for inspection only.
    allowed = () if work.get("backfill") else _PASSIVE_ALLOWED[work["kind"]]
    if work.get("backfill"):
        warnings.append("backfill-actions-suppressed")
    for key in _PASSIVE_IGNORED:
        if interpretation[key] and key not in allowed:
            warnings.append(f"passive-{key}-ignored")
    sourceIds = coverage["reviewedIds"]
    origin = {
        "by": "passive-processing",
        "activity": work["kind"],
        "inferenceId": inference["id"],
        "workId": work["id"],
        "sourceIds": sourceIds,
    }

    processedIds, decisions = _rememberNotes(
        transaction, inference, interpretation["remember"] if "remember" in allowed else [], endedAt, origin, warnings)
    reactionIds = []
    if "react" in allowed:
        for text in interpretation["react"]:
            reactionIds.append(_newWork(transaction, kind="reaction", now=endedAt, purpose=text, origin=origin))
    candidateIds = []
    if "candidate" in allowed:
        maximum = settings["passive"]["maxCandidates"]
        lifetime = settings["passive"]["candidateLifetimeSeconds"]
        if len(interpretation["candidate"]) > maximum:
            warnings.append("candidates-beyond-limit-ignored")
        for text in interpretation["candidate"][:maximum]:
            candidateIds.append(
                _newWork(
                    transaction,
                    kind="task",
                    now=endedAt,
                    purpose=text,
                    origin=origin,
                    optional=True,
                    expiresAt=_shift(endedAt, lifetime) if lifetime else None,
                    extra={"spontaneous": True},
                )
            )
    if work["kind"] == "memory-processing":
        _commitReview(transaction, inference, coverage, processedIds)

    step = {
        "inferenceId": inference["id"],
        "at": endedAt,
        "thinking": interpretation["thinking"],
        "processedMemoryIds": processedIds,
        "reactionIds": reactionIds,
        "candidateIds": candidateIds,
    }
    updated = {**work, "steps": [*work["steps"], step], "activeProcessingNs": work["activeProcessingNs"] + durationNs}
    _closeWork(transaction, updated, state="completed", reason="processed", at=endedAt)
    transaction.set(
        address,
        {
            **inference,
            "state": "completed",
            "endedAt": endedAt,
            "interpretation": {**interpretation, "warnings": warnings},
            "coverage": coverage,
            "processedMemoryIds": processedIds,
            "memoryDecisions": decisions,
            "reactionIds": reactionIds,
            "candidateIds": candidateIds,
        },
    )
    _commitChallenges(transaction, decisions, endedAt)
    transaction.commit()
    return {
        "inferenceId": inference["id"],
        "state": "completed",
        "workId": work["id"],
        "workState": "completed",
        "passive": True,
        "communications": [],
        "processedMemoryIds": processedIds,
        "reactionIds": reactionIds,
        "candidateIds": candidateIds,
        "warnings": warnings,
        "durationNs": durationNs,
    }


def pendingOutbox(ctx, payload):
    """Read-only: returns deliberate communications not yet delivered."""
    delivered = _load(ctx.memory, _OUTBOX_DELIVERED, 0)
    last = _load(ctx.memory, _SEQUENCES["outbox"][0], 0)
    episode = _load(ctx.memory, _PROACTIVE)
    entries = [_load(ctx.memory, _itemAddress("outbox", number)[1]) for number in range(delivered + 1, last + 1)]
    return [{**entry, "suppressed": True} if "conversationWorkId" in entry and (
        not episode or episode["workId"] != entry["conversationWorkId"]
        or episode["userSequence"] != _load(ctx.memory, _USER_SEQUENCE, 0)) else entry for entry in entries]


def acknowledgeOutbox(ctx, payload):
    """Records delivery of outgoing communications up to and including one id."""
    payload = _requirePayload(payload, "throughId")
    number = int(_addressOf(payload["throughId"]).rsplit("/o", 1)[1])
    transaction = ctx.memory.openTransaction()
    if number > _load(transaction, _SEQUENCES["outbox"][0], 0):
        transaction.abort()
        raise ValueError("Cannot acknowledge an outbox entry that does not exist.")
    suppressed = set(payload.get("suppressedIds", []))
    for ordinal in range(_load(transaction, _OUTBOX_DELIVERED, 0) + 1, number + 1):
        entry = _load(transaction, _itemAddress("outbox", ordinal)[1])
        if entry.get("experienceId"):
            experience = _load(transaction, _addressOf(entry["experienceId"]))
            skipped = "conversationWorkId" in entry and entry["id"] in suppressed
            transaction.set(_addressOf(experience["id"]), {**experience,
                            "deliveryState": "suppressed" if skipped else "delivered",
                            "acknowledgedAt": _now(payload)})
    if number > _load(transaction, _OUTBOX_DELIVERED, 0):
        transaction.set(_OUTBOX_DELIVERED, number)
    _finishConversation(transaction, _now(payload))
    transaction.commit()
    return {"delivered": number}


# ---------------------------------------------------------------------------
# Debugger state (run-scoped) and breakpoint actions
# ---------------------------------------------------------------------------


class StaleBreakpoint(RuntimeError):
    """A breakpoint action named a pause that is not (or no longer) current."""


def _debugState(ctx, view) -> dict:
    """The debugger state of this ApplicationRun; another run's state means nothing here."""
    runId = ctx.identity.applicationRunId
    stored = _load(view, _DEBUG)
    if isinstance(stored, dict) and stored.get("applicationRunId") == runId:
        stored = dict(stored)
        stored.setdefault("ruleBreakpoints", _settings(ctx)["ruleBreakpointsAtStart"])
        return stored
    settings = _settings(ctx)
    return {
        "applicationRunId": runId,
        "breakpoints": settings["breakpointsAtStart"],
        "ruleBreakpoints": settings["ruleBreakpointsAtStart"],
        "held": False,
        "pause": None,
        "pauseSequence": 0,
    }


def _setDebug(ctx, debug: dict) -> None:
    transaction = ctx.memory.openTransaction()
    transaction.set(_DEBUG, debug)
    transaction.commit()


def _followUpConversation(record: dict) -> list[dict]:
    """The developer's side conversation about a generated response, as sent to the model:
    the prompt as submitted, the model's own response, then the follow-up turns."""
    return [
        {"role": "user", "content": record.get("submittedPrompt") or record["prompt"]},
        {"role": "assistant", "content": record.get("generatedOutput", record.get("rawOutput", ""))},
        *({"role": turn["role"], "content": turn["content"]} for turn in record.get("followUp", [])),
    ]


def _pauseView(ctx, pause: dict) -> dict:
    """A pause as the host shows it: with the paused prompt, raw output or follow-up conversation."""
    record = _load(ctx.memory, _addressOf(pause["inferenceId"])) or {}
    view = {key: pause[key] for key in ("pauseId", "phase", "inferenceId", "workId")}
    view["reason"] = pause.get("reason", "breakpoint")
    if pause["phase"] == "output":
        view["rawOutput"] = record.get("rawOutput")
        view["formatError"] = record.get("formatError")
        view["followUp"] = list(record.get("followUp", []))
    elif pause["phase"] == "follow-up":
        view["conversation"] = _followUpConversation(record) if record else []
        view["message"] = pause.get("message", "")
    else:
        view["prompt"] = record.get("prompt")
    return view


def _pauseValid(ctx, pause: dict) -> bool:
    """A prompt pause needs a prepared inference; output and follow-up pauses a generated one."""
    record = _load(ctx.memory, _addressOf(pause["inferenceId"]))
    expected = "prepared" if pause["phase"] == "prompt" else "generated"
    return (isinstance(record, dict) and record.get("state") == expected
            and _canResume(ctx.memory, record, _now(None)))


def _clearPauseOf(ctx, inferenceId: str) -> None:
    """Clears the pause on one inference (superseded or recorded as interrupted)."""
    debug = _debugState(ctx, ctx.memory)
    pause = debug["pause"]
    if pause is not None and pause["inferenceId"] == inferenceId:
        record = _load(ctx.memory, _addressOf(inferenceId))
        if pause["phase"] == "output" and record.get("formatError"):
            return  # Supersession invalidates effects, but the error still needs acknowledgement.
        _setDebug(ctx, {**debug, "pause": None, "clearedPauseId": pause["pauseId"]})
        _note("breakpointCleared")
        _diagnostic(f"breakpoint on {inferenceId} is stale and was cleared")


def _isRuleWork(inference: dict) -> bool:
    """An inference that writes or changes Minesweeper rules (rule writing, loss review)."""
    return bool(inference.get("inputs", {}).get("ruleWork"))


def _breaksAt(debug: dict, inference: dict) -> str | None:
    """Why the breakpoint stops at this inference: "breakpoint", "rule", or None."""
    if debug["breakpoints"]:
        return "breakpoint"
    if debug.get("ruleBreakpoints") and _isRuleWork(inference):
        return "rule"
    return None


def _pauseAt(ctx, debug: dict, inference: dict, phase: str, reason: str = "breakpoint") -> dict:
    """Pauses at a breakpoint phase; the step then reports idle."""
    sequence = debug["pauseSequence"] + 1
    pause = {
        "pauseId": f"{debug['applicationRunId']}:p{sequence}",
        "phase": phase,
        "inferenceId": inference["id"],
        "workId": inference.get("workId"),
        "continued": False,
        "reason": reason,
    }
    _setDebug(ctx, {**debug, "pause": pause, "pauseSequence": sequence, "clearedPauseId": None})
    where = {"prompt": "before inference", "output": "after generation of",
             "follow-up": "for a follow-up message about"}[phase]
    what = " (rule work)" if reason == "rule" else ""
    _diagnostic(f"paused {where} {inference['id']}{what}")
    _note("paused", pause=_pauseView(ctx, pause))
    return {"next": "idle"}


def changeBreakpoint(ctx, payload):
    """Debugger actions, run as Jobs: mode, pause, continue, replace-prompt, replace-output, hold,
    follow-up, use-reply, accept.

    A pauseId names the pause the action was made against; if it is not the
    current pause the action fails with StaleBreakpoint and changes nothing.
    hold (used by the host to interrupt) pauses before a still prepared
    inference, so the step does not start it again by itself.

    continue: at a prompt pause an "editedPrompt" replaces the prompt first; at
    an output pause an "editedOutput" replaces the response; at a follow-up
    pause "followUp" is the message to send (empty: back to the response).
    follow-up (output pause): a side conversation with the model about its
    response; with "message" it is sent at once. Its turns are kept in the
    inference record and never shown in later prompts. use-reply puts a
    follow-up reply (default the last) in place of the response to act on.
    accept (invalid response only): processes the response without the
    format check, with the lenient reader of the older format.
    """
    payload = _requirePayload(payload, "action")
    action = payload["action"]
    debug = _debugState(ctx, ctx.memory)
    pause = debug["pause"]
    if action == "mode":
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        _setDebug(ctx, {**debug, "breakpoints": enabled})
        _note("breakpoints", enabled=enabled)
        _diagnostic(
            f"breakpoint mode {'on' if enabled else 'off'} (pause before each inference and after each response)"
        )
        return {"breakpoints": enabled}
    if action == "rule-mode":
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false.")
        _setDebug(ctx, {**debug, "ruleBreakpoints": enabled})
        _note("ruleBreakpoints", enabled=enabled)
        _diagnostic(
            f"rule breakpoints {'on' if enabled else 'off'} (pause before and after each inference that writes"
            " or reviews Minesweeper rules)"
        )
        return {"ruleBreakpoints": enabled}
    if action == "pause":
        _setDebug(ctx, {**debug, "held": True})
        _note("held", held=True)
        _diagnostic("paused")
        return {"held": True}
    if action == "hold":
        if pause is not None and pause["phase"] == "follow-up":
            # An interrupted follow-up: stay at the follow-up breakpoint, message kept, nothing sent again.
            if pause.get("continued"):
                stopped = {**pause, "continued": False}
                _setDebug(ctx, {**debug, "pause": stopped})
                _note("pauseChanged", pause=_pauseView(ctx, stopped))
            return {"held": True, "pauseId": pause["pauseId"], "followUp": True}
        if pause is not None and pause["phase"] == "output":
            return {"held": False}
        payload = _requirePayload(payload, "inferenceId")
        record = _load(ctx.memory, _addressOf(payload["inferenceId"]))
        if not (isinstance(record, dict) and record.get("state") == "prepared"
                and _canResume(ctx.memory, record, _now(None))):
            return {"held": False}
        if pause is not None and pause["inferenceId"] == record["id"] and pause["phase"] == "prompt":
            if pause.get("continued"):
                _setDebug(ctx, {**debug, "pause": {**pause, "continued": False}})
            return {"held": True, "pauseId": pause["pauseId"]}
        _pauseAt(ctx, debug, record, "prompt")
        return {"held": True, "pauseId": _debugState(ctx, ctx.memory)["pause"]["pauseId"]}
    if action not in ("continue", "replace-prompt", "replace-output", "retry", "follow-up", "use-reply", "accept"):
        raise ValueError(f"Unknown breakpoint action {action!r}.")
    pauseId = payload.get("pauseId")
    if (pause is None and pauseId is not None and pauseId == debug.get("clearedPauseId")
            and action == "continue" and set(payload) <= {"action", "pauseId"}):
        # Acknowledge a vanished pause without releasing a hold or executing any phase.
        return {"continued": True, "stale": True}
    if pauseId is not None and (pause is None or pause["pauseId"] != pauseId):
        raise StaleBreakpoint("That breakpoint is no longer current.")
    if pause is not None and not _pauseValid(ctx, pause):
        paused = _load(ctx.memory, _addressOf(pause["inferenceId"]))
        if paused and paused["state"] == "generated" and paused.get("formatError"):
            raise StaleBreakpoint("Resume eligible work before repairing this output error.")
        state = "generated" if pause["phase"] == "output" else "prepared"
        if action != "continue" and not (action == "retry" and pause["phase"] != "prompt"):
            raise StaleBreakpoint("The paused inference changed; continue to clear the breakpoint.")
        _acknowledgeSupersededError(ctx, pause)
        _setDebug(ctx, {**debug, "pause": None, "held": False})
        _note("breakpointCleared")
        _note("held", held=False)
        _diagnostic(f"breakpoint on {pause['inferenceId']} is stale (the inference is no longer {state}); cleared")
        return {"continued": True, "stale": True}
    if action in ("follow-up", "use-reply", "accept"):
        return _followUpAction(ctx, debug, pause, action, payload)
    if action == "retry":
        if pause is None or pause["phase"] not in ("output", "follow-up"):
            raise StaleBreakpoint("No generated inference is paused for retry.")
        address = _addressOf(pause["inferenceId"])
        record = _load(ctx.memory, address)
        attemptFields = ("generatedOutput", "rawOutput", "timing", "metrics", "nativeReasoning", "formatError",
                         "startedAt", "generatedAt", "submittedPrompt", "submittedPromptSha256", "replayOptions", "followUp",
                         "acceptedUnchecked")
        attempts = [*record.get("rejectedAttempts", []), {key: record[key] for key in attemptFields if key in record}]
        cleared = {key: value for key, value in record.items() if key not in (*attemptFields, "formatErrorOutputSha256")}
        transaction = ctx.memory.openTransaction()
        transaction.set(address, {**cleared, "state": "prepared", "rejectedAttempts": attempts,
                                  "interventions": [*record["interventions"], {"kind": "output-retry", "by": "developer", "at": _now(payload)}]})
        transaction.commit()
        _setDebug(ctx, {**debug, "held": False, "pause": None})
        _note("breakpointCleared")
        _note("held", held=False)
        return {"retried": True, "inferenceId": record["id"]}
    if action == "continue":
        if pause is not None and pause["phase"] == "follow-up":
            message = payload.get("followUp", "")
            if type(message) is not str:
                raise TypeError("followUp must be a string.")
            if not message.strip():  # nothing to send: back to the response
                _pauseAt(ctx, debug, _load(ctx.memory, _addressOf(pause["inferenceId"])), "output",
                         pause.get("reason", "breakpoint"))
                return {"continued": False, "back": True}
            _setDebug(ctx, {**debug, "held": False, "pause": {**pause, "continued": True, "message": message}})
            _note("held", held=False)
            return {"continued": True, "followUp": True}
        if "editedPrompt" in payload:
            if pauseId is None or pause is None or pause["phase"] != "prompt":
                raise StaleBreakpoint("Select the current prompt breakpoint to continue with an edited prompt.")
            record = _load(ctx.memory, _addressOf(pause["inferenceId"]))
            if payload["editedPrompt"] != record["prompt"]:
                replacePrompt(ctx, {"inferenceId": record["id"], "prompt": payload["editedPrompt"]})
                _diagnostic(f"prompt of {record['id']} replaced by developer")
        if "editedOutput" in payload:
            if pauseId is None or pause is None or pause["phase"] != "output":
                raise StaleBreakpoint("Select the current output breakpoint to continue with edits.")
            record = _load(ctx.memory, _addressOf(pause["inferenceId"]))
            if payload["editedOutput"] != record["rawOutput"]:
                replaceOutput(ctx, {"inferenceId": record["id"], "rawOutput": payload["editedOutput"]})
        _setDebug(ctx, {**debug, "held": False, "pause": None if pause is None else {**pause, "continued": True}})
        _note("held", held=False)
        return {"continued": True}
    if action == "replace-output":
        if pause is None or pause["phase"] != "output":
            raise StaleBreakpoint("No inference is paused after generation.")
        replaceOutput(ctx, {"inferenceId": pause["inferenceId"], "rawOutput": _requirePayload(payload, "text")["text"]})
        _diagnostic(f"output of {pause['inferenceId']} replaced by developer")
        _note("pauseChanged", pause=_pauseView(ctx, pause))
        return {"replaced": "output"}
    if pause is None:
        raise StaleBreakpoint("No inference is paused.")
    if pause["phase"] == "output":
        raise StaleBreakpoint("The paused inference has already run; its prompt cannot be replaced.")
    replacePrompt(ctx, {"inferenceId": pause["inferenceId"], "prompt": _requirePayload(payload, "text")["text"]})
    _diagnostic(f"prompt of {pause['inferenceId']} replaced by developer")
    _note("pauseChanged", pause=_pauseView(ctx, pause))
    return {"replaced": "prompt"}


def _followUpAction(ctx, debug: dict, pause: dict | None, action: str, payload: dict) -> dict:
    """follow-up, use-reply and accept: all act on the response paused after generation."""
    if pause is None or pause["phase"] != "output":
        raise StaleBreakpoint("No response is paused after generation.")
    address = _addressOf(pause["inferenceId"])
    record = _load(ctx.memory, address)
    reason = pause.get("reason", "breakpoint")
    if action == "follow-up":
        message = payload.get("message")
        if message is not None and (type(message) is not str or not message.strip()):
            raise ValueError("A follow-up message needs text.")
        _pauseAt(ctx, debug, record, "follow-up", reason)
        if message is None:
            return {"followUp": "opened"}
        current = _debugState(ctx, ctx.memory)
        _setDebug(ctx, {**current, "held": False, "pause": {**current["pause"], "continued": True, "message": message}})
        _note("held", held=False)
        return {"followUp": "sent"}
    if action == "use-reply":
        replies = [turn["content"] for turn in record.get("followUp", []) if turn["role"] == "assistant"]
        if not replies:
            raise ValueError("There is no follow-up reply to use.")
        index = payload.get("index", len(replies) - 1)
        if type(index) is not int or not 0 <= index < len(replies):
            raise ValueError(f"index must be 0 to {len(replies) - 1}.")
        replaceOutput(ctx, {"inferenceId": record["id"], "rawOutput": replies[index]})
        _diagnostic(f"follow-up reply {index + 1} of {record['id']} is now the response to act on")
        _note("pauseChanged", pause=_pauseView(ctx, pause))
        return {"replaced": "output", "reply": index}
    # accept
    if "editedOutput" in payload and payload["editedOutput"] != record["rawOutput"]:
        replaceOutput(ctx, {"inferenceId": record["id"], "rawOutput": payload["editedOutput"]})
        record = _load(ctx.memory, address)
    try:
        interpretResult(record["rawOutput"], contract=record.get("resultContract", LEGACY_RESULT_CONTRACT))
    except ThinkingFormatError:
        pass
    else:
        raise ValueError("The response is valid; use Continue.")
    transaction = ctx.memory.openTransaction()
    transaction.set(address, {**record, "acceptedUnchecked": True, "interventions": [
        *record["interventions"], {"kind": "accepted-unchecked", "by": "developer", "at": _now(payload),
                                   "outputSha256": _sha256(record["rawOutput"])}]})
    transaction.commit()
    _diagnostic(f"response of {record['id']} accepted without the format check")
    _setDebug(ctx, {**debug, "held": False, "pause": {**pause, "continued": True}})
    _note("held", held=False)
    return {"continued": True, "accepted": True}


def _stepFollowUp(ctx, debug: dict, pause: dict, record: dict) -> dict:
    """Sends the developer's follow-up message with the whole conversation so far, then
    pauses at the response again. Nothing in the reply is acted on unless the developer
    uses it; the turns stay in the inference record only."""
    _requireCurrent(ctx.memory, record, _now(None))
    message = pause["message"]
    # Back to a not-continued follow-up pause first: a cancelled call leaves it there, message kept.
    _setDebug(ctx, {**debug, "pause": {**pause, "continued": False}})
    settings = _settings(ctx)
    model = record.get("model") or _selectedModel(ctx, ctx.memory)
    managed = _managedModels(ctx) is not None
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    conversation = [*_followUpConversation(record), {"role": "user", "content": message}]
    query = LlmMessages(tuple(LlmMessage(turn["role"], turn["content"]) for turn in conversation)).toQuery()
    askedAt = _now(None)

    def observe(event):
        if link is not None and event.eventType == "delta":
            link.appendPartial(event.text)

    if link is not None:
        scope = currentExecutionScope()
        link.beginInference(record["id"], None if scope is None else scope.jobId)
    try:
        if managed:
            _ensureModel(ctx, settings["providerName"], model)
        result = ctx.llm.run(
            providerName=settings["providerName"],
            model=model,
            providerOptions=settings["providerOptions"],
            query=query,
            streamObserver=observe,
            **({"context": FreshContext()} if managed else {}),
        )
    except ExecutionCancelled:
        raise
    except Exception as error:  # noqa: BLE001 - shown to the developer; the follow-up can be sent again.
        _diagnostic(f"follow-up about {record['id']} failed: {type(error).__qualname__}: {error}")
        return {"next": "idle"}
    finally:
        if link is not None:
            link.endInference()
    answeredAt = _now(None)
    turns = [*record.get("followUp", []), {"role": "user", "content": message, "at": askedAt},
             {"role": "assistant", "content": result.rawText, "at": answeredAt, "model": model}]
    transaction = ctx.memory.openTransaction()
    transaction.set(_addressOf(record["id"]), {**record, "followUp": turns, "interventions": [
        *record["interventions"], {"kind": "follow-up", "by": "developer", "at": askedAt}]})
    transaction.commit()
    return _pauseAt(ctx, _debugState(ctx, ctx.memory), _load(ctx.memory, _addressOf(record["id"])), "output",
                    pause.get("reason", "breakpoint"))


def describeDebugger(ctx, payload):
    """Read-only: this run's debugger state, with the current pause as the host shows it."""
    debug = _debugState(ctx, ctx.memory)
    pause = debug["pause"]
    return {
        "applicationRunId": debug["applicationRunId"],
        "breakpoints": debug["breakpoints"],
        "ruleBreakpoints": debug["ruleBreakpoints"],
        "held": debug["held"],
        "pause": None if pause is None else _pauseView(ctx, pause),
        "continued": bool(pause and pause.get("continued")),
    }


# ---------------------------------------------------------------------------
# The declared step (aiBuddy.step@1)
# ---------------------------------------------------------------------------


def _findInference(view, state: str):
    """The latest inference of an open undertaking that is in state, or None."""
    for work in _openWork(view):
        last = _lastInference(view, work)
        if last is not None and last["state"] == state and _canResume(view, last, _now(None)):
            return last
    return None


def nextDueAt(view, now: str) -> str | None:
    """The earliest future time at which scheduling can change by itself, or None.

    notBefore of open, not suspended undertakings (periodic checks and
    intentions included) and the expiry of unstarted ones.
    """
    times = []
    composingUntil = _compositionUntil(view, now)
    if composingUntil and _lifecycle(view)["state"] == "active":
        times.append(composingUntil)
    episode = _load(view, _PROACTIVE)
    if episode and episode["state"] == "waiting" and _lifecycle(view)["state"] == "active" and not composingUntil:
        if episode.get("nextAt") and _secondsBetween(now, episode["nextAt"]) > 0:
            times.append(episode["nextAt"])
    for work in _openWork(view):
        if work["state"] == "suspended":
            continue
        if work["notBefore"] and _secondsBetween(now, work["notBefore"]) > 0:
            times.append(work["notBefore"])
        if work["startedAt"] is None and work["expiresAt"] and _secondsBetween(now, work["expiresAt"]) > 0:
            times.append(work["expiresAt"])
    return min(times, key=_parseTime) if times else None


def _idle(ctx, now: str) -> dict:
    due = nextDueAt(ctx.memory, now)
    if _pressure():
        retry = _shift(now, 60)
        if due is None or _parseTime(retry) < _parseTime(due):
            due = retry
    return {"next": "idle"} if due is None else {"next": "at", "at": _parseTime(due).isoformat()}


def _stepExecute(ctx, inference: dict, now: str) -> dict:
    if _work(ctx.memory, inference["workId"])["kind"] == "initiate-conversation" and _compositionUntil(ctx.memory, now):
        return _idle(ctx, now)
    result = executeInference(ctx, {"inferenceId": inference["id"], "now": now})
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    partial = "" if link is None else link.partialText(inference["id"])
    record = _load(ctx.memory, _addressOf(inference["id"]))
    _note(
        "executed",
        inferenceId=inference["id"],
        workId=inference.get("workId"),
        result=result,
        record=record,
        partial=partial,
    )
    return {"next": "now"}


def _stepProcess(ctx, inference: dict, now: str) -> dict:
    if _work(ctx.memory, inference["workId"])["kind"] == "initiate-conversation" and _compositionUntil(ctx.memory, now):
        return _idle(ctx, now)
    result = processInference(ctx, {"inferenceId": inference["id"], "now": now})
    if result.get("formatInvalid"):
        return {"next": "idle"}
    record = _load(ctx.memory, _addressOf(inference["id"]))
    _note(
        "processed",
        inferenceId=inference["id"],
        workId=inference.get("workId"),
        result=result,
        record=record,
        outbox=pendingOutbox(ctx, None),
    )
    return {"next": "now"}


def _acknowledgeSupersededError(ctx, pause):
    if _load(ctx.memory, _PENDING_ERROR_ACK) == pause["inferenceId"]:
        transaction = ctx.memory.openTransaction()
        transaction.set(_PENDING_ERROR_ACK, None)
        transaction.commit()


def stepApplication(ctx, payload):
    """The declared step: one phase per call, then a directive for the executor.

    Order: a pause that was continued (its phase), a generated inference
    (unless held by the output breakpoint), a prepared one (unless held by
    the prompt breakpoint), then preparation of the next one. "now" after
    progress; "idle" at a breakpoint, while the developer holds AI Buddy, or
    with nothing eligible and nothing due; "at" the next due time.
    """
    now = _now(None)
    held = _pressure()
    if held != ctx.link.reserveHeld:
        ctx.link.reserveHeld = held
        _diagnostic("Disk reserve reached or free space unavailable. Optional work held. See /budget."
                    if held else "Disk reserve available. Optional work eligible again.")
    debug = _debugState(ctx, ctx.memory)
    if debug["held"]:
        return {"next": "idle"}
    pause = debug["pause"]
    if pause is not None:
        if not pause.get("continued"):
            return {"next": "idle"}
        if pause["phase"] == "follow-up" and _pauseValid(ctx, pause):
            return _stepFollowUp(ctx, debug, pause, _load(ctx.memory, _addressOf(pause["inferenceId"])))
        _setDebug(ctx, {**debug, "pause": None})
        _note("breakpointCleared")
        if not _pauseValid(ctx, pause):
            _acknowledgeSupersededError(ctx, pause)
            _diagnostic(f"breakpoint on {pause['inferenceId']} is stale; cleared, continuing")
            return {"next": "now"}
        record = _load(ctx.memory, _addressOf(pause["inferenceId"]))
        if pause["phase"] == "output":
            return _stepProcess(ctx, record, now)
        return _stepExecute(ctx, record, now)
    pendingError = _load(ctx.memory, _PENDING_ERROR_ACK)
    if pendingError is not None:
        return _pauseAt(ctx, debug, _load(ctx.memory, _addressOf(pendingError)), "output")
    # Reopen saved format errors before scheduling, even during draft composition.
    for work in _openWork(ctx.memory):
        record = _lastInference(ctx.memory, work)
        if record and record["state"] == "generated" and record.get("formatError"):
            return _pauseAt(ctx, debug, record, "output")
    generated = _findInference(ctx.memory, "generated")
    if generated is not None:
        reason = _breaksAt(debug, generated)
        if reason:
            return _pauseAt(ctx, debug, generated, "output", reason)
        return _stepProcess(ctx, generated, now)
    prepared = _findInference(ctx.memory, "prepared")
    if prepared is not None:
        reason = _breaksAt(debug, prepared)
        if reason:
            return _pauseAt(ctx, debug, prepared, "prompt", reason)
        return _stepExecute(ctx, prepared, now)
    result = prepareCycle(ctx, {"now": now})
    _note("prepared", result=result)
    if result.get("idle"):
        return _idle(ctx, now)
    return {"next": "now"}


# ---------------------------------------------------------------------------
# HostLink: the in-memory connection to the host adapter (never saved)
# ---------------------------------------------------------------------------

_LINKS: dict = {}  # codeEntryInstanceId -> HostLink of this loaded CodeEntry


class HostLink:
    """Run-scoped, in-memory connection between this CodeEntry and its host adapter.

    Batches: every non-inspection AI Buddy invocation publishes one batch
    when it ends, also when it raises: its Job id, capability, outcome, the
    events it noted and, for the step, the directive. A batch describes work
    whose Job has not committed yet. A step batch that changed state carries
    a token; the next invocation publishes a confirmation record for it
    ({"kind": "confirmation", "token", "committed"}), see the module notes.

    Order: every record gets the next sequence number, and listeners are
    called under the link lock, so each listener sees records in sequence
    order. attach() replays the kept records to the new listener first, under
    the same lock, so no newer record can overtake them. Listeners run on the
    thread that publishes (executor worker inside a Job, or an inspection
    reader) and must only take note: never block, never call back into AI
    Buddy. The last BACKLOG records are kept.

    Streaming: the running inference's partial output and the Job streaming it.

    Services: what onApplicationRun obtained for the launcher (frontend
    channel and connection); sealed after the hook.
    """

    BACKLOG = 256

    def __init__(self, applicationRunId: str) -> None:
        self.applicationRunId = applicationRunId
        self._lock = threading.Lock()
        self._batches: deque = deque(maxlen=self.BACKLOG)
        self._sequence = 0
        self._tokens = 0
        self._pendingToken: int | None = None
        self._listeners: list = []
        self._services: dict = {}
        self._sealed = False
        self._inferenceId: str | None = None
        self._jobId: str | None = None
        self._running = False
        self._fragments: list[str] = []
        self.listenerFailures = 0
        self.lastBundleBytes = 0
        self.budgetPolicy = (0, None)
        self.reserveHeld = False
        self.activity = {"logicalReads": 0, "materialTextBytesRead": 0, "inferenceBytesStaged": 0,
                         "unmeasuredInferenceWrites": 0}
        self.pendingPrompt = None
        self.indexLock = threading.Lock()
        self.indexGeneration = 0
        self.indexedRetrieval = False
        self.lexicalIndex = None
        self.watchLock = threading.RLock()
        self.watchEnabled = False
        self.watchGeneration = 0
        self.watchSaveBlocked = False

    def promptWatchPlan(self):
        with self.watchLock:
            bundle = self.promptBundle
            return (_promptIdentity(bundle), list(bundle.configurationSources["watchPaths"]),
                    copy.deepcopy(_diskPromptBundle(bundle).watchInputs),
                    self.watchEnabled, self.watchGeneration, self.watchSaveBlocked)

    def observePromptWatch(self, io, paths):
        return _observePromptWatch(io, paths)

    # records --------------------------------------------------------------
    def attach(self, listener) -> int:
        """Replays the kept records to listener, then adds it; returns how many were replayed."""
        with self._lock:
            kept = list(self._batches)
            for batch in kept:
                self._call(listener, batch)
            self._listeners.append(listener)
            return len(kept)

    def detach(self, listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    @property
    def sequence(self) -> int:
        """Sequence number of the latest record."""
        with self._lock:
            return self._sequence

    def publish(self, batch: dict) -> None:
        with self._lock:
            self._publishLocked(batch)

    def _publishLocked(self, batch: dict) -> None:
        self._sequence += 1
        batch["sequence"] = self._sequence
        self._batches.append(batch)
        for listener in self._listeners:
            self._call(listener, batch)

    def _call(self, listener, batch: dict) -> None:
        try:
            listener(batch)
        except Exception:  # noqa: BLE001 - a host listener never fails AI Buddy work.
            self.listenerFailures += 1

    # commit evidence --------------------------------------------------------
    def reserveToken(self) -> int:
        """A fresh token for the step batch being finished (see the module notes)."""
        with self._lock:
            self._tokens += 1
            return self._tokens

    def publishPending(self, batch: dict) -> None:
        """Publishes a step batch whose commit must be confirmed by the next invocation."""
        with self._lock:
            self._pendingToken = batch["token"]
            self._publishLocked(batch)

    def resolve(self, committed) -> None:
        """Called at the start of every outermost invocation, under the run lane: the pending
        token was committed exactly when the committed evidence names it."""
        with self._lock:
            token, self._pendingToken = self._pendingToken, None
            if token is None:
                return
            ok = (
                isinstance(committed, dict)
                and committed.get("applicationRunId") == self.applicationRunId
                and committed.get("token") == token
            )
            self._publishLocked({"kind": "confirmation", "token": token, "committed": ok})

    def resolvePrompt(self, committed) -> None:
        """Publish the staged snapshot only after the actual Job is accepted."""
        with self.watchLock:
            if self.pendingPrompt is not None:
                marker, candidate = self.pendingPrompt
                self.pendingPrompt = None
                if committed == marker:
                    self.promptBundle = candidate

    # streaming ------------------------------------------------------------
    def beginInference(self, inferenceId: str, jobId: str | None = None) -> None:
        with self._lock:
            self._inferenceId, self._jobId, self._running, self._fragments = inferenceId, jobId, True, []

    def appendPartial(self, text: str) -> None:
        with self._lock:
            self._fragments.append(text)

    def endInference(self) -> None:
        with self._lock:
            self._running = False

    @property
    def runningInference(self) -> str | None:
        """Id of the inference streaming now, or None."""
        with self._lock:
            return self._inferenceId if self._running else None

    @property
    def streaming(self) -> tuple[str, str | None] | None:
        """(inferenceId, jobId of the step streaming it) while an inference streams, else None."""
        with self._lock:
            return (self._inferenceId, self._jobId) if self._running else None

    def partialText(self, inferenceId: str | None = None) -> str:
        """Partial output of the latest (or the named) inference, so far."""
        with self._lock:
            if inferenceId is not None and inferenceId != self._inferenceId:
                return ""
            return "".join(self._fragments)

    # services -------------------------------------------------------------
    def provide(self, name: str, value) -> None:
        with self._lock:
            if self._sealed:
                raise RuntimeError("HostLink services are sealed.")
            self._services[name] = value

    def seal(self) -> None:
        with self._lock:
            self._sealed = True

    def service(self, name: str):
        """A service obtained by onApplicationRun, or None."""
        with self._lock:
            return self._services.get(name)


def describeHostLink(ctx, payload):
    """Read-only: this run's HostLink (an in-memory handle; nothing is changed)."""
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    if link is None:
        raise RuntimeError("AI Buddy has no HostLink for this run.")
    return link


def describeHostStart(ctx, payload):
    """Read-only: one consistent starting point for a host adapter.

    The debugger state, the committed delivery watermark and the undelivered
    communication, all from the same committed view, and the HostLink
    sequence at that moment: records up to it are already reflected here.
    """
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    return {
        "debugger": describeDebugger(ctx, None),
        "delivered": _load(ctx.memory, _OUTBOX_DELIVERED, 0),
        "pending": pendingOutbox(ctx, None),
        "inactive": _lifecycle(ctx.memory)["state"] == "inactive",
        "userSequence": _load(ctx.memory, _USER_SEQUENCE, 0),
        "composingUntil": _compositionUntil(ctx.memory, _now(None)),
        "sequence": 0 if link is None else link.sequence,
    }


def confirmHost(ctx, payload):
    """Read-only: an invocation that lets a pending step confirmation be published (the
    guard does it before every invocation); returns the HostLink sequence."""
    link = _LINKS.get(ctx.identity.codeEntryInstanceId)
    return {"sequence": 0 if link is None else link.sequence}


# ---------------------------------------------------------------------------
# Capabilities: developer inspection and intervention
# ---------------------------------------------------------------------------


def _replayOptions(options):
    """Only store known generation controls in browser-visible records."""
    allowed = {"temperature", "maxTokens", "timeoutSeconds", "seed", "topP", "topK",
               "minP", "repeatPenalty", "stop", "reasoningFormat", "reasoningEffort", "chatTemplateKwargs"}
    if options.keys() - allowed:
        return None
    return copy.deepcopy(options)


_LAB_CONTROLS = frozenset({
    "temperature", "maxTokens", "timeoutSeconds", "seed", "topP", "topK", "minP", "repeatPenalty",
})


def _labControls(options):
    return {key: value for key, value in options.items() if key in _LAB_CONTROLS and type(value) in (int, float)}


def laboratoryDefaults(ctx, payload):
    """Expose only editable numeric settings for submissions without recorded options."""
    return _labControls(_settings(ctx)["providerOptions"])


def _experimentOptions(base, overrides):
    if not isinstance(overrides, dict) or overrides.keys() - _LAB_CONTROLS:
        raise ValueError("Expected an object containing only editable generation controls.")
    options = copy.deepcopy(base)
    for key, value in overrides.items():
        if value is None:
            options.pop(key, None)
            continue
        if key in ("seed", "maxTokens", "topK"):
            valid = type(value) is int and abs(value) <= 2**53 - 1 and (key == "seed" or value > 0)
        elif type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max:
            valid = False
        elif key in ("topP", "minP"):
            valid = 0 <= value <= 1
        else:
            valid = value >= 0 if key == "temperature" else value > 0
        if not valid:
            raise ValueError(f"Invalid generation control: {key}.")
        options[key] = value
    return options


def replayInference(ctx, payload):
    """Generate once using the unchanged submission and its original options when available."""
    return _runLaboratory(ctx, payload, edited=False)


def experimentInference(ctx, payload):
    """Use a transient draft while retaining the historical submission as the identity check."""
    return _runLaboratory(ctx, payload, edited=True)


def _previewResult(record, output, kind):
    """Parse a fresh generation. A historic developer override never waives format checks."""
    contract = record.get("resultContract", LEGACY_RESULT_CONTRACT)
    preview = {"contract": contract, "actions": [], "warnings": []}
    try:
        parsed = interpretResult(output, contract=contract)
    except ThinkingFormatError as error:
        return {**preview, "status": "invalid", "error": str(error)}
    except ValueError as error:
        return {**preview, "status": "unavailable", "error": str(error)}

    warnings = preview["warnings"]
    warnings.extend(parsed["warnings"])
    preview.update(thinking=parsed["thinking"], nativeArtifacts=parsed.get("nativeReasoningArtifacts", False))
    if not kind:
        return {**preview, "status": "unavailable", "error": "Original work type unavailable."}
    if record.get("rendering") is None:
        warnings.append("No recorded action list. Using legacy restrictions.")
    filtered = parsed.copy()  # The shared filter replaces groups, never edits their contents.
    try:
        _filterOfferedActions(record, kind, filtered, warnings)
    except (RuntimeError, KeyError, TypeError, AttributeError) as error:
        return {**preview, "status": "unavailable", "error": f"Cannot check recorded permissions: {error}"}

    def add(tag, value, reason):
        preview["actions"].append({"tag": tag, "value": value, "ignoredBecause": reason})

    inputs = record.get("inputs") or {}
    passive = kind in _PASSIVE_INFERENCE
    for tag in _ACTION_TAGS:
        key = {"say": "communications", "recall": "recalls"}.get(tag, tag)
        if not parsed[key]:
            continue
        reason = None
        if passive and tag not in _PASSIVE_ALLOWED[kind]:
            reason = "Unavailable in this passive activity"
        elif not filtered[key]:
            reason = "Not offered"
        elif not passive and tag in ("react", "candidate"):
            reason = "Passive processing only"
        elif tag in ("recall", "continue") and not inputs.get("recallOffered", True):
            reason = "Continuation unavailable"
        for value in parsed[key]:
            add(tag, value, reason)
    permittedMoves = {move["op"] for move in filtered["gameMoves"]}
    for move in parsed["gameMoves"]:
        reason = None
        if passive or not inputs.get("gameMovesAvailable"):
            reason = "Game moves unavailable"
        elif move["op"] not in permittedMoves:
            reason = "Not offered"
        add(move["op"], move["cell"], reason)
    return {**preview, "status": "parsed"}


def _laboratoryUsage(metadata):
    """Keep usage distinct from llama.cpp timing counts, especially with prompt caching."""
    usage = metadata.get("usage") if isinstance(metadata, Mapping) else None
    if not isinstance(usage, Mapping):
        return {}
    counts = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if type(value) is int and 0 <= value <= 2**53 - 1:
            counts[key] = value
    return counts


class _LaboratoryBudget:
    """One explicit Laboratory Job. Count complete prompts under the selected profile."""

    def __init__(self, ctx, request):
        if ctx.inspection:
            raise ValueError("Token packing requires a Laboratory Job.")
        _requirePayload(request, "outputTokens", "marginTokens")
        if set(request) - {"contextTokens", "outputTokens", "marginTokens"}:
            raise ValueError("Unknown token budget field.")
        for key, value in request.items():
            if type(value) is not int or not (0 if key == "marginTokens" else 1) <= value <= 2**31 - 1:
                raise ValueError("Use positive integer token counts and a nonnegative margin.")
        self.ctx = ctx
        settings = _settings(ctx)
        self.provider = settings["providerName"]
        self.model = _selectedModel(ctx, ctx.memory)
        self.managed = _managedModels(ctx) is not None
        self.options = _experimentOptions(settings["providerOptions"], {"maxTokens": request["outputTokens"]})
        config = ctx.config.get("llamaCpp", {})
        entry = config["models"][self.model] if self.managed else {}
        window = entry.get("contextWindowTokens", config.get("contextWindowTokens"))
        slots = entry.get("parallelSlots", config.get("parallelSlots", 1)) if self.managed else 1
        if type(slots) is not int or slots < 1:
            raise ValueError("Invalid managed parallel slot count.")
        if self.managed and settings["nativeReasoning"] == "off" and entry.get(
                "serverReasoning", config.get("serverReasoning")) == "on":
            raise ValueError("Selected model explicitly enables server reasoning.")
        ceiling = window // slots if type(window) is int and window > 0 else None
        context = request.get("contextTokens", ceiling)
        if context is None:
            raise ValueError("Enter the per-request context size. No model context is configured.")
        if ceiling is not None and context > ceiling:
            raise ValueError(f"Context exceeds the configured per-slot allowance of {ceiling} tokens.")
        self.limit = context - request["outputTokens"] - request["marginTokens"]
        if self.limit <= 0:
            raise ValueError("Leave positive input space after output and margin.")
        self.counts = {}
        self.report = {**request, "contextTokens": context, "configuredPerSlot": ceiling, "slots": slots,
                       "provider": self.provider, "model": self.model, "inputLimit": self.limit,
                       "source": "manual" if "contextTokens" in request else "configured",
                       "attempts": [], "estimatorCalls": 0, "skippedPrefixes": 0}

    def count(self, prompt):
        digest = _sha256(prompt)
        if digest not in self.counts:
            if self.managed and not self.counts:
                _ensureModel(self.ctx, self.provider, self.model)
            tokens = self.ctx.llm.estimateInputTokens(
                providerName=self.provider, model=self.model, providerOptions=copy.deepcopy(self.options),
                query=LlmQuery(formatId="text/plain", payload=prompt))
            if type(tokens) is not int or tokens < 0:
                raise ValueError("Provider returned an invalid input-token estimate.")
            self.counts[digest] = tokens
            self.report["estimatorCalls"] = len(self.counts)
        return self.counts[digest]


def packLaboratorySource(ctx, payload):
    """Provider access is explicit and serialized. Never generate or apply the proposed prompt."""
    _requirePayload(payload, "comparison", "budget")
    budget = _LaboratoryBudget(ctx, payload["budget"])
    return _laboratorySource(ctx, {k: v for k, v in payload.items() if k != "budget"}, budget)


def laboratorySource(ctx, payload):
    """List actual work or capture one fresh rendering without reserving any state."""
    return _laboratorySource(ctx, payload, None)


def _laboratorySource(ctx, payload, budget):
    _requirePayload(payload)
    if not payload:
        return {"openWork": _previewWorkList(ctx.memory)}
    started = time.perf_counter_ns()
    study = {"options": _comparisonOptions(payload["comparison"]), "budget": budget} if "comparison" in payload else None
    if set(payload) - {"composer", "comparison"} not in ({"workId"}, {"text"}):
        raise ValueError("Select work or provide one hypothetical message.")
    text = payload.get("text")
    if "text" in payload and (type(text) is not str or not text.strip()):
        raise ValueError("Enter a hypothetical message.")
    if "composer" in payload:
        composer = _requirePayload(payload["composer"], "expected", "overrides")
        if set(composer) != {"expected", "overrides"}:
            raise ValueError("Unexpected Laboratory composer fields.")
        preview = _previewComposerRequest(ctx, {**composer, "workId": payload.get("workId")}, hypothetical=text, study=study)
    else:
        preview = _previewPrompt(ctx, payload.get("workId"), hypothetical=text, fresh=True, study=study)
    if not preview["available"]:
        return {"available": False, "reason": preview["reason"]}
    result = _capturePreview(ctx, preview, payload, text)
    if study is not None:
        report = study["report"]
        prompt, rendering, inputs = study["rendered"]
        alternate = {**preview, "prompt": prompt, "promptSha256": _sha256(prompt),
                     "inputs": inputs, "rendering": rendering}
        if report["fitsBudget"]:
            result["challenger"] = _capturePreview(ctx, alternate, payload, text)
        if budget:
            for capture in (result, result.get("challenger")):
                if capture:
                    capture["controls"]["maxTokens"] = budget.report["outputTokens"]
        result["comparison"] = {**report, "totalNs": time.perf_counter_ns() - started,
                                "logicalReads": ctx.cost["logicalReads"],
                                "materialTextBytesRead": ctx.cost["materialTextBytesRead"]}
    return result


def _capturePreview(ctx, preview, payload, text):
    settings = _settings(ctx)
    configuration = preview.get("draftConfiguration", preview["activeConfiguration"])
    inputs = preview["inputs"]
    rendering = preview["rendering"]
    # Only the parser's historical evidence crosses back into a generation request.
    evidence = {"kind": preview["workKind"], "offered": rendering["offeredActions"],
                "recall": inputs.get("recallOffered", True), "moves": inputs.get("gameMovesAvailable", False),
                "provider": settings["providerName"], "model": _selectedModel(ctx, ctx.memory),
                "policy": settings["nativeReasoning"], "contract": RESULT_CONTRACT,
                "composerDraft": "composer" in payload, "digest": preview["promptSha256"], "observedAt": preview["observedAt"],
                "workId": preview["workId"] if text is None else None,
                "configurationSha256": configuration["configurationSha256"]}
    return {"available": True, "prompt": preview["prompt"], "snapshot": evidence,
            "controls": _labControls(settings["providerOptions"]), "observedAt": preview["observedAt"],
            "workId": preview["workId"] if text is None else None, "inputs": inputs, "rendering": rendering,
            "configurationSha256": configuration["configurationSha256"]}


def runLaboratorySnapshot(ctx, payload):
    """Browser-supplied evidence affects preview labels only, never provider configuration or actions."""
    snapshot = _requirePayload(payload, "snapshot", "prompt", "overrides")["snapshot"]
    if set(payload) - {"experimentalModel"} != {"snapshot", "prompt", "overrides"} or not isinstance(snapshot, dict):
        raise ValueError("Invalid snapshot request.")
    offered = snapshot.get("offered")
    if (not isinstance(snapshot.get("digest"), str) or not re.fullmatch(r"[a-f0-9]{64}", snapshot["digest"])
            or snapshot.get("contract") != RESULT_CONTRACT or type(snapshot.get("kind")) is not str
            or snapshot["kind"] not in ACTIVITIES or not isinstance(offered, list)
            or not all(type(tag) is str for tag in offered)
            or type(snapshot.get("recall")) is not bool or type(snapshot.get("moves")) is not bool
            or "model" not in snapshot or snapshot.get("policy") != _settings(ctx)["nativeReasoning"]):
        raise ValueError("Invalid or incompatible Laboratory snapshot. Capture a new prompt.")
    record = {"provider": snapshot.get("provider"), "model": snapshot["model"], "purpose": snapshot["kind"],
              "resultContract": RESULT_CONTRACT, "rendering": {"contract": RENDER_CONTRACT, "offeredActions": offered},
              "inputs": {"recallOffered": snapshot["recall"], "gameMovesAvailable": snapshot["moves"]}}
    return _generateLaboratory(ctx, record, payload, edited=True)


def _runLaboratory(ctx, payload, *, edited):
    identifier = _requirePayload(payload, "id")["id"]
    address = _addressOf(identifier)
    fields = {"id", "submittedPromptSha256"}
    if edited:
        fields.update(("prompt", "overrides"))
        if "experimentalModel" in payload:
            fields.add("experimentalModel")
    if identifier[0] != "i" or set(payload) != fields:
        raise ValueError("Invalid Laboratory request fields or inference ID.")
    record = _load(ctx.memory, address) or {}
    prompt = record.get("submittedPrompt")
    if (not isinstance(prompt, str) or not isinstance(record.get("generatedOutput"), str)
            or record.get("submittedPromptSha256") != _sha256(prompt)
            or payload["submittedPromptSha256"] != record["submittedPromptSha256"]):
        raise ValueError("Submission unavailable or changed. Reopen the inference.")
    return _generateLaboratory(ctx, record, payload, edited=edited)


def _generateLaboratory(ctx, record, payload, *, edited):
    prompt = record.get("submittedPrompt")
    settings = _settings(ctx)
    provider = settings["providerName"]
    selected = _selectedModel(ctx, ctx.memory)
    catalog = _managedModels(ctx)
    managed = catalog is not None
    if record.get("provider") != provider or "model" not in record:
        raise ValueError("Select the original provider before replaying.")
    model = selected
    if edited and "experimentalModel" in payload:
        model = payload["experimentalModel"]
        if not managed or type(model) is not str or model not in catalog:
            raise ValueError("Select a model from the managed catalog.")
    elif record["model"] != selected:
        raise ValueError("Select the original provider and model before replaying.")
    options = record.get("replayOptions")
    if options is None:
        options = settings["providerOptions"]
    elif record.get("nativeReasoning", {}).get("policy") != settings["nativeReasoning"]:
        raise ValueError("Restore the original native reasoning policy before replaying.")
    if edited:
        prompt = payload["prompt"]
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Experimental prompt must contain text.")
        options = _experimentOptions(options, payload["overrides"])
    if managed:
        llama = ctx.config["llamaCpp"]
        entry = llama["models"][model]
        if settings["nativeReasoning"] == "off" and entry.get("serverReasoning", llama.get("serverReasoning")) == "on":
            raise ValueError("Selected model explicitly enables server reasoning.")

    firstNs = firstKind = None

    def observe(event):
        # Record latency only. Never forward fragments to the HostLink or retain native reasoning.
        nonlocal firstNs, firstKind
        if firstNs is not None or event.eventType != "delta":
            return
        reasoning = event.metadata.get("llamaCppReasoning")
        hasReasoning = isinstance(reasoning, Mapping) and bool(reasoning.get("content"))
        if event.text or hasReasoning:
            firstNs = max(0, time.monotonic_ns() - startedNs)
            firstKind = "reasoning" if hasReasoning else "content"

    try:
        if managed:
            _ensureModel(ctx, provider, model)
        startedNs = time.monotonic_ns()
        result = ctx.llm.run(
            providerName=provider, model=model, providerOptions=copy.deepcopy(options),
            query=LlmQuery(formatId="text/plain", payload=prompt),
            streamObserver=observe,
            **({"context": FreshContext()} if managed else {}),
        )
    finally:
        if managed and model != selected:
            try:
                _ensureModel(ctx, provider, selected)
            except Exception as error:
                raise RuntimeError(f"Could not restore Buddy's managed model {selected!r}: {error}") from error
    kind = record.get("purpose")
    if kind == "continuation" or not kind:
        # Continuations may belong to proactive work. Only read the immutable work type.
        workId = record.get("workId")
        kind = None
        if isinstance(workId, str) and re.fullmatch(r"w(?:[0-9]{6}|[1-9][0-9]{6,})", workId):
            work = _load(ctx.memory, _addressOf(workId)) or {}
            kind = work.get("kind")
    return {"id": record.get("id"), "provider": provider, "model": model,
            "metrics": _inferenceMetrics(result.providerMetadata, firstNs, firstKind),
            "usage": _laboratoryUsage(result.providerMetadata),
            "originalPreview": _previewResult(record, record["generatedOutput"], kind) if "id" in record else None,
            "preview": _previewResult(record, result.rawText, kind),
            "controls": _labControls(options),
            "optionsSource": "current" if record.get("replayOptions") is None else "recorded",
            "options": _replayOptions(options), "output": result.rawText}


def _unavailable(reason):
    return {"basis": "unavailable", "reason": reason}


def _explainSelection(view, record, target, request):
    inputs = record.get("inputs", {})
    rendering = record.get("rendering")
    if request:
        recalls = record.get("recalls", [])
        if request > len(recalls):
            return _unavailable("no-such-recall")
        recall = recalls[request - 1]
        if recall["outcome"] == "not-available":
            return {"basis": "recorded", "reason": "recall-not-available"}
        receipt = record.get("recallReceipt")
    else:
        receipt = inputs.get("selectionReceipt")
    if not receipt or receipt.get("policy") != _SELECTION_POLICY or receipt.get("method") != RETRIEVAL_METHOD:
        return _unavailable("missing-or-unsupported-receipt")
    phase = receipt["phase"]
    if phase not in (("recall",) if request else ("automatic", "associated")):
        return _unavailable("unsupported-selection-phase")
    cohort = receipt["corpus"]
    through = cohort["through"]
    if int(target[1:]) > through[target[0]]:
        return {"basis": "recorded", "reason": "after-corpus-cutoff"}
    material = []
    for kind in ("experience", "memory"):
        for n in range(1, through[kind[0]] + 1):
            item = _load(view, _itemAddress(kind, n)[1])
            if not item:
                return _unavailable("missing-corpus-row")
            material.append(item)
    if cohort.get("revised"):
        material = _guardedMaterial(view, material)
    if _cohort(material, split=cohort.get("format") == "split@1") != cohort:
        return _unavailable("corpus-diverged")
    if phase == "associated":
        material = [item for item in material if not _ownReflection(item)]
        if not any(item["id"] == target for item in material):
            return {"basis": "reconstructed", "reason": "self-output"}
    shown, inPrompt = [], set()
    if request:
        if request > len(receipt["requests"]) or "earlierShown" not in receipt:
            return _unavailable("receipt-truncated")
        expected = receipt["requests"][request - 1]
        query = recall["query"]
        shown = list(receipt["earlierShown"])
        if rendering is None:
            for prior in recalls[:request - 1]:
                shown.extend(hit["id"] for hit in prior["results"])
        inPrompt = _recallExposure(inputs, rendering)
        winners = recall["results"]
    else:
        query = receipt.get("query")
        if query is None or _sha256(query) != receipt["querySha256"]:
            return _unavailable("query-truncated-or-diverged")
        expected = receipt
        winners = inputs.get("automaticRetrieval", {}).get("results")
    groups = _selectionGroups(material, inputs, record["workId"], phase, shown, inPrompt)
    results, summary, detail, _ = _select(material, query, expected["limit"], groups, target=target)
    if (any(expected.get(k) != v for k, v in summary.items())
            or (phase == "associated" and [hit["id"] for hit in results] != inputs["associatedIds"])
            or (phase != "associated" and results != winners)):
        return _unavailable("ranking-diverged")
    item = next(row for row in material if row["id"] == target)
    submitted = record.get("submittedPrompt")
    return {"basis": "reconstructed", "phase": phase, **detail,
            "literalInSubmission": item["text"] in submitted if submitted is not None else None,
            "literalCaveat": "The same wording may occur through another route."}


def _trailExposure(record):
    inputs = record.get("inputs", {})
    rendering = record.get("rendering")
    if not rendering or "shown" not in rendering:
        return _unavailable("no-rendering-evidence")
    shown = rendering["shown"]
    selected = {
        "latestExperiences": inputs.get("experienceSnapshot", {}).get("selectedIds", []),
        "recent": inputs.get("recentIds", []),
        "memories": [h["id"] for h in inputs.get("automaticRetrieval", {}).get("results", [])],
        "importantState": inputs.get("importantStateIds", []),
        "relevantState": [h["id"] for h in inputs.get("stateRetrieval", [])],
        "material": inputs.get("materialIds", []), "associated": inputs.get("associatedIds", []),
    }
    omitted = {}
    for source, keys in selected.items():
        visible = set(shown.get(source, []))
        missing = [key for key in keys if key not in visible]
        if missing:
            omitted[source] = missing
    return {"basis": "recorded", "selected": selected, "rendered": shown, "omittedFromSection": omitted,
            "configurationSha256": rendering.get("configurationSha256"),
            "note": "Rendered IDs may be references. Edited submissions lose section attribution."}


def _trailText(text):
    if text is None:
        return None
    return {"sha256": _sha256(text), "characters": len(text), "excerpt": text[:240], "truncated": len(text) > 240}


def _deliveryEvidence(view, key):
    entry = _load(view, _addressOf(key))
    if not entry:
        return _unavailable("missing-outbox-entry")
    experienceId = entry.get("experienceId")
    experience = _load(view, _addressOf(experienceId)) if experienceId else None
    return {"id": key, "experienceId": experienceId, "text": _trailText(entry.get("text")),
            "acknowledged": _itemNumber(entry) <= _load(view, _OUTBOX_DELIVERED, 0),
            "deliveryState": (experience or {}).get("deliveryState", "unknown"),
            "acknowledgedAt": (experience or {}).get("acknowledgedAt")}


def describeTrail(ctx, payload):
    """Read historical evidence in one committed view. No current prompt or live search fallback."""
    payload = _requirePayload(payload, "id")
    key = payload["id"]
    view = ctx.memory
    item = _load(view, _addressOf(key))
    if not item:
        return _unavailable("missing-record")
    origin = item.get("origin", {})
    inferenceId = key if key.startswith("i") else item.get("inferenceId") or origin.get("inferenceId")
    if not inferenceId:
        return {"id": key, "origin": origin if len(_evidenceBytes(origin)) <= 4096 else {"truncated": True},
                "workAttempts": item.get("inferenceIds", [])[-12:],
                **_unavailable("no-producing-inference")}
    record = _load(view, _addressOf(inferenceId))
    if not record:
        return _unavailable("missing-inference")
    inputs = record.get("inputs", {})
    work = _load(view, _addressOf(record["workId"])) or {}
    frozen = inputs.get("experienceIds")
    frozenSet = set(frozen or [])
    later = [k for k in work.get("inputExperienceIds", []) if k not in frozenSet] if frozen is not None else None
    links = work.get("inferenceIds", [])
    position = links.index(inferenceId) if inferenceId in links else None
    following = links[position + 1] if position is not None and position + 1 < len(links) else None
    target = payload.get("targetId")
    request = payload.get("recall", 0)
    if type(request) is not int or request < 0 or (request and target is None):
        raise ValueError("Use 0 for preparation or supply a target ID and a positive recall number.")
    if target is not None and (not isinstance(target, str) or not re.fullmatch(r"[em](?:[0-9]{6}|[1-9][0-9]{6,})", target)):
        raise ValueError("Target must be a memory or experience ID.")
    built, submitted = record.get("builtPrompt"), record.get("submittedPrompt")
    generated, processed = record.get("generatedOutput"), record.get("rawOutput")
    interpretation = record.get("interpretation") or {}
    effectFields = ("rememberedIds", "processedMemoryIds", "reactionIds", "candidateIds", "intendedWorkIds",
                    "outboxIds", "chosenWorkId", "gameMoves", "ruleChanges", "startedActivities", "lifecycleChange",
                    "disregarded", "investigationId", "nextGameWorkId", "noRule")
    evidence = {
        "basis": "recorded", "id": key, "inferenceId": inferenceId, "state": record["state"],
        "purpose": record.get("purpose"), "workId": record["workId"], "workKind": work.get("kind"),
        "supersededBy": record.get("supersededBy"), "interruptReason": record.get("interruptReason"),
        "partialOutput": _trailText(record.get("partialOutput")), "error": record.get("error"),
        "recordOrigin": origin, "workOrigin": work.get("origin"), "nextWorkAttempt": following,
        "primaryMaterialIds": inputs.get("materialIds"),
        "workAttemptsNow": links, "workStateNow": work.get("state"),
        "previousWorkAttempt": links[position - 1] if position else None,
        "workPurposeNow": _trailText(work.get("purpose")), "additionalInputsNow": later,
        "frozenInputs": frozen, "amendmentSequence": record.get("amendmentSequence"),
        "times": {name: record[name] for name in ("preparedAt", "startedAt", "generatedAt", "endedAt",
                  "interruptedAt", "supersededAt") if name in record},
        "preparation": inputs.get("selectionReceipt"), "exposure": _trailExposure(record),
        "recordedAutomaticHits": inputs.get("automaticRetrieval"),
        "retrievalIndex": inputs.get("retrievalIndex"), "recallIndex": record.get("recallIndex"),
        "ranking": "Shared lexical weights descending, then timestamp and ID descending." if inputs.get("selectionReceipt") else None,
        "budget": "Count limit only. No recorded per-item token cutoff." if inputs.get("selectionReceipt") else None,
        "built": _trailText(built), "submitted": _trailText(submitted),
        "submissionEdited": built != submitted if built is not None and submitted is not None else None,
        "model": record.get("model"), "generated": _trailText(generated), "finalOutput": _trailText(processed),
        "outputEdited": generated != processed if generated is not None and processed is not None else None,
        "interventions": record.get("interventions", []), "rejectedAttempts": len(record.get("rejectedAttempts", [])),
        "acceptedUnchecked": record.get("acceptedUnchecked", False), "formatError": record.get("formatError"),
        "interpretedThinking": _trailText(interpretation.get("thinking")),
        "thinkingSource": ("unavailable" if generated is None or processed is None else
                           "model-reported" if generated == processed else "developer-edited-response"),
        "submittedDigestMatches": (_sha256(submitted) == record["submittedPromptSha256"]
                                   if submitted is not None and record.get("submittedPromptSha256") else None),
        "interpretedActions": _trailText(interpretation.get("actionText")),
        "followUpTurns": len(record.get("followUp") or []),
        "warnings": interpretation.get("warnings", []), "coverage": record.get("coverage"),
        "memoryDecisions": record.get("memoryDecisions"), "knownThrough": inputs.get("knownThrough"),
        "citations": [_load(view, _stancePath(d["id"]) + "/contribution")
                      for d in record.get("memoryDecisions", [])[:12] if d.get("id")],
        "committedEffects": {k: record[k] for k in effectFields if k in record} if record["state"] == "completed" else None,
        "delivery": [_deliveryEvidence(view, k) for k in record.get("outboxIds", [])[:12]],
        "recallsAfterGeneration": record.get("recalls", []), "recallReceipt": record.get("recallReceipt"),
        "save": _unavailable("no-adapter-observation"),
        "limits": "Use the full inference record for exact text and edits. No proof of model causality or human receipt.",
    }
    if target:
        exposure = evidence["exposure"]
        if "rendered" in exposure:
            evidence["targetRoutes"] = {
                name: [source for source, keys in exposure[name].items() if target in keys]
                for name in ("selected", "rendered", "omittedFromSection")}
        evidence["lookup"] = {"targetId": target, "recall": request,
                              **_explainSelection(view, record, target, request)}
    # Keep the linked view small even with large interventions, action bursts and unusually long prompts.
    truncated = ["delivery"] if len(record.get("outboxIds", [])) > 12 else []
    remaining = 28672
    for name, value in list(evidence.items()):
        size = len(_evidenceBytes(value))
        if size > 6144 or (size > remaining and name not in ("lookup", "targetRoutes", "save")):
            evidence[name] = {"seeRecord": inferenceId, "truncated": True}
            truncated.append(name)
        else:
            remaining -= size
    evidence["truncatedFields"] = truncated
    return evidence


def describeRecord(ctx, payload):
    """Read-only: returns one stored record by identifier."""
    payload = _requirePayload(payload, "id")
    record = _load(ctx.memory, _addressOf(payload["id"]))
    return _workDefaults(record) if record is not None and payload["id"][0] == "w" else record


def describeLlm(ctx, payload):
    """Read-only: inference mode, configured models (names and context sizes only) and the selection."""
    models = _managedModels(ctx)
    if models is None:
        return {"mode": "external", "models": [], "selected": _settings(ctx)["model"], "default": None}
    llama = ctx.config["llamaCpp"]
    described = []
    for name in models:
        entry = llama["models"][name] if isinstance(llama["models"][name], dict) else {}
        described.append(
            {"name": name, "contextWindowTokens": entry.get("contextWindowTokens", llama.get("contextWindowTokens"))}
        )
    return {
        "mode": "managed",
        "models": described,
        "selected": _selectedModel(ctx, ctx.memory),
        "default": _defaultModel(ctx, models),
    }


def selectLlm(ctx, payload):
    """Developer: choose the model for following inferences; loads it now unless {"load": false}.

    Runs as a Job at the loop's safe boundary, so it never interrupts an
    inference. Loading a different model restarts the managed llama-server
    with the new weights (AI Buddy keeps running); the current model is a no-op.
    """
    payload = _requirePayload(payload, "model")
    models = _managedModels(ctx)
    if models is None:
        raise ValueError("Model selection needs the platform-managed llama.cpp server (llama.local.json5).")
    model = payload["model"]
    if model not in models:
        raise ValueError(f"Unknown model {model!r}; configured: {', '.join(models)}.")
    load = payload.get("load", True)
    if type(load) is not bool:
        raise ValueError("load must be true or false.")
    previous = _selectedModel(ctx, ctx.memory)
    if load:
        _ensureModel(ctx, _settings(ctx)["providerName"], model)
    transaction = ctx.memory.openTransaction()
    transaction.set(_LLM, {"model": model, "selectedAt": _now(payload), "by": "developer", "previous": previous})
    transaction.commit()
    return {"model": model, "previous": previous, "loaded": load}


def describeStatus(ctx, payload):
    """Read-only: returns a compact summary of current AI Buddy state."""
    return {
        "schema": _load(ctx.memory, _META, {}).get("schema"),
        "personalityName": _load(ctx.memory, _PERSONALITY, {}).get("name"),
        "experiences": _load(ctx.memory, _SEQUENCES["experience"][0], 0),
        "memories": _load(ctx.memory, _SEQUENCES["memory"][0], 0),
        "inferences": _load(ctx.memory, _SEQUENCES["inference"][0], 0),
        "openWork": [
            {
                "id": work["id"],
                "kind": work["kind"],
                "state": work["state"],
                "purpose": work["purpose"],
                "steps": len(work["steps"]),
            }
            for work in _openWork(ctx.memory)
        ],
        "situation": [
            {"id": item["id"], "important": item["important"], "text": item["text"]}
            for item in _collection(ctx.memory, "situation")
            if item["active"]
        ],
        "outboxDelivered": _load(ctx.memory, _OUTBOX_DELIVERED, 0),
        "outboxTotal": _load(ctx.memory, _SEQUENCES["outbox"][0], 0),
        "conversation": _load(ctx.memory, _PROACTIVE),
        "composingUntil": _compositionUntil(ctx.memory, _now(None)),
        "lifecycle": {key: value for key, value in _lifecycle(ctx.memory).items() if key != "history"},
        "rules": len(_rules(ctx.memory)),
        "game": None if _currentGame(ctx.memory) is None else _gameSummary(_currentGame(ctx.memory)),
        "llm": {
            "mode": "external" if _managedModels(ctx) is None else "managed",
            "model": _selectedModel(ctx, ctx.memory),
        },
    }


def describeGame(ctx, payload):
    """Read-only Minesweeper state: the game in progress, or a given game id.

    {"showMines": true} is a developer view that also marks mine positions.
    """
    payload = payload if isinstance(payload, dict) else {}
    game = _load(ctx.memory, _addressOf(payload["gameId"])) if payload.get("gameId") else _currentGame(ctx.memory)
    if game is None:
        last = _load(ctx.memory, _SEQUENCES["game"][0], 0)
        return {"available": False, "lastGameId": _itemAddress("game", last)[0] if last else None}
    return {
        "available": game["status"] == "in-progress",
        "id": game["id"],
        "status": game["status"],
        "play": _gamePlay(game),
        "summary": _gameSummary(game),
        "board": renderBoard(game, showMines=bool(payload.get("showMines"))),
        "moves": game["moves"][-10:],
        "workIds": game["workIds"],
    }


def startPassive(ctx, payload):
    """Developer: establish a passive processing undertaking now (memory-processing or salient-subjects)."""
    payload = _requirePayload(payload, "activity")
    if payload["activity"] not in _PASSIVE_INFERENCE:
        raise ValueError(f"Passive activity must be one of {', '.join(_PASSIVE_INFERENCE)}.")
    backfill = payload.get("backfill", False)
    if type(backfill) is not bool or (backfill and payload["activity"] != "memory-processing"):
        raise ValueError("Backfill is a boolean option for memory-processing only.")
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    workId, created = _establishActivity(
        transaction, payload["activity"], now=now, origin={"by": "developer", "at": now}
    )
    work = _work(transaction, workId)
    if not created and work.get("backfill", False) != backfill:
        transaction.abort()
        raise ValueError("Finish the open memory review before switching backfill mode.")
    if created and backfill:
        transaction.set(_addressOf(workId), {**work, "backfill": True})
    transaction.commit()
    return {"workId": workId, "created": created}


def startGame(ctx, payload):
    """Developer Queue directive for Minesweeper: establish (or reuse) the game undertaking.

    Optional width, height, mines, seed and play ("rules" or "free") apply when a
    new game is created; play defaults to aiBuddy.minesweeper.play.
    """
    payload = payload if isinstance(payload, dict) else {}
    params = {}
    for key in ("width", "height", "mines", "seed"):
        if payload.get(key) is not None:
            if type(payload[key]) is not int or payload[key] < (0 if key == "seed" else 1):
                raise ValueError(f"Invalid Minesweeper {key}.")
            params[key] = payload[key]
    if payload.get("play") is not None:
        if payload["play"] not in _MINESWEEPER_PLAY:
            raise ValueError(f"Minesweeper play must be one of {', '.join(_MINESWEEPER_PLAY)}.")
        params["play"] = payload["play"]
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    workId, created = _establishActivity(
        transaction,
        "minesweeper",
        now=now,
        origin={"by": "developer", "at": now},
        important=bool(payload.get("important")),
        params=params,
    )
    transaction.commit()
    return {"workId": workId, "created": created}


def changeLifecycle(ctx, payload):
    """Developer lifecycle operations: activate, deactivate, rest, wake.

    Activation is an explicit ordered operation; it records a notice so the
    next prompt states how long AI Buddy was inactive. Deactivation records
    who caused it ("by"), so quiescence can restore activity afterwards.
    """
    payload = _requirePayload(payload, "action")
    action = payload["action"]
    now = _now(payload)
    by = payload.get("by", "developer")
    transaction = ctx.memory.openTransaction()
    current = _lifecycle(transaction)
    state = current["state"]
    if action == "activate":
        if state == "active":
            transaction.commit()
            return {"state": state, "changed": False}
        updated = _setLifecycle(
            transaction, current, "active", now=now, by=by, reason=payload.get("reason") or "activated"
        )
        if state == "inactive":
            notice = {"kind": "activation", "at": now, "inactiveSince": current.get("since")}
            transaction.set(
                _LIFECYCLE, {**updated, "notices": [*updated.get("notices", []), notice], "deactivatedBy": None}
            )
    elif action == "deactivate":
        if state == "inactive":
            transaction.commit()
            return {"state": state, "changed": False}
        updated = _setLifecycle(
            transaction, current, "inactive", now=now, by=by, reason=payload.get("reason") or "deactivated"
        )
        transaction.set(_LIFECYCLE, {**updated, "deactivatedBy": by, "stateBeforeDeactivation": state})
    elif action == "rest":
        if state != "active":
            raise RuntimeError(f"AI Buddy can rest only when active (it is {state}).")
        _setLifecycle(transaction, current, "resting", now=now, by=by, reason=payload.get("reason") or "rest")
    elif action == "wake":
        if state != "resting":
            raise RuntimeError(f"AI Buddy is not resting (it is {state}).")
        _setLifecycle(transaction, current, "active", now=now, by=by, reason=payload.get("reason") or "woken")
    else:
        raise ValueError(f"Unknown lifecycle action {action!r}.")
    if by != "quiescence":
        _resetConversation(transaction, now)
    transaction.commit()
    pause = _debugState(ctx, ctx.memory)["pause"]
    if pause and not _pauseValid(ctx, pause):
        _clearPauseOf(ctx, pause["inferenceId"])
    return {"state": _lifecycle(ctx.memory)["state"], "changed": True, "previous": state,
            "resetProactiveThrough": _load(ctx.memory, _SEQUENCES["outbox"][0], 0) if by != "quiescence" else 0}


def describeRules(ctx, payload):
    """Read-only: rules in order, optionally including retired ones."""
    payload = payload if isinstance(payload, dict) else {}
    rules = _rules(ctx.memory, includeRetired=bool(payload.get("includeRetired")))
    scope = payload.get("scope")
    return [rule for rule in rules if scope is None or rule["scope"] == scope]


def _developerDefinition(scope, text) -> dict | None:
    """A developer's minesweeper rule text with a pattern or condition line is a rule definition."""
    if scope != "minesweeper" or not _looksLikeDefinition(text):
        return None
    try:
        return parseRuleDefinition(text, allowConditions=True)
    except RuleDefinitionError as error:
        raise ValueError(f"Invalid Minesweeper rule definition: {error}.") from error


def addRule(ctx, payload):
    """Developer rule: protected unless "editable" is true.

    Minesweeper text with a "pattern:" (or "when:") line is parsed as a rule
    definition, which rule-based play can apply.
    """
    payload = _requirePayload(payload, "text")
    now = _now(payload)
    scope = payload.get("scope", "general")
    transaction = ctx.memory.openTransaction()
    ruleId = _newRule(
        transaction,
        text=payload["text"],
        scope=scope,
        editable=bool(payload.get("editable", False)),
        origin={"by": "developer", "at": now},
        now=now,
        order=payload.get("order"),
        definition=_developerDefinition(scope, payload["text"]),
    )
    transaction.commit()
    return {"ruleId": ruleId}


def changeRule(ctx, payload):
    """Developer authority over any rule: revise, retire, reorder (order value), editable (true/false)."""
    payload = _requirePayload(payload, "ruleId", "action")
    now = _now(payload)
    address = _addressOf(payload["ruleId"])
    transaction = ctx.memory.openTransaction()
    rule = _load(transaction, address)
    if rule is None or payload["ruleId"][0] != "r":
        raise ValueError(f"Unknown rule {payload['ruleId']!r}.")
    action = payload["action"]
    revision = {"at": now, "by": "developer", "action": action}
    if action == "revise":
        text = payload.get("text")
        if type(text) is not str or not text.strip():
            raise ValueError("Revising a rule needs text.")
        definition = _developerDefinition(rule["scope"], text)
        if rule.get("definition") and definition is None:
            raise ValueError("This rule has a definition; revise it with a definition (a pattern: or when: line).")
        updated = {
            **rule,
            "text": ruleDefinitionText(definition) if definition else text.strip(),
            "revisions": [*rule["revisions"], {**revision, "previousText": rule["text"]}],
        }
        if definition:
            updated["definition"] = definition
    elif action == "retire":
        updated = {**rule, "active": False, "retiredAt": now, "revisions": [*rule["revisions"], revision]}
    elif action == "reorder":
        order = payload.get("order")
        if not isinstance(order, (int, float)):
            raise ValueError("Reordering a rule needs a numeric order.")
        updated = {
            **rule,
            "order": order,
            "revisions": [*rule["revisions"], {**revision, "previousOrder": rule["order"]}],
        }
    elif action == "editable":
        updated = {
            **rule,
            "editable": bool(payload.get("value")),
            "revisions": [*rule["revisions"], {**revision, "editable": bool(payload.get("value"))}],
        }
    else:
        raise ValueError(f"Unknown rule action {action!r}.")
    transaction.set(address, updated)
    transaction.commit()
    return {"ruleId": rule["id"], "action": action}


def describeSchedule(ctx, payload):
    """Read-only: eligibility and selection as they would be decided now."""
    decision = evaluateSchedule(ctx.memory, _now(payload))
    return {key: decision[key] for key in ("policy", "now", "selected", "reason", "candidates")}


def describePersonality(ctx, payload):
    """Read-only: returns the authoritative personality."""
    return _load(ctx.memory, _PERSONALITY)


def searchMemory(ctx, payload):
    """Read-only: runs retrieval for a developer query and shows what is stored."""
    payload = _requirePayload(payload, "query")
    limit = payload.get("limit", 10)
    material = _memoryMaterial(ctx.memory)
    byId = {item["id"]: item for item in material}
    hits = retrieve(material, payload["query"], limit=limit)
    return {
        "method": RETRIEVAL_METHOD,
        "storedCount": len(material),
        "results": [{**hit, "text": describeMaterial(byId[hit["id"]])} for hit in hits],
    }


def injectMemory(ctx, payload):
    """Developer intervention: establishes a memory marked as developer-provided."""
    payload = _requirePayload(payload, "text")
    text = payload["text"]
    if type(text) is not str or not text.strip():
        raise ValueError("Injected memory text must be a non-empty string.")
    at = _now(payload)
    transaction = ctx.memory.openTransaction()
    memoryId, _ = _allocate(transaction, "memory")
    _formNote(transaction, {"id": memoryId, "kind": "deliberate", "text": text.strip(),
                            "establishedAt": at, "origin": {"by": "developer", "at": at}})
    transaction.commit()
    return {"memoryId": memoryId}


def describeProvenance(ctx, payload):
    """Read-only: follows one memory or experience to the processing that produced it."""
    payload = _requirePayload(payload, "id")
    item = _load(ctx.memory, _addressOf(payload["id"]))
    if item is None:
        return None
    origin = item.get("origin", {})
    inferenceId = origin.get("inferenceId") or item.get("inferenceId")
    inference = None if inferenceId is None else _load(ctx.memory, _addressOf(inferenceId))
    # Work membership may have changed after the producing call. Never borrow later inputs.
    frozen = inference.get("inputs", {}).get("experienceIds") if inference else None
    primary = origin.get("sourceIds")
    if primary is not None:
        sources = [key for key in primary if key.startswith("e")]
        basis = "primary-batch" if primary else "unknown"
    elif frozen is not None:
        sources = frozen
        basis = "frozen-inputs"
    else:
        sources = []
        basis = "unknown" if inferenceId else "direct"
    return {
        "item": item,
        "producedBy": origin.get("by", "ai-buddy" if inference else "observation"),
        "inference": None
        if inference is None
        else {
            "id": inference["id"],
            "thinking": inference.get("interpretation", {}).get("thinking"),
            "developerInterventions": inference.get("interventions", []),
        },
        "sourceBasis": basis,
        "stance": _stance(ctx.memory, item["id"]) if item["id"].startswith("m") else None,
        "channel": (item.get("source") if item.get("sourceRecorded") else "unknown")
                   if item["kind"] == "user-message" else None,
        "sourceExperiences": [_load(ctx.memory, _addressOf(source)) for source in sources],
        "sourceMemories": [_load(ctx.memory, _addressOf(key)) for key in primary or [] if key.startswith("m")],
    }


def addWork(ctx, payload):
    """Developer Queue directive: establishes a task or recheck, optionally Important."""
    payload = _requirePayload(payload, "kind")
    kind = payload["kind"]
    if kind not in ("task", "recheck"):
        raise ValueError("Developers can establish 'task' or 'recheck' work.")
    now = _now(payload)
    purpose = payload.get("purpose")
    extra = {}
    if kind == "task" and (type(purpose) is not str or not purpose.strip()):
        raise ValueError("A task requires a purpose.")
    transaction = ctx.memory.openTransaction()
    if kind == "recheck":
        original = _load(transaction, _addressOf(payload.get("recheckOf", "")))
        if original is None or original["state"] != "completed":
            raise ValueError("A recheck requires a completed thing to do.")
        extra["recheckOf"] = original["id"]
    workId = _newWork(
        transaction,
        kind=kind,
        now=now,
        origin={"by": "developer", "at": now},
        purpose=purpose.strip() if isinstance(purpose, str) and purpose.strip() else None,
        important=bool(payload.get("important")),
        optional=bool(payload.get("optional")),
        dependsOn=payload.get("dependsOn", []),
        notBefore=_shift(now, payload["notBeforeSeconds"]) if payload.get("notBeforeSeconds") else None,
        expiresAt=_shift(now, payload["expiresInSeconds"]) if payload.get("expiresInSeconds") else None,
        extra=extra,
    )
    transaction.commit()
    return {"workId": workId}


def requestChoice(ctx, payload):
    """Developer Choice directive: asks inference to choose among open undertakings."""
    payload = _requirePayload(payload, "candidateIds")
    candidateIds = payload["candidateIds"]
    if not isinstance(candidateIds, list) or len(candidateIds) < 2:
        raise ValueError("A choice requires at least two candidate ids.")
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    for candidateId in candidateIds:
        candidate = _load(transaction, _addressOf(candidateId))
        if candidate is None or candidate["state"] in _TERMINAL:
            raise ValueError(f"Choice candidate {candidateId!r} is not an open thing to do.")
    workId = _newWork(
        transaction,
        kind="choice",
        now=now,
        origin={"by": "developer", "at": now},
        purpose=payload.get("purpose"),
        important=True,
        extra={"candidateIds": list(candidateIds)},
    )
    transaction.commit()
    return {"workId": workId}


def changeWork(ctx, payload):
    """Developer intervention on one thing to do.

    actions: suspend, resume, abandon, amend (purpose), important (value),
    interrupt (the Interrupt directive: make it current at the next boundary).
    """
    payload = _requirePayload(payload, "workId", "action")
    action = payload["action"]
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    work = _work(transaction, payload["workId"])
    if work["state"] in _TERMINAL:
        raise RuntimeError(f"{work['id']} has already ended ({work['state']}).")
    last = _lastInference(transaction, work)
    if action in ("abandon", "amend"):
        _supersede(transaction, last, f"developer-{action}", now)
    intervention = {"by": "developer", "action": action, "at": now}
    if action == "review":
        if (not work.get("reviewRequired") or payload.get("revisions") != work["reviewRequired"]
                or any(type(n) is not int for n in payload["revisions"].values())):
            raise ValueError("Provide the current reviewRequired revisions.")
        intervention["revisions"] = work["reviewRequired"]
        updated = {**work, "reviewRequired": {}}
    elif action == "suspend":
        updated = {**work, "state": "suspended", "stateBeforeSuspend": work["state"]}
    elif action == "resume":
        if work["state"] != "suspended":
            raise RuntimeError(f"{work['id']} is not suspended.")
        updated = {**work, "state": work.get("stateBeforeSuspend") or "pending"}
    elif action == "abandon":
        _closeWork(
            transaction,
            {**work, "interventions": [*work.get("interventions", []), intervention]},
            state="abandoned",
            reason="abandoned-by-developer",
            at=now,
        )
        transaction.commit()
        if last:
            _clearPauseOf(ctx, last["id"])
        return {"workId": work["id"], "state": "abandoned"}
    elif action == "amend":
        purpose = payload.get("purpose")
        if type(purpose) is not str or not purpose.strip():
            raise ValueError("Amending requires a new purpose.")
        step = {"kind": "amended", "at": now, "by": "the developer", "purpose": purpose.strip()}
        updated = {**work, "purpose": purpose.strip(), "steps": [*work["steps"], step],
                   "amendmentSequence": work["amendmentSequence"] + 1}
    elif action == "important":
        updated = {**work, "important": bool(payload.get("value", True))}
    elif action == "interrupt":
        updated = {**work, "interrupt": True}
    else:
        raise ValueError(f"Unknown work action {action!r}.")
    transaction.set(
        _addressOf(work["id"]), {**updated, "interventions": [*work.get("interventions", []), intervention]}
    )
    transaction.commit()
    if action in ("suspend", "amend") and last:
        _clearPauseOf(ctx, last["id"])
    return {"workId": work["id"], "state": updated["state"]}


def changeSituation(ctx, payload):
    """Developer State / Important State: add information, or deactivate it."""
    payload = _requirePayload(payload, "action")
    now = _now(payload)
    transaction = ctx.memory.openTransaction()
    if payload["action"] == "add":
        text = payload.get("text")
        if type(text) is not str or not text.strip():
            raise ValueError("State information requires text.")
        itemId, address = _allocate(transaction, "situation")
        transaction.set(
            address,
            {
                "id": itemId,
                "text": text.strip(),
                "important": bool(payload.get("important")),
                "active": True,
                "establishedAt": now,
                "by": "developer",
            },
        )
        result = {"situationId": itemId}
    elif payload["action"] == "remove":
        address = _addressOf(payload.get("situationId", ""))
        item = _load(transaction, address)
        if item is None:
            raise ValueError("Unknown state information.")
        transaction.set(address, {**item, "active": False, "removedAt": now})
        result = {"situationId": item["id"]}
    else:
        raise ValueError(f"Unknown state action {payload['action']!r}.")
    transaction.commit()
    return result


# The phases (prepareCycle, executeInference, processInference) are not
# capabilities: only the declared step sequences them.
CAPABILITIES = {
    STEP_CAPABILITY: stepApplication,
    "aiBuddy.input.receive@1": receiveInput,
    "aiBuddy.input.composition@1": receiveComposition,
    "aiBuddy.cycle.recordInterrupted@1": recordInterrupted,
    "aiBuddy.debug.breakpoint@1": changeBreakpoint,
    "aiBuddy.debug.debugger.describe@1": describeDebugger,
    "aiBuddy.host.link@1": describeHostLink,
    "aiBuddy.host.start@1": describeHostStart,
    "aiBuddy.host.confirm@1": confirmHost,
    "aiBuddy.outbox.pending@1": pendingOutbox,
    "aiBuddy.outbox.acknowledge@1": acknowledgeOutbox,
    "aiBuddy.debug.prompt.replace@1": replacePrompt,
    "aiBuddy.debug.laboratory.replay@1": replayInference,
    "aiBuddy.debug.laboratory.defaults@1": laboratoryDefaults,
    "aiBuddy.debug.laboratory.source@1": laboratorySource,
    "aiBuddy.debug.laboratory.pack@1": packLaboratorySource,
    "aiBuddy.debug.laboratory.runSnapshot@1": runLaboratorySnapshot,
    "aiBuddy.debug.laboratory.experiment@1": experimentInference,
    "aiBuddy.debug.prompt.describe@1": describePromptConfiguration,
    "aiBuddy.debug.prompt.preview@1": previewPrompt,
    "aiBuddy.debug.prompt.reload@1": reloadPromptConfiguration,
    "aiBuddy.host.promptWatch.reload@1": watchReloadPromptConfiguration,
    "aiBuddy.debug.prompt.composer.describe@1": describePromptComposer,
    "aiBuddy.debug.prompt.composer.parse@1": parsePromptDefinition,
    "aiBuddy.debug.prompt.composer.preview@1": previewPromptComposer,
    "aiBuddy.debug.prompt.composer.apply@1": applyPromptComposer,
    "aiBuddy.debug.prompt.composer.save@1": savePromptComposer,
    "aiBuddy.debug.prompt.composer.reconcileSave@1": reconcilePromptComposerSave,
    "aiBuddy.debug.output.replace@1": replaceOutput,
    "aiBuddy.debug.record.describe@1": describeRecord,
    "aiBuddy.debug.trail@1": describeTrail,
    "aiBuddy.debug.budget@1": describeBudget,
    "aiBuddy.debug.status@1": describeStatus,
    "aiBuddy.debug.schedule@1": describeSchedule,
    "aiBuddy.debug.personality.describe@1": describePersonality,
    "aiBuddy.debug.memory.search@1": searchMemory,
    "aiBuddy.debug.memory.stance@1": describeStance,
    "aiBuddy.debug.memory.revise@1": reviseMemory,
    "aiBuddy.debug.memory.inject@1": injectMemory,
    "aiBuddy.debug.memory.provenance@1": describeProvenance,
    "aiBuddy.debug.work.add@1": addWork,
    "aiBuddy.debug.work.choose@1": requestChoice,
    "aiBuddy.debug.work.change@1": changeWork,
    "aiBuddy.debug.situation.change@1": changeSituation,
    "aiBuddy.debug.game.start@1": startGame,
    "aiBuddy.debug.lifecycle.change@1": changeLifecycle,
    "aiBuddy.game.minesweeper.state@1": describeGame,
    "aiBuddy.debug.rule.list@1": describeRules,
    "aiBuddy.debug.rule.add@1": addRule,
    "aiBuddy.debug.rule.change@1": changeRule,
    "aiBuddy.debug.passive.coverage@1": describePassiveCoverage,
    "aiBuddy.debug.passive.start@1": startPassive,
    "aiBuddy.debug.llm.describe@1": describeLlm,
    "aiBuddy.debug.llm.select@1": selectLlm,
}


# ---------------------------------------------------------------------------
# Lifecycle hooks
# ---------------------------------------------------------------------------


def _validatePersonality(value) -> dict:
    """Requires the minimal authoritative personality shape."""
    if not isinstance(value, dict):
        raise TypeError("Personality must be a JSON object.")
    for key in ("name", "summary"):
        if type(value.get(key)) is not str or not value[key].strip():
            raise ValueError(f"Personality requires a non-empty string {key!r}.")
    return value


class _TrackedTransaction:
    """Forwards to a transaction facade, remembering whether it was committed."""

    def __init__(self, transaction, owner: "_TrackedMemory") -> None:
        self._transaction = transaction
        self._owner = owner

    def set(self, address, value):
        if address.startswith(_INFERENCE_PREFIX) and isinstance(value, dict):
            value = _compactInference(value)
            ctx = _INVOCATION.get()
            if isinstance(ctx, _GuardedContext):
                try:
                    ctx.cost["inferenceBytesStaged"] += len(_evidenceBytes(value))
                except (TypeError, ValueError, OverflowError, RecursionError):
                    ctx.cost["unmeasuredInferenceWrites"] += 1
        return self._transaction.set(address, value)

    def commit(self):
        result = self._transaction.commit()
        self._owner.committed += 1
        return result

    def openTransaction(self):
        return self._owner._track(self._transaction.openTransaction())

    def __getattr__(self, name):
        return getattr(self._transaction, name)


class _TrackedMemory:
    """Forwards to a memory facade, remembering every transaction opened and how many committed."""

    def __init__(self, memory) -> None:
        self._memory = memory
        self.opened = []
        self.committed = 0

    def _track(self, transaction):
        tracked = _TrackedTransaction(transaction, self)
        self.opened.append(tracked)
        return tracked

    def openTransaction(self):
        return self._track(self._memory.openTransaction())

    def __getattr__(self, name):
        return getattr(self._memory, name)


class _GuardedContext:
    """Forwards to a CodeEntryContext with transaction tracking on memory."""

    def __init__(self, ctx) -> None:
        self._ctx = ctx
        self.memory = _TrackedMemory(ctx.memory)
        self.lexicalIndex = None
        self.pressure = None
        self.cost = {"logicalReads": 0, "materialTextBytesRead": 0, "inferenceBytesStaged": 0,
                         "unmeasuredInferenceWrites": 0}

    def __getattr__(self, name):
        return getattr(self._ctx, name)


def _guarded(handler, capabilityId: str, link: HostLink):
    """Wraps a capability so a raised exception never leaves a transaction open.

    Without this, a capability that raises after opening a transaction (for
    example on invalid developer input) leaves an active child transaction,
    and the platform cannot abort the Job's own transaction.

    It also makes the invocation's clock current. An outermost invocation
    (Job or inspection) first resolves the HostLink's pending step token from
    the committed evidence; an outermost non-inspection invocation publishes
    its batch when it ends, and a step that committed state also commits its
    token as evidence (module notes).
    """

    def invoke(ctx, payload):
        guarded = _GuardedContext(ctx)
        guarded.link = link
        clockToken = _INVOCATION.set(guarded)
        first = _ACTIVE.get() is None
        activeToken = _ACTIVE.set(True) if first else None
        outermost = first and not ctx.inspection
        journal: list = []
        journalToken = _JOURNAL.set(journal) if outermost else None
        batch = {"capabilityId": capabilityId, "outcome": "returned", "errorType": None, "error": None}
        try:
            if first:
                link.resolve(_load(ctx.memory, _HOST_COMMITTED))
                link.resolvePrompt(_load(ctx.memory, _PROMPT_COMMITTED))
            result = handler(guarded, payload)
            if guarded.lexicalIndex is not None:
                with link.indexLock:
                    if link.indexGeneration == guarded.indexGeneration:
                        link.lexicalIndex = guarded.lexicalIndex
            if capabilityId == STEP_CAPABILITY:
                batch["directive"] = dict(result)
                if outermost and guarded.memory.committed:
                    token = link.reserveToken()
                    evidence = guarded.memory.openTransaction()
                    evidence.set(_HOST_COMMITTED, {"applicationRunId": link.applicationRunId, "token": token})
                    evidence.commit()
                    batch["token"] = token
            return result
        except BaseException as error:
            batch.update(outcome="raised", errorType=type(error).__name__, error=f"{type(error).__name__}: {error}")
            for transaction in reversed(guarded.memory.opened):
                try:
                    transaction.abort()
                except Exception:  # noqa: BLE001 - already committed or aborted.
                    pass
            raise
        finally:
            if not ctx.inspection:
                for key, amount in guarded.cost.items():
                    link.activity[key] += amount
            _INVOCATION.reset(clockToken)
            if first:
                _ACTIVE.reset(activeToken)
            if outermost:
                _JOURNAL.reset(journalToken)
                scope = currentExecutionScope()
                batch["jobId"] = None if scope is None else scope.jobId
                batch["events"] = journal
                if "token" in batch:
                    link.publishPending(batch)
                else:
                    link.publish(batch)

    invoke.__name__ = handler.__name__
    invoke.__doc__ = handler.__doc__
    return invoke


def _withClock(hook):
    """Runs a lifecycle hook with its Context's clock current."""

    def run(ctx, state):
        token = _INVOCATION.set(ctx)
        try:
            return hook(ctx, state)
        finally:
            _INVOCATION.reset(token)

    run.__name__ = hook.__name__
    run.__doc__ = hook.__doc__
    return run


def onLoad(ctx):
    """Registers AI Buddy capabilities, each guarded; returns this run's HostLink as state."""
    bundle = _loadPromptBundle(ctx)
    link = HostLink(ctx.identity.applicationRunId)
    policy = ctx.config.get("aiBuddy", {})
    reserve, volume = policy.get("reserveBytes", 0), policy.get("saveVolume")
    if type(reserve) is not int or reserve < 0:
        raise ValueError("aiBuddy.reserveBytes must be a nonnegative integer.")
    if volume is not None and type(volume) is not str:
        raise ValueError("aiBuddy.saveVolume must be a path string.")
    link.budgetPolicy = (reserve, volume)
    link.indexedRetrieval = policy.get("indexedRetrieval", False)
    if type(link.indexedRetrieval) is not bool and link.indexedRetrieval != "verify":
        raise ValueError('aiBuddy.indexedRetrieval requires true, false or "verify".')
    link.proposals = policy.get("stanceProposals", False)
    if type(link.proposals) is not bool:
        raise ValueError("aiBuddy.stanceProposals must be boolean.")
    # Restored memory is not available here. onApplicationRun establishes
    # the content revision against the committed marker before execution.
    link.promptBundle = bundle
    _LINKS[ctx.identity.codeEntryInstanceId] = link
    for capabilityId, handler in CAPABILITIES.items():
        ctx.capabilities.register(capabilityId, _guarded(handler, capabilityId, link))
    return link


def onUnload(ctx, state):
    """Forgets this CodeEntry's HostLink."""
    _LINKS.pop(ctx.identity.codeEntryInstanceId, None)


_FRONTEND_SERVICES = (("channel", "frontend.host.channel@1"), ("connection", "frontend.host.connection@1"))


@_withClock
def onApplicationRun(ctx, state):
    """Applies startup model selection, then obtains and seals the frontend services.

    frontend.host.channel@1 seals the served browser sources, so it is called
    here, once, inside the run hook, and never through inspection.
    """
    _establishPromptRevision(ctx, state)
    if not _settings(ctx)["proactive"]["enabled"] and _load(ctx.memory, _PROACTIVE) is not None:
        transaction = ctx.memory.openTransaction()
        _resetConversation(transaction, _now({}))
        transaction.commit()
    model = ctx.config.get("aiBuddy", {}).get("modelAtStart")
    if model is not None:
        # The executor activates after this hook. A resumed prepared inference
        # must already see the requested selection, without loading weights here.
        selectLlm(ctx, {"model": model, "load": False})
    link = state
    if link is None:
        return
    try:
        for name, capabilityId in _FRONTEND_SERVICES:
            try:
                link.provide(name, ctx.capabilities.call(capabilityId))
            except LookupError:
                break  # frontend.host is not part of this run
    finally:
        link.seal()


@_withClock
def onApplicationCreate(ctx, state):
    """Establishes a fresh AI Buddy: authoritative personality, empty personal memory."""
    personality = _validatePersonality(
        _json5Object(ctx.io.readText(ctx.packRoot / "personality.json5"), "personality.json5")
    )
    transaction = ctx.memory.openTransaction()
    transaction.set(_META, {"schema": STATE_SCHEMA, "createdAt": _now({}), "migrations": []})
    transaction.set(_LIFECYCLE, _lifecycle(transaction))
    transaction.set(_PERSONALITY, personality)
    for sequenceAddress, _base, _prefix in _SEQUENCES.values():
        transaction.set(sequenceAddress, 0)
    transaction.set(_WORK_OPEN, [])
    transaction.set(_OUTBOX_DELIVERED, 0)
    _seedRules(ctx, transaction, _now({}))
    transaction.commit()


_MIGRATIONS = {
    # from schema: (to schema, sequences to add)
    "aibuddy.state@1": ("aibuddy.state@2", ("memory",)),
    "aibuddy.state@2": ("aibuddy.state@3", ("situation",)),
    "aibuddy.state@3": ("aibuddy.state@4", ("game",)),
    "aibuddy.state@4": ("aibuddy.state@5", ("rule",)),
    "aibuddy.state@5": ("aibuddy.state@6", ()),
    "aibuddy.state@6": ("aibuddy.state@7", ()),
}


@_withClock
def onApplicationLoad(ctx, state):
    """Migrates restored state step by step to the current schema.

    Migrations add empty collections and record themselves in aibuddy/meta.
    Existing records are not rewritten; readers default fields that earlier
    schemas did not have.
    """
    with state.indexLock:
        state.indexGeneration += 1
        state.lexicalIndex = None
    meta = _load(ctx.memory, _META)
    if not isinstance(meta, dict):
        raise RuntimeError(f"Unsupported AI Buddy state: {meta!r}.")
    schema = meta.get("schema")
    if schema == STATE_SCHEMA:
        _recordRestart(ctx)
        return
    if schema not in _MIGRATIONS:
        raise RuntimeError(f"Unsupported AI Buddy state schema: {schema!r}.")
    transaction = ctx.memory.openTransaction()
    migrations = list(meta.get("migrations", []))
    while schema in _MIGRATIONS:
        target, sequences = _MIGRATIONS[schema]
        for kind in sequences:
            transaction.set(_SEQUENCES[kind][0], 0)
        if "rule" in sequences:
            _seedRules(ctx, transaction, _now({}))
        migrations.append({"from": schema, "to": target, "at": _now({})})
        schema = target
    transaction.set(_META, {**meta, "schema": schema, "migrations": migrations})
    transaction.commit()
    _recordRestart(ctx)


def _recordRestart(ctx) -> None:
    """Records that the application restarted, for the next prompt to state."""
    transaction = ctx.memory.openTransaction()
    _restoreReview(transaction)
    # Older saves may contain an answer generated before the final amendment.
    for work in _openWork(transaction):
        record = _lastInference(transaction, work)
        if record and record["state"] in ("prepared", "generated") and not _matchesAttempt(work, record):
            _supersede(transaction, record, "restored-amendment", _now(None))
            dispositions = dict(work["inputDispositions"])
            for key in work["inputExperienceIds"]:
                if dispositions.get(key, {}).get("state") != "processed":
                    dispositions[key] = {"state": "pending"}
            transaction.set(_addressOf(work["id"]), {**work, "inputDispositions": dispositions})
    lifecycle = _lifecycle(transaction)
    notice = {"kind": "restart", "lastSeenAt": lifecycle.get("lastSeenAt")}
    transaction.set(
        _LIFECYCLE,
        {**lifecycle, "notices": [*lifecycle.get("notices", []), notice], "restarts": lifecycle.get("restarts", 0) + 1},
    )
    transaction.commit()
