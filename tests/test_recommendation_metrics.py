from pathlib import Path

from scripts.recommendation_metrics import Comparison, score

FIXTURE = Path(__file__).parent / "fixtures" / "recommendation_metrics.json"


def test_metrics_report_paired_denominators_and_reject_wrong_cheapest_quote() -> None:
    comparison = Comparison.model_validate_json(FIXTURE.read_text(encoding="utf-8"))
    baseline = score(comparison, "baseline")
    candidate = score(comparison, "candidate")
    assert baseline["top1_purchasable_hits"] == {"numerator": 0, "denominator": 3, "rate": 0.0}
    assert candidate["top1_purchasable_hits"] == {"numerator": 2, "denominator": 3, "rate": 2 / 3}
    assert baseline["top3_purchasable_hits"] == {"numerator": 1, "denominator": 3, "rate": 1 / 3}
    assert candidate["top3_purchasable_hits"]["numerator"] == 2
    assert candidate["lowest_verified_price_hits"] == {
        "numerator": 1,
        "denominator": 2,
        "rate": 0.5,
    }
    assert baseline["known_unavailable_recommendations"]["numerator"] == 1
    assert baseline["unverified_recommendations"]["numerator"] == 1
    assert candidate["confirmed_price_accuracy"]["numerator"] == 1
    assert candidate["confirmed_price_accuracy"]["denominator"] == 2
    assert candidate["empty_results"]["numerator"] == 1
    assert candidate["p95_duration_ms"] == 5000
    assert candidate["platform_failures"] == 1
