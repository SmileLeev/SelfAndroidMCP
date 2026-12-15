"""Compare recommendation runs against shared, manually labelled offers."""

from __future__ import annotations

import argparse
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class OfferLabel(Record):
    status: Literal["purchasable", "unavailable", "unknown"]
    total: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def require_price_only_for_buyable_offer(self) -> OfferLabel:
        if (self.status == "purchasable") != (self.total is not None):
            raise ValueError("only purchasable labels must include a verified total")
        return self


class Prediction(Record):
    offer_id: str = Field(min_length=1)
    total: Decimal | None = Field(default=None, ge=0)


class Run(Record):
    recommendations: list[Prediction]
    duration_ms: int = Field(ge=0)
    failed_platforms: set[str] = Field(default_factory=set)

    @model_validator(mode="after")
    def unique_offers(self) -> Run:
        if len({item.offer_id for item in self.recommendations}) != len(self.recommendations):
            raise ValueError("a run may contain each offer only once")
        return self


class Sample(Record):
    offers: dict[str, OfferLabel]
    baseline: Run
    candidate: Run


class Budget(Record):
    platforms: set[str] = Field(min_length=1)
    max_pages_per_platform: int = Field(gt=0)
    verify_attempts_per_platform: int = Field(ge=0)
    timeout_seconds: float = Field(gt=0)


class Comparison(Record):
    budget: Budget
    samples: dict[str, Sample] = Field(min_length=1)


def rate(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def score(comparison: Comparison, version: Literal["baseline", "candidate"]) -> dict:
    top_one = top_three = cheapest_hits = cheapest_tasks = empty = 0
    unverified = unavailable = comparable = correct = reported = failures = 0
    latencies = []
    for sample in comparison.samples.values():
        run = sample.baseline if version == "baseline" else sample.candidate
        if not run.failed_platforms <= comparison.budget.platforms:
            raise ValueError("failed_platforms contains a platform outside the shared budget")
        failures += len(run.failed_platforms)
        latencies.append(run.duration_ms)
        empty += not run.recommendations
        valid_prices = [label.total for label in sample.offers.values() if label.total is not None]
        minimum = min(valid_prices, default=None)
        cheapest_tasks += minimum is not None
        has_cheapest = has_valid_top_three = False
        for rank, recommendation in enumerate(run.recommendations, 1):
            reported += 1
            label = sample.offers.get(recommendation.offer_id)
            if label is None or label.status == "unknown":
                unverified += 1
                continue
            if label.status == "unavailable":
                unavailable += 1
                continue
            comparable += 1
            price_correct = recommendation.total == label.total
            correct += price_correct
            has_valid_top_three |= rank <= 3
            top_one += rank == 1
            has_cheapest |= price_correct and label.total == minimum
        top_three += has_valid_top_three
        cheapest_hits += has_cheapest

    tasks = len(comparison.samples)
    latencies.sort()
    return {
        "top1_purchasable_hits": rate(top_one, tasks),
        "top3_purchasable_hits": rate(top_three, tasks),
        "lowest_verified_price_hits": rate(cheapest_hits, cheapest_tasks),
        "known_unavailable_recommendations": rate(unavailable, reported),
        "unverified_recommendations": rate(unverified, reported),
        "confirmed_price_accuracy": rate(correct, comparable),
        "empty_results": rate(empty, tasks),
        "platform_failures": failures,
        "p95_duration_ms": latencies[math.ceil(0.95 * tasks) - 1],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("comparison", type=Path, help="Paired run and offer labels in JSON")
    args = parser.parse_args()
    comparison = Comparison.model_validate_json(args.comparison.read_text(encoding="utf-8"))
    output = {
        "budget": comparison.budget.model_dump(mode="json"),
        "baseline": score(comparison, "baseline"),
        "candidate": score(comparison, "candidate"),
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
