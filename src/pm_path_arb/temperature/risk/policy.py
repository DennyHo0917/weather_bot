from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from pm_path_arb.common.city_policy import city_size_multiplier, resolve_city_policy_value
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.entry_sources import entry_source_from_candidate
from pm_path_arb.temperature.models.decisions import TradeCandidate
from pm_path_arb.temperature.models.forecasts import ForecastSnapshot
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.risk.caps import TemperatureExposureSnapshot
from pm_path_arb.temperature.risk.kill_switch import TemperatureKillSwitchState
from pm_path_arb.temperature.risk.limits import (
    CandidateEnvelope,
    RiskApprovedCandidate,
    RiskDecision,
    RiskEvaluationBatch,
)
from pm_path_arb.temperature.types import (
    CandidateRiskStatus,
    CandidateState,
    ProviderKind,
    ProviderStatus,
    TemperatureEntrySource,
    TemperatureBucketShape,
    TemperatureMarketState,
)

_OPEN_BUCKET_PENALTY_WIDTH = 10_000
_STATION_ALIGNED_MODES = {
    "station_id_aligned",
    "station_name_aligned",
    "station_coordinates_aligned",
    "official_station_aligned",
}
_SAME_DAY_BAND_NO_REASON = "same_day_prediction_outside_range_no"
_SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON = "official_new_high_invalidated_lower_exact_bucket"
_PULLBACK_BREAKOUT_NO_REASON = "official_first_pullback_invalidated_higher_bucket"
_SAME_DAY_BREAKOUT_NO_REASONS = {
    _SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON,
}
_HARD_VETO_FORECAST_HIGH_GAP_C = Decimal("3")
_HARD_VETO_HOURLY_FORECAST_BIAS_C = Decimal("2")
_HARD_VETO_ENTRY_GATE_LOCAL_TIME = time(hour=5)


def _bucket_width(bucket: TemperatureBucketMarket) -> int:
    if bucket.bucket_shape is TemperatureBucketShape.EXACT:
        return 1
    if bucket.bucket_shape is TemperatureBucketShape.BOUNDED:
        return int((bucket.upper_bound_c or Decimal("0")) - (bucket.lower_bound_c or Decimal("0"))) + 1
    return _OPEN_BUCKET_PENALTY_WIDTH


def _expected_entry_price(fair_value: BucketFairValue) -> Decimal:
    return fair_value.explanation.entry_price_assumption or fair_value.entry_price_target


def _requires_station_alignment(candidates: list[CandidateEnvelope]) -> bool:
    if not candidates:
        return False
    resolution_source = candidates[0].event.resolution_source
    return bool(resolution_source.station_id or resolution_source.station_name)


def _has_station_aligned_provider(forecast_snapshot: ForecastSnapshot) -> bool:
    for provider in forecast_snapshot.providers:
        if provider.status not in {ProviderStatus.SUCCESS, ProviderStatus.STALE}:
            continue
        alignment_mode = str(provider.metadata.get("contract_alignment_mode") or "")
        if alignment_mode in _STATION_ALIGNED_MODES:
            return True
    return False


def _is_same_local_day(*, event: TemperatureMarketEvent, now: datetime) -> bool:
    return now.astimezone(ZoneInfo(event.timezone)).date() == event.target_date


def _is_ordinary_band_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason == _SAME_DAY_BAND_NO_REASON


def _is_same_day_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason in _SAME_DAY_BREAKOUT_NO_REASONS


def _is_new_high_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason == _SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON


def _is_pullback_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason == _PULLBACK_BREAKOUT_NO_REASON


def _buy_no_top_of_book_below_floor(
    *,
    candidate: TradeCandidate,
    bucket: TemperatureBucketMarket,
    execution: TemperatureExecutionConfig,
) -> bool:
    return (
        candidate.side == "buy_no"
        and entry_source_from_candidate(candidate) is TemperatureEntrySource.ORDINARY
        and (bucket.best_ask is None or bucket.best_ask < execution.buy_no_min_entry_price)
    )


def _requires_same_day_official_observation(candidate: TradeCandidate) -> bool:
    if candidate.side != "buy_no":
        return True
    return _is_same_day_breakout_no_candidate(candidate)


def _buy_no_size_limit(
    *,
    candidate: TradeCandidate,
    bucket: TemperatureBucketMarket,
    forecast_snapshot: ForecastSnapshot,
    risk: TemperatureRiskConfig,
) -> Decimal | None:
    del bucket
    del forecast_snapshot
    if candidate.side != "buy_no":
        return None
    source = entry_source_from_candidate(candidate)
    if source is TemperatureEntrySource.BREAKOUT:
        return risk.breakout_order_shares
    if risk.order_shares is None:
        return None
    return risk.order_shares


def _buy_no_source_active_size(
    *,
    candidate: TradeCandidate,
    exposure: TemperatureExposureSnapshot,
) -> Decimal:
    source = entry_source_from_candidate(candidate)
    if source is TemperatureEntrySource.BREAKOUT:
        return exposure.breakout_active_entry_size(candidate.token_id)
    return exposure.ordinary_active_entry_size(candidate.token_id)


def _buy_no_source_slot_occupied(
    *,
    candidate: TradeCandidate,
    exposure: TemperatureExposureSnapshot,
) -> bool:
    return _buy_no_source_active_size(candidate=candidate, exposure=exposure) > 0


def _proposed_entry_size(
    *,
    candidate: TradeCandidate,
    event: TemperatureMarketEvent,
    bucket: TemperatureBucketMarket,
    buy_no_size_cap: Decimal | None,
    risk: TemperatureRiskConfig,
) -> Decimal:
    if (
        candidate.side == "buy_no"
        and entry_source_from_candidate(candidate) is TemperatureEntrySource.ORDINARY
    ):
        multiplier = _city_size_multiplier(event=event, risk=risk) * _ordinary_price_band_multiplier(
            entry_price=candidate.market_price,
            risk=risk,
        )
        if buy_no_size_cap is not None:
            return (buy_no_size_cap * multiplier).quantize(Decimal("1.000000"))
        if risk.order_shares is not None:
            return (risk.order_shares * multiplier).quantize(Decimal("1.000000"))
    if buy_no_size_cap is not None:
        return buy_no_size_cap.quantize(Decimal("1.000000"))

    if risk.order_shares is not None:
        requested_size = risk.order_shares
        return requested_size.quantize(Decimal("1.000000"))

    return bucket.min_order_size.quantize(Decimal("1.000000"))


def _city_size_multiplier(
    *,
    event: TemperatureMarketEvent,
    risk: TemperatureRiskConfig,
) -> Decimal:
    return city_size_multiplier(
        city_key=event.city_key,
        display_name=event.display_name,
        high_accuracy_multiplier=risk.city_high_accuracy_multiplier,
        conservative_multiplier=risk.city_conservative_multiplier,
        high_accuracy_city_keys=risk.city_high_accuracy_cities,
        conservative_city_keys=risk.city_conservative_cities,
    )


def _ordinary_price_band_multiplier(
    *,
    entry_price: Decimal,
    risk: TemperatureRiskConfig,
) -> Decimal:
    if entry_price <= Decimal("0.90"):
        return risk.ordinary_price_band_le_090_multiplier
    if entry_price <= Decimal("0.93"):
        return risk.ordinary_price_band_le_093_multiplier
    if entry_price <= Decimal("0.95"):
        return risk.ordinary_price_band_le_095_multiplier
    if entry_price <= Decimal("0.96"):
        return risk.ordinary_price_band_le_096_multiplier
    return Decimal("0")


def _eligible_hourly_forecast_providers(
    forecast_snapshot: ForecastSnapshot,
):
    primary = [
        provider
        for provider in forecast_snapshot.providers
        if provider.status in {ProviderStatus.SUCCESS, ProviderStatus.STALE}
        and provider.hourly_points
        and provider.provider_kind is ProviderKind.PRIMARY
    ]
    if primary:
        return primary
    return [
        provider
        for provider in forecast_snapshot.providers
        if provider.status in {ProviderStatus.SUCCESS, ProviderStatus.STALE}
        and provider.hourly_points
    ]


def _hourly_forecast_temp_at_observation(
    *,
    forecast_snapshot: ForecastSnapshot,
    observed_at: datetime,
) -> Decimal | None:
    provider_values: list[Decimal] = []
    for provider in _eligible_hourly_forecast_providers(forecast_snapshot):
        nearest_point = min(
            provider.hourly_points,
            key=lambda point: abs((point.ts_utc - observed_at).total_seconds()),
        )
        if abs((nearest_point.ts_utc - observed_at).total_seconds()) > 90 * 60:
            continue
        provider_values.append(nearest_point.temp_c)
    if not provider_values:
        return None
    return sum(provider_values, start=Decimal("0")) / Decimal(len(provider_values))


def _same_day_hard_veto_enabled_for_event(
    *,
    event: TemperatureMarketEvent,
    same_day_buy_no_start_local_time: time,
    same_day_buy_no_start_local_time_by_city: Mapping[str, time] | None,
) -> bool:
    effective_start_time = resolve_city_policy_value(
        same_day_buy_no_start_local_time_by_city or {},
        city_key=event.city_key,
        display_name=event.display_name,
    ) or same_day_buy_no_start_local_time
    return effective_start_time == _HARD_VETO_ENTRY_GATE_LOCAL_TIME


def _same_day_ordinary_buy_no_hard_veto(
    *,
    candidate: TradeCandidate,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    same_day_buy_no_start_local_time: time,
    same_day_buy_no_start_local_time_by_city: Mapping[str, time] | None,
) -> tuple[str, str] | None:
    if (
        candidate.side != "buy_no"
        or entry_source_from_candidate(candidate) is not TemperatureEntrySource.ORDINARY
        or not _is_same_local_day(event=event, now=now)
        or not _same_day_hard_veto_enabled_for_event(
            event=event,
            same_day_buy_no_start_local_time=same_day_buy_no_start_local_time,
            same_day_buy_no_start_local_time_by_city=same_day_buy_no_start_local_time_by_city,
        )
    ):
        return None
    observation = forecast_snapshot.official_observation
    official_forecast = forecast_snapshot.official_forecast
    if (
        observation is None
        or observation.status != "success"
        or observation.latest_observed_temp_c is None
        or official_forecast is None
        or official_forecast.status != "success"
        or official_forecast.predicted_high_c is None
    ):
        return None

    observed_temp_c = observation.latest_observed_temp_c
    forecast_high_c = official_forecast.predicted_high_c
    if observed_temp_c >= forecast_high_c:
        return (
            "same_day_no_veto_observed_at_or_above_forecast_high",
            (
                f"latest observed temp {observed_temp_c}C is already at/above "
                f"forecast high {forecast_high_c}C"
            ),
        )

    observed_at = observation.latest_observed_at or now
    hourly_forecast_temp_c = _hourly_forecast_temp_at_observation(
        forecast_snapshot=forecast_snapshot,
        observed_at=observed_at,
    )
    if hourly_forecast_temp_c is None:
        return None

    gap_to_forecast_high_c = forecast_high_c - observed_temp_c
    observed_vs_hourly_forecast_c = observed_temp_c - hourly_forecast_temp_c
    if (
        gap_to_forecast_high_c <= _HARD_VETO_FORECAST_HIGH_GAP_C
        and observed_vs_hourly_forecast_c >= _HARD_VETO_HOURLY_FORECAST_BIAS_C
    ):
        return (
            "same_day_no_veto_near_forecast_high_and_running_hot",
            (
                f"latest observed temp {observed_temp_c}C is within "
                f"{gap_to_forecast_high_c}C of forecast high {forecast_high_c}C and "
                f"{observed_vs_hourly_forecast_c}C above hourly forecast {hourly_forecast_temp_c}C"
            ),
        )
    return None


class TemperatureCandidateSelector:
    def build_candidates(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        forecast_snapshot: ForecastSnapshot,
    ) -> list[CandidateEnvelope]:
        fair_values_by_token = {fair_value.token_id: fair_value for fair_value in fair_values}
        ranked: list[tuple[CandidateEnvelope, tuple[Decimal, Decimal, int, str]]] = []
        for bucket_index, bucket in enumerate(event.buckets):
            fair_value = fair_values_by_token.get(bucket.token_id)
            if fair_value is None or fair_value.ev_net_entry <= 0:
                continue
            expected_entry_price = _expected_entry_price(fair_value)
            bucket_width = _bucket_width(bucket)
            candidate = TradeCandidate(
                candidate_id=f"{event.market_event_id}:{bucket.token_id}",
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=bucket.token_id,
                fair_value=fair_value.fair_value,
                market_price=expected_entry_price,
                edge=fair_value.fair_value - expected_entry_price,
                ev_net=fair_value.ev_net_entry,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                risk_status=CandidateRiskStatus.PENDING,
                state=CandidateState.PRICED,
                decision_reason="positive_ev",
            )
            envelope = CandidateEnvelope(
                candidate=candidate,
                event=event,
                bucket=bucket,
                fair_value=fair_value,
                bucket_index=bucket_index,
                bucket_width_c=bucket_width,
                expected_entry_price=expected_entry_price,
            )
            ranked.append(
                (
                    envelope,
                    (
                        -fair_value.ev_net_entry,
                        -fair_value.bucket_probability,
                        bucket_width,
                        bucket.token_id,
                    ),
                )
            )

        if not ranked:
            return []

        ranked.sort(key=lambda item: item[1])
        selected = [ranked[0][0]]
        if event.state is TemperatureMarketState.LOCKED:
            return selected
        primary = ranked[0][0]
        for envelope, _rank in ranked[1:]:
            if not self._is_adjacent(primary, envelope):
                continue
            if self._disallowed_open_pair(primary, envelope):
                continue
            selected.append(envelope)
            break
        return selected

    @staticmethod
    def _is_adjacent(left: CandidateEnvelope, right: CandidateEnvelope) -> bool:
        return abs(left.bucket_index - right.bucket_index) == 1

    @staticmethod
    def _disallowed_open_pair(left: CandidateEnvelope, right: CandidateEnvelope) -> bool:
        return (
            left.bucket.bucket_shape in {TemperatureBucketShape.OPEN_LOW, TemperatureBucketShape.OPEN_HIGH}
            and left.bucket.bucket_shape == right.bucket.bucket_shape
        )


class TemperatureRiskPolicyService:
    def evaluate_candidates(
        self,
        *,
        candidates: list[CandidateEnvelope],
        exposure: TemperatureExposureSnapshot,
        risk: TemperatureRiskConfig,
        execution: TemperatureExecutionConfig,
        forecast: TemperatureForecastConfig,
        forecast_snapshot: ForecastSnapshot,
        kill_switch: TemperatureKillSwitchState,
        now: datetime,
        same_day_buy_no_start_local_time: time = _HARD_VETO_ENTRY_GATE_LOCAL_TIME,
        same_day_buy_no_start_local_time_by_city: Mapping[str, time] | None = None,
    ) -> RiskEvaluationBatch:
        batch = RiskEvaluationBatch()
        if kill_switch.active:
            for envelope in candidates:
                batch.rejected.append(
                    RiskDecision(
                        candidate_id=envelope.candidate.candidate_id,
                        token_id=envelope.candidate.token_id,
                        approved=False,
                        reason="kill_switch_active",
                        details="global kill switch blocks new entries",
                        decided_at=now,
                    )
                )
            return batch

        if not forecast_snapshot.freshness_ok:
            for envelope in candidates:
                batch.rejected.append(
                    RiskDecision(
                        candidate_id=envelope.candidate.candidate_id,
                        token_id=envelope.candidate.token_id,
                        approved=False,
                        reason="forecast_not_fresh",
                        details="forecast snapshot freshness is not acceptable",
                        decided_at=now,
                    )
                )
            return batch

        if not forecast_snapshot.official_observation_trading_ok:
            details = (
                forecast_snapshot.official_observation_trading_details
                or forecast_snapshot.official_observation_trading_reason
                or "official observation trading guard paused the market"
            )
            reason = (
                forecast_snapshot.official_observation_trading_reason
                or "official_observation_market_paused"
            )
            for envelope in candidates:
                batch.rejected.append(
                    RiskDecision(
                        candidate_id=envelope.candidate.candidate_id,
                        token_id=envelope.candidate.token_id,
                        approved=False,
                        reason=reason,
                        details=details,
                        decided_at=now,
                    )
                )
            return batch

        if forecast_snapshot.provider_disagreement_score > forecast.max_disagreement_c:
            for envelope in candidates:
                batch.rejected.append(
                    RiskDecision(
                        candidate_id=envelope.candidate.candidate_id,
                        token_id=envelope.candidate.token_id,
                        approved=False,
                        reason="forecast_disagreement",
                        details=(
                            f"provider disagreement {forecast_snapshot.provider_disagreement_score} "
                            f"exceeds {forecast.max_disagreement_c}"
                        ),
                        decided_at=now,
                    )
                )
            return batch

        remaining_candidates = list(candidates)
        if _requires_station_alignment(candidates) and not _has_station_aligned_provider(
            forecast_snapshot
        ):
            aligned_exempt: list[CandidateEnvelope] = []
            for envelope in remaining_candidates:
                if envelope.candidate.side == "buy_no":
                    aligned_exempt.append(envelope)
                    continue
                batch.rejected.append(
                    RiskDecision(
                        candidate_id=envelope.candidate.candidate_id,
                        token_id=envelope.candidate.token_id,
                        approved=False,
                        reason="resolution_contract_unaligned",
                        details=(
                            "event resolves to a specific station but no forecast provider "
                            "reported station-level contract alignment"
                        ),
                        decided_at=now,
                    )
                )
            remaining_candidates = aligned_exempt
            if not remaining_candidates:
                return batch

        if remaining_candidates and _is_same_local_day(event=remaining_candidates[0].event, now=now):
            observation = forecast_snapshot.official_observation
            if observation is None or observation.status != "success":
                observation_optional: list[CandidateEnvelope] = []
                for envelope in remaining_candidates:
                    if _requires_same_day_official_observation(envelope.candidate):
                        batch.rejected.append(
                            RiskDecision(
                                candidate_id=envelope.candidate.candidate_id,
                                token_id=envelope.candidate.token_id,
                                approved=False,
                                reason="official_observation_unavailable",
                                details=(
                                    "candidate depends on a successful official "
                                    "resolution-source observation snapshot"
                                ),
                                decided_at=now,
                            )
                        )
                        continue
                    observation_optional.append(envelope)
                remaining_candidates = observation_optional
                if not remaining_candidates:
                    return batch

        for envelope in remaining_candidates:
            decision = self._evaluate_one(
                envelope=envelope,
                exposure=exposure,
                risk=risk,
                execution=execution,
                forecast_snapshot=forecast_snapshot,
                now=now,
                same_day_buy_no_start_local_time=same_day_buy_no_start_local_time,
                same_day_buy_no_start_local_time_by_city=same_day_buy_no_start_local_time_by_city,
            )
            if decision.approved:
                approved_candidate = envelope.candidate.model_copy(
                    update={
                        "risk_status": CandidateRiskStatus.APPROVED,
                        "state": CandidateState.RISK_APPROVED,
                    }
                )
                batch.approved.append(
                    RiskApprovedCandidate(
                        envelope=envelope.model_copy(update={"candidate": approved_candidate}),
                        decision=decision,
                    )
                )
                self._reserve_exposure(exposure, envelope, decision)
            else:
                batch.rejected.append(decision)
        return batch

    def _evaluate_one(
        self,
        *,
        envelope: CandidateEnvelope,
        exposure: TemperatureExposureSnapshot,
        risk: TemperatureRiskConfig,
        execution: TemperatureExecutionConfig,
        forecast_snapshot: ForecastSnapshot,
        now: datetime,
        same_day_buy_no_start_local_time: time,
        same_day_buy_no_start_local_time_by_city: Mapping[str, time] | None,
    ) -> RiskDecision:
        candidate = envelope.candidate
        bucket = envelope.bucket
        event = envelope.event

        if candidate.ev_net <= 0:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="non_positive_ev",
                details="candidate EV must be strictly positive",
                decided_at=now,
            )
        if event.state is TemperatureMarketState.LOCKED:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="event_locked",
                details="new entries are blocked once an event is locked",
                decided_at=now,
            )
        hard_veto = _same_day_ordinary_buy_no_hard_veto(
            candidate=candidate,
            event=event,
            forecast_snapshot=forecast_snapshot,
            now=now,
            same_day_buy_no_start_local_time=same_day_buy_no_start_local_time,
            same_day_buy_no_start_local_time_by_city=same_day_buy_no_start_local_time_by_city,
        )
        if hard_veto is not None:
            reason, details = hard_veto
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason=reason,
                details=details,
                decided_at=now,
            )
        if _buy_no_top_of_book_below_floor(
            candidate=candidate,
            bucket=bucket,
            execution=execution,
        ):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="buy_no_entry_price_below_floor",
                details=(
                    f"buy_no top-of-book ask {bucket.best_ask} is below configured floor "
                    f"{execution.buy_no_min_entry_price}"
                ),
                decided_at=now,
            )
        if _is_pullback_breakout_no_candidate(candidate):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="pullback_breakout_retired",
                details="pullback breakout entries have been retired and are no longer tradable",
                decided_at=now,
            )
        buy_no_size_cap = _buy_no_size_limit(
            candidate=candidate,
            bucket=bucket,
            forecast_snapshot=forecast_snapshot,
            risk=risk,
        )
        if _is_new_high_breakout_no_candidate(candidate) and buy_no_size_cap is None:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="breakout_order_shares_not_configured",
                details="breakout candidates require breakout_order_shares",
                decided_at=now,
            )
        if (
            entry_source_from_candidate(candidate) is TemperatureEntrySource.ORDINARY
            and exposure.has_pending_exit_order(candidate.token_id)
        ):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="buy_no_exit_pending",
                details="ordinary buy_no cannot add while the token already has a live exit order",
                decided_at=now,
            )
        if _buy_no_source_slot_occupied(candidate=candidate, exposure=exposure):
            source = entry_source_from_candidate(candidate)
            source_label = "breakout" if source is TemperatureEntrySource.BREAKOUT else "ordinary"
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="buy_no_size_limit_reached",
                details=(
                    f"{source_label} buy_no slot already occupied for token "
                    f"{candidate.token_id}; only one active order/position is allowed per source"
                ),
                decided_at=now,
            )
        expected_price = envelope.expected_entry_price
        if expected_price <= 0 or expected_price >= 1:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="invalid_entry_price",
                details="expected maker entry price is not tradable",
                decided_at=now,
            )

        size = _proposed_entry_size(
            candidate=candidate,
            event=event,
            bucket=bucket,
            buy_no_size_cap=buy_no_size_cap,
            risk=risk,
        )
        reserved_notional = size * expected_price
        if size < bucket.min_order_size or reserved_notional <= 0:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="below_min_order_size",
                details="configured share size produces an order smaller than venue minimum size",
                decided_at=now,
            )

        return RiskDecision(
            candidate_id=candidate.candidate_id,
            token_id=candidate.token_id,
            approved=True,
            reason="risk_approved",
            proposed_price=expected_price,
            proposed_size=size,
            reserved_notional_usd=reserved_notional,
            decided_at=now,
        )

    @staticmethod
    def _reserve_exposure(
        exposure: TemperatureExposureSnapshot,
        envelope: CandidateEnvelope,
        decision: RiskDecision,
    ) -> None:
        reserved_notional = decision.reserved_notional_usd or Decimal("0")
        event_id = envelope.event.market_event_id
        city_day_key = exposure.city_day_key(envelope.event.city_key, envelope.event.target_date)
        token_id = envelope.candidate.token_id
        entry_source = entry_source_from_candidate(envelope.candidate)
        was_already_active = token_id in exposure.open_position_token_ids or token_id in exposure.open_order_token_ids

        exposure.bucket_notionals[token_id] = exposure.bucket_notional(token_id) + reserved_notional
        exposure.event_notionals[event_id] = exposure.event_notional(event_id) + reserved_notional
        exposure.city_day_notionals[city_day_key] = (
            exposure.city_day_notionals.get(city_day_key, Decimal("0")) + reserved_notional
        )
        exposure.global_notional_usd += reserved_notional
        exposure.open_order_reserved_collateral_usd += reserved_notional
        exposure.open_order_token_ids.add(token_id)
        exposure.open_order_sizes_by_token[token_id] = (
            exposure.open_order_size(token_id) + (decision.proposed_size or Decimal("0"))
        )
        reserved_size = decision.proposed_size or Decimal("0")
        effective_entry_source = entry_source or TemperatureEntrySource.ORDINARY
        if effective_entry_source is TemperatureEntrySource.ORDINARY:
            exposure.ordinary_open_entry_order_sizes_by_token[token_id] = (
                exposure.ordinary_open_entry_order_size(token_id) + reserved_size
            )
        elif effective_entry_source is TemperatureEntrySource.BREAKOUT:
            exposure.breakout_open_entry_order_sizes_by_token[token_id] = (
                exposure.breakout_open_entry_order_size(token_id) + reserved_size
            )
        elif effective_entry_source is TemperatureEntrySource.PULLBACK:
            exposure.pullback_open_entry_order_sizes_by_token[token_id] = (
                exposure.pullback_open_entry_order_size(token_id) + reserved_size
            )
        if not was_already_active:
            exposure.active_bucket_count_by_event[event_id] = exposure.event_bucket_count(event_id) + 1
