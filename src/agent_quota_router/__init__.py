"""Quota-aware routing and a hard spend guard for multi-agent setups."""

from .router import NoEligiblePoolError, PoolRouter, RoutingDecision
from .spend_guard import CapExceededError, Reservation, SpendGuard, UnknownModelError

__all__ = [
    "CapExceededError",
    "NoEligiblePoolError",
    "PoolRouter",
    "Reservation",
    "RoutingDecision",
    "SpendGuard",
    "UnknownModelError",
]
__version__ = "0.1.0"
