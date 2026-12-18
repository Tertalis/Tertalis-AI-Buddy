# file: tests/first_party/applications/aiBuddy/test_passiveCoverage.py ; version: 2
"""Increment 9b. The review queue, confirmed prefix and actual submissions can differ."""
from __future__ import annotations

import threading
import time

import pytest

START = "aiBuddy.debug.passive.start@1"
REPORT = "aiBuddy.debug.passive.coverage@1"
INJECT = "aiBuddy.debug.memory.inject@1"
NORMAL = {"activity": "memory-processing"}
ONE = {"passive": {"batchSize": 1}}
CURSOR = "aibuddy/passive/cursor"
STATE = "aibuddy/passive/coverage"


def _attempt(h, n):
    return h.read("aiBuddy.debug.record.describe@1", {"id": f"i{n:06d}"})


def _restart(h, makeHarness, responses):
    applicationId = h.runtime.applicationRun.application.applicationId
    h.runtime.saveApplication()
    h.close()
    restored = makeHarness(responses, applicationId=applicationId, settings=ONE)
    restored.settle()
    return restored


def test_associated_waiter_survives_own_output_restart_and_continuous_inputs(makeHarness):
    h = makeHarness(["<remember>Miso kitten</remember>", "<remember>Miso reflection</remember>"], settings=ONE)
    h.run("Miso kitten")
    h.developer(START, NORMAL)
    evidence = _attempt(h, 2)["coverage"]
    assert evidence["reviewedIds"] == ["e000001"]
    assert evidence["associatedIds"] == ["m000001"]
    assert evidence["selfExemptIds"] == ["m000002"]
    assert evidence["cursorAfter"] == {"experience": 1, "memory": 0}
    h = _restart(h, makeHarness, ["quiet"] * 4)
    h.run("Miso again")
    assert h.read(REPORT)["nextIds"] == ["m000001"]
    h.developer(START, NORMAL)
    assert _attempt(h, 4)["coverage"]["reviewedIds"] == ["m000001"]
    assert "m000002" not in _attempt(h, 4)["inputs"]["associatedIds"]
    assert h.state.load(CURSOR) == {"experience": 1, "memory": 2}
    h.run("More Miso")
    h.developer(START, NORMAL)
    assert _attempt(h, 6)["coverage"]["reviewedIds"] == ["e000002"]


def test_developer_note_between_prepare_and_commit_remains_pending(makeHarness):
    h = makeHarness(["quiet", "<remember>reflection</remember>", "quiet"], settings=ONE)
    h.run("first")
    h.driver.setBreakBeforeInference(True)
    h.developer(START, NORMAL)
    assert _attempt(h, 2)["state"] == "prepared"
    h.developer(INJECT, {"text": "inserted during review"})
    h.continueRun()
    assert h.read(REPORT)["nextIds"] == ["m000001"]
    assert h.state.load(CURSOR)["memory"] == 0
    h.driver.setBreakBeforeInference(False)
    h.developer(START, NORMAL)
    assert h.state.load(CURSOR)["memory"] == 2
    h.developer(START, NORMAL)
    assert len(h.providerPrompts()) == 3


def test_edited_submission_leaves_gap_but_does_not_block_new_reviews(makeHarness):
    h = makeHarness(["quiet", "<remember>edited result</remember>", "quiet", "quiet",
                     "<react>wake</react><remember>duplicate</remember>"], settings=ONE)
    h.run("removed from submission")
    h.driver.setBreakBeforeInference(True)
    h.developer(START, NORMAL)
    h.driver.replacePrompt("different material")
    h.continueRun()
    assert _attempt(h, 2)["coverage"]["unknownIds"] == ["e000001"]
    assert h.state.load("aibuddy/memories/m000001")["origin"]["sourceIds"] == []
    h.driver.setBreakBeforeInference(False)
    h.run("new experience")
    h.developer(START, NORMAL)
    report = h.read(REPORT)
    assert report["confirmed"]["experience"] == 0 and report["through"]["experience"] == 2
    assert report["nextIds"] == [] and report["backfillIds"] == ["e000001"]
    h.developer(START, {**NORMAL, "backfill": True})
    repaired = _attempt(h, 5)
    assert repaired["coverage"]["backfill"] and repaired["coverage"]["reviewedIds"] == ["e000001"]
    assert repaired["processedMemoryIds"] == repaired["reactionIds"] == []
    assert h.state.load("aibuddy/memories/sequence") == 1
    assert h.read(REPORT)["confirmed"]["experience"] == 2
    assert h.read(REPORT)["unknownCount"] == 0
    h.developer(START, {**NORMAL, "backfill": True})
    assert len(h.providerPrompts()) == 5


@pytest.mark.parametrize("missing", [False, True])
def test_legacy_jump_requires_proof_and_never_automatically_replays(makeHarness, missing):
    h = makeHarness(["<remember>Miso</remember>", "<remember>reflection</remember>"], settings=ONE)
    h.run("Miso")
    h.developer(START, NORMAL)
    record = _attempt(h, 2)
    tx = h.state.openTransaction()
    tx.setAbsent(STATE)
    tx.set(CURSOR, {"experience": 1, "memory": 2})
    del record["coverage"]
    if missing:
        del record["submittedPrompt"]
    tx.set("aibuddy/inferences/i000002", record)
    tx.commit()
    h = _restart(h, makeHarness, [])
    report = h.read(REPORT)
    assert report["unknownCount"] == (2 if missing else 1)
    assert report["confirmed"] == {"experience": 0 if missing else 1, "memory": 0}
    assert report["backfillIds"] == (["e000001"] if missing else ["m000001"])
    assert report["nextIds"] == []
    h.developer(START, NORMAL)
    assert len(h.providerPrompts()) == 2
    assert _attempt(h, 2) == record


def test_salience_is_independent_and_its_output_can_be_reviewed(makeHarness):
    h = makeHarness(["quiet", "<remember>idea</remember>", "quiet"])
    h.run("topic")
    h.developer(INJECT, {"text": "note"})
    h.developer(START, {"activity": "salient-subjects"})
    assert _attempt(h, 2)["coverage"]["purpose"] == "salient-subjects"
    assert h.read(REPORT)["nextIds"] == ["e000001", "m000001", "m000002"]
    h.developer(START, NORMAL)
    assert h.state.load(CURSOR) == {"experience": 1, "memory": 2}


def test_cancelled_review_keeps_attempt_and_retries_same_primary(makeHarness):
    h = makeHarness(["quiet", {"block": True}, "quiet", "quiet"], settings=ONE, interruptPolicy="cancel")
    h.run("old")
    h.driver.developerJob(START, NORMAL)
    worker = threading.Thread(target=h.settle)
    worker.start()
    deadline = time.monotonic() + 5
    while h.driver.partialOutputSoFar != "partial thought":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    h.driver.submitInput("new")
    worker.join(timeout=10)
    assert not worker.is_alive()
    first = _attempt(h, 2)
    assert first["state"] == "interrupted" and first["partialOutput"] == "partial thought"
    assert "coverage" not in first
    assert _attempt(h, 4)["coverage"]["reviewedIds"] == first["inputs"]["materialIds"] == ["e000001"]
    assert h.read(REPORT)["nextIds"] == ["e000002"]


def test_invalid_result_and_mode_collision_leave_review_open(makeHarness):
    h = makeHarness(["quiet", {"verbatim": True, "text": "invalid"}], settings=ONE)
    h.run("review me")
    h.developer(START, NORMAL)
    assert h.driver.pausedSnapshot["formatError"]
    assert _attempt(h, 2)["state"] == "generated" and "coverage" not in _attempt(h, 2)
    with pytest.raises(Exception, match="open memory review"):
        h.developer(START, {**NORMAL, "backfill": True})
    assert h.read(REPORT)["nextIds"] == ["e000001"]
    assert h.read(REPORT)["unknownCount"] == 0


def test_odd_batches_alternate_first_kind_and_lend_spare_capacity(makeHarness):
    h = makeHarness(["quiet"] * 7, settings={"passive": {"batchSize": 3}})
    h.run("first", "second", "third", "fourth")
    for n in range(3):
        h.developer(INJECT, {"text": f"note {n}"})
    for expected in (["e000001", "m000001", "e000002"], ["m000002", "e000003", "m000003"], ["e000004"]):
        assert h.read(REPORT)["nextIds"] == expected
        h.developer(START, NORMAL)
    assert h.state.load(CURSOR) == {"experience": 4, "memory": 3}
