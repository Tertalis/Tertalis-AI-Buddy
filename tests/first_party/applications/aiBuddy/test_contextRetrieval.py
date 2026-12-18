# file: tests/first_party/applications/aiBuddy/test_contextRetrieval.py ; version: 1
"""Increment 12c. Read-only retrieval interventions on a single observation."""
from __future__ import annotations

import pytest

SOURCE = "aiBuddy.debug.laboratory.source@1"
INJECT = "aiBuddy.debug.memory.inject@1"
WRITE = "aiBuddy.debug.memory.revise@1"


def compare(h, text, **options):
    return h.read(SOURCE, {"text": text, "comparison": options})


def identify(h, key, subject):
    h.developer(WRITE, {"id": key, "expectedRevision": 1, "operation": "identify",
                        "subject": subject, "relation": "location", "reason": "explicit identity"})


def test_open_work_can_recover_a_note_without_query_overlap(makeHarness, engine):
    h = makeHarness([], memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "Miso has an appointment"})
    h.developer(INJECT, {"text": "orchid greenhouse"})
    h.holdQueue()
    tx = h.state.openTransaction()
    task = engine._newWork(tx, kind="task", now=h.clock(), origin={"by": "test"}, purpose="Call about Miso")
    for extra in ({"state": "suspended"}, {"reviewRequired": {"m000002": 2}}):
        engine._newWork(tx, kind="task", now=h.clock(), origin={"by": "test"}, purpose="orchid", extra=extra)
    tx.commit()
    before = h.state.snapshot()
    result = compare(h, "How did it go?", workCues=True, targetId="m000001")
    report = result["comparison"]
    assert report["baseline"]["target"]["reason"] == "no-shared-term"
    assert report["challenger"]["target"]["reason"] == "selected"
    assert report["challenger"]["target"]["context"]["paths"][0]["workIds"] == [task]
    assert "Miso has an appointment" in result["challenger"]["prompt"]
    assert "greenhouse" not in result["challenger"]["prompt"]
    assert h.state.snapshot() == before and not h.providerPrompts()


def test_explicit_subject_links_keep_names_separate_and_keep_corrections(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0})
    for text, subject in [("collar", "cat:Ada"), ("upstairs", "cat:Ada"), ("blue office", "person:Ada")]:
        key = h.developer(INJECT, {"text": text})["memoryId"]
        identify(h, key, subject)
    h.developer(WRITE, {"id": "m000002", "expectedRevision": 2, "operation": "correct",
                        "text": "downstairs", "reason": "updated account"})
    result = compare(h, "collar", associations=True, targetId="m000002")
    report = result["comparison"]
    assert report["context"]["seeds"] == ["m000001"]
    assert report["challenger"]["target"]["context"]["paths"][0]["edge"] == "same-subject"
    assert "downstairs" in result["challenger"]["prompt"]
    assert "m000002" in report["challenger"]["revisionNotices"]
    assert "blue office" not in result["challenger"]["prompt"]
    assert "downstairs" not in result["prompt"]


def test_reverse_context_link_and_shared_roots_are_not_independent_votes(makeHarness):
    h = makeHarness(["<remember>garden roses</remember><remember>garden herbs</remember>"],
                    memory={"recentLimit": 0, "automaticLimit": 2})
    h.developer(INJECT, {"text": "garden wall"})
    h.advance(5)
    h.run("lavender")
    links = compare(h, "lavender", associations=True)["comparison"]["context"]
    assert links["seeds"] == ["e000001"]
    assert links["linked"] == 2
    assert any(p["edge"] == "derived-context" for row in links["candidates"]
               for p in row["paths"] if p["channel"] == "association")
    report = compare(h, "garden", diversity=True)["comparison"]
    rows = report["context"]["candidates"]
    assert [row["id"] for row in rows] == ["m000003", "m000001", "m000002"]
    assert rows[-1]["deferredForSharedRoots"] and rows[-1]["rootsConsidered"] == ["e000001"]
    assert report["challenger"]["renderedMemories"] == ["m000003", "m000001"]


def test_time_is_soft_and_never_admits_unrelated_records(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0, "automaticLimit": 1})
    h.developer(INJECT, {"text": "rare garden"})
    h.advance(86400)
    h.developer(INJECT, {"text": "garden"})
    h.developer(INJECT, {"text": "unrelated"})
    result = compare(h, "rare garden", recency=True)
    report = result["comparison"]
    assert report["baseline"]["renderedMemories"] == ["m000001"]
    assert report["challenger"]["renderedMemories"] == ["m000002"]
    assert [row["recencyBoost"] for row in report["context"]["candidates"]] == pytest.approx([0.2, 0.1])


def test_association_fanout_and_zero_limit(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0, "automaticLimit": 0})
    for text in ["anchor", "one", "two", "three", "four", "five"]:
        key = h.developer(INJECT, {"text": text})["memoryId"]
        identify(h, key, "same")
    report = compare(h, "anchor", associations=True, targetId="m000002")["comparison"]
    assert report["challenger"]["target"]["reason"] == "association-limit"
    assert report["context"]["linked"] == 4 and report["context"]["discardedEdges"] == 1
    assert not report["challenger"]["rankedSelection"]


@pytest.mark.parametrize("option", ["recency", "associations", "workCues", "diversity"])
def test_switches_require_booleans(makeHarness, option):
    h = makeHarness([])
    with pytest.raises(ValueError, match="boolean"):
        compare(h, "garden", **{option: 1})


def test_shortlist_cutoff_differs_from_unmatched_and_final_limit(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0, "automaticLimit": 1})
    for n in range(21):
        h.developer(INJECT, {"text": f"garden {n}"})
    h.developer(INJECT, {"text": "orchid"})
    for key, reason in [("m000001", "outside-shortlist"), ("m000002", "below-limit"),
                        ("m000021", "selected"), ("m000022", "no-channel-match")]:
        result = compare(h, "garden", recency=True, targetId=key)
        assert result["comparison"]["challenger"]["target"]["reason"] == reason
