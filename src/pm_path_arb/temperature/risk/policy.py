from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
from zoneinfo import ZoneInfo

from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperatureRiskConfig,
)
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
    ProviderStatus,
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
_NEXT_DAY_BAND_NO_REASON = "next_day_prediction_outside_range_no"
_SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON = "official_new_high_invalidated_lower_exact_bucket"
_PULLBACK_BREAKOUT_NO_REASON = "official_first_pullback_invalidated_higher_bucket"
_SAME_DAY_BREAKOUT_NO_REASONS = {
    _SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON,
    _PULLBACK_BREAKOUT_NO_REASON,
}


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
    return candidate.side == "buy_no" and candidate.decision_reason in {
        _SAME_DAY_BAND_NO_REASON,
        _NEXT_DAY_BAND_NO_REASON,
    }


def _is_same_day_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason in _SAME_DAY_BREAKOUT_NO_REASONS


def _is_new_high_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason == _SAME_DAY_NEW_HIGH_BREAKOUT_NO_REASON


def _is_pullback_breakout_no_candidate(candidate: TradeCandidate) -> bool:
    return candidate.side == "buy_no" and candidate.decision_reason == _PULLBACK_BREAKOUT_NO_REASON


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
    if _is_pullback_breakout_no_candidate(candidate):
        return risk.pullback_order_shares
    if _is_new_high_breakout_no_candidate(candidate):
        return risk.breakout_order_shares
    if risk.order_shares is None:
        return None
    if _is_ordinary_band_no_candidate(candidate):
        return risk.order_shares
    if not _is_same_day_breakout_no_candidate(candidate):
        return risk.order_shares
    return risk.order_shares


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
        token_active_size = exposure.active_size(candidate.token_id)
        buy_no_size_cap = _buy_no_size_limit(
            candidate=candidate,
            bucket=bucket,
            forecast_snapshot=forecast_snapshot,
            risk=risk,
        )
        if _is_pullback_breakout_no_candidate(candidate) and buy_no_size_cap is None:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="pullback_order_shares_not_configured",
                details="pullback breakout candidates require pullback_order_shares",
                decided_at=now,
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
            candidate.token_id in exposure.open_position_token_ids
            or candidate.token_id in exposure.open_order_token_ids
        ) and (candidate.side != "buy_no" or buy_no_size_cap is None):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="duplicate_inventory",
                details="token already has open inventory or resting order",
                decided_at=now,
            )
        if (
            buy_no_size_cap is not None
            and not _is_same_day_breakout_no_candidate(candidate)
            and token_active_size >= buy_no_size_cap
        ):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="buy_no_size_limit_reached",
                details=(
                    f"buy_no active size {token_active_size} already reached configured limit "
                    f"{buy_no_size_cap}"
                ),
                decided_at=now,
            )
        if (
            exposure.event_bucket_count(event.market_event_id) >= risk.max_buckets_per_event
            and not _is_ordinary_band_no_candidate(candidate)
        ):
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="max_buckets_per_event",
                details="event already has the maximum allowed active buckets",
                decided_at=now,
            )
        if exposure.event_churn(event.market_event_id) >= execution.max_unfilled_churn_per_event:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="event_churn_limit",
                details=(
                    "event churn exceeds the configured threshold "
                    f"({execution.max_unfilled_churn_per_event})"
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

        bucket_remaining = risk.max_bucket_notional_usd - exposure.bucket_notional(candidate.token_id)
        event_remaining = risk.max_event_notional_usd - exposure.event_notional(event.market_event_id)
        city_remaining = risk.max_city_day_notional_usd - exposure.city_day_notional(
            event.city_key,
            event.target_date,
        )
        global_remaining = risk.max_global_notional_usd - exposure.global_notional_usd
        allowed_notional = min(
            risk.max_order_notional_usd,
            bucket_remaining,
            event_remaining,
            city_remaining,
            global_remaining,
        )
        if allowed_notional <= 0:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="cap_exhausted",
                details="no remaining notional capacity for candidate",
                decided_at=now,
            )

        if _is_same_day_breakout_no_candidate(candidate) and buy_no_size_cap is not None:
            size = buy_no_size_cap.quantize(Decimal("1.000000"))
        elif risk.order_shares is not None:
            requested_size = risk.order_shares
            if buy_no_size_cap is not None:
                requested_size = min(
                    requested_size,
                    max(buy_no_size_cap - token_active_size, Decimal("0")),
                )
            size = requested_size.quantize(Decimal("1.000000"))
        else:
            size = (allowed_notional / expected_price).quantize(
                Decimal("1.000000"),
                rounding=ROUND_FLOOR,
            )
        reserved_notional = size * expected_price
        if reserved_notional > allowed_notional:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="order_shares_exceeds_capacity",
                details="configured order_shares exceeds remaining notional capacity",
                decided_at=now,
            )
        if size < bucket.min_order_size or reserved_notional <= 0:
            return RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=candidate.token_id,
                approved=False,
                reason="below_min_order_size",
                details="remaining capacity produces an order smaller than venue minimum size",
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
        if not was_already_active:
            exposure.active_bucket_count_by_event[event_id] = exposure.event_bucket_count(event_id) + 1
