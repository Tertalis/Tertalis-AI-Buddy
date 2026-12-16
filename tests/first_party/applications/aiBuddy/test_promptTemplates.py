"""Template composition contracts, offered actions and saved inference compatibility."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def override(tmp_path, *, parts=None, templates=None, phrases=None):
    path = tmp_path / "overrides.json5"
    path.write_text("// Local override with JSON5 trailing commas.\n" + json.dumps({
        "format": "aibuddy.prompt-template@1", "parts": parts or {},
        "templates": templates or {}, "phrases": phrases or {},
    }), encoding="utf-8")
    return {"promptOverrides": str(path)}


def context(engine, **changes):
    values = dict(personality={"name": "Buddy", "summary": "Test personality."}, now="2026-12-02T12:00:00+01:00",
                  work=engine._workDefaults({"id": "w000001", "kind": "task", "purpose": "Task {notATemplate}"}),
                  byId={}, related={}, recent=[], relevant=[], storedCount=0, importantState=[], relevantState=[],
                  allowContinue=True, timeLines=[], notices=[], movesPerStep=3, stepsInPrompt=3,
                  canStartActivity=False, rules=[], ruleScope="general")
    values.update(changes)
    return engine._activeContext(**values)


def bundle(engine, *, parts=None, templates=None):
    default = engine._standalonePromptBundle()
    configuredParts = copy.deepcopy(default.parts)
    configuredTemplates = copy.deepcopy(default.templates)
    configuredParts.update(parts or {})
    configuredTemplates.update(templates or {})
    return engine._PromptBundle(configuredTemplates, configuredParts, default.phrases, "test.json5")


def test_template_controls_order_literal_parts_and_nonrecursive_data(engine):
    configured = bundle(engine, parts={"introduction": "Literal {{braces}}: {name}"}, templates={"active": [
        {"ref": "situation"}, {"ref": "introduction"}, {"ref": "action.say"},
        {"ref": "thinkingProtocol"}, {"ref": "latestExperiences"}]})
    text, evidence = configured.render("active", context(engine))
    assert text.index("Task {notATemplate}") < text.index("Literal {braces}: Buddy")
    assert evidence["offeredActions"] == ["say"]
    assert evidence["configurationSha256"] == configured.digest
    assert evidence["root"] == "active"


@pytest.mark.parametrize("bad", [
    {"ref": "missing"}, {"ref": "loop"}, "{name.__class__}", "{name!r}", "{name:20}", "{missing}",
    {"data": "missing"}, {"data": "rules"}, {"if": "expression > 0", "then": "x"},
    {"ref": "situation", "extra": True}, {"action": "delete", "text": "x"},
    {"items": "rules", "format": "{text}"}, {"items": "situation", "format": "{text}"},
    {"items": "memories", "format": "{number}: {text}"},
    {"action": "say", "text": {"ref": "situation"}}, 42,
])
def test_invalid_templates_fail_with_definition_context(engine, bad):
    with pytest.raises((TypeError, ValueError), match="test.json5"):
        bundle(engine, parts={"loop": bad})


def test_duplicate_json5_keys_and_nonfinite_values_are_rejected(engine):
    assert engine._json5Object('{"x": 1, // comment\n}', "ok.json5") == {"x": 1}
    for text in ('{"x": 1, "x": 2}', '{"x": NaN}', '{"x": Infinity}', "[]"):
        with pytest.raises(ValueError, match="bad.json5"):
            engine._json5Object(text, "bad.json5")


def test_reference_expansion_and_output_are_bounded(engine):
    parts = {"depth0": "x"}
    for number in range(1, 35):
        parts[f"depth{number}"] = {"ref": f"depth{number - 1}"}
    with pytest.raises(ValueError, match="limits"):
        bundle(engine, parts=parts)
    ctx = context(engine)
    ctx["sources"]["situation"]["rows"] = [{"text": "x" * 1_000_001}]
    with pytest.raises(ValueError, match="exceeds"):
        bundle(engine).render("active", ctx)


def test_whole_definition_override_and_input_isolation(engine):
    parts = {"introduction": ["replacement"]}
    configured = bundle(engine, parts=parts)
    parts["introduction"].append("late change")
    text, _ = configured.render("active", context(engine))
    assert "replacement\n\nAbout you:" in text
    assert "late change" not in text and "This is not a chat transcript" not in text


def test_all_memory_states_and_rendered_ids(engine):
    configured = bundle(engine)
    ctx = context(engine)
    assert "no personal memories yet" in configured.render("active", ctx)[0]
    ctx["facts"]["hasPersonalMemories"] = True
    assert "No other memories were found" in configured.render("active", ctx)[0]
    ctx["facts"]["retrievalEnabled"] = False
    assert "retrieval is disabled" in configured.render("active", ctx)[0]
    ctx["facts"]["retrievalEnabled"] = True
    ctx["sources"]["memories"] = engine._source(["Stored {literal}"], ["m000001"])
    text, evidence = configured.render("active", ctx)
    assert "Stored {literal}" in text and evidence["shown"]["memories"] == ["m000001"]
    text, evidence = bundle(engine, parts={"memories": "Nothing selected for display."}).render("active", ctx)
    assert "Stored {literal}" not in text and "memories" not in evidence["shown"]


def test_numbered_rule_prerequisites_are_independent_of_section_order(engine):
    ctx = context(engine, rules=[{"id": "r000009", "text": "Rule nine", "editable": True},
                               {"id": "r000002", "text": "Rule two", "editable": False}])
    configured = bundle(engine, templates={"active": [{"ref": "actions"}, {"ref": "rules"}, {"ref": "situation"},
                                                      {"ref": "thinkingProtocol"}, {"ref": "latestExperiences"}]})
    text, evidence = configured.render("active", ctx)
    assert "1. Rule nine" in text and "2. Rule two (protected)" in text
    assert evidence["shown"]["rules"] == ["r000009", "r000002"]
    assert "revise" in evidence["offeredActions"]
    _, hidden = bundle(engine, parts={"rules": []}).render("active", ctx)
    assert "revise" not in hidden["offeredActions"] and "disregard" not in hidden["offeredActions"]
    with pytest.raises(ValueError, match="repeated"):
        bundle(engine, templates={"active": [{"ref": "rules"}, {"ref": "rules"},
                                             {"ref": "situation"}, {"ref": "actions"}]}).render("active", ctx)


def test_missing_context_or_only_unavailable_actions_cannot_run(engine):
    for template in ([{"ref": "introduction"}, {"ref": "actions"}],
                     [{"ref": "situation"}, {"action": "choose", "text": "choose"}]):
        with pytest.raises(ValueError):
            bundle(engine, templates={"active": template}).render("active", context(engine))


def test_configuration_paths_are_pack_relative_and_unknown_values_fail_before_start(engine, tmp_path):
    base = Path(engine.__file__).parent
    path = tmp_path / "new-template.json5"
    path.write_text(json.dumps({"format": engine.PROMPT_FORMAT, "templates": []}), encoding="utf-8")
    ctx = SimpleNamespace(packRoot=base, config={"aiBuddy": {"promptTemplate": str(path)}},
                          io=SimpleNamespace(readText=lambda selected: Path(selected).read_text(encoding="utf-8"),
                                           observeFile=lambda selected: {"state": "file" if Path(selected).is_file() else "missing"}))
    with pytest.raises(ValueError, match="must be objects"):
        engine._loadPromptBundle(ctx)
    ctx.config["aiBuddy"] = {"promptParts": False}
    with pytest.raises(ValueError, match="promptParts"):
        engine._loadPromptBundle(ctx)


def test_omitted_say_cannot_be_executed_even_when_response_is_developer_replaced(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"action.say": []})
    h = makeHarness(["<say>not delivered</say><remember>keep this</remember>"], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.continueExecution()
    h.settle()
    h.driver.replaceOutput("<thinking>Consider the input.</thinking><say>still not delivered</say><remember>edited memory</remember>")
    h.continueRun()
    assert h.spoken == []
    assert h.finished[0]["rememberedIds"] == ["m000001"]
    assert "say-not-offered-ignored" in h.finished[0]["interpretation"]["warnings"]


def test_unrendered_memories_do_not_block_recall(makeHarness, tmp_path):
    h = makeHarness(["<recall>garden</recall>", "<say>done</say>"],
                    settings=override(tmp_path, parts={"memories": [], "previousSteps": []}),
                    memory={"recentLimit": 0})
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "The garden has roses."})
    h.run("garden")
    first = h.finished[0]
    assert first["inputs"]["automaticRetrieval"]["results"]
    assert first["recalls"][0]["results"][0]["id"] == "m000001"
    assert "memories" not in first["rendering"]["shown"]
    assert h.work("w000001")["shownMemoryIds"] == []


def test_omitted_lifecycle_notices_survive_and_do_not_leak_between_instances(makeHarness, tmp_path):
    hidden = makeHarness(["<say>A</say>"], settings=override(tmp_path, parts={"lifecycle": [], "introduction": "Instance A"}))
    otherPath = tmp_path / "other.json5"
    otherPath.write_text('{"format":"aibuddy.prompt-template@1","parts":{"introduction":"Instance B"}}', encoding="utf-8")
    visible = makeHarness(["<say>B</say>"], settings={"promptOverrides": str(otherPath)})
    for h in (hidden, visible):
        h.developer("aiBuddy.debug.lifecycle.change@1", {"action": "deactivate"})
        h.developer("aiBuddy.debug.lifecycle.change@1", {"action": "activate"})
        h.run("hello")
    assert "Instance A" in hidden.finished[0]["builtPrompt"] and "Instance B" not in hidden.finished[0]["builtPrompt"]
    assert "Instance B" in visible.finished[0]["builtPrompt"] and "Instance A" not in visible.finished[0]["builtPrompt"]
    assert hidden.state.load("aibuddy/lifecycle")["notices"]
    assert visible.state.load("aibuddy/lifecycle")["notices"] == []


def test_configuration_is_frozen_until_restart_and_prepared_prompt_is_frozen_across_restart(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Old introduction"})
    h = makeHarness(["<say>first</say>"], settings=settings)
    h.run("first")
    override(tmp_path, parts={"introduction": "New introduction"})
    h.driver.setBreakBeforeInference(True)
    h.run("second")
    pending = h.pauses[-1]
    assert "Old introduction" in pending["prompt"] and "New introduction" not in pending["prompt"]
    identifier = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    restored = makeHarness(["<say>second</say>", "<say>third</say>"], applicationId=identifier, settings=settings)
    restored.settle()
    assert restored.finished[0]["submittedPrompt"] == pending["prompt"]
    restored.run("third")
    assert "New introduction" in restored.finished[-1]["builtPrompt"] and "Old introduction" not in restored.finished[-1]["builtPrompt"]
    assert restored.state.load("aibuddy/personality")["name"] == "Buddy"


def test_passive_template_cannot_offer_speech(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"reflection.actions": [
        {"action": "say", "text": "Say something"},
        {"action": "remember", "text": "Remember something"}]})
    h = makeHarness(["<say>hello</say>", "<say>forbidden</say><remember>reflection</remember>"], settings=settings)
    h.run("hello")
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert h.spoken == ["hello"]
    assert h.finished[-1]["rendering"]["offeredActions"] == ["remember"]
    assert "Say something" not in h.finished[-1]["builtPrompt"]


def _write_record(h, record):
    transaction = h.state.openTransaction()
    transaction.set(f"aibuddy/inferences/{record['id']}", record)
    transaction.commit()


@pytest.mark.parametrize("legacy", [False, True])
def test_generated_response_uses_its_original_permissions_after_restart(makeHarness, tmp_path, legacy):
    settings = override(tmp_path, parts={} if legacy else {"action.say": []})
    h = makeHarness(["<say>response before restart</say>"], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.continueExecution()
    h.settle()
    record = h.read("aiBuddy.debug.record.describe@1", {"id": h.outputPauses[-1]["inferenceId"]})
    assert record["state"] == "generated"
    if legacy:
        record.pop("rendering")
        record.pop("metrics")
        record.pop("resultContract")
        _write_record(h, record)
    applicationId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    settings = override(tmp_path, parts={"action.say": []} if legacy else {})
    restored = makeHarness([], applicationId=applicationId, settings=settings)
    restored.settle()
    assert restored.spoken == (["response before restart"] if legacy else [])
    assert restored.finished[0]["generatedOutput"] == record["generatedOutput"]
    assert len(restored.providerPrompts()) == 1, "generated records are processed without a second model call"


def test_rules_omitted_from_prompt_cannot_be_edited_by_number(makeHarness, tmp_path):
    h = makeHarness(["<revise>1:changed</revise><disregard>1:skip</disregard>"],
                    settings=override(tmp_path, parts={"rules": []}))
    h.developer("aiBuddy.debug.rule.add@1", {"scope": "general", "text": "Keep this rule", "editable": True})
    before = h.read("aiBuddy.debug.rule.list@1")
    h.run("hello")
    assert h.read("aiBuddy.debug.rule.list@1") == before
    assert "revise" not in h.finished[0]["rendering"]["offeredActions"]
    assert h.finished[0]["disregarded"] == []

def test_runtime_prompt_layers_and_source_precedence(engine, tmp_path):
    base = Path(engine.__file__).parent
    for name in ("prompt-template.json5", "prompt-parts.json5"):
        (tmp_path / name).write_bytes((base / name).read_bytes())
    original = engine._standalonePromptBundle()
    localParts = {"format": engine.PROMPT_FORMAT, "parts": dict(original.parts, introduction="Local"),
                  "phrases": original.phrases}
    (tmp_path / "prompt-parts.local.json5").write_text(json.dumps(localParts), encoding="utf-8")
    (tmp_path / "prompt-overrides.local.json5").write_text(
        json.dumps({"format": engine.PROMPT_FORMAT, "parts": {"introduction": "Hand override"}}), encoding="utf-8")
    (tmp_path / "prompt-editor.local.json5").write_text(
        json.dumps({"format": engine.PROMPT_FORMAT, "parts": {"introduction": "Editor overlay"}}), encoding="utf-8")
    ctx = SimpleNamespace(packRoot=tmp_path, config={"aiBuddy": {}},
                          io=SimpleNamespace(readText=lambda path: path.read_text(encoding="utf-8"),
                                             observeFile=lambda path: {"state": "file" if path.is_file() else "missing"}))
    enabled = engine._loadPromptBundle(ctx)
    assert enabled.parts["introduction"] == "Editor overlay"
    assert enabled.configurationSources["definitionSources"]["parts"]["introduction"] == "editor"
    assert enabled.configurationSources["editorMasks"]["parts"] == ["introduction"]
    assert enabled.configurationSources["files"]["parts"].endswith("prompt-parts.local.json5")
    disabled = engine._loadPromptBundle(ctx, editorEnabled=False)
    assert disabled.parts["introduction"] == "Hand override"
    assert disabled.configurationSources["definitionSources"]["parts"]["introduction"] == "override"
    ctx.config["aiBuddy"]["promptParts"] = "prompt-parts.json5"
    explicit = engine._loadPromptBundle(ctx, editorEnabled=False)
    assert explicit.configurationSources["files"]["parts"].endswith("prompt-parts.json5")
    assert explicit.parts["introduction"] == "Hand override"
    engine._validatePromptCandidate(enabled)


def test_reload_keeps_prepared_prompt_permissions_and_rejects_bad_candidate(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Old prompt", "action.say": []})
    h = makeHarness(["<say>not offered</say><remember>first</remember>", "<say>new answer</say>"], settings=settings)
    before = h.read("aiBuddy.debug.prompt.describe@1")
    h.driver.setBreakBeforeInference(True)
    h.run("first")
    old = h.read("aiBuddy.debug.record.describe@1", {"id": h.pauses[-1]["inferenceId"]})
    assert "Old prompt" in old["prompt"] and "say" not in old["rendering"]["offeredActions"]
    override(tmp_path, parts={"thinkingProtocol": []})
    with pytest.raises(Exception, match="render probe"):
        h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert h.read("aiBuddy.debug.prompt.describe@1") == before
    override(tmp_path, parts={"introduction": "New prompt"})
    result = h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert result["revision"] == before["revision"] + 1
    assert h.read("aiBuddy.debug.prompt.describe@1") == result
    assert h.read("aiBuddy.debug.record.describe@1", {"id": old["id"]}) == old
    h.continueRun()
    assert h.spoken == [] and h.finished[-1]["rendering"]["configurationSha256"] == before["configurationSha256"]
    h.run("second")
    nextRecord = h.read("aiBuddy.debug.record.describe@1", {"id": h.pauses[-1]["inferenceId"]})
    assert "New prompt" in nextRecord["prompt"] and "say" in nextRecord["rendering"]["offeredActions"]
    assert nextRecord["rendering"]["configurationRevision"] == result["revision"]
    h.continueRun()
    assert h.spoken == ["new answer"]


def test_discarded_reload_marker_does_not_activate_candidate(engine):
    link = engine.HostLink("test-run")
    link.promptBundle = "old"
    marker = {"applicationRunId": "test-run", "revision": 2, "configurationSha256": "new"}
    link.pendingPrompt = (marker, "new")
    link.resolvePrompt(None)
    assert link.promptBundle == "old" and link.pendingPrompt is None
    link.pendingPrompt = (marker, "new")
    link.resolvePrompt(marker)
    assert link.promptBundle == "new" and link.pendingPrompt is None
