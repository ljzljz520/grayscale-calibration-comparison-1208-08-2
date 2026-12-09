"""Measurement units and conversions into the canonical unit (optical density)."""

from __future__ import annotations

import math
from dataclasses import dataclass

DENSITY = "density"          # canonical: optical density D = -log10(R), linear in tone steps
REFLECT_PCT = "reflect_pct"  # reflectance percentage, non-linear in D
RAW_DN = "raw_dn"            # sensor code value, device dependent, needs calibration

ALL_UNITS = (DENSITY, REFLECT_PCT, RAW_DN)


class UnitError(ValueError):
    pass


def density_to_reflect_pct(density: float) -> float:
    return 100.0 * (10.0 ** (-density))


def reflect_pct_to_density(value_pct: float) -> float:
    if value_pct <= 0.0:
        raise UnitError("reflectance must be strictly positive to convert to density")
    return -math.log10(value_pct / 100.0)


@dataclass(frozen=True)
class Calibration:
    """Per-swatch affine calibration of a raw code value onto optical density.

    raw_dn -> D follows D = gain * raw_dn + offset for one calibration batch.
    Every swatch carries its own parameters, so switching a calibration batch
    applies an independent (gain, offset) transform to each swatch rather than
    one global multiplier.
    """

    cal_id: str
    gain: float
    offset: float
    saturated_dn: float  # readings at or above this value are saturated

    def raw_to_density(self, raw_dn: float) -> float:
        return self.gain * raw_dn + self.offset

    def density_to_raw(self, density: float) -> float:
        return (density - self.offset) / self.gain


def to_density(value: float, unit: str, cal: Calibration | None = None) -> float:
    """Convert any supported reading into canonical optical density."""
    if unit == DENSITY:
        return value
    if unit == REFLECT_PCT:
        return reflect_pct_to_density(value)
    if unit == RAW_DN:
        if cal is None:
            raise UnitError("raw_dn readings require a calibration")
        return cal.raw_to_density(value)
    raise UnitError(f"unknown unit {unit!r}")


def from_density(density: float, unit: str, cal: Calibration | None = None) -> float:
    """Render a canonical density in the requested display unit."""
    if unit == DENSITY:
        return density
    if unit == REFLECT_PCT:
        return density_to_reflect_pct(density)
    if unit == RAW_DN:
        if cal is None:
            raise UnitError("raw_dn readings require a calibration")
        return cal.density_to_raw(density)
    raise UnitError(f"unknown unit {unit!r}")
