"""Template composition contracts, offered actions and saved inference compatibility."""
from __future__ import annotations

import copy
import json
import shutil
import sys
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
                          io=SimpleNamespace(readObservedText=lambda selected: {"value": Path(selected).read_bytes().decode("utf-8"),
                                                                             "observation": {"path": str(Path(selected).resolve())}},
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
                          io=SimpleNamespace(readObservedText=lambda path: {"value": path.read_bytes().decode("utf-8"),
                                                                         "observation": {"path": str(path.resolve())}},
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


def test_reload_distinguishes_content_revision_and_source_text(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Experiment"})
    h = makeHarness([], settings=settings)
    h.settle()
    address = "aibuddy/host/prompt-committed"
    first = h.read("aiBuddy.debug.prompt.describe@1")
    initialMarker = h.state.load(address)
    initialStateRevision = h.state.revisionId(address)
    assert h.developer("aiBuddy.debug.prompt.reload@1", {}) == first
    assert h.state.load(address) == initialMarker and h.state.revisionId(address) == initialStateRevision

    path = Path(settings["promptOverrides"])
    path.write_text(path.read_text(encoding="utf-8") + "\n// A new comment only\n", encoding="utf-8")
    provenance = h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert provenance["configurationSha256"] == first["configurationSha256"]
    assert provenance["revision"] == first["revision"]
    assert provenance["fileTextSha256"]["override"] != first["fileTextSha256"]["override"]
    changedMarker = h.state.load(address)
    assert changedMarker["token"] != initialMarker["token"]
    assert h.read("aiBuddy.debug.prompt.describe@1") == provenance

    changed = h.developer("aiBuddy.debug.prompt.reload@1", {"editorEnabled": False})
    assert changed["revision"] == first["revision"] and changed["editorEnabled"] is False
    assert h.state.load(address)["token"] != changedMarker["token"]

    override(tmp_path, parts={"introduction": "Another experiment"})
    content = h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert content["revision"] == first["revision"] + 1
    assert content["configurationSha256"] != first["configurationSha256"]


def test_prompt_revision_resumes_from_saved_marker(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Version one"})
    h = makeHarness([], settings=settings)
    h.settle()
    initial = h.read("aiBuddy.debug.prompt.describe@1")
    override(tmp_path, parts={"introduction": "Version two"})
    second = h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert second["revision"] == initial["revision"] + 1
    appId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    h2 = makeHarness([], applicationId=appId, settings=settings)
    h2.settle()
    restored = h2.read("aiBuddy.debug.prompt.describe@1")
    assert restored["applicationRunId"] != second["applicationRunId"]
    assert restored["revision"] == second["revision"]
    assert restored["configurationSha256"] == second["configurationSha256"]
    assert h2.developer("aiBuddy.debug.prompt.reload@1", {}) == restored
    h2.driver.requestSave()
    h2.settle()
    h2.close()

    override(tmp_path, parts={"introduction": "Version three while stopped"})
    h3 = makeHarness([], applicationId=appId, settings=settings)
    h3.settle()
    edited = h3.read("aiBuddy.debug.prompt.describe@1")
    assert edited["revision"] == restored["revision"] + 1
    assert edited["configurationSha256"] != restored["configurationSha256"]


def test_aborted_provenance_reload_does_not_match_prior_success(engine):
    link = engine.HostLink("test-run")
    old = SimpleNamespace(revision=3, digest="same-content")
    changed = SimpleNamespace(revision=3, digest="same-content")
    link.promptBundle = old
    prior = engine._promptMarker(link, old)
    candidate = engine._promptMarker(link, changed)
    assert prior["revision"] == candidate["revision"]
    assert prior["configurationSha256"] == candidate["configurationSha256"]
    assert prior["token"] != candidate["token"]
    link.pendingPrompt = (candidate, changed)
    link.resolvePrompt(prior)
    assert link.promptBundle is old
    assert link.pendingPrompt is None


def _establish_while_paused(h, engine, kind, **kwargs):
    # Directly set up real committed fixtures on the paused lane, before the
    # executor can prepare anything. Actual preparation is then run normally.
    h.holdQueue()
    transaction = h.state.openTransaction()
    workId = engine._newWork(transaction, kind=kind, now=h.clock(), origin={"by": "test"}, **kwargs)
    transaction.commit()
    return workId


@pytest.mark.parametrize("kind", ["task", "memory-processing", "salient-subjects"])
def test_fresh_preview_is_read_only_and_matches_immediate_preparation(makeHarness, engine, kind):
    h = makeHarness([])
    h.driver.setBreakBeforeInference(True)
    h.settle()
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "Remember the garden."})
    workId = _establish_while_paused(h, engine, kind, purpose="Inspect garden")
    before = h.state.snapshot()
    selected = h.read("aiBuddy.debug.prompt.preview@1")
    preview = h.read("aiBuddy.debug.prompt.preview@1", {"workId": workId})
    assert selected == preview
    assert preview["available"] and preview["mode"] == "fresh-current-state"
    assert preview["workId"] == workId
    assert preview["characters"] == len(preview["prompt"])
    assert preview["modelTokens"] is None
    assert preview["rendering"]["root"] == ("active" if kind == "task" else kind)
    assert preview["rendering"]["shown"]
    assert len(preview["rendering"]["composition"]) > 0
    assert preview["rendering"]["composition"][0]["kind"] == "part"
    assert h.state.snapshot() == before
    assert not h.providerPrompts() and not h.spoken

    h.settle()
    record = h.read("aiBuddy.debug.record.describe@1", {"id": h.pauses[-1]["inferenceId"]})
    assert record["workId"] == workId and record["prompt"] == preview["prompt"]
    assert record["inputs"] == preview["inputs"]
    assert all(preview["rendering"][key] == value for key, value in record["rendering"].items())
    assert "composition" not in record["rendering"], "trace is preview-only"


def test_preview_exposes_order_and_omissions_from_actual_active_configuration(makeHarness, engine, tmp_path):
    settings = override(tmp_path, parts={"action.say": [], "memories": []})
    h = makeHarness([], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.settle()
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "Relevant garden memory"})
    workId = _establish_while_paused(h, engine, "task", purpose="garden")
    preview = h.read("aiBuddy.debug.prompt.preview@1", {"workId": workId})
    evidence = preview["rendering"]
    assert "say" in evidence["eligibleActions"] and "say" not in evidence["offeredActions"]
    assert "say" in evidence["omittedEligibleActions"]
    assert any(part["kind"] == "part" and part["name"] == "action.say"
               and not part["emitted"] and part["definitionSource"] == "override" for part in evidence["composition"])
    assert "memories" in evidence["unshownSources"]
    assert "situation" in [entry["name"] for entry in evidence["composition"] if entry["kind"] == "source"]
    h.settle()


def test_preview_distinguishes_frozen_from_fresh_after_reload(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Frozen text", "action.say": []})
    h = makeHarness([], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.run("input")
    old = h.pauses[-1]
    initial = h.read("aiBuddy.debug.prompt.preview@1")
    assert initial["mode"] == "frozen" and initial["prompt"] == old["prompt"]
    override(tmp_path, parts={"introduction": "Fresh text"})
    active = h.developer("aiBuddy.debug.prompt.reload@1", {})
    h.driver.replacePrompt("DEVELOPER EDIT")
    h.settle()
    state = h.state.snapshot()
    frozen = h.read("aiBuddy.debug.prompt.preview@1")
    fresh = h.read("aiBuddy.debug.prompt.preview@1", {"workId": old["workId"]})
    assert frozen["prompt"] == "DEVELOPER EDIT" and frozen["promptEdited"]
    assert frozen["rendering"]["configurationSha256"] != active["configurationSha256"]
    assert frozen["activeConfiguration"] == active
    assert "say" not in frozen["rendering"]["offeredActions"]
    assert "Fresh text" in fresh["prompt"] and "say" in fresh["rendering"]["offeredActions"]
    assert "composition" not in frozen["rendering"]
    assert h.state.snapshot() == state and not h.providerPrompts()
    h.driver.continueExecution()
    h.settle()
    generated = h.read("aiBuddy.debug.prompt.preview@1")
    assert generated["inferenceState"] == "generated" and generated["prompt"] == "DEVELOPER EDIT"


def test_unavailable_preview_does_not_create_work_game_or_passive_cursor(makeHarness, engine):
    h = makeHarness([])
    h.settle()
    before = h.state.snapshot()
    assert not h.read("aiBuddy.debug.prompt.preview@1")["available"]
    assert h.state.snapshot() == before
    gameId = _establish_while_paused(h, engine, "minesweeper")
    transaction = h.state.openTransaction()
    passiveId = engine._newWork(transaction, kind="memory-processing", now=h.clock(), origin={"by": "test"})
    transaction.commit()
    before = h.state.snapshot()
    game = h.read("aiBuddy.debug.prompt.preview@1", {"workId": gameId})
    passive = h.read("aiBuddy.debug.prompt.preview@1", {"workId": passiveId})
    assert not game["available"] and "not yet materialized" in game["reason"]
    assert not passive["available"] and "No unprocessed material" in passive["reason"]
    assert h.state.snapshot() == before
    assert not h.providerPrompts() and not h.spoken


def test_provenance_reload_outer_job_cancel_is_not_activated(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Unchanging content"})
    h = makeHarness([], settings=settings)
    h.settle()
    address = "aibuddy/host/prompt-committed"
    before = h.read("aiBuddy.debug.prompt.describe@1")
    marker = h.state.load(address)
    path = Path(settings["promptOverrides"])
    path.write_text(path.read_text(encoding="utf-8") + "\n// provenance edit\n", encoding="utf-8")
    cancelled = []
    after = h.driver.link.sequence

    def cancelReturned(batch):
        # A returned handler has staged its candidate and child transaction;
        # the outer Job has not committed. Exercise actual platform abort.
        if (batch["sequence"] > after and not cancelled
                and batch.get("capabilityId") == "aiBuddy.debug.prompt.reload@1"
                and batch.get("outcome") == "returned"):
            cancelled.append(batch["jobId"])
            h.runtime.executor.cancel(batch["jobId"])

    h.driver.link.attach(cancelReturned)
    with pytest.raises(Exception):
        h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert cancelled
    assert h.state.load(address) == marker
    assert h.read("aiBuddy.debug.prompt.describe@1") == before
    h.driver.link.detach(cancelReturned)
    accepted = h.developer("aiBuddy.debug.prompt.reload@1", {})
    assert accepted["revision"] == before["revision"]
    assert accepted["fileTextSha256"] != before["fileTextSha256"]
    assert h.read("aiBuddy.debug.prompt.describe@1") == accepted


def _composer_snapshot(h):
    return h.read("aiBuddy.debug.prompt.composer.describe@1")


def _composer_payload(snapshot, **groups):
    return {"expected": snapshot["identity"], "overrides": groups}


def test_composer_preview_and_apply_keep_frozen_record_and_source_files(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Disk intro"})
    path = Path(settings["promptOverrides"])
    originalFile = path.read_bytes()
    h = makeHarness([], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.run("sample input")
    frozen = h.read("aiBuddy.debug.prompt.preview@1")
    initial = _composer_snapshot(h)
    request = _composer_payload(initial, parts={"introduction": "Draft intro", "action.say": []},
                                phrases={"personality.heading": "Draft personality heading:"})
    before = h.state.snapshot()
    candidate = h.read("aiBuddy.debug.prompt.composer.preview@1", request)
    assert candidate["mode"] == "draft-current-state"
    assert candidate["workId"] == frozen["workId"]
    assert "Draft intro" in candidate["prompt"] and "Draft personality heading:" in candidate["prompt"]
    assert "say" not in candidate["rendering"]["offeredActions"]
    assert "configurationRevision" not in candidate["rendering"]
    assert candidate["draftConfiguration"]["revision"] is None
    assert candidate["activeConfiguration"] == initial["activeConfiguration"]
    assert _composer_snapshot(h) == initial and h.state.snapshot() == before
    assert not h.providerPrompts() and path.read_bytes() == originalFile
    activated = h.developer("aiBuddy.debug.prompt.composer.apply@1", request)
    assert activated["revision"] == initial["identity"]["revision"] + 1
    assert activated["configurationSha256"] == candidate["draftConfiguration"]["configurationSha256"]
    assert activated["definitionSources"]["parts"]["introduction"] == "composer"
    assert activated["composerMasks"]["parts"] == ["action.say", "introduction"]
    assert _composer_snapshot(h)["diskDefinitions"]["parts"]["introduction"] == "Disk intro"
    record = h.read("aiBuddy.debug.prompt.preview@1")
    assert record["prompt"] == frozen["prompt"]
    assert record["rendering"] == frozen["rendering"] and "say" in record["rendering"]["offeredActions"]
    fresh = h.read("aiBuddy.debug.prompt.preview@1", {"workId": record["workId"]})
    assert "Draft intro" in fresh["prompt"] and "say" not in fresh["rendering"]["offeredActions"]
    assert path.read_bytes() == originalFile and not h.providerPrompts()


def test_composer_stale_identity_disk_changes_reload_and_explicit_reset(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Disk intro"})
    h = makeHarness([], settings=settings)
    h.settle()
    initial = _composer_snapshot(h)
    request = _composer_payload(initial, parts={"introduction": "Disk intro"})
    applied = h.developer("aiBuddy.debug.prompt.composer.apply@1", request)
    assert applied["revision"] == initial["identity"]["revision"]
    assert applied["configurationSha256"] == initial["identity"]["configurationSha256"]
    assert applied["activationToken"] != initial["identity"]["activationToken"]
    with pytest.raises(Exception, match="Active prompt configuration changed"):
        h.developer("aiBuddy.debug.prompt.composer.apply@1", request)
    current = _composer_snapshot(h)
    path = Path(settings["promptOverrides"])
    override(tmp_path, parts={"introduction": "New disk intro"})
    updatedFile = path.read_bytes()
    with pytest.raises(Exception, match="Prompt files changed"):
        h.developer("aiBuddy.debug.prompt.composer.apply@1", _composer_payload(current))
    assert _composer_snapshot(h) == current
    reloaded = h.developer("aiBuddy.debug.prompt.reload@1", {"editorEnabled": False})
    assert reloaded["revision"] == applied["revision"]
    assert reloaded["editorEnabled"] is False
    assert reloaded["activationToken"] != applied["activationToken"]
    new = _composer_snapshot(h)
    assert new["diskDefinitions"]["parts"]["introduction"] == "New disk intro"
    assert new["appliedOverrides"]["parts"]["introduction"] == "Disk intro"
    with pytest.raises(Exception, match="Active prompt configuration changed"):
        h.developer("aiBuddy.debug.prompt.reload@1", {"discardComposer": True, "expected": current["identity"]})
    reset = h.developer("aiBuddy.debug.prompt.reload@1", {"discardComposer": True, "expected": new["identity"]})
    assert reset["revision"] == reloaded["revision"] + 1
    assert reset["definitionSources"]["parts"]["introduction"] == "override"
    assert not any(_composer_snapshot(h)["appliedOverrides"].values())
    assert path.read_bytes() == updatedFile


def test_composer_invalid_draft_isolated_and_apply_discarded_on_restart(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Disk intro"})
    path = Path(settings["promptOverrides"])
    fileBefore = path.read_bytes()
    h = makeHarness([], settings=settings)
    h.settle()
    initial = _composer_snapshot(h)
    stateBefore = h.state.snapshot()
    assert h.read("aiBuddy.debug.prompt.composer.parse@1", {"text": '["x", // a comment\n]'}) == {"value": ["x"]}
    with pytest.raises(Exception):
        h.read("aiBuddy.debug.prompt.composer.parse@1", {"text": '{"x": 1, "x": 2}'})
    invalid = _composer_payload(initial, templates={"active": ["missing mandatory context"]})
    with pytest.raises(Exception):
        h.read("aiBuddy.debug.prompt.composer.preview@1", invalid)
    with pytest.raises(Exception):
        h.developer("aiBuddy.debug.prompt.composer.apply@1", invalid)
    assert _composer_snapshot(h) == initial and h.state.snapshot() == stateBefore
    valid = _composer_payload(initial, parts={"introduction": "Run-only intro"})
    applied = h.developer("aiBuddy.debug.prompt.composer.apply@1", valid)
    appId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    h2 = makeHarness([], applicationId=appId, settings=settings)
    h2.settle()
    restored = _composer_snapshot(h2)
    assert not any(restored["appliedOverrides"].values())
    assert restored["identity"]["configurationSha256"] == initial["identity"]["configurationSha256"]
    assert restored["identity"]["revision"] == applied["revision"] + 1
    assert restored["identity"]["applicationRunId"] != applied["applicationRunId"]
    assert path.read_bytes() == fileBefore


def test_composer_apply_outer_job_cancel_is_not_activated(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"introduction": "Disk intro"})
    h = makeHarness([], settings=settings)
    h.settle()
    initial = _composer_snapshot(h)
    marker = h.state.load("aibuddy/host/prompt-committed")
    cancelled = []
    after = h.driver.link.sequence

    def cancelReturned(batch):
        if (batch["sequence"] > after and not cancelled
                and batch.get("capabilityId") == "aiBuddy.debug.prompt.composer.apply@1"
                and batch.get("outcome") == "returned"):
            cancelled.append(batch["jobId"])
            h.runtime.executor.cancel(batch["jobId"])

    h.driver.link.attach(cancelReturned)
    request = _composer_payload(initial, parts={"introduction": "Run-only intro"})
    with pytest.raises(Exception):
        h.developer("aiBuddy.debug.prompt.composer.apply@1", request)
    assert cancelled
    assert h.state.load("aibuddy/host/prompt-committed") == marker
    assert _composer_snapshot(h) == initial
    h.driver.link.detach(cancelReturned)
    accepted = h.developer("aiBuddy.debug.prompt.composer.apply@1", request)
    assert accepted["revision"] == initial["identity"]["revision"] + 1


def _isolated_prompt_pack(engine, tmp_path):
    root = tmp_path / "buddy-pack"
    shutil.copytree(Path(engine.__file__).parent, root, ignore=shutil.ignore_patterns("*.local.*", "__pycache__"))
    return root


def test_default_harness_ignores_developer_local_prompt_files(makeHarness, engine, tmp_path, monkeypatch):
    sourceApp = tmp_path / "developer-app"
    sourcePack = sourceApp / "pack"
    shutil.copytree(Path(engine.__file__).parent, sourcePack,
                    ignore=shutil.ignore_patterns("*.local.*", "__pycache__"))
    for name in ("prompt-template", "prompt-parts", "prompt-overrides", "prompt-editor"):
        (sourcePack / f"{name}.local.json5").write_text("invalid developer config", encoding="utf-8")
    monkeypatch.setattr(sys.modules[makeHarness.__module__], "APP_ROOT", sourceApp)
    h = makeHarness(["<remember>A test memory.</remember><rule>A test rule.</rule>"])
    h.run("hello")
    assert h.state.load("aibuddy/memories/m000001")["text"] == "A test memory."
    assert h.state.load("aibuddy/rules/r000002")["text"] == "A test rule."
    assert all(path.read_text(encoding="utf-8") == "invalid developer config"
               for path in sourcePack.glob("*.local.json5"))


def _save_editor(h, identity, mode="save", **fields):
    result = h.developer("aiBuddy.debug.prompt.composer.save@1",
                         {"expected": identity, "mode": mode, **fields})
    return {"expected": identity, **result}


def test_editor_save_reconcile_restart_and_clear_saved_definitions(makeHarness, engine, tmp_path):
    root = _isolated_prompt_pack(engine, tmp_path)
    settings = override(tmp_path, parts={"introduction": "Hand intro"})
    path = root / "prompt-editor.local.json5"
    hand = Path(settings["promptOverrides"])
    handBytes = hand.read_bytes()
    h = makeHarness([], settings=settings, promptPackRoot=root)
    h.settle()
    initial = _composer_snapshot(h)
    h.developer("aiBuddy.debug.prompt.composer.apply@1",
                _composer_payload(initial, parts={"introduction": "Saved intro", "action.say": []}))
    applied = _composer_snapshot(h)
    marker = h.state.load("aibuddy/host/prompt-committed")
    reconciliation = _save_editor(h, applied["identity"])
    assert path.is_file() and hand.read_bytes() == handBytes
    assert h.state.load("aibuddy/host/prompt-committed") == marker
    afterWrite = _composer_snapshot(h)
    assert afterWrite["identity"] == applied["identity"]
    assert not afterWrite["editorFile"]["matchesAccepted"]
    accepted = h.developer("aiBuddy.debug.prompt.composer.reconcileSave@1", reconciliation)
    persisted = _composer_snapshot(h)
    assert persisted["editorFile"]["matchesAccepted"]
    assert persisted["savedOverrides"]["parts"] == {"introduction": "Saved intro", "action.say": []}
    assert not any(persisted["appliedOverrides"].values())
    assert accepted["revision"] == applied["identity"]["revision"]
    assert accepted["definitionSources"]["parts"]["introduction"] == "editor"
    appId = h.runtime.applicationRun.application.applicationId
    h.driver.requestSave()
    h.settle()
    h.close()
    h2 = makeHarness([], applicationId=appId, settings=settings, promptPackRoot=root)
    h2.settle()
    restored = _composer_snapshot(h2)
    assert restored["identity"]["revision"] == accepted["revision"]
    assert restored["savedOverrides"] == persisted["savedOverrides"]
    cleared = _save_editor(h2, restored["identity"], "resetDefinition", group="parts", name="introduction")
    result = h2.developer("aiBuddy.debug.prompt.composer.reconcileSave@1", cleared)
    assert result["revision"] == accepted["revision"] + 1
    assert result["definitionSources"]["parts"]["introduction"] == "override"
    remaining = _composer_snapshot(h2)
    clearing = _save_editor(h2, remaining["identity"], "resetAll")
    h2.developer("aiBuddy.debug.prompt.composer.reconcileSave@1", clearing)
    assert not any(_composer_snapshot(h2)["savedOverrides"].values())
    assert json.loads(path.read_text(encoding="utf-8"))["parts"] == {}
    assert hand.read_bytes() == handBytes


def test_editor_save_conflicts_disabled_and_hand_authored_alias(makeHarness, engine, tmp_path):
    root = _isolated_prompt_pack(engine, tmp_path)
    h = makeHarness([], promptPackRoot=root)
    h.settle()
    initial = _composer_snapshot(h)
    h.developer("aiBuddy.debug.prompt.composer.apply@1", _composer_payload(initial, parts={"introduction": "Edit"}))
    active = _composer_snapshot(h)
    with pytest.raises(Exception, match="Active prompt configuration changed"):
        _save_editor(h, initial["identity"])
    path = root / "prompt-editor.local.json5"
    path.write_text('{"format":"aibuddy.prompt-template@2","parts":{"introduction":"External"}}', encoding="utf-8")
    external = path.read_bytes()
    with pytest.raises(Exception, match="changed"):
        _save_editor(h, active["identity"])
    assert path.read_bytes() == external
    h.developer("aiBuddy.debug.prompt.reload@1", {"editorEnabled": False})
    disabled = _composer_snapshot(h)
    with pytest.raises(Exception, match="disabled"):
        _save_editor(h, disabled["identity"])
    assert path.read_bytes() == external
    h.developer("aiBuddy.debug.prompt.reload@1", {"editorEnabled": True})
    enabled = _composer_snapshot(h)
    reconciliation = _save_editor(h, enabled["identity"])
    path.write_bytes(external)  # another editor changed it before reconciliation
    with pytest.raises(Exception, match="changed after Save"):
        h.developer("aiBuddy.debug.prompt.composer.reconcileSave@1", reconciliation)
    assert _composer_snapshot(h)["identity"] == enabled["identity"]
    assert path.read_bytes() == external
    h.close()
    alias = makeHarness([], promptPackRoot=root, settings={"promptOverrides": str(path)})
    alias.settle()
    before = _composer_snapshot(alias)
    alias.developer("aiBuddy.debug.prompt.composer.apply@1", _composer_payload(before, parts={"introduction": "Edit"}))
    with pytest.raises(Exception, match="hand-authored"):
        _save_editor(alias, _composer_snapshot(alias)["identity"])
    assert path.read_bytes() == external


def test_editor_save_cancellation_and_write_failure_do_not_publish_prompt(makeHarness, engine, tmp_path, monkeypatch):
    from backend.io.managedIo import ManagedIoTransaction, IoWriteError

    root = _isolated_prompt_pack(engine, tmp_path)
    path = root / "prompt-editor.local.json5"
    h = makeHarness([], promptPackRoot=root)
    h.settle()
    initial = _composer_snapshot(h)
    h.developer("aiBuddy.debug.prompt.composer.apply@1", _composer_payload(initial, parts={"introduction": "Edit"}))
    active = _composer_snapshot(h)
    marker = h.state.load("aibuddy/host/prompt-committed")
    cancelled = []
    after = h.driver.link.sequence

    def cancelReturned(batch):
        if (batch["sequence"] > after and not cancelled
                and batch.get("capabilityId") == "aiBuddy.debug.prompt.composer.save@1"
                and batch.get("outcome") == "returned"):
            cancelled.append(batch["jobId"])
            h.runtime.executor.cancel(batch["jobId"])

    h.driver.link.attach(cancelReturned)
    with pytest.raises(Exception):
        _save_editor(h, active["identity"])
    h.driver.link.detach(cancelReturned)
    assert cancelled and not path.exists()
    assert h.state.load("aibuddy/host/prompt-committed") == marker
    assert _composer_snapshot(h)["identity"] == active["identity"]
    commit = ManagedIoTransaction.commit

    def failEditor(self):
        if path in self._writes:
            raise IoWriteError("test editor write failure")
        return commit(self)

    monkeypatch.setattr(ManagedIoTransaction, "commit", failEditor)
    with pytest.raises(Exception, match="test editor write failure"):
        _save_editor(h, active["identity"])
    assert not path.exists()
    assert h.state.load("aibuddy/host/prompt-committed") == marker
    assert h.driver.link.pendingPrompt is None


def _wait_prompt_watch(h, predicate, timeout=8):
    import time
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        status = h.driver.promptWatch()
        if predicate(status):
            h.settle()
            return status
        time.sleep(0.05)
    pytest.fail(f"Prompt watch did not settle: {h.driver.promptWatch()}")


def test_hot_reload_optional_creation_deletion_and_invalid_file_no_retry(makeHarness, engine, tmp_path):
    root = _isolated_prompt_pack(engine, tmp_path)
    h = makeHarness([], promptPackRoot=root)
    h.settle()
    initial = _composer_snapshot(h)
    assert h.driver.promptWatch()["enabled"] is False
    h.driver.promptWatch(True)
    _wait_prompt_watch(h, lambda status: status["status"] == "watching; disk matches accepted snapshot")
    path = root / "prompt-overrides.local.json5"
    path.write_text('{"format":"aibuddy.prompt-template@2","parts":{"introduction":"Hot edit"}}', encoding="utf-8")
    _wait_prompt_watch(h, lambda status: status["status"] == "accepted" and not status["pending"])
    updated = _composer_snapshot(h)
    assert updated["diskDefinitions"]["parts"]["introduction"] == "Hot edit"
    assert updated["identity"]["revision"] == initial["identity"]["revision"] + 1
    path.write_text("invalid JSON5", encoding="utf-8")
    _wait_prompt_watch(h, lambda status: status["status"].startswith("reload failed"))
    sequence = h.driver.link.sequence
    import time
    time.sleep(1.5)
    assert h.driver.link.sequence == sequence, "identical invalid file must not enqueue repeated Jobs"
    assert _composer_snapshot(h)["identity"] == updated["identity"]
    path.unlink()
    _wait_prompt_watch(h, lambda status: status["status"] == "accepted" and not status["pending"])
    assert _composer_snapshot(h)["identity"]["configurationSha256"] == initial["identity"]["configurationSha256"]
    assert not h.providerPrompts()
    h.driver.promptWatch(False)


def test_watch_refuses_old_generation_and_stale_observation(makeHarness, engine, tmp_path):
    root = _isolated_prompt_pack(engine, tmp_path)
    h = makeHarness([], promptPackRoot=root)
    h.settle()
    identity, paths, _accepted, _enabled, generation, _blocked = h.driver.link.promptWatchPlan()
    observations = h.driver.link.observePromptWatch(h.runtime.io, paths)
    payload = {"expected": identity, "generation": generation, "observations": observations}
    assert h.developer("aiBuddy.host.promptWatch.reload@1", payload) == {"status": "superseded"}
    h.driver.promptWatch(True)
    _wait_prompt_watch(h, lambda status: status["status"] == "watching; disk matches accepted snapshot")
    _, _, _, _, generation, _ = h.driver.link.promptWatchPlan()
    payload["generation"] = generation
    h.holdQueue()
    (root / "prompt-overrides.local.json5").write_text('{"format":"aibuddy.prompt-template@2"}', encoding="utf-8")
    assert h.developer("aiBuddy.host.promptWatch.reload@1", payload) == {"status": "changed-again"}
    h.driver.promptWatch(False)


def test_watch_waits_for_editor_save_reconciliation(makeHarness, engine, tmp_path):
    root = _isolated_prompt_pack(engine, tmp_path)
    h = makeHarness([], promptPackRoot=root)
    h.settle()
    h.driver.promptWatch(True)
    _wait_prompt_watch(h, lambda status: status["status"] == "watching; disk matches accepted snapshot")
    h.developer("aiBuddy.debug.prompt.composer.apply@1",
                _composer_payload(_composer_snapshot(h), parts={"introduction": "Saved via composer"}))
    active = _composer_snapshot(h)
    reconciliation = _save_editor(h, active["identity"])
    _wait_prompt_watch(h, lambda status: status["saveBlocked"] and status["status"].startswith("paused"))
    assert _composer_snapshot(h)["identity"] == active["identity"]
    h.developer("aiBuddy.debug.prompt.composer.reconcileSave@1", reconciliation)
    _wait_prompt_watch(h, lambda status: not status["saveBlocked"] and status["status"] == "watching; disk matches accepted snapshot")
    assert _composer_snapshot(h)["savedOverrides"]["parts"]["introduction"] == "Saved via composer"
    h.driver.promptWatch(False)


def test_laboratory_replays_submission_without_consuming_output_pause(makeHarness):
    response = "<thinking>experiment</thinking><say>ignored</say><remember>ignored</remember>"
    h = makeHarness(["<say>original</say>", response], settings={"providerOptions": {"temperature": 0.4}})
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.replacePrompt("DEVELOPER EDIT")
    h.settle()
    h.driver.continueExecution()
    h.settle()
    identifier = h.outputPauses[-1]["inferenceId"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": identifier})
    before = h.state.snapshot()
    capability = "aiBuddy.debug.laboratory.replay@1"
    with pytest.raises(ValueError, match="changed"):
        h.developer(capability, {"id": identifier, "submittedPromptSha256": "stale"})
    replay = h.developer(capability, {"id": identifier, "submittedPromptSha256": record["submittedPromptSha256"]})
    assert h.providerPrompts() == ["DEVELOPER EDIT", "DEVELOPER EDIT"]
    assert replay["output"] == response and replay["optionsSource"] == "recorded"
    assert replay["options"]["temperature"] == 0.4
    assert replay["metrics"]["contract"] == "aibuddy.inference-metrics@1"
    assert replay["originalPreview"]["contract"] == record["resultContract"]
    assert replay["preview"]["status"] == "parsed"
    assert replay["preview"]["thinking"] == "experiment"
    assert {action["tag"] for action in replay["preview"]["actions"]} == {"say", "remember"}
    assert h.state.snapshot() == before
    assert h.read("aiBuddy.debug.record.describe@1", {"id": identifier}) == record


@pytest.mark.parametrize("legacy", [False, True])
def test_laboratory_draft_is_transient_and_preserves_replay(makeHarness, legacy):
    response = "<thinking>draft</thinking><say>ignored</say><remember>ignored</remember>"
    base = {"temperature": 0.4, "seed": 12, "repeatPenalty": 1.1}
    h = makeHarness(["<say>original</say>", response, response], settings={"providerOptions": base})
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.continueExecution()
    h.settle()
    identifier = h.outputPauses[-1]["inferenceId"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": identifier})
    if legacy:
        record.pop("replayOptions")
        record["inputs"].pop("selectionReceipt", None)
        _write_record(h, record)
    before = h.state.snapshot()
    assert h.read("aiBuddy.debug.laboratory.defaults@1", {}) == base
    source = {"id": identifier, "submittedPromptSha256": record["submittedPromptSha256"]}
    capability = "aiBuddy.debug.laboratory.experiment@1"
    draft = {**source, "prompt": "  temporary\n", "overrides": {"temperature": 0, "seed": None, "maxTokens": 20}}
    for invalid in ({"prompt": " "}, {"submittedPromptSha256": "stale"}, {"model": "other"}):
        with pytest.raises(ValueError):
            h.developer(capability, {**draft, **invalid})
    for overrides in ({"topP": 1.1}, {"minP": -1}, {"topK": 0}, {"temperature": False}, {"seed": 1.2},
                      {"timeoutSeconds": 0}, {"repeatPenalty": 0}, {"maxTokens": -1},
                      {"chatTemplateKwargs": {}}, {"reasoningEffort": "high"}, {"stop": ["end"]}):
        with pytest.raises(ValueError):
            h.developer(capability, {**draft, "overrides": overrides})
    replay = "aiBuddy.debug.laboratory.replay@1"
    with pytest.raises(ValueError):
        h.developer(replay, draft)
    result = h.developer(capability, draft)
    assert result["output"] == response
    assert result["optionsSource"] == ("current" if legacy else "recorded")
    assert result["preview"]["status"] == "parsed"
    assert result["controls"] == {"temperature": 0, "maxTokens": 20, "repeatPenalty": 1.1}
    assert h.developer(replay, source)["controls"] == base
    assert h.providerPrompts() == [record["submittedPrompt"], draft["prompt"], record["submittedPrompt"]]
    assert not h.spoken
    assert h.state.snapshot() == before
    assert h.read("aiBuddy.debug.record.describe@1", {"id": identifier}) == record


def test_laboratory_preview_uses_historical_offers_without_application(makeHarness, tmp_path):
    settings = override(tmp_path, parts={"action.say": []})
    output = "<thinking>draft</thinking><say>hidden</say><remember>temporary</remember>"
    h = makeHarness(["<remember>source</remember>", output], settings=settings)
    h.driver.setBreakBeforeInference(True)
    h.run("hello")
    h.driver.continueExecution()
    h.settle()
    identifier = h.outputPauses[-1]["inferenceId"]
    record = h.read("aiBuddy.debug.record.describe@1", {"id": identifier})
    before = h.state.snapshot()
    result = h.developer("aiBuddy.debug.laboratory.experiment@1", {
        "id": identifier, "submittedPromptSha256": record["submittedPromptSha256"],
        "prompt": "Please use <say>.", "overrides": {},
    })
    preview = result["preview"]
    assert result["output"] == output
    assert "say-not-offered-ignored" in preview["warnings"]
    actions = {action["tag"]: action for action in preview["actions"]}
    assert actions["say"]["ignoredBecause"] == "Not offered"
    assert actions["remember"]["ignoredBecause"] is None
    assert not h.spoken and h.state.snapshot() == before


def test_laboratory_preview_parser_contract_and_invalid_output(engine):
    record = {"resultContract": engine.RESULT_CONTRACT, "acceptedUnchecked": True}
    invalid = engine._previewResult(record, "<say>invalid</say>", "task")
    assert invalid["status"] == "invalid" and not invalid["actions"]
    assert "thinking" in invalid["error"]
    legacy = engine._previewResult({}, "<say>legacy</say><remember>", "task")
    assert legacy["contract"] == engine.LEGACY_RESULT_CONTRACT
    assert legacy["actions"] == [{"tag": "say", "value": "legacy", "ignoredBecause": None}]
    assert "unclosed-remember-ignored" in legacy["warnings"]
    unavailable = engine._previewResult({"resultContract": "future"}, "raw", "task")
    assert unavailable["status"] == "unavailable" and not unavailable["actions"]


def test_laboratory_preview_restricts_passive_proactive_and_game_actions(engine):
    record = {"resultContract": engine.RESULT_CONTRACT,
              "rendering": {"contract": engine.RENDER_CONTRACT, "offeredActions": ["react", "stop", "flag"]},
              "inputs": {"recallOffered": False, "gameMovesAvailable": True}}
    output = ("<thinking><say>not an action</say></thinking><react>idea</react><stop/>"
              "<flag>A1</flag><reveal>B1</reveal><continue/>")

    def reasons(kind):
        result = engine._previewResult(record, output, kind)
        assert result["status"] == "parsed"
        return {action["tag"]: action["ignoredBecause"] for action in result["actions"]}

    active = reasons("task")
    assert "say" not in active and active["flag"] is None and active["reveal"]
    assert active["react"] and active["continue"] and active["stop"] is None
    passive = reasons("memory-processing")
    assert passive["react"] is None and passive["stop"] and passive["flag"]
    proactive = reasons("initiate-conversation")
    assert proactive["stop"] and proactive["flag"]


def test_laboratory_counts_are_reported_separately_and_exclude_private_metadata(engine):
    metadata = {
        "usage": {"prompt_tokens": 0, "completion_tokens": 8, "total_tokens": 8, "extra": "hidden"},
        "timings": {"predicted_n": 7, "predicted_ms": 500},
        "llamaCppReasoning": {"content": "private"},
    }
    assert engine._laboratoryUsage(metadata) == {"prompt_tokens": 0, "completion_tokens": 8, "total_tokens": 8}
    metrics = engine._inferenceMetrics(metadata, 0, "reasoning")
    assert metrics["firstGenerationNs"] == 0 and metrics["tokensPerSecond"] == 14
    assert metrics["generatedTokens"] == 7 and "private" not in repr(metrics)
    for usage in (None, [], {"prompt_tokens": False, "completion_tokens": -1, "total_tokens": 1.5},
                  {"total_tokens": 2**53}):
        assert engine._laboratoryUsage({"usage": usage}) == {}


@pytest.mark.parametrize("kind", ["task", "memory-processing", "salient-subjects"])
def test_laboratory_fresh_source_matches_explicit_preview(makeHarness, engine, kind):
    h = makeHarness([])
    h.settle()
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "Remember the garden."})
    workId = _establish_while_paused(h, engine, kind, purpose="Inspect garden")
    before = h.state.snapshot()
    source = "aiBuddy.debug.laboratory.source@1"
    assert workId in [work["id"] for work in h.read(source, {})["openWork"]]
    result = h.read(source, {"workId": workId})
    expected = h.read("aiBuddy.debug.prompt.preview@1", {"workId": workId})
    assert result["prompt"] == expected["prompt"]
    assert result["snapshot"]["digest"] == expected["promptSha256"]
    assert result["snapshot"]["offered"] == expected["rendering"]["offeredActions"]
    assert result["inputs"] == expected["inputs"]
    assert not h.providerPrompts() and h.state.snapshot() == before


def test_laboratory_hypothetical_message_and_snapshot_are_isolated(makeHarness):
    h = makeHarness(["<thinking>consider</thinking><say>hidden</say><remember>ignore</remember>"])
    h.settle()
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "The garden contains lavender."})
    source = "aiBuddy.debug.laboratory.source@1"
    run = "aiBuddy.debug.laboratory.runSnapshot@1"
    before = h.state.snapshot()
    assert not h.read(source, {"workId": None})["available"]
    result = h.read(source, {"text": "What is in the garden?"})
    assert "What is in the garden?" in result["prompt"]
    assert result["workId"] is None and result["snapshot"]["kind"] == "process-user-input"
    assert result["inputs"]["automaticRetrieval"]["results"]
    assert h.state.snapshot() == before and not h.providerPrompts()
    payload = {"snapshot": result["snapshot"], "prompt": result["prompt"], "overrides": {}}
    with pytest.raises(ValueError):
        h.developer(run, {**payload, "snapshot": {**result["snapshot"], "model": "wrong"}})
    with pytest.raises(ValueError):
        h.developer(run, {**payload, "overrides": {"reasoningEffort": "high"}})
    response = h.developer(run, payload)
    assert response["preview"]["status"] == "parsed" and response["originalPreview"] is None
    assert h.providerPrompts() == [result["prompt"]]
    assert not h.spoken and h.state.snapshot() == before


def test_laboratory_hypothetical_amendment_preserves_prepared_pause(makeHarness):
    h = makeHarness([])
    h.driver.setBreakBeforeInference(True)
    h.run("existing message")
    before = h.state.snapshot()
    frozen = h.read("aiBuddy.debug.prompt.preview@1")
    assert frozen["mode"] == "frozen"
    result = h.read("aiBuddy.debug.laboratory.source@1", {"text": "additional hypothetical message"})
    assert "existing message" in result["prompt"] and "additional hypothetical message" in result["prompt"]
    assert h.read("aiBuddy.debug.prompt.preview@1") == frozen
    assert h.state.snapshot() == before and not h.providerPrompts()


def test_laboratory_composer_snapshot_keeps_active_configuration(makeHarness):
    h = makeHarness([])
    h.settle()
    initial = _composer_snapshot(h)
    before = h.state.snapshot()
    request = _composer_payload(initial, parts={"introduction": "Unapplied laboratory intro", "action.say": []})
    source = "aiBuddy.debug.laboratory.source@1"
    result = h.read(source, {"text": "hypothetical", "composer": request})
    assert "Unapplied laboratory intro" in result["prompt"]
    assert result["snapshot"]["composerDraft"] and "say" not in result["snapshot"]["offered"]
    assert result["configurationSha256"] != initial["identity"]["configurationSha256"]
    active = h.read(source, {"text": "hypothetical"})
    assert "Unapplied laboratory intro" not in active["prompt"]
    assert active["configurationSha256"] == initial["identity"]["configurationSha256"]
    assert _composer_snapshot(h) == initial and h.state.snapshot() == before and not h.providerPrompts()


@pytest.mark.parametrize("failure", [False, True])
def test_laboratory_model_override_restores_managed_profile(engine, monkeypatch, failure):
    transitions = []
    config = {"llamaCpp": {"manageServer": True, "models": {"buddy": {}, "trial": {}}, "defaultModel": "buddy"}}
    memory = SimpleNamespace(load=lambda address: engine.MISSING)

    def generate(**request):
        assert request["model"] == "trial"
        if failure:
            raise RuntimeError("scripted failure")
        return SimpleNamespace(rawText="<thinking>check</thinking><say>trial</say>", providerMetadata={})

    ctx = SimpleNamespace(config=config, memory=memory, llm=SimpleNamespace(run=generate))
    monkeypatch.setattr(engine, "_ensureModel", lambda ctx, provider, model: transitions.append(model))
    settings = {"providerName": "llama.cpp", "nativeReasoning": "off", "providerOptions": {}}
    monkeypatch.setattr(engine, "_settings", lambda ctx: settings)
    record = {"provider": "llama.cpp", "model": "buddy", "purpose": "task", "resultContract": engine.RESULT_CONTRACT}
    payload = {"prompt": "draft", "overrides": {}, "experimentalModel": "trial"}
    with pytest.raises(ValueError, match="catalog"):
        engine._generateLaboratory(ctx, record, {**payload, "experimentalModel": "unknown"}, edited=True)
    assert not transitions
    if failure:
        with pytest.raises(RuntimeError, match="scripted failure"):
            engine._generateLaboratory(ctx, record, payload, edited=True)
    else:
        assert engine._generateLaboratory(ctx, record, payload, edited=True)["model"] == "trial"
    assert transitions == ["trial", "buddy"]
    assert engine._selectedModel(ctx, memory) == "buddy"


@pytest.mark.parametrize("hide", [False, True])
def test_decision_trail_separates_selected_sections_from_rendered_sections(makeHarness, tmp_path, hide):
    settings = override(tmp_path, parts={"importantState": [], "memories": []}) if hide else {}
    h = makeHarness(["quiet"], settings=settings, memory={"recentLimit": 0})
    h.developer("aiBuddy.debug.situation.change@1", {"action": "add", "important": True, "text": "meeting"})
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "garden roses"})
    h.run("garden")
    evidence = h.read("aiBuddy.debug.trail@1", {"id": "i000001", "targetId": "m000001"})
    assert evidence["lookup"]["reason"] == "selected"
    assert evidence["lookup"]["literalInSubmission"] is not hide
    for name in ("importantState", "memories"):
        assert evidence["exposure"]["selected"][name]
        assert (name in evidence["exposure"]["omittedFromSection"]) is hide
