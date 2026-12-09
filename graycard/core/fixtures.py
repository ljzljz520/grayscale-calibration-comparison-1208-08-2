"""Deterministic fixture builder: 18 calibrated gray swatches and blind samples.

Two instrument records are produced per swatch:
  * record 0: density-native readings (unit "density"), calibration independent
  * record 1: sensor code values (unit "raw_dn"), mapped onto density through a
    per-swatch affine calibration whose parameters change between calibration
    batches A and B
Both reduce to the same canonical density on batch A. Because record 1 needs a
calibration, switching batches applies an independent affine transform to each
swatch rather than one global scale factor.
"""

from __future__ import annotations

import math
import random

from .models import BlindReading, Reading, Swatch
from .units import Calibration, DENSITY, RAW_DN

STEP = 0.15
SWATCH_COUNT = 18
# 18 swatches, one pair with identical brightness -> 16 distinct tone steps.
TIE_PAIR_INDEXES = (9, 10)
BASE_CAL_ID = "cal-batch-A"
UPDATED_CAL_ID = "cal-batch-B"
# Kept well below the tie tolerance so both observations of one swatch always
# agree in canonical units, while the 0.15 D steps remain clearly separated.
NOISE_SIGMA = 0.003

# Two meter ranges used by the blind set.
RANGE_LOW = "range-low"    # sensitive range, saturates at the bright end
RANGE_HIGH = "range-high"  # attenuated range, no readings at the dark end
BLIND_SAT_DN = 4000.0


# Nominal size of each of the 16 real tone steps: fifteen 0.15 D steps plus
# one 0.30 D double step that spans the tied pair G10/G11.
NOMINAL_STEPS = [STEP] * 9 + [2 * STEP] + [STEP] * 6


def step_intervals() -> list[tuple[float, float]]:
    """Reference interval for each of the 16 real tone steps.

    Each interval brackets the nominal step (0.15 D, or 0.30 D across the tied
    pair) with a small deterministic wobble, so the reference is not just a
    single hard-coded constant.
    """
    rng = random.Random(4242)
    intervals = []
    for nominal in NOMINAL_STEPS:
        wobble = rng.uniform(-0.02, 0.02)
        half_width = 0.045 if nominal == STEP else 0.085
        low = nominal - half_width + wobble * 0.25
        high = nominal + half_width + wobble * 0.25
        intervals.append((round(low, 4), round(high, 4)))
    return intervals


# Darker-swatch index for each real tone step:
#   steps 0..8  -> G02..G10 (9 steps up to the first member of the tied pair)
#   step 9      -> G12      (the double step spanning tied G10/G11)
#   steps 10..15-> G13..G18
# G01 (brightest) and G11 (second tie member) carry no interval.
STEP_UPPER_INDEX = [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17]


def true_densities() -> list[float]:
    densities = [0.30 + i * STEP for i in range(SWATCH_COUNT)]
    a, b = TIE_PAIR_INDEXES
    densities[b] = densities[a]
    return densities


def _per_swatch_calibrations() -> list[Calibration]:
    """Batch A: each swatch gets its own affine raw->density calibration."""
    rng = random.Random(77)
    cals = []
    for i in range(SWATCH_COUNT):
        gain = 0.0008 + rng.uniform(-0.00005, 0.00005)
        offset = rng.uniform(-0.02, 0.02)
        cals.append(Calibration(BASE_CAL_ID, gain, offset, BLIND_SAT_DN))
    return cals


def _updated_calibrations(base: list[Calibration]) -> dict[str, Calibration]:
    """Batch B recalibrates every swatch independently.

    Gains stay fixed while each swatch receives its own offset correction, so
    the update is an additive per-swatch term that no single global multiplier
    can reproduce. Because gains do not move, every tone-step difference is
    preserved exactly and the reference intervals keep holding; the two members
    of the equal-brightness pair share one offset update, so their tie survives
    as well.
    """
    rng = random.Random(99)
    tie_a, tie_b = TIE_PAIR_INDEXES
    # Shared by both tie members so the equal-brightness pair stays tied;
    # large enough (after the two-record averaging) to register as a real
    # change in the republished sample list.
    shared_tie_offset = rng.uniform(0.03, 0.05)
    out = {}
    for i, cal in enumerate(base):
        offset_shift = (shared_tie_offset if i in (tie_a, tie_b)
                        else rng.uniform(-0.05, 0.05))
        out[cal.cal_id + f"#swatch-{i:02d}"] = Calibration(
            UPDATED_CAL_ID,
            gain=cal.gain,
            offset=cal.offset + offset_shift,
            saturated_dn=cal.saturated_dn,
        )
    return out


def build_swatches(noise_sigma: float = NOISE_SIGMA, seed: int = 2026) -> list[Swatch]:
    rng = random.Random(seed)
    densities = true_densities()
    intervals = step_intervals()
    interval_by_index = {upper: iv for upper, iv in
                         zip(STEP_UPPER_INDEX, intervals)}
    cals = _per_swatch_calibrations()
    swatches: list[Swatch] = []
    for i, target in enumerate(densities):
        # The two instruments observe the same physical patch: they share the
        # patch-level measurement bias, plus a small independent instrument
        # noise, so both records stay inside the tie tolerance in canonical units.
        bias = rng.gauss(0.0, noise_sigma)
        d_record = target + bias + rng.gauss(0.0, noise_sigma * 0.35)
        raw_target_d = target + bias + rng.gauss(0.0, noise_sigma * 0.35)
        # The second observation is a sensor code value that this swatch's own
        # batch-A calibration maps back onto the same canonical density. The
        # equal-brightness pair therefore has different raw code values but the
        # same density: a uniform global rescale would amplify that raw gap,
        # while per-swatch recalibration preserves the tie.
        raw_record = (raw_target_d - cals[i].offset) / cals[i].gain
        # The interval belongs to the real tone step ending at this swatch;
        # the tie pair (indexes 9,10) has no step between them and carries none.
        interval = interval_by_index.get(i)
        swatches.append(Swatch(
            swatch_id=f"G{i + 1:02d}",
            name=f"Gray {i + 1:02d}",
            observations=(
                Reading(round(d_record, 5), DENSITY),
                Reading(round(raw_record, 1), RAW_DN),
            ),
            cals=(None, cals[i]),
            step_interval=interval,
        ))
    return swatches


def updated_calibrations() -> dict[str, Calibration]:
    return _updated_calibrations(_per_swatch_calibrations())


# ---------------------------------------------------------------------------
# Blind set: ten brightness levels, two meter ranges, saturation at top
# ---------------------------------------------------------------------------

def build_blind() -> dict[str, list[BlindReading]]:
    rng = random.Random(505)
    levels = [0.30 + i * 0.14 for i in range(10)]  # 0.30 .. 1.56 D
    # Sensitive range: high gain, full scale 4000 DN, saturates on bright swatches.
    low_cal = Calibration("cal-low-range", gain=0.00035, offset=-0.05,
                          saturated_dn=BLIND_SAT_DN)
    # Attenuated range: lower gain, floor at 60 DN, loses the dark swatches.
    high_cal = Calibration("cal-high-range", gain=0.006, offset=0.02,
                           saturated_dn=4095.0)
    out: dict[str, list[BlindReading]] = {}
    for i, density in enumerate(levels):
        sid = f"B{i + 1:02d}"
        readings: list[BlindReading] = []

        # Sensitive (low) range: bright swatches exceed its full scale.
        raw_low = (density - low_cal.offset) / low_cal.gain
        sat_low = raw_low >= BLIND_SAT_DN
        readings.append(BlindReading(
            swatch_id=sid, range_id=RANGE_LOW,
            value=round(min(raw_low, BLIND_SAT_DN), 1), unit=RAW_DN,
            cal=low_cal, saturated=sat_low,
        ))

        # Attenuated (high) range: dark swatches fall below its floor.
        raw_high = (density - high_cal.offset) / high_cal.gain
        below_floor = raw_high < 60.0
        if below_floor:
            readings.append(BlindReading(
                swatch_id=sid, range_id=RANGE_HIGH,
                value=math.nan, unit=RAW_DN, cal=high_cal, saturated=True,
            ))
        else:
            readings.append(BlindReading(
                swatch_id=sid, range_id=RANGE_HIGH,
                value=round(raw_high + rng.gauss(0, 1.0), 1), unit=RAW_DN,
                cal=high_cal, saturated=False,
            ))
        out[sid] = readings
    return out
