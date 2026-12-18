# file: tests/first_party/applications/aiBuddy/test_operatingBudget.py ; version: 1
"""Application-owned evidence and save headroom. Storage fault fixtures use disposable roots."""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sys

import pytest

BUDGET = "aiBuddy.debug.budget@1"
RECORD = "aiBuddy.debug.record.describe@1"


def test_minimum_width_addresses_and_numeric_ties(engine):
    for kind, (_, base, prefix) in engine._SEQUENCES.items():
        for number in (1, 999999, 1000000):
            key, address = engine._itemAddress(kind, number)
            assert key == f"{prefix}{number:06d}"
            assert engine._addressOf(key) == address == f"{base}/{key}"
    for key in ("m0100000", "m12345", "w-00001", "i000001/"):
        with pytest.raises(ValueError):
            engine._addressOf(key)
    rows = [{"id": key, "text": "garden"} for key in ("m999999", "m1000000")]
    assert engine.retrieve(rows, "garden", limit=1)[0]["id"] == "m1000000"


def test_local_pool_preserves_roles_retries_and_followups(engine):
    prompt = "Řeka\r\n" * 100
    edited = prompt + " "
    output = "長い答え" * 100
    original = {"builtPrompt": prompt, "prompt": edited, "submittedPrompt": edited,
                "generatedOutput": output, "rawOutput": output + "!",
                "submittedPromptSha256": hashlib.sha256(edited.encode()).hexdigest(),
                "rejectedAttempts": [{"submittedPrompt": prompt, "generatedOutput": output, "rawOutput": output}],
                "followUp": [{"role": "assistant", "content": output}]}
    before = copy.deepcopy(original)
    packed = engine._compactInference(original)
    assert original == before and engine._expandInference(original) == before
    assert len(packed["textPool"]["values"]) == 3
    assert engine._expandInference(json.loads(json.dumps(packed))) == before
    assert len(engine._evidenceBytes(packed)) < len(engine._evidenceBytes(original))
    packed["submittedPrompt"] = {"ref": -1}
    with pytest.raises(ValueError, match="reference"):
        engine._expandInference(packed)


def test_pooled_record_restore_and_laboratory_submission(makeHarness):
    h = makeHarness(["<say>" + "hello " * 60 + "</say>"])
    h.run("What did I say?")
    applicationId = h.runtime.applicationRun.application.applicationId
    original = h.read(RECORD, {"id": "i000001"})
    stored = h.state.load("aibuddy/inferences/i000001")
    assert stored["builtPrompt"] == stored["submittedPrompt"] == stored["prompt"]
    assert isinstance(stored["prompt"]["ref"], int)
    assert stored["rawOutput"] == stored["generatedOutput"]
    assert "textPool" not in original
    h.runtime.saveApplication()
    h.close()
    h = makeHarness(["replayed"], applicationId=applicationId)
    h.settle()
    assert h.read(RECORD, {"id": "i000001"}) == original
    before = h.state.snapshot()
    h.developer("aiBuddy.debug.laboratory.replay@1", {
        "id": original["id"], "submittedPromptSha256": original["submittedPromptSha256"]})
    assert h.providerPrompts()[-1] == original["submittedPrompt"]
    assert h.state.snapshot() == before


def test_pressure_holds_optional_review_and_keeps_user_and_saves_live(makeHarness, tmp_path):
    h = makeHarness(["<say>available</say>"], settings={"reserveBytes": 10**15, "saveVolume": str(tmp_path)})
    h.developer("aiBuddy.debug.memory.inject@1", {"text": "note"})
    review = h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert not h.providerPrompts()
    h.run("hello")
    assert h.spoken == ["available"] and h.work(review["workId"])["state"] == "pending"
    h.driver.requestSave()
    h.settle()
    budget = h.driver.query(BUDGET).result(timeout=5)
    assert budget["optionalHeld"] and budget["freeBytes"] < budget["reserveBytes"]
    assert budget["activity"]["logicalReads"] > 0
    assert budget["activity"]["materialTextBytesRead"] > 0
    assert budget["activity"]["inferenceBytesStaged"] > 0
    assert budget["lastOutcome"] == "saved" and budget["lastSuccessfulSave"]["laneWaitMs"] >= 0
    assert budget["acknowledgedThrough"] == 1
    assert h.read(BUDGET)["activity"] == budget["activity"]


def test_save_failure_preserves_accepted_generation_and_retry(makeHarness, monkeypatch):
    h = makeHarness([])
    h.settle()
    before = h.runtime.acceptedSaveBundle.generation

    def fail():
        raise OSError("disposable save failure")

    with monkeypatch.context() as patch:
        patch.setattr(h.runtime, "saveApplication", fail)
        h.driver.requestSave()
        h.settle()
        failed = h.driver.query(BUDGET).result(timeout=5)
        assert failed["lastOutcome"] == "failed" and failed["acceptedGeneration"] == before
        assert failed["lastFailure"]["type"] == "OSError"
    h.driver.requestSave()
    h.settle()
    saved = h.driver.query(BUDGET).result(timeout=5)
    assert saved["lastOutcome"] == "saved" and saved["acceptedGeneration"] == before + 1
    assert saved["saveCounts"]["failed"] == 1


def test_pointer_and_fallback_on_disposable_copies_only(makeHarness, tmp_path):
    h = makeHarness([])
    module = sys.modules[type(h.driver).__module__]
    h.settle()
    older = h.runtime.saveApplication()
    root = h.store.savesRoot
    identity = {"appPackId": older.appPackId, "applicationId": older.applicationId}
    pointer = (h.store.applicationPath(**identity) / "current").read_bytes()
    newer = h.runtime.saveApplication()
    h.close()
    for mode in ("stale", "corrupt", "unreadable"):
        destination = tmp_path / mode
        shutil.copytree(root, destination)
        store = module.ObservedStore(destination)
        directory = store.applicationPath(**identity)
        if mode == "stale":
            (directory / "current").write_bytes(pointer)
            assert module._storageInventory(directory)["occupiedAbovePointer"]
        elif mode == "corrupt":
            (directory / "generations" / f"{newer.generation:08d}.bundle").write_bytes(b"broken")
        else:
            (directory / "current").write_bytes(b"{")
            assert module._storageInventory(directory)["pointerGeneration"] is None
            with pytest.raises((ValueError, RuntimeError)):
                store.load(**identity)
            continue
        restored = store.load(**identity)
        assert restored.bundle.generation == older.generation
        assert store.loadEvidence["occupiedThroughAtLoad"] == newer.generation
        assert store.loadEvidence["fallbackFrom"] == (newer.generation if mode == "corrupt" else None)


def test_forecast_requires_observations_and_reserves_one_more_generation(makeHarness):
    h = makeHarness([])
    module = sys.modules[type(h.driver).__module__]
    assert not module._forecast([], 1000, 100)["available"]
    report = module._forecast([(0, 100), (2_000_000_000, 100)], 1000, 100)
    assert report["projectedSaves"] == 8 and report["secondsToReserve"] == 16
    assert module._forecast([(0, 100), (1_000_000_000, 120)], 1000, 100)["projectedSaves"] < 6


def test_edited_roles_and_followup_survive_restore(makeHarness):
    response = "<thinking>First thought</thinking><say>hello</say>"
    edit = "<thinking>Edited response</thinking><say>edited</say>"
    h = makeHarness([response, {"verbatim": True, "text": response}], settings={"breakpointsAtStart": True})
    h.run("question")
    prompt = h.driver.pausedSnapshot["prompt"] + "\nAdditional instruction."
    h.driver.continueExecution(editedPrompt=prompt).result(timeout=5)
    h.settle()
    h.driver.followUp("Repeat the response.", pauseId=h.driver.pausedSnapshot["pauseId"]).result(timeout=5)
    h.settle()
    h.driver.continueExecution(editedOutput=edit).result(timeout=5)
    h.settle()
    before = h.read(RECORD, {"id": "i000001"})
    assert before["builtPrompt"] != before["submittedPrompt"] == prompt
    assert before["followUp"][-1]["content"] == before["generatedOutput"] == response
    assert before["rawOutput"] == edit
    assert before["submittedPromptSha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    applicationId = h.runtime.applicationRun.application.applicationId
    h.runtime.saveApplication()
    h.close()
    h = makeHarness([], applicationId=applicationId)
    h.settle()
    assert h.read(RECORD, {"id": "i000001"}) == before
