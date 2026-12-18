# file: tests/first_party/applications/aiBuddy/test_stanceHistory.py ; version: 1
"""Increment 11. Evidence, effective time, contested accounts and correction guards."""
from __future__ import annotations

import json

import pytest

READ = "aiBuddy.debug.memory.stance@1"
WRITE = "aiBuddy.debug.memory.revise@1"
INJECT = "aiBuddy.debug.memory.inject@1"
RECORD = "aiBuddy.debug.record.describe@1"
BREAKS = {"breakpointsAtStart": True, "stanceProposals": True}


def stance(h, key="m000001", **options):
    return h.read(READ, {"id": key, **options})


def revise(h, operation, revision, **values):
    return h.developer(WRITE, {"id": "m000001", "operation": operation, "expectedRevision": revision,
                               "reason": "explicit operator review", **values})


def test_change_preserves_prior_interval_and_correction_revises_past(makeHarness):
    h = makeHarness([])
    h.developer(INJECT, {"text": "Ada lives in Brno"})
    before = h.clock()
    h.advance(60)
    revise(h, "change", 1, effectiveAt=h.clock(), text="Ada moved to Prague")
    assert stance(h, effectiveAt=before)["asOf"]["text"] == "Ada lives in Brno"
    assert stance(h)["asOf"]["text"] == "Ada moved to Prague"
    h.advance(60)
    revise(h, "correct", 2, text="Ada never lived in Brno")
    assert stance(h, effectiveAt=before)["asOf"]["text"] == "Ada never lived in Brno"
    assert stance(h, knownAt=before)["asOf"]["text"] == "Ada lives in Brno"
    assert stance(h, knownThrough=2)["asOf"]["revision"] == 2
    assert stance(h, knownThrough=0)["asOf"] is None
    assert h.read(RECORD, {"id": "m000001"})["text"] == "Ada lives in Brno"
    with pytest.raises(ValueError, match="Stale"):
        revise(h, "correct", 2, text="outdated edit")
    assert len(stance(h)["history"]) == 3


def test_names_do_not_join_and_competing_accounts_survive_restore(makeHarness):
    h = makeHarness([])
    h.developer(INJECT, {"text": "Ada the cat lives with Kim"})
    h.developer(INJECT, {"text": "Ada the person lives with Joe"})
    revise(h, "identify", 1, subject="cat:Ada", relation="household")
    revise(h, "dispute", 2, text="Sam reports Ada the cat lives with Lee")
    before = stance(h)
    assert before["asOf"]["status"] == "contested"
    assert len(before["asOf"]["alternatives"]) == 2
    app = h.runtime.applicationRun.application.applicationId
    h.runtime.saveApplication()
    h.close()
    h = makeHarness(["quiet"], applicationId=app)
    h.settle()
    assert stance(h) == before
    h.run("Who lives with Lee?")
    assert "conflicting accounts" in h.providerPrompts()[-1]
    assert stance(h, "m000002")["asOf"]["revision"] == 1
    revise(h, "resolve", 3, text="Ada the cat lives with Lee")
    assert stance(h)["asOf"]["status"] == "provisional"
    assert stance(h, knownThrough=before["knownThrough"])["asOf"]["status"] == "contested"


def test_revised_basis_holds_intention_but_preserves_delivered_reply(makeHarness):
    h = makeHarness(["<remember>Miso is mine</remember><say>ok</say><intend>buy cat food</intend>",
                     "reviewed"], settings=BREAKS)
    h.run("Miso needs a vet")
    h.continueRun()
    assert h.driver.pausedSnapshot["workId"] == "w000002"
    spoken = h.read(RECORD, {"id": "e000002"})
    result = revise(h, "correct", 1, text="Miso belongs to my sister")
    assert result["heldWorkIds"] == ["w000002"]
    assert h.read(RECORD, {"id": "i000002"})["state"] == "superseded"
    assert h.read(RECORD, {"id": "e000002"}) == spoken
    assert h.spoken == ["ok"] and h.work("w000002")["reviewRequired"] == {"m000001": 2}
    h.developer("aiBuddy.debug.work.change@1", {"workId": "w000002", "action": "review",
                                               "revisions": {"m000001": 2}})
    assert "Miso belongs to my sister" in h.driver.pausedSnapshot["prompt"]


def test_echoes_do_not_multiply_roots_and_old_selection_is_inspectable(makeHarness):
    h = makeHarness(["<say>echo</say>" * 4, "<remember>Ada visited</remember>", "quiet", "quiet"],
                    memory={"recentLimit": 0})
    h.run("Ada visited")
    h.developer("aiBuddy.debug.passive.start@1", {"activity": "memory-processing"})
    assert stance(h)["asOf"]["roots"] == ["e000001"]
    h.run("Ada visited")
    revise(h, "correct", 1, text="Only a telephone call")
    h.run("telephone")
    assert "Only a telephone call" in h.providerPrompts()[-1]
    for key in ("i000003", "i000004"):
        trail = h.read("aiBuddy.debug.trail@1", {"id": key, "targetId": "m000001"})
        assert trail["lookup"]["reason"] == "selected"


def _offer(h):
    key = h.driver.pausedSnapshot["inferenceId"]
    return h.read(RECORD, {"id": key})["inputs"]["proposal"]


def _submit(h, proposal):
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    text = "<thinking>Edited.</thinking><remember>@stance/1 " + json.dumps(proposal) + "</remember>"
    h.driver.continueExecution(editedOutput=text).result(timeout=5)
    h.settle()
    return h.finished[-1]["memoryDecisions"][0]


def _claim(scope):
    return {"scope": scope, "text": "Ada is waiting", "subject": "cat:Ada", "relation": "location",
            "kind": "inference", "status": "suspected", "sources": [{"id": "e000001", "start": 0, "end": 3}]}


def test_citation_span_and_operator_attribution(makeHarness):
    h = makeHarness(["quiet"], settings=BREAKS)
    h.run("Ada is at the door")
    assert _submit(h, _claim(_offer(h)["scope"]))["outcome"] == "stored"
    evidence = stance(h)
    assert evidence["asOf"]["actor"] == "developer-edited"
    assert evidence["asOf"]["status"] == "suspected"
    citation = evidence["contribution"]["citations"][0]
    assert citation["end"] == 3 and citation["id"] == "e000001"
    assert evidence["contribution"]["support"] == "unassessed"


@pytest.mark.parametrize("case", ["future", "hidden", "foreign", "span"])
def test_invalid_proposal_is_disposed_without_becoming_a_note(makeHarness, case):
    h = makeHarness(["quiet"], settings=BREAKS, memory={"automaticLimit": 0})
    h.developer(INJECT, {"text": "hidden"})
    h.run("Ada")
    value = _claim(_offer(h)["scope"])
    if case == "foreign":
        other = makeHarness([], settings=BREAKS, memory={"automaticLimit": 0})
        other.run("Ada")
        value["scope"] = _offer(other)["scope"]
    elif case == "span":
        value["sources"][0]["end"] = 4
    else:
        value["sources"] = ["e000002" if case == "future" else "m000001"]
    assert _submit(h, value)["outcome"] == "rejected"
    assert h.state.load("aibuddy/memories/sequence") == 1


def test_model_challenge_keeps_both_accounts_open(makeHarness):
    h = makeHarness(["quiet"], settings=BREAKS, memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "Ada is sleeping"})
    revise(h, "identify", 1, subject="cat:Ada", relation="location")
    h.run("Ada is at the door")
    proposal = _claim(_offer(h)["scope"])
    proposal.update(target="m000001", reason="conflicting report")
    assert _submit(h, proposal)["outcome"] == "stored"
    current = stance(h)["asOf"]
    assert current["proposedBy"] == "m000002" and current["status"] == "contested"
    assert current["alternatives"] == ["Ada is sleeping", "Ada is waiting"]


def test_revision_invalidates_generated_actions_before_commit(makeHarness):
    h = makeHarness(["<thinking>Plan.</thinking><say>obsolete</say><remember>obsolete</remember>",
                     "<thinking>Review.</thinking><say>updated</say>"], settings=BREAKS)
    h.developer(INJECT, {"text": "Ada lives in Brno"})
    h.run("Where does Ada live?")
    h.driver.continueExecution().result(timeout=5)
    h.settle()
    pause = h.driver.pausedSnapshot
    assert pause["phase"] == "output"
    revise(h, "correct", 1, text="Ada lives in Prague")
    original = h.read(RECORD, {"id": pause["inferenceId"]})
    assert original["state"] == "superseded" and original["supersededFrom"] == "generated"
    assert h.state.load("aibuddy/memories/sequence") == 1
    assert not h.spoken and "Ada lives in Prague" in h.driver.pausedSnapshot["prompt"]
    h.continueRun()
    assert h.spoken == ["updated"]
