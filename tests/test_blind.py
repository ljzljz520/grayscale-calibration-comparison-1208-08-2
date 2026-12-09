import math

import pytest

from graycard.core.fixtures import RANGE_HIGH, RANGE_LOW, build_blind
from graycard.core.models import TIE_TOLERANCE_D, compare_blind_pair


@pytest.fixture(scope="module")
def blind():
    return build_blind()


def _reading(blind, sid, range_id):
    return next(r for r in blind[sid] if r.range_id == range_id)


def test_sensitive_range_saturates_at_bright_end(blind):
    # brightest swatches must saturate on the sensitive range
    saturated = [sid for sid in sorted(blind)
                 if _reading(blind, sid, RANGE_LOW).saturated]
    dark_ok = [sid for sid in sorted(blind)
               if not _reading(blind, sid, RANGE_LOW).saturated]
    assert saturated, "expected bright-end saturation on the sensitive range"
    assert dark_ok, "sensitive range must still read the dark swatches"
    # saturation threshold is monotone: if Bk saturates, every brighter one does
    flags = [_reading(blind, sid, RANGE_LOW).saturated
             for sid in sorted(blind)]
    assert flags == sorted(flags)


def test_attenuated_range_misses_dark_end(blind):
    missing = [sid for sid in sorted(blind)
               if _reading(blind, sid, RANGE_HIGH).saturated]
    readable = [sid for sid in sorted(blind)
                if not _reading(blind, sid, RANGE_HIGH).saturated]
    assert missing and readable
    # the dark end drops out first
    assert missing == sorted(blind)[:len(missing)]


def test_low_light_covered_by_sensitive_range(blind):
    # requirement: at the dark end the sensitive range still has a reading;
    # the attenuated range has already dropped out
    darkest = sorted(blind)[0]
    low = _reading(blind, darkest, RANGE_LOW)
    high = _reading(blind, darkest, RANGE_HIGH)
    assert low.saturated is False
    assert high.saturated is True


def test_mid_light_readable_on_both_ranges(blind):
    # somewhere in the middle both ranges produce valid readings
    mid = [sid for sid in sorted(blind)
           if not _reading(blind, sid, RANGE_LOW).saturated
           and not _reading(blind, sid, RANGE_HIGH).saturated]
    assert mid, "expected an overlap region readable on both ranges"


def test_saturated_pair_is_indeterminate(blind):
    bright_ids = [sid for sid in sorted(blind)
                  if _reading(blind, sid, RANGE_LOW).saturated]
    a, b = bright_ids[0], bright_ids[1]
    verdicts = compare_blind_pair(blind[a], blind[b])
    low_verdict = next(v for v in verdicts if v.range_id == RANGE_LOW)
    assert low_verdict.comparable is False
    assert low_verdict.relation == "indeterminate"
    assert math.isnan(low_verdict.delta_d)


def test_one_sided_saturation_is_indeterminate(blind):
    saturated = next(sid for sid in sorted(blind)
                     if _reading(blind, sid, RANGE_LOW).saturated)
    readable = next(sid for sid in sorted(blind)
                    if not _reading(blind, sid, RANGE_LOW).saturated)
    verdicts = compare_blind_pair(blind[saturated], blind[readable])
    low_verdict = next(v for v in verdicts if v.range_id == RANGE_LOW)
    assert low_verdict.comparable is False
    assert "saturated" in low_verdict.reason


def test_comparable_pair_gives_order(blind):
    # B01 has the lowest density -> brightest; B08 the darkest readable one
    a, b = "B01", "B08"
    verdicts = compare_blind_pair(blind[a], blind[b])
    low_verdict = next(v for v in verdicts if v.range_id == RANGE_LOW)
    assert low_verdict.comparable is True
    assert low_verdict.relation == "left_brighter"
    assert low_verdict.delta_d > 0


def test_darker_swallow_order_other_direction(blind):
    a, b = "B08", "B01"  # dark first, bright second
    verdicts = compare_blind_pair(blind[a], blind[b])
    low_verdict = next(v for v in verdicts if v.range_id == RANGE_LOW)
    assert low_verdict.comparable is True
    assert low_verdict.relation == "right_brighter"
    assert low_verdict.delta_d < 0


def test_verdict_matrix_covers_shared_ranges_only(blind):
    ids = sorted(blind)
    verdicts = compare_blind_pair(blind[ids[0]], blind[ids[1]])
    assert {v.range_id for v in verdicts} == {RANGE_LOW, RANGE_HIGH}


def test_tie_detection_inside_blind_pair(blind):
    # two neighboring dark swatches whose density gap exceeds tolerance should
    # be ordered; construct an exact tie via duplicated readings
    ids = [sid for sid in sorted(blind)
           if not _reading(blind, sid, RANGE_LOW).saturated]
    a = blind[ids[0]]
    clone = [type(r)(**{**r.__dict__, "swatch_id": "X99"}) for r in a]
    verdicts = compare_blind_pair(a, clone)
    for v in verdicts:
        if v.comparable:
            assert v.relation == "tied"
            assert abs(v.delta_d) <= TIE_TOLERANCE_D
