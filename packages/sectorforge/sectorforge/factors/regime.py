"""
sectorforge/factors/regime.py

F&G regime classification for SectorForge.

Gates:
  Extreme Greed (F&G > 80): suppress rotation — market likely overbought
  Greed (60-80): allow rotation but reduce position sizes
  Neutral (40-60): standard rotation
  Fear (20-40): boost contrarian rotation into accumulating sectors
  Extreme Fear (< 20): reduce but don't eliminate (sectors can still recover)
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RegimeMode(str, Enum):
    EXTREME_GREED = "EXTREME_GREED"
    GREED         = "GREED"
    NEUTRAL       = "NEUTRAL"
    FEAR          = "FEAR"
    EXTREME_FEAR  = "EXTREME_FEAR"


@dataclass
class RegimeContext:
    fg_value:         int
    mode:             RegimeMode
    label:            str
    size_multiplier:  float   # scales allocation_pct
    rotation_allowed: bool    # False only in extreme conditions


def classify_regime(fg_value: int) -> RegimeContext:
    """
    Classify the market regime from Fear & Greed index.

    Returns a RegimeContext with mode, label, and sizing guidance.
    """
    if fg_value > 80:
        return RegimeContext(
            fg_value=fg_value,
            mode=RegimeMode.EXTREME_GREED,
            label="Extreme Greed",
            size_multiplier=0.4,
            rotation_allowed=True,  # still rotate but with reduced size
        )
    elif fg_value > 60:
        return RegimeContext(
            fg_value=fg_value,
            mode=RegimeMode.GREED,
            label="Greed",
            size_multiplier=0.75,
            rotation_allowed=True,
        )
    elif fg_value >= 40:
        return RegimeContext(
            fg_value=fg_value,
            mode=RegimeMode.NEUTRAL,
            label="Neutral",
            size_multiplier=1.0,
            rotation_allowed=True,
        )
    elif fg_value >= 20:
        return RegimeContext(
            fg_value=fg_value,
            mode=RegimeMode.FEAR,
            label="Fear",
            size_multiplier=1.1,   # slight boost for contrarian rotation
            rotation_allowed=True,
        )
    else:
        return RegimeContext(
            fg_value=fg_value,
            mode=RegimeMode.EXTREME_FEAR,
            label="Extreme Fear",
            size_multiplier=0.6,
            rotation_allowed=False,  # hard stop: F&G < 20 is too extreme for rotation
        )


def regime_to_dict(rc: RegimeContext) -> dict:
    return {
        "fear_greed_value": rc.fg_value,
        "fear_greed_label": rc.label,
        "regime_mode":      rc.mode.value,
        "size_multiplier":  rc.size_multiplier,
        "rotation_allowed": rc.rotation_allowed,
    }
