"""Modular debrid account unlockers.

Original file-host URLs always stay in the task store, UI, and Copy URL;
unlocked ephemeral direct URLs are kept strictly in runtime memory and masked
to origin-only in logs.
"""
from .base import DebridError, DebridResult, DebridUnlocker, mask_direct_url, validate_auth_url
from .providers import (
    ALL_DEBRID_PROVIDERS,
    AllDebridUnlocker,
    MegaDebridUnlocker,
    PremiumizeUnlocker,
    RealDebridUnlocker,
    TorBoxUnlocker,
    create_unlocker,
)

__all__ = [
    "ALL_DEBRID_PROVIDERS",
    "AllDebridUnlocker",
    "DebridError",
    "DebridResult",
    "DebridUnlocker",
    "MegaDebridUnlocker",
    "PremiumizeUnlocker",
    "RealDebridUnlocker",
    "TorBoxUnlocker",
    "create_unlocker",
    "mask_direct_url",
    "validate_auth_url",
]
