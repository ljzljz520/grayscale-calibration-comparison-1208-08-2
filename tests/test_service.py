import math

import pytest

from graycard.core.models import TIE_TOLERANCE_D, rank_swatches
from graycard.core.service import GrayCardService, ReferenceError
from graycard.core.units import ALL_UNITS, from_density


@pytest.fixture()
def svc():
    return GrayCardService()


def test_reference_checks_pass_on_baseline(svc):
    svc.assert_reference_intervals()
    svc.assert_tie_intact()


def test_unit_switching_never_moves_order(svc):
    baseline = svc.ranked().order
    for unit in ALL_UNITS:
        values = svc.display_values(unit)
        # every rendered value is exactly the canonical density re-expressed;
        # the density-native record has no calibration, hence no raw-dn form
        for sw in svc.swatches:
            for idx, d in enumerate(sw.canonical()):
                cal = sw.cals[idx]
                if unit == "raw_dn" and cal is None:
                    assert math.isnan(values[sw.swatch_id][idx])
                else:
                    assert values[sw.swatch_id][idx] == pytest.approx(
                        from_density(d, unit, cal))
        assert svc.ranked().order == baseline
    # repeated back-and-forth switching leaves the order byte-identical
    sequence = ["density", "reflect_pct", "raw_dn", "reflect_pct", "density"] * 5
    orders = {tuple(svc.ranked().order) for _ in sequence}
    assert orders == {tuple(baseline)}


def test_reflectance_display_preserves_ranks_explicitly(svc):
    ranked_d = svc.ranked()
    # ranking derived purely from reflectance-rendered values must match the
    # canonical density ranking (higher density == lower reflectance)
    reflect = svc.display_values("reflect_pct")
    reflect_order = sorted(ranked_d.order,
                           key=lambda sid: -reflect[sid][0])
    assert reflect_order == list(ranked_d.order)


def test_known_tie_never_flagged_significant(svc):
    ranked = svc.ranked()
    step = next(st for st in ranked.steps
                if {st.lower_swatch_id, st.upper_swatch_id} == {"G10", "G11"})
    assert step.tied
    assert abs(step.step_d) <= TIE_TOLERANCE_D
    svc.assert_tie_intact()


# ---------------------------------------------------------------------------
# Global uniform rescale counterexample
# ---------------------------------------------------------------------------

def test_global_scale_breaks_the_true_tie(svc):
    # a large enough uniform multiplier amplifies the dropped offset residuals
    # past the tie tolerance, which the per-swatch recalibration never does
    assert svc.global_scale_tie_broken(1.5) is True
    scaled = dict(svc.global_scale_rerank(1.5))
    assert abs(scaled["G10"] - scaled["G11"]) > TIE_TOLERANCE_D


def test_per_swatch_recalibration_keeps_the_tie(svc):
    svc.apply_calibration_b()
    ranked = rank_swatches(svc.swatches)
    assert ("G10", "G11") in {tuple(g) for g in ranked.tie_groups}
    svc.assert_tie_intact()
    svc.assert_reference_intervals()


def test_calibration_b_is_not_a_uniform_scale(svc):
    before = {s.swatch_id: s.density() for s in svc.swatches}
    svc.apply_calibration_b()
    after = {s.swatch_id: s.density() for s in svc.swatches}
    ratios = [after[sid] / before[sid] for sid in before]
    # a single global multiplier would give identical ratios for every swatch
    assert max(ratios) - min(ratios) > 0.02


# ---------------------------------------------------------------------------
# Incremental republishing and version retention
# ---------------------------------------------------------------------------

def test_incremental_publish_and_version_retention(svc):
    old = svc.latest_list()
    revision = svc.apply_calibration_b()
    new = svc.latest_list()

    assert revision.previous.list_id == old.list_id
    assert revision.new_list.list_id == new.list_id
    assert old.list_id != new.list_id

    # old list is retained untouched for review
    assert svc.get_list(old.list_id) is revision.previous
    assert old.cal_id == "cal-batch-A"
    assert new.cal_id == "cal-batch-B"

    # only genuinely changed entries are republished
    changed_ids = {e.swatch_id for e in revision.changed_entries}
    old_by = old.by_id()
    new_by = new.by_id()
    for sid in new_by:
        moved = old_by[sid].rank != new_by[sid].rank
        shifted = abs(old_by[sid].density - new_by[sid].density) > TIE_TOLERANCE_D
        assert (sid in changed_ids) == (moved or shifted)

    # every republished entry traces to calibration batch B
    assert all(e.cal_id == "cal-batch-B" for e in revision.changed_entries)
    # affected ranks cover both ends of every rank move
    for e in revision.changed_entries:
        if old_by[e.swatch_id].rank != e.rank:
            assert e.rank in revision.affected_ranks
            assert old_by[e.swatch_id].rank in revision.affected_ranks


def test_reset_restores_baseline(svc):
    svc.apply_calibration_b()
    svc.reset_calibration()
    assert svc.calibration_id() == "cal-batch-A"
    base = GrayCardService()
    assert svc.ranked().order == base.ranked().order
    svc.assert_tie_intact()


def test_reference_error_raised_on_broken_interval(svc, monkeypatch):
    # widen a step beyond its interval to prove the guard actually fires
    from graycard.core import models
    original = models.rank_swatches

    def broken(swatches, tolerance=TIE_TOLERANCE_D):
        ranked = original(swatches, tolerance)
        steps = list(ranked.steps)
        first = next(s for s in steps if not s.tied and s.interval)
        idx = steps.index(first)
        steps[idx] = type(first)(**{**first.__dict__,
                                    "step_d": first.interval[1] + 1.0,
                                    "inside_interval": False})
        return type(ranked)(**{**ranked.__dict__, "steps": tuple(steps)})

    monkeypatch.setattr(models, "rank_swatches", broken)
    monkeypatch.setattr("graycard.core.service.rank_swatches", broken)
    with pytest.raises(ReferenceError):
        svc.assert_reference_intervals()
