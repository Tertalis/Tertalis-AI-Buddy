# file: tests/first_party/applications/aiBuddy/test_indexedRetrieval.py ; version: 1
"""Increment 12b. Scan equivalence, cache lifetime and result-time retrieval."""
from __future__ import annotations

import pytest

READ = "aiBuddy.debug.record.describe@1"
TRAIL = "aiBuddy.debug.trail@1"
INJECT = "aiBuddy.debug.memory.inject@1"
WRITE = "aiBuddy.debug.memory.revise@1"
VERIFY = {"indexedRetrieval": "verify"}
MEMORY = {"recentLimit": 0, "automaticLimit": 1}


def record(h, number):
    return h.read(READ, {"id": f"i{number:06d}"})


def test_on_demand_reads_and_exact_ranking_survive_append_and_correction(makeHarness):
    h = makeHarness(["<say>flowers</say>", "quiet", "quiet"], settings=VERIFY, memory=MEMORY)
    for note in ("garden gate", "garden roses", "unrelated"):
        h.developer(INJECT, {"text": note})
    h.run("garden")
    first = record(h, 1)["inputs"]
    assert first["retrievalIndex"]["mode"] == "cold"
    assert first["retrievalIndex"]["verification"] == "matched"
    assert first["automaticRetrieval"]["results"][0]["id"] == "m000002"
    assert first["selectionReceipt"]["corpus"]["format"] == "split@1"
    before = h.state.snapshot()
    h.read("aiBuddy.debug.laboratory.source@1", {"text": "imaginary plant", "comparison": {}})
    assert before == h.state.snapshot()
    h.run("garden")
    info = record(h, 2)["inputs"]["retrievalIndex"]
    assert info["mode"] == "extend" and info["rowsRead"] == 2  # delivery plus next input
    assert info["verification"] == "matched" and info["directRows"] == 2
    h.developer(WRITE, {"id": "m000001", "operation": "correct", "text": "orchid house",
                        "expectedRevision": 1, "reason": "new address"})
    h.run("orchid")
    after = record(h, 3)
    assert after["inputs"]["retrievalIndex"]["mode"] == "revision"
    assert after["inputs"]["retrievalIndex"]["verification"] == "matched"
    assert "orchid house" in after["builtPrompt"] and "garden gate" in after["builtPrompt"]
    for number, target in [(1, "m000002"), (3, "m000001")]:
        trail = h.read(TRAIL, {"id": f"i{number:06d}", "targetId": target})
        assert trail["lookup"]["reason"] == "selected"
        assert trail["retrievalIndex"]["verification"] == "matched"


def test_recall_rechecks_after_pause_and_continuation_reuses_index(makeHarness):
    h = makeHarness(["<recall>garden</recall>", "done"], settings=VERIFY,
                    memory={"recentLimit": 0, "automaticLimit": 0})
    h.driver.setBreakBeforeInference(True)
    h.run("garden")
    h.developer(INJECT, {"text": "garden wall"})
    h.continueRun()
    h.continueRun()
    first = record(h, 1)
    assert first["inputs"]["automaticRetrieval"]["results"] == []
    assert first["recalls"][0]["results"][0]["id"] == "m000001"
    assert first["recallIndex"]["mode"] == "extend"
    assert first["recallIndex"]["verification"] == "matched"
    follow = record(h, 2)
    assert follow["inputs"]["retrievalIndex"]["mode"] == "reuse"
    assert follow["inputs"]["retrievalIndex"]["rowsRead"] == 0
    assert "garden wall" in follow["builtPrompt"]
    assert h.read(TRAIL, {"id": "i000001", "targetId": "m000001", "recall": 1})["lookup"]["reason"] == "selected"


def test_restore_is_cold_and_switching_instances_never_reuses_ids(makeHarness):
    h = makeHarness(["quiet"], settings={"indexedRetrieval": True}, memory=MEMORY)
    h.developer(INJECT, {"text": "garden east"})
    h.run("garden")
    app = h.runtime.applicationRun.application.applicationId
    h.runtime.saveApplication()
    h.close()
    second = makeHarness(["quiet"], settings={"indexedRetrieval": True}, memory=MEMORY)
    second.developer(INJECT, {"text": "garden west"})
    second.run("garden")
    assert "garden east" not in record(second, 1)["builtPrompt"]
    restored = makeHarness(["quiet"], applicationId=app, settings={"indexedRetrieval": True}, memory=MEMORY)
    restored.run("garden")
    result = record(restored, 2)
    assert result["inputs"]["retrievalIndex"]["mode"] == "cold"
    assert "garden east" in result["builtPrompt"] and "garden west" not in result["builtPrompt"]


def test_default_scan_remains_compatible(makeHarness):
    h = makeHarness(["quiet"])
    h.run("hello")
    inputs = record(h, 1)["inputs"]
    assert "retrievalIndex" not in inputs
    assert "format" not in inputs["selectionReceipt"]["corpus"]


def test_same_size_replacement_rollback_and_divergent_growth(engine):
    class State:
        def __init__(self, names):
            self.data = {engine._SEQUENCES["memory"][0]: len(names)}
            self.reads = []
            chain = None
            for n, name in enumerate(names, 1):
                key, path = engine._itemAddress("memory", n)
                row = {"id": key, "text": name, "kind": "deliberate"}
                self.data[path] = row
                chain = engine._chain(chain, engine._appendIdentity(row))
            self.data[engine._INDEX_TIP + "m"] = chain

        def load(self, path):
            self.reads.append(path)
            return self.data.get(path, engine.MISSING)

    index = engine._refreshIndex(State(["first", "obsolete"]), None)
    for mode, names in [("branch", ["first", "second"]), ("rollback", ["first"]),
                        ("branch", ["foreign", "fresh"]), ("extend", ["foreign", "fresh", "third"]),
                        ("reuse", ["foreign", "fresh", "third"])]:
        view = State(names)
        index = engine._refreshIndex(view, index)
        assert index.evidence["mode"] == mode
        if mode in ("extend", "reuse"):
            assert engine._addressOf("m000001") not in view.reads
        corpus = engine._memoryMaterial(view)
        assert engine._cohort(index) == engine._cohort(corpus, split=True)
        for query in ("first", "obsolete", "third foreign", "absent", ""):
            assert engine._rank(index, query) == engine._rank(corpus, query)
    damaged = State(["foreign", "fresh", "third", "fourth"])
    del damaged.data[engine._addressOf("m000004")]
    with pytest.raises(ValueError, match="m000004"):
        engine._refreshIndex(damaged, index)
