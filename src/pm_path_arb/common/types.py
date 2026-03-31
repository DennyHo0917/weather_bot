from __future__ import annotations

from enum import Enum, IntEnum
from typing import NewType

EventId = NewType("EventId", str)
MarketId = NewType("MarketId", str)


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class SystemRunState(str, Enum):
    STARTING = "STARTING"
    WARMING_UP = "WARMING_UP"
    READY = "READY"
    DEGRADED = "DEGRADED"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class SettlementActionType(str, Enum):
    REDEEM = "REDEEM"
    MERGE = "MERGE"


class RedemptionTaskStatus(str, Enum):
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    CONFIRMED = "CONFIRMED"
    SUCCEEDED = "SUCCEEDED"
    RETRYABLE = "RETRYABLE"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class SignatureType(IntEnum):
    EOA = 0
    PROXY_WALLET = 2
