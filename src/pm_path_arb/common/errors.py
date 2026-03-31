class AppError(Exception):
    """Base application error."""


class ConfigurationError(AppError):
    """Raised when static config or env config is invalid."""


class ExternalApiUnavailableError(AppError):
    """Raised when an external API is unavailable."""


class MarketStateNotFoundError(AppError):
    """Raised when market state is missing."""


class StaleMarketDataError(AppError):
    """Raised when market data is stale."""


class OrderSubmissionError(AppError):
    """Raised when order submission fails."""


class OrderRejectedError(AppError):
    """Raised when an order is rejected."""


class IllegalStateTransitionError(AppError):
    """Raised when a state machine transition is invalid."""


class CycleStopRequestedError(AppError):
    """Raised when a long-running cycle is asked to stop cooperatively."""


class ForecastQuorumError(AppError):
    """Raised when there are not enough fresh primary forecasts to price an event."""
