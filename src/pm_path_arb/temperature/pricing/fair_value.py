from __future__ import annotations

from decimal import Decimal

from pydantic import ConfigDict

from pm_path_arb.temperature.config import TemperatureExecutionConfig, TemperaturePricingConfig
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.forecasts import TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.pricing.bucket_mapping import bucket_probability
from pm_path_arb.temperature.pricing.ev import (
    entry_fill_penalty,
    estimate_fee_cost,
    exit_fill_penalty,
    max_entry_price,
    min_exit_price,
)


class BucketPricingContext(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    degraded_freshness: bool = False
    provider_ids: tuple[str, ...] = ()
    fee_rate_bps: Decimal = Decimal("0")
    repricing_count: int = 0


def _clamp_probability_price(value: Decimal) -> Decimal:
    if value < 0:
        return Decimal("0")
    if value > 1:
        return Decimal("1")
    return value


def _expected_entry_price(bucket: TemperatureBucketMarket, execution: TemperatureExecutionConfig) -> Decimal:
    if bucket.best_bid is None or bucket.best_ask is None or bucket.best_bid >= bucket.best_ask:
        return Decimal("1")
    candidate = bucket.best_bid + (Decimal(execution.maker_tick_improvement) * bucket.tick_size)
    if candidate >= bucket.best_ask:
        return Decimal("1")
    return candidate


def _expected_exit_price(bucket: TemperatureBucketMarket, execution: TemperatureExecutionConfig) -> Decimal:
    if bucket.best_bid is None or bucket.best_ask is None or bucket.best_bid >= bucket.best_ask:
        return Decimal("0")
    candidate = bucket.best_ask - (Decimal(execution.maker_tick_improvement) * bucket.tick_size)
    if candidate <= bucket.best_bid:
        return Decimal("0")
    return candidate


class TemperatureFairValueService:
    def price_bucket(
        self,
        *,
        bucket: TemperatureBucketMarket,
        distribution: TemperatureDistribution,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        context: BucketPricingContext | None = None,
        pricing_id: str | None = None,
    ) -> BucketFairValue:
        effective_context = context or BucketPricingContext()
        probability = bucket_probability(distribution, bucket)
        fair_value = _clamp_probability_price(probability)

        p_entry = _expected_entry_price(bucket, execution)
        p_exit = _expected_exit_price(bucket, execution)
        stale_penalty = (
            pricing.stale_data_penalty if effective_context.degraded_freshness else Decimal("0")
        )

        entry_fee_cost = estimate_fee_cost(
            p_entry,
            fee_rate_bps=effective_context.fee_rate_bps,
        )
        exit_fee_cost = estimate_fee_cost(
            p_exit,
            fee_rate_bps=effective_context.fee_rate_bps,
        )
        entry_penalty = entry_fill_penalty(
            base_fill_penalty=pricing.fill_penalty,
            best_bid=bucket.best_bid,
            best_ask=bucket.best_ask,
            tick_size=bucket.tick_size,
        )
        exit_penalty = exit_fill_penalty(
            base_fill_penalty=pricing.fill_penalty,
            best_bid=bucket.best_bid,
            best_ask=bucket.best_ask,
            tick_size=bucket.tick_size,
            repricing_count=effective_context.repricing_count,
        )
        ev_net_entry = probability - p_entry - entry_fee_cost - entry_penalty - stale_penalty
        ev_net_exit = p_exit - probability - exit_fee_cost - exit_penalty

        entry_target = _clamp_probability_price(
            max_entry_price(
                probability=probability,
                fee_cost=entry_fee_cost,
                fill_penalty=entry_penalty,
                stale_penalty=stale_penalty,
                entry_ev_threshold=pricing.entry_ev_threshold,
            )
        )
        exit_target = _clamp_probability_price(
            min_exit_price(
                probability=probability,
                fee_cost=exit_fee_cost,
                fill_penalty=exit_penalty,
                exit_ev_threshold=pricing.exit_ev_threshold,
            )
        )
        return BucketFairValue(
            pricing_id=pricing_id or f"{distribution.distribution_id}:{bucket.token_id}",
            token_id=bucket.token_id,
            bucket_probability=probability,
            fair_value=fair_value,
            entry_price_target=entry_target,
            exit_price_target=exit_target,
            ev_net_entry=ev_net_entry,
            ev_net_exit=ev_net_exit,
            explanation=PricingExplanation(
                provider_ids=list(effective_context.provider_ids),
                fee_cost=entry_fee_cost,
                fill_penalty=entry_penalty,
                stale_penalty=stale_penalty,
                entry_price_assumption=p_entry,
                exit_price_assumption=p_exit,
            ),
        )

    def price_event(
        self,
        *,
        buckets: list[TemperatureBucketMarket],
        distribution: TemperatureDistribution,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        context: BucketPricingContext | None = None,
    ) -> list[BucketFairValue]:
        return [
            self.price_bucket(
                bucket=bucket,
                distribution=distribution,
                pricing=pricing,
                execution=execution,
                context=context,
            )
            for bucket in buckets
        ]
