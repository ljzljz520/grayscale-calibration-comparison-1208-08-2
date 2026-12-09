import pytest

from graycard.core.fixtures import (SWATCH_COUNT, TIE_PAIR_INDEXES,
                                    build_swatches, step_intervals, true_densities)
from graycard.core.models import TIE_TOLERANCE_D, rank_swatches
from graycard.core.units import DENSITY, RAW_DN


@pytest.fixture(scope="module")
def swatches():
    return build_swatches()


@pytest.fixture(scope="module")
def ranked(swatches):
    return rank_swatches(swatches)


def test_fixture_shape(swatches):
    assert len(swatches) == SWATCH_COUNT
    for s in swatches:
        assert len(s.observations) == 2
        assert s.observations[0].unit == DENSITY
        assert s.observations[1].unit == RAW_DN
        assert s.cals[0] is None and s.cals[1] is not None
        # G01 is the brightest (no step above it); G11 is the second tie
        # member (its only upper boundary is the tie step, which has no interval)
        assert (s.step_interval is None) == (s.swatch_id in ("G01", "G11"))


def test_eighteen_distinct_ids_and_sixteen_intervals():
    sw = build_swatches()
    ids = {s.swatch_id for s in sw}
    assert len(ids) == SWATCH_COUNT
    # 16 real tone steps -> 16 reference intervals across the set
    intervals = [s.step_interval for s in sw if s.step_interval is not None]
    assert len(intervals) == SWATCH_COUNT - 2


def test_both_observations_reduce_to_same_canonical(swatches):
    for s in swatches:
        d0, d1 = s.canonical()
        assert d0 == pytest.approx(d1, abs=0.012)
        # the raw-dn reading re-expressed through its own batch-A calibration
        # must reproduce the stored code value exactly
        cal = s.cals[1]
        assert cal.density_to_raw(d1) == pytest.approx(s.observations[1].value)


def test_reference_intervals_bracket_nominal_step():
    from graycard.core.fixtures import NOMINAL_STEPS
    for (low, high), nominal in zip(step_intervals(), NOMINAL_STEPS):
        assert low <= nominal <= high
        assert high - low <= 0.18


def test_order_is_bright_to_dark(ranked):
    # non-decreasing overall, and equal-density tie members keep input order
    densities = [ranked.densities[sid] for sid in ranked.order]
    assert densities == sorted(densities)
    g10, g11 = ranked.order.index("G10"), ranked.order.index("G11")
    assert g11 == g10 + 1
    assert ranked.ranks["G10"] == ranked.ranks["G11"]


def test_known_equal_pair_is_tied(ranked):
    tie_groups = ranked.tie_groups
    assert ("G10", "G11") in {tuple(g) for g in tie_groups}
    assert ranked.ranks["G10"] == ranked.ranks["G11"]
    # and it must not be reported as a significant step
    tie_step = next(st for st in ranked.steps
                    if {st.lower_swatch_id, st.upper_swatch_id} == {"G10", "G11"})
    assert tie_step.tied is True
    assert abs(tie_step.step_d) <= TIE_TOLERANCE_D


def test_no_spurious_ties(ranked):
    # only the single known pair is tied
    assert ranked.tie_groups == [("G10", "G11")]


def test_every_adjacent_step_inside_reference_interval(ranked):
    real_steps = [st for st in ranked.steps if not st.tied]
    assert len(real_steps) == SWATCH_COUNT - 2
    for st in real_steps:
        assert st.inside_interval is True
        low, high = st.interval
        assert low <= st.step_d <= high


def test_rank_count(ranked):
    # 18 swatches with one tie -> 17 distinct ranks, ranks numbered 0..16
    assert max(ranked.ranks.values()) == SWATCH_COUNT - 2
    assert len(set(ranked.ranks.values())) == SWATCH_COUNT - 1


def test_each_individual_observation_also_passes_intervals(swatches):
    """Requirement: BOTH records, converted back to canonical units, must keep
    every adjacent step inside its reference interval."""
    ranked = rank_swatches(swatches)
    by_id = {s.swatch_id: s for s in swatches}
    for obs_idx in (0, 1):
        for st in ranked.steps:
            if st.tied or st.interval is None:
                continue
            da = by_id[st.lower_swatch_id].canonical()[obs_idx]
            db = by_id[st.upper_swatch_id].canonical()[obs_idx]
            step = db - da
            low, high = st.interval
            assert low <= step <= high, (
                f"obs{obs_idx} step {st.lower_swatch_id}->{st.upper_swatch_id} "
                f"= {step:.4f} outside {st.interval}")


def test_true_densities_have_exact_tie():
    d = true_densities()
    i, j = TIE_PAIR_INDEXES
    assert d[i] == d[j]
