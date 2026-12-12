"""Pure retry-delay policy. Never shorten an explicit provider lower bound."""
import math


def redditPmRetryDelay(value, safetyBuffer=0):
    try:
        if isinstance(value, bool):
            return 60
        delay = float(value)
        if not math.isfinite(delay) or delay < 0:
            return 60
        return math.ceil(delay) + safetyBuffer
    except (TypeError, ValueError, OverflowError):
        return 60
