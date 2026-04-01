from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.temperature.alpha.models import (
    CorrectedTemperatureEstimate,
    ScoredTemperatureOpportunity,
)
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue


class TemperatureAlphaScoringService:
    def score_event(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        estimate: CorrectedTemperatureEstimate,
        created_at: datetime | None = None,
    ) -> list[ScoredTemperatureOpportunity]:
        effective_created_at = created_at or datetime.now(UTC)
        markets_by_token = {bucket.token_id: bucket for bucket in event.buckets}
        scored: list[ScoredTemperatureOpportunity] = []
        for fair_value in fair_values:
            bucket = markets_by_token.get(fair_value.token_id)
            spread = _spread(bucket.best_bid, bucket.best_ask) if bucket is not None else None
            execution_score = _execution_score(spread)
            suppression_reasons = []
            if fair_value.ev_net_entry <= 0:
                suppression_reasons.append("non_positive_ev")
            scored.append(
                ScoredTemperatureOpportunity(
                    score_id=f"score:{event.market_event_id}:{fair_value.token_id}",
                    market_event_id=event.market_event_id,
                    city_key=event.city_key,
                    target_date=event.target_date,
                    token_id=fair_value.token_id,
                    estimate_id=estimate.estimate_id,
                    pricing_id=fair_value.pricing_id,
                    bucket_probability=fair_value.bucket_probability,
                    entry_ev_net=fair_value.ev_net_entry,
                    confidence_score=estimate.confidence_score,
                    execution_score=execution_score,
                    final_score=(
                        fair_value.ev_net_entry
                        * estimate.confidence_score
                        * execution_score
                    ),
                    rank_within_event=0,
                    global_rank=None,
                    suppression_reasons=suppression_reasons,
                    created_at=effective_created_at,
                )
            )
        ranked = sorted(
            scored,
            key=lambda item: (
                item.entry_ev_net <= 0,
                -item.final_score,
                -item.entry_ev_net,
                -item.confidence_score,
                _spread(
                    markets_by_token[item.token_id].best_bid,
                    markets_by_token[item.token_id].best_ask,
                ),
                item.token_id,
            ),
        )
        return [
            score.model_copy(update={"rank_within_event": index})
            for index, score in enumerate(ranked, start=1)
        ]


def _spread(best_bid: Decimal | None, best_ask: Decimal | None) -> Decimal:
    if best_bid is None or best_ask is None:
        return Decimal("1")
    spread = best_ask - best_bid
    return spread if spread > 0 else Decimal("0")


def _execution_score(spread: Decimal | None) -> Decimal:
    if spread is None:
        return Decimal("0.50")
    return max(Decimal("0.05"), Decimal("1") - spread)
