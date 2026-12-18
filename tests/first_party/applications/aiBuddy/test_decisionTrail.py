# file: tests/first_party/applications/aiBuddy/test_decisionTrail.py ; version: 1
"""Historical selection and delivery evidence. All lookups must be observational."""
from __future__ import annotations

import json

import pytest

TRAIL = "aiBuddy.debug.trail@1"
INJECT = "aiBuddy.debug.memory.inject@1"


def trail(h, key="i000001", target=None, recall=0):
    return h.read(TRAIL, {"id": key, "targetId": target, "recall": recall})


def test_historical_cutoff_rank_and_delivery_do_not_follow_current_search(makeHarness):
    h = makeHarness(["<say>flowers</say>"], memory={"recentLimit": 0, "automaticLimit": 1})
    for text in ("garden gate", "garden roses", "kittens"):
        h.developer(INJECT, {"text": text})
    h.run("garden")
    h.developer(INJECT, {"text": "garden today"})
    before = h.state.snapshot()
    answer = trail(h, "e000002", "m000002")
    assert answer["inferenceId"] == "i000001" and answer["frozenInputs"] == ["e000001"]
    assert answer["delivery"][0]["acknowledged"] and answer["delivery"][0]["acknowledgedAt"]
    assert answer["lookup"]["reason"] == "selected" and answer["lookup"]["basis"] == "reconstructed"
    assert answer["targetRoutes"]["rendered"] == ["memories"]
    assert answer["preparation"]["corpus"]["through"] == {"e": 1, "m": 3}
    assert answer["preparation"]["firstOutside"]["id"] == "m000001"
    assert trail(h, "o000001", "m000001")["lookup"]["eligibleRank"] == 2
    assert trail(h, target="m000003")["lookup"]["reason"] == "no-shared-term"
    assert trail(h, target="m000004")["lookup"]["reason"] == "after-corpus-cutoff"
    assert trail(h, target="e000001")["lookup"]["reason"] == "input"
    assert h.state.snapshot() == before
    h.driver.requestSave()
    h.settle()
    saved = h.driver.query(TRAIL, {"id": "i000001"}).result(timeout=5)["save"]
    assert saved["processedBeforeRequest"] and saved["acknowledgedThroughBeforeRequest"] >= 1


def test_recall_uses_result_time_corpus_and_the_next_rendering(makeHarness):
    h = makeHarness(["<recall>garden</recall>", "<recall>garden</recall>", "done"],
                    memory={"recentLimit": 0, "automaticLimit": 0})
    h.driver.setBreakBeforeInference(True)
    h.run("garden")
    h.developer(INJECT, {"text": "garden wall"})
    h.continueRun()
    h.continueRun()
    h.continueRun()
    assert trail(h, target="m000001")["lookup"]["reason"] == "after-corpus-cutoff"
    first = trail(h, "i000001", "m000001", 1)
    assert first["lookup"]["reason"] == "selected"
    assert first["nextWorkAttempt"] == "i000002"
    assert first["lookup"]["literalInSubmission"] is False
    second = trail(h, "i000002", "m000001", 1)
    assert second["lookup"]["reason"] == "earlier-shown"
    assert "previousSteps" in second["targetRoutes"]["rendered"]
    assert second["recallsAfterGeneration"][0]["outcome"] == "no-further"


def test_replaced_prompt_distinguishes_rendered_recall_filter_from_actual_text(makeHarness):
    h = makeHarness(["<recall>garden</recall>", "done"], memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "garden wall"})
    h.driver.setBreakBeforeInference(True)
    h.run("garden")
    h.driver.replacePrompt("No original context.")
    h.continueRun()
    result = trail(h, target="m000001", recall=1)
    assert result["submissionEdited"] and result["lookup"]["literalInSubmission"] is False
    assert result["targetRoutes"]["rendered"] == ["memories"]
    assert result["lookup"]["reason"] == "in-rendering"


def test_unavailable_recall_is_recorded_without_a_fictitious_search(makeHarness):
    h = makeHarness(["<recall>garden</recall>"] * 2, memory={"maxContinuations": 1})
    h.run("garden")
    result = trail(h, "i000002", "e000001", 1)
    assert result["lookup"]["reason"] == "recall-not-available"
    assert result["recallReceipt"]["corpus"] is None


def test_passive_reaction_links_to_mixed_primary_sources(makeHarness):
    h = makeHarness(["quiet", "<remember>note</remember><react>ask later</react>", "<say>question</say>"])
    h.run("cat")
    h.developer(INJECT, {"text": "cat food"})
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    result = trail(h, "e000002")
    assert result["workKind"] == "reaction"
    assert result["workOrigin"]["inferenceId"] == "i000002"
    assert result["workOrigin"]["sourceIds"] == ["e000001", "m000001"]
    assert trail(h, "m000002", "m000001")["lookup"]["reason"] == "primary"
    source = h.read("aiBuddy.debug.memory.provenance@1", {"id": "m000002"})
    assert source["sourceMemories"][0]["text"] == "cat food"
    assert source["sourceExperiences"][0]["text"] == "cat"


def test_later_amendment_never_expands_frozen_inputs(makeHarness):
    h = makeHarness(["<say>first</say><continue>more</continue>", "done"], settings={"breakpointsAtStart": True})
    h.run("A")
    h.continueRun()
    h.run("B")
    result = trail(h, "e000002")
    assert result["additionalInputsNow"] == ["e000003"]
    assert result["frozenInputs"] == ["e000001"]


@pytest.mark.parametrize("legacy", [True, False])
def test_lookup_fails_closed_for_old_or_changed_evidence(makeHarness, legacy):
    h = makeHarness(["done"])
    h.developer(INJECT, {"text": "garden"})
    h.run("garden")
    tx = h.state.openTransaction()
    if legacy:
        path = "aibuddy/inferences/i000001"
        record = tx.load(path)
        tx.set(path, {**record, "inputs": {k: v for k, v in record["inputs"].items() if k != "selectionReceipt"}})
    else:
        path = "aibuddy/memories/m000001"
        tx.set(path, {**tx.load(path), "text": "changed"})
    tx.commit()
    result = trail(h, target="m000001")
    assert result["lookup"]["basis"] == "unavailable"
    assert result["lookup"]["reason"] == ("missing-or-unsupported-receipt" if legacy else "corpus-diverged")
    assert result["submitted"]["excerpt"]


def test_diagnostics_have_a_shared_recall_cap_and_never_enter_memory_search(makeHarness):
    h = makeHarness(["<recall>garden</recall>" * 36, "done"])
    h.run("garden " * 480)
    record = h.finished[0]
    for receipt in (record["inputs"]["selectionReceipt"], record["recallReceipt"]):
        assert len(json.dumps(receipt, ensure_ascii=False, separators=(",", ":")).encode()) <= 4096
        assert receipt["truncated"]
    assert trail(h, target="e000001")["lookup"]["reason"] == "query-truncated-or-diverged"
    assert trail(h, target="e000001", recall=36)["lookup"]["reason"] == "receipt-truncated"
    assert h.read("aiBuddy.debug.memory.search@1", {"query": "filtersSha256"})["results"] == []
