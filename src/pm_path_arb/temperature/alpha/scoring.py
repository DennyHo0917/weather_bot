from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.temperature.alpha.models import (
    CorrectedTemperatureEstimate,
    ScoredTemperatureOpportunity,
)
from pm_path_arb.temperature.forecast.observations import _detect_first_pullback
from pm_path_arb.temperature.models import ForecastSnapshot, TemperatureBucketMarket
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.types import ProviderStatus


class TemperatureAlphaScoringService:
    def score_event(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        estimate: CorrectedTemperatureEstimate,
        forecast_snapshot: ForecastSnapshot,
        created_at: datetime | None = None,
    ) -> list[ScoredTemperatureOpportunity]:
        effective_created_at = created_at or datetime.now(UTC)
        markets_by_token = {bucket.token_id: bucket for bucket in event.buckets}
        pullback_source_count, _pullback_sources = _pullback_consensus_sources(
            forecast_snapshot=forecast_snapshot,
        )
        scored: list[ScoredTemperatureOpportunity] = []
        for fair_value in fair_values:
            bucket = markets_by_token.get(fair_value.token_id)
            spread = _spread(bucket.best_bid, bucket.best_ask) if bucket is not None else None
            execution_score = _execution_score(spread)
            observation_score_multiplier = _observation_score_multiplier(
                bucket=bucket,
                observed_bucket=_observed_bucket(forecast_snapshot),
                pullback_source_count=pullback_source_count,
            )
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
                    observation_pullback_sources=pullback_source_count,
                    observation_score_multiplier=observation_score_multiplier,
                    final_score=(
                        fair_value.ev_net_entry
                        * estimate.confidence_score
                        * execution_score
                        * observation_score_multiplier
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


def _observed_bucket(forecast_snapshot: ForecastSnapshot) -> int | None:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None
    return observation.observed_high_bucket_c


def _bucket_contains_observed(bucket: TemperatureBucketMarket | None, observed_bucket: int | None) -> bool:
    if bucket is None or observed_bucket is None:
        return False
    lower = bucket.lower_bound_c
    upper = bucket.upper_bound_c
    if lower is not None and observed_bucket < int(lower):
        return False
    if upper is not None and observed_bucket > int(upper):
        return False
    return True


def _observation_score_multiplier(
    *,
    bucket: TemperatureBucketMarket | None,
    observed_bucket: int | None,
    pullback_source_count: int,
) -> Decimal:
    if not _bucket_contains_observed(bucket, observed_bucket):
        return Decimal("1")
    if pullback_source_count >= 3:
        bonus_steps = pullback_source_count - 3
        return min(Decimal("1.60"), Decimal("1.35") + (Decimal("0.05") * Decimal(bonus_steps)))
    if pullback_source_count == 2:
        return Decimal("1.20")
    return Decimal("1")


def _pullback_consensus_sources(
    *,
    forecast_snapshot: ForecastSnapshot,
) -> tuple[int, list[str]]:
    sources: list[str] = []
    observation = forecast_snapshot.official_observation
    if (
        observation is not None
        and observation.status == "success"
        and observation.first_pullback_seen
    ):
        sources.append(f"official:{observation.source_name}")
    for provider in forecast_snapshot.providers:
        if provider.status not in {ProviderStatus.SUCCESS, ProviderStatus.STALE}:
            continue
        if not provider.hourly_points:
            continue
        timezone_name = str(
            provider.metadata.get("resolution_timezone")
            or provider.metadata.get("timezone")
            or ""
        ).strip()
        if not timezone_name:
            continue
        _peak_point, pullback_point = _detect_first_pullback(
            provider.hourly_points,
            timezone_name=timezone_name,
        )
        if pullback_point is not None:
            sources.append(provider.provider_id)
    return len(sources), sources
