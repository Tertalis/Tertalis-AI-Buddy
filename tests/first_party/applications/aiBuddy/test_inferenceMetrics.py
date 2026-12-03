"""Generation latency/throughput use evidence, not text/chunk-count estimates."""
import math
import sys

import pytest

bridgeModule = sys.modules["aiBuddyFrontendBridge"]


@pytest.mark.parametrize("timing,rate", [
    ({"predicted_n": 20, "predicted_ms": 500}, 40),
    ({"predicted_n": 0, "predicted_ms": 500}, 0),
    ({"predicted_per_second": 12.5}, 12.5),
    ({"predicted_n": True, "predicted_ms": 100}, None),
    ({"predicted_n": 20, "predicted_ms": 0}, None),
    ({"predicted_n": 20, "predicted_ms": -1}, None),
    ({"predicted_n": 20, "predicted_ms": math.nan}, None),
    ({"predicted_per_second": math.inf}, None),
    ({"predicted_per_second": "12"}, None),
    ({"predicted_n": 10**400, "predicted_ms": 1}, None),
    ({"predicted_n": 100, "predicted_ms": 5e-324}, None),
])
def test_numeric_evidence_and_unavailable_values(engine, timing, rate):
    result = engine._inferenceMetrics({"timings": timing}, None, None)
    assert result["tokensPerSecond"] == rate
    assert result["firstGenerationNs"] is None
    if rate is None:
        assert result["throughputSource"] is None


def test_usage_count_is_not_combined_with_wall_time_or_unrelated_generation_time(engine):
    result = engine._inferenceMetrics({"usage": {"completion_tokens": 30}, "timings": {"predicted_ms": 500}}, 0, "content")
    assert result["tokensPerSecond"] is None and result["firstGenerationNs"] == 0


def test_reasoning_is_first_generation_and_private_text_is_not_copied_into_metrics(makeHarness):
    h = makeHarness([{"metadataFirst": True, "reasoning": "private reasoning", "text": "<say>done</say>",
                      "metadata": {"timings": {"predicted_n": 10, "predicted_ms": 250},
                                   "usage": {"completion_tokens": 10}}}], frontend=True)
    h.run("hello")
    result = h.finished[0]
    assert result["metrics"]["firstGenerationKind"] == "reasoning"
    assert result["metrics"]["firstGenerationNs"] >= 0
    assert result["metrics"]["tokensPerSecond"] == 40
    assert "private reasoning" not in repr(result["metrics"])
    summary = bridgeModule.FrontendBridge._inferenceSummary(result)
    assert summary["metrics"]["tokensPerSecond"] == 40
    assert not {"prompt", "rendering", "rawOutput", "providerMetadata"} & summary.keys()


def test_empty_stream_and_old_records_have_no_invented_metrics(makeHarness):
    h = makeHarness([{"metadataFirst": True, "text": "", "verbatim": True}])
    h.run("hello")
    record = h.read("aiBuddy.debug.record.describe@1", {"id": h.driver.pausedSnapshot["inferenceId"]})
    assert record["metrics"]["firstGenerationNs"] is None
    assert record["metrics"]["tokensPerSecond"] is None
    assert record["formatError"] and h.finished == []
    summary = bridgeModule.FrontendBridge._inferenceSummary({"id": "i000001", "timing": {"durationNs": 0}})
    assert summary["durationNs"] == 0
    assert summary["metrics"]["tokensPerSecond"] is None
