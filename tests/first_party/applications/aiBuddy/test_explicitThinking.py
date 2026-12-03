"""Explicit-thought framing, no-action failures, snapshots and record compatibility."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

import pytest


@pytest.mark.parametrize("raw", [
    "<say>early</say>", "preface<thinking>think</thinking><say>late</say>",
    "<thinking></thinking>", "<thinking>   </thinking>", "<thinking>unfinished<say>unsafe</say>",
    "<thinking>one</thinking><say>literal </thinking> in speech</say>",
    "<think>native</think><thinking>application</thinking>",
    "<THINKING>wrong delimiters</THINKING>", "<thinking/> <say>no</say>",
    "<thinking>valid thought</thinking><say>early</say><remember>unclosed",
    "<thinking>valid thought</thinking>plain tail <say>late</say>",
    "<thinking>valid thought</thinking><unknown>bad</unknown>",
])
def test_invalid_frame_is_rejected_before_action_extraction(engine, raw):
    with pytest.raises(engine.ThinkingFormatError):
        engine.interpretResult(raw)


def test_commands_discussed_in_thought_are_inert(engine):
    result = engine.interpretResult(" \n<thinking>Consider <say>do not speak</say><remember>do not store</remember> "
                                    "and <reveal>1,1</reveal>.</thinking><say>Chosen response</say>")
    assert result["communications"] == ["Chosen response"]
    assert result["remember"] == [] and result["gameMoves"] == []
    assert "do not speak" in result["thinking"]
    assert result["actionText"] == "<say>Chosen response</say>"
    assert result["contract"] == engine.RESULT_CONTRACT
    literal = engine.interpretResult("<thinking>Explain the notation.</thinking><say>Example: <remember>literal</remember></say>")
    assert literal["communications"] == ["Example: <remember>literal</remember>"] and literal["remember"] == []


def test_last_thinking_close_keeps_embedded_tags_and_commands_inert(engine):
    thought = "Consider <thinking>example</thinking><say>inert</say> and <thinking> by itself."
    result = engine.interpretResult(f"<thinking>{thought}</thinking><say>Delivered</say>")
    assert result["thinking"] == thought
    assert result["communications"] == ["Delivered"]


def test_thought_only_and_native_artifacts_are_not_actions(engine):
    result = engine.interpretResult("<thinking>No action is needed.</thinking>")
    assert result["communications"] == [] and result["thinking"] == "No action is needed."
    result = engine.interpretResult("<thinking>Choose silence.</thinking><think><say>native</say></think>")
    assert result["communications"] == []
    assert "native" not in result["thinking"] and result["actionText"] == ""
    legacy = engine.interpretResult("old thought <say>old response</say>", contract=engine.LEGACY_RESULT_CONTRACT)
    assert legacy["thinking"] == "old thought" and legacy["communications"] == ["old response"]
    with pytest.raises(ValueError, match="Unsupported"):
        engine.interpretResult("<thinking>yes</thinking>", contract="future")


def raw(text):
    return {"text": text, "verbatim": True}


@pytest.mark.parametrize("invalid", ["<say>must not speak</say><remember>must not store</remember>",
                                     "<thinking>Decide.</thinking><say>must not speak</say><remember>unclosed"])
def test_invalid_output_is_stable_paused_and_repairable_without_side_effects(makeHarness, invalid):
    h = makeHarness([raw(invalid)])
    h.run("hello")
    assert h.spoken == [] and h.finished == []
    pause = h.driver.pausedSnapshot
    assert pause["phase"] == "output" and pause["formatError"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": pause["inferenceId"]})
    assert record["state"] == "generated" and record["formatError"]
    assert h.state.load("aibuddy/memories/sequence") == 0
    assert h.work(record["workId"])["state"] == "in-progress"
    sequence = h.driver.link.sequence
    h.settle()
    assert h.driver.link.sequence == sequence, "invalid output must stay idle without automatic retries"
    h.driver.continueExecution()
    h.settle()
    assert len(h.providerPrompts()) == 1 and h.spoken == []
    h.driver.continueExecution(pauseId=h.driver.pausedSnapshot["pauseId"],
                               editedOutput="<thinking>Reply to the greeting.</thinking><say>Hello</say>")
    h.settle()
    assert h.spoken == ["Hello"]
    assert h.finished[0]["formatError"] is None
    assert h.finished[0]["generatedOutput"] == invalid


def test_explicit_retry_retains_rejected_attempt_and_stale_pause_conflicts(makeHarness):
    h = makeHarness([raw("bad format"), "<thinking>Consider the greeting.</thinking><say>good</say>"])
    h.run("hello")
    pause = h.driver.pausedSnapshot
    h.driver.retryOutput(pauseId=pause["pauseId"]).result(timeout=5)
    h.settle()
    assert h.spoken == ["good"] and len(h.providerPrompts()) == 2
    result = h.finished[0]
    assert result["rejectedAttempts"][0]["rawOutput"] == "bad format"
    assert result["rejectedAttempts"][0]["formatError"]
    assert h.providerPrompts()[0] == h.providerPrompts()[1]
    with pytest.raises(Exception, match="no longer current"):
        h.driver.retryOutput(pauseId=pause["pauseId"]).result(timeout=5)


def test_invalid_passive_output_does_not_advance_cursor_or_create_work(makeHarness):
    h = makeHarness(["<say>hello</say>", raw("<remember>bad</remember><react>wake</react>")])
    h.run("hello")
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert h.driver.pausedSnapshot["formatError"]
    from backend.values import MISSING
    assert h.state.load("aibuddy/passive/cursor") is MISSING
    assert h.state.load("aibuddy/memories/sequence") == 0
    assert h.state.load("aibuddy/work/sequence") == 2
    assert h.spoken == ["hello"]


def test_latest_snapshot_includes_newer_events_and_uses_record_order_for_ties(makeHarness):
    h = makeHarness(["<continue>more consideration</continue>", "<say>done</say>"])
    h.stepInferences(1)
    h.driver.submitInput("first input")
    assert h.driver.waitQuiet(5)
    # Other recorded experience arrives after the undertaking started. It must
    # be selected even though it is newer than the earliest input experience.
    tx = h.state.openTransaction()
    tx.set("aibuddy/experiences/e000002", {"id": "e000002", "kind": "user-message", "receivedAt": h.clock(),
                                         "text": "a later experience", "workId": "other"})
    tx.set("aibuddy/experiences/sequence", 2)
    tx.commit()
    h.settle()
    first, second = h.finished
    snapshot = second["inputs"]["experienceSnapshot"]
    assert snapshot["cutoff"] == 2 and snapshot["previousCutoff"] == 1
    assert snapshot["newIds"] == ["e000002"] and snapshot["newCount"] == 1
    assert "a later experience" in second["builtPrompt"]
    assert second["builtPrompt"].count("first input") == 1
    assert first["resultContract"] == second["resultContract"] == "aibuddy.result.tags@7"


def test_no_new_experience_and_disabled_window_are_explicit(makeHarness):
    h = makeHarness(["<continue>more</continue>", "<say>done</say>"], memory={"recentLimit": 0})
    h.run("input")
    second = h.finished[1]
    assert "No new experiences" in second["builtPrompt"]
    assert "excluded by recentLimit=0" in second["builtPrompt"]
    assert second["inputs"]["experienceSnapshot"]["selectedIds"] == []
    assert second["rendering"]["shown"]["latestExperiences"] == []


def test_saved_generated_legacy_record_keeps_legacy_contract(makeHarness):
    h = makeHarness([raw("legacy thought <say>legacy reply</say>")])
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.continueExecution()
    h.settle()
    record = h.read("aiBuddy.debug.record.describe@1", {"id": h.outputPauses[-1]["inferenceId"]})
    record.pop("resultContract")
    record["rendering"]["contract"] = "aibuddy.prompt-render@1"
    tx = h.state.openTransaction()
    tx.set(f"aibuddy/inferences/{record['id']}", record)
    tx.commit()
    appId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    restored = makeHarness([], applicationId=appId)
    restored.settle()
    assert restored.spoken == ["legacy reply"]
    assert restored.finished[0]["interpretation"]["contract"] == "aibuddy.result.tags@6"
    assert len(restored.providerPrompts()) == 1


def test_saved_prepared_legacy_prompt_does_not_acquire_new_output_syntax(makeHarness):
    h = makeHarness([])
    h.driver.setBreakBeforeInference(True)
    h.run("old prepared prompt")
    identifier = h.pauses[0]["inferenceId"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": identifier})
    record.pop("resultContract")
    record["rendering"]["contract"] = "aibuddy.prompt-render@1"
    record["prompt"] = record["builtPrompt"] = "Legacy prompt: decide what to do."
    tx = h.state.openTransaction()
    tx.set(f"aibuddy/inferences/{identifier}", record)
    tx.commit()
    appId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    restored = makeHarness([raw("old free thought <say>old response</say>")], applicationId=appId)
    restored.settle()
    assert restored.spoken == ["old response"]
    assert restored.providerPrompts() == ["Legacy prompt: decide what to do."]


def test_required_thinking_protocol_cannot_be_omitted(makeHarness, tmp_path):
    import json
    path = tmp_path / "override.json5"
    path.write_text(json.dumps({"format": "aibuddy.prompt-template@2", "parts": {"thinkingProtocol": []}}), encoding="utf-8")
    h = makeHarness([], settings={"promptOverrides": str(path)})
    h.run("hello")
    assert h.providerPrompts() == []
    assert h.runtime.executor.snapshot()["phase"] == "faulted"
    assert any("thinkingProtocol" in line for line in h.diagnostics)


def test_native_policy_is_explicit_and_does_not_mutate_user_options(engine):
    original = {"chatTemplateKwargs": {"enable_thinking": False, "other": "value"}}
    ctx = SimpleNamespace(config={"aiBuddy": {"providerOptions": original}},
                          io=SimpleNamespace(readText=lambda path: path.read_text(encoding="utf-8")),
                          packRoot=Path(engine.__file__).parent)
    options = engine._settings(ctx)["providerOptions"]
    assert options["reasoningEffort"] == "none" and options["chatTemplateKwargs"]["enable_thinking"] is False
    assert "reasoningEffort" not in original
    for conflicting in ({"reasoningEffort": "high"}, {"chatTemplateKwargs": {"enable_thinking": True}}):
        ctx.config["aiBuddy"]["providerOptions"] = conflicting
        with pytest.raises(ValueError, match="conflict"):
            engine._settings(ctx)
    ctx.config["aiBuddy"]["nativeReasoning"] = "preserve"
    assert engine._settings(ctx)["providerOptions"] == conflicting


def test_unexpected_native_reasoning_is_reported_without_becoming_application_thought(makeHarness):
    h = makeHarness([{"metadataFirst": True, "reasoning": "private native text",
                      "text": "<thinking>Consider the actual input.</thinking><say>hello</say>"}])
    h.run("input")
    record = h.finished[0]
    assert record["nativeReasoning"] == {"policy": "off", "observed": True}
    assert record["interpretation"]["thinking"] == "Consider the actual input."
    assert "private native text" not in str(record)
    assert any("native reasoning was observed" in line for line in h.diagnostics)
