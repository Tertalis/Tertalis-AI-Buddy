# file: tests/first_party/applications/aiBuddy/test_tokenPacking.py ; version: 1
"""Explicit Laboratory token jobs. No synthetic token count is production evidence."""
from types import SimpleNamespace

import pytest

PACK = "aiBuddy.debug.laboratory.pack@1"
SOURCE = "aiBuddy.debug.laboratory.source@1"
NOTE = "aiBuddy.debug.memory.inject@1"


def pack(h, text, limit, **comparison):
    return h.developer(PACK, {"text": text, "comparison": comparison,
                              "budget": {"contextTokens": limit + 160, "outputTokens": 128, "marginTokens": 32}})


def test_exact_fit_preserves_correction_and_one_token_less_drops_whole_hit(makeHarness):
    h = makeHarness([], measure=True, settings={"indexedRetrieval": True}, memory={"recentLimit": 0})
    h.developer(NOTE, {"text": "garden gate"})
    h.developer("aiBuddy.debug.memory.revise@1", {"id": "m000001", "expectedRevision": 1,
                "operation": "correct", "text": "zahradní brána", "reason": "corrected description"})
    before = h.state.snapshot()
    request = {"aliases": {"entrance": "garden"}}
    original = h.read(SOURCE, {"text": "entrance", "comparison": request})
    assert original["comparison"]["modelTokens"] is None
    prompt = original["challenger"]["prompt"]
    exact = 17 + len(prompt.encode("utf-8"))
    fitted = pack(h, "entrance", exact, **request)
    assert fitted["challenger"]["prompt"] == prompt
    assert fitted["challenger"]["controls"]["maxTokens"] == 128
    assert fitted["comparison"]["challenger"]["remainingInput"] == 0
    assert "garden gate" in prompt and "zahradní brána" in prompt
    trimmed = pack(h, "entrance", exact - 1, **request)
    report = trimmed["comparison"]
    assert report["challenger"]["omittedForBudget"] == ["m000001"]
    assert report["tokenBudget"]["attempts"][0]["revisionNotices"] == ["m000001"]
    assert "garden gate" not in trimmed["challenger"]["prompt"]
    assert report["tokenBudget"]["attempts"][-1]["digest"] == trimmed["challenger"]["snapshot"]["digest"]
    assert before == h.state.snapshot() and not h.providerPrompts()


def test_mandatory_context_overflow_fails_closed_and_keeps_pause(makeHarness):
    h = makeHarness([], measure=True)
    h.driver.setBreakBeforeInference(True)
    h.run("existing question")
    pause = h.driver.pausedSnapshot
    before = h.state.snapshot()
    data = pack(h, "another question", 1)
    assert not data["comparison"]["fitsBudget"] and "challenger" not in data
    assert not data["comparison"]["baseline"]["fitsTokens"]
    assert data["comparison"]["tokenBudget"]["estimatorCalls"] == 1
    assert h.driver.pausedSnapshot == pause and before == h.state.snapshot()
    assert not h.providerPrompts()


def test_bounded_provider_calls_allow_mandatory_only_attempt(makeHarness):
    h = makeHarness([], measure=True, memory={"automaticLimit": 25, "recentLimit": 0})
    for n in range(25):
        h.developer(NOTE, {"text": f"garden {n}"})
    report = pack(h, "garden", 1)["comparison"]["tokenBudget"]
    assert report["estimatorCalls"] <= 16 and report["skippedPrefixes"] > 0
    assert report["attempts"][-1]["hits"] == 0


def test_missing_estimator_cannot_fall_back_to_character_count(makeHarness):
    h = makeHarness([])
    with pytest.raises(RuntimeError, match="token estimator"):
        pack(h, "hello", 4000)
    assert not h.providerPrompts()


def test_managed_context_and_request_controls(engine, monkeypatch):
    calls = []
    config = {"llamaCpp": {"manageServer": True, "defaultModel": "main", "parallelSlots": 2,
                           "models": {"main": {"contextWindowTokens": 8192}}}}
    ctx = SimpleNamespace(inspection=False, config=config, memory=SimpleNamespace(load=lambda key: engine.MISSING),
                          llm=SimpleNamespace(estimateInputTokens=lambda **kwargs: calls.append(kwargs) or 42))
    monkeypatch.setattr(engine, "_settings", lambda ctx: {"providerName": "llama.cpp", "nativeReasoning": "off",
                        "providerOptions": {"chatTemplateKwargs": {"enable_thinking": False}}})
    monkeypatch.setattr(engine, "_ensureModel", lambda ctx, provider, model: calls.append(model))
    request = {"outputTokens": 512, "marginTokens": 128}
    budget = engine._LaboratoryBudget(ctx, request)
    assert budget.limit == 3456
    assert budget.count("full") == budget.count("full") == 42
    assert len(calls) == 2 and calls[0] == calls[1]["model"] == "main"
    assert calls[1]["query"].payload == "full"
    assert calls[1]["providerOptions"] == {"maxTokens": 512, "chatTemplateKwargs": {"enable_thinking": False}}
    for invalid in ({"contextTokens": 4097}, {"marginTokens": True}, {"outputTokens": 0}, {"outputTokens": 4096}):
        with pytest.raises(ValueError):
            engine._LaboratoryBudget(ctx, {**request, **invalid})
