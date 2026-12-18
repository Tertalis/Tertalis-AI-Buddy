# file: tests/first_party/applications/aiBuddy/test_retrievalComparison.py ; version: 1
"""Cold indexes and isolated comparisons against the active prompt path."""
from __future__ import annotations

import pytest

SOURCE = "aiBuddy.debug.laboratory.source@1"
INJECT = "aiBuddy.debug.memory.inject@1"
REVISE = "aiBuddy.debug.memory.revise@1"


def compare(h, text, **options):
    return h.read(SOURCE, {"text": text, "comparison": options})


def test_postings_preserve_exact_scores_ties_wide_ids_and_search_text(engine):
    rows = [{"id": key, "text": "ivy fern", "at": "same"}
            for key in ["m999999", "e000001", "m1000000"]]
    rows.append({"id": "m000001", "text": "old", "searchText": "old moss"})
    for query in ("", "the", "ivy ivy fern", "ivy moss", "absent"):
        indexed, cost = engine._postingsRank(rows, engine._terms(query), engine._terms)
        assert indexed == engine._rank(rows, query)
        assert cost["documents"] == len(rows)
    assert [row[2] for row in engine._rank(rows, "ivy")[0]] == ["m1000000", "m999999", "e000001"]


def test_comparison_adds_alias_without_modifying_input_or_instance(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "Miso sleeps upstairs"})
    before = h.state.snapshot()
    ordinary = h.read(SOURCE, {"text": "Call the vet"})
    data = compare(h, "Call the vet", aliases={"vet": "Miso", "miso": "recursive"}, targetId="m000001")
    report = data["comparison"]
    assert report["lexicalParity"] and report["expandedTerms"] == ["miso"]
    assert report["baseline"]["target"]["reason"] == "no-shared-term"
    assert report["challenger"]["target"]["reason"] == "selected"
    assert report["challenger"]["renderedMemories"] == ["m000001"]
    assert data["inputs"] == ordinary["inputs"] and data["prompt"] == ordinary["prompt"]
    assert "Miso sleeps upstairs" in data["challenger"]["prompt"]
    assert "Miso sleeps upstairs" not in data["prompt"]
    assert data["snapshot"]["observedAt"] == data["challenger"]["snapshot"]["observedAt"]
    assert data["challenger"]["snapshot"]["digest"] == report["challenger"]["promptSha256"]
    assert h.state.snapshot() == before and not h.providerPrompts()


def test_unicode_cue_and_zero_limit_preserve_filters(makeHarness):
    h = makeHarness([], memory={"automaticLimit": 0})
    h.developer(INJECT, {"text": "Москва"})
    data = compare(h, "Where?", cue="МОСКВА", targetId="m000001")
    report = data["comparison"]
    assert report["baseline"]["target"]["reason"] == "no-shared-term"
    assert report["challenger"]["target"]["reason"] == "below-limit"
    assert report["challenger"]["firstOutside"]["id"] == "m000001"
    assert not report["challenger"]["rankedSelection"]
    assert compare(h, "Москва", targetId="e000001")["comparison"]["challenger"]["target"]["reason"] == "input"


def test_rebuild_after_revision_and_instance_switch_keeps_correction_attached(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "Ada lives in Brno"})
    other = makeHarness([], memory={"recentLimit": 0})
    other.developer(INJECT, {"text": "Ada works in Prague"})
    options = {"aliases": {"destination": "Prague"}}
    assert "Ada lives" not in compare(h, "destination", **options)["challenger"]["prompt"]
    h.developer(REVISE, {"id": "m000001", "expectedRevision": 1, "operation": "correct",
                         "text": "Ada lives in Prague", "reason": "Corrected address"})
    data = compare(h, "destination", **options)
    trial = data["challenger"]
    assert "Ada lives in Prague" in trial["prompt"] and "Ada lives in Brno" in trial["prompt"]
    assert "m000001" in data["comparison"]["challenger"]["revisionNotices"]
    second = compare(other, "destination", **options)["challenger"]["prompt"]
    assert "Ada works in Prague" in second and "Ada lives" not in second
    trimmed = compare(h, "destination", maxCharacters=len(data["prompt"]), **options)
    assert trimmed["comparison"]["challenger"]["omittedForBudget"] == ["m000001"]
    assert trimmed["challenger"]["prompt"] == data["prompt"]
    tiny = compare(h, "destination", maxCharacters=1, **options)
    assert not tiny["comparison"]["fitsBudget"] and "challenger" not in tiny


def test_open_work_and_composer_share_snapshot_while_pause_survives(makeHarness):
    h = makeHarness([])
    h.driver.setBreakBeforeInference(True)
    h.run("What about the vet?")
    active = h.read("aiBuddy.debug.prompt.composer.describe@1")
    before = h.state.snapshot()
    draft = {"expected": active["identity"], "overrides": {"parts": {"introduction": "Study only"}}}
    data = h.read(SOURCE, {"workId": "w000001", "composer": draft, "comparison": {}})
    for capture in (data, data["challenger"]):
        assert capture["snapshot"]["composerDraft"] and "Study only" in capture["prompt"]
    assert "Study only" not in h.driver.pausedSnapshot["prompt"]
    assert h.state.snapshot() == before and not h.providerPrompts()


@pytest.mark.parametrize("options", [{"aliases": []}, {"maxCharacters": True}, {"cue": 0},
                                     {"targetId": "w000001"}, {"targetId": "m000099"}, {"persist": True}])
def test_bad_options_never_write(makeHarness, options):
    h = makeHarness([])
    h.settle()
    before = h.state.snapshot()
    with pytest.raises(ValueError):
        compare(h, "question", **options)
    assert h.state.snapshot() == before


def test_composer_can_hide_a_selected_hit_without_changing_rank(makeHarness):
    h = makeHarness([], memory={"recentLimit": 0})
    h.developer(INJECT, {"text": "orchid greenhouse"})
    active = h.read("aiBuddy.debug.prompt.composer.describe@1")
    draft = {"expected": active["identity"], "overrides": {"parts": {"memories": []}}}
    data = h.read(SOURCE, {"text": "orchid", "composer": draft, "comparison": {"targetId": "m000001"}})
    for name in ("baseline", "challenger"):
        report = data["comparison"][name]
        assert report["target"]["reason"] == "selected"
        assert report["notRenderedByComposer"] == ["m000001"]
        assert not report["targetRoutes"]
    assert "greenhouse" not in data["challenger"]["prompt"]


def test_latest_snapshot_reads_only_the_requested_tail(engine, monkeypatch):
    reads = []

    class View:
        def load(self, address):
            if address == engine._SEQUENCES["experience"][0]:
                return 1000001
            if address == engine._GUARDS:
                return {}
            reads.append(address)
            return {"id": address.split("/")[-1], "kind": "user-message", "text": "hello", "receivedAt": "now"}

    monkeypatch.setattr(engine, "_phrase", lambda identifier, **fields: identifier)
    monkeypatch.setattr(engine, "describeMaterial", lambda item: item["text"])
    work = {"inferenceIds": [], "steps": [], "inputExperienceIds": []}
    empty = engine._latestExperiences(View(), work, 0)["evidence"]
    assert empty["latestId"] == "e1000001" and not reads
    tail = engine._latestExperiences(View(), work, 2)["evidence"]
    assert tail["selectedIds"] == ["e1000000", "e1000001"]
    assert reads == [engine._addressOf(key) for key in tail["selectedIds"]]
