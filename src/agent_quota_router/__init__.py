"""Quota-aware routing and a hard spend guard for multi-agent setups."""

from .review_guard import CrossModelReviewGuard
from .router import NoEligiblePoolError, PoolRouter, RoutingDecision
from .spend_guard import CapExceededError, Reservation, SpendGuard, SpendSummary, UnknownModelError

__all__ = [
    "CapExceededError",
    "CrossModelReviewGuard",
    "SpendSummary",
    "NoEligiblePoolError",
    "PoolRouter",
    "Reservation",
    "RoutingDecision",
    "SpendGuard",
    "UnknownModelError",
]
__version__ = "0.1.0"
