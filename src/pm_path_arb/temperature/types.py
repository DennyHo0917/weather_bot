from __future__ import annotations

from enum import Enum


class TemperatureRuntimeMode(str, Enum):
    BACKTEST = "backtest"
    REPLAY = "replay"
    PAPER = "paper"
    LIVE = "live"


class TemperatureAlphaStatus(str, Enum):
    DISABLED = "disabled"
    BASELINE_ONLY = "baseline_only"
    ALPHA_ACTIVE = "alpha_active"
    ALPHA_DEGRADED = "alpha_degraded"


class TemperatureMetric(str, Enum):
    DAILY_HIGH = "daily_high"
    DAILY_LOW = "daily_low"


class TemperatureRunState(str, Enum):
    BOOTSTRAPPING = "bootstrapping"
    READY = "ready"
    DEGRADED = "degraded"
    PAUSED = "paused"
    STOPPED = "stopped"


class TemperatureMarketState(str, Enum):
    DISCOVERED = "discovered"
    NORMALIZED = "normalized"
    ELIGIBLE = "eligible"
    TRADABLE = "tradable"
    LOCKED = "locked"
    RESOLVED = "resolved"
    ARCHIVED = "archived"
    REJECTED = "rejected"


class ForecastLifecycleState(str, Enum):
    MISSING = "missing"
    FETCHED = "fetched"
    NORMALIZED = "normalized"
    ENSEMBLED = "ensembled"
    STALE = "stale"
    INVALID = "invalid"
    ARCHIVED = "archived"


class TemperatureBucketShape(str, Enum):
    EXACT = "exact"
    BOUNDED = "bounded"
    OPEN_LOW = "open_low"
    OPEN_HIGH = "open_high"


class ProviderKind(str, Enum):
    PRIMARY = "primary"
    REFERENCE_SURFACE = "reference_surface"
    HISTORICAL_CALIBRATION = "historical_calibration"


class ProviderStatus(str, Enum):
    SUCCESS = "success"
    STALE = "stale"
    FAILED = "failed"
    DISABLED = "disabled"


class CandidateState(str, Enum):
    IDENTIFIED = "identified"
    PRICED = "priced"
    RISK_REJECTED = "risk_rejected"
    RISK_APPROVED = "risk_approved"
    EXECUTION_PLANNED = "execution_planned"
    EXPIRED = "expired"


class CandidateRiskStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class TemperatureOrderState(str, Enum):
    PLANNED = "planned"
    SUBMITTING = "submitting"
    RESTING = "resting"
    PARTIAL_FILL = "partial_fill"
    FILLED = "filled"
    CANCEL_PENDING = "cancel_pending"
    CANCELED = "canceled"
    EXPIRED = "expired"
    REJECTED = "rejected"
    ERROR_PENDING_RECONCILE = "error_pending_reconcile"


class TemperatureEntrySource(str, Enum):
    ORDINARY = "ordinary"
    BREAKOUT = "breakout"
    PULLBACK = "pullback"
    PRE_BREAKOUT = "pre_breakout"


class PreBreakoutPaperState(str, Enum):
    OPENED = "opened"
    SETTLED = "settled"


class YesBandPaperState(str, Enum):
    OPENED = "opened"
    SETTLED = "settled"


class PositionState(str, Enum):
    NONE = "none"
    OPENING = "opening"
    OPEN = "open"
    REDUCING = "reducing"
    CLOSED = "closed"
    SETTLED = "settled"
    ORPHANED_NEEDS_RECONCILE = "orphaned_needs_reconcile"


class ResolutionState(str, Enum):
    AWAITING_OFFICIAL_RESULT = "awaiting_official_result"
    RESOLVED_YES = "resolved_yes"
    RESOLVED_NO = "resolved_no"
    REDEEM_PENDING = "redeem_pending"
    REDEEMED = "redeemed"
    ARCHIVED = "archived"


class ExecutionIntentAction(str, Enum):
    CREATE = "create"
    CANCEL = "cancel"
    REPLACE = "replace"
    EXIT = "exit"
    HOLD = "hold"
