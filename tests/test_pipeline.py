import math

from graycard.core.pipeline import (BUDGET_SECONDS, GROUP_COUNT, PIXELS_PER_GROUP,
                                    WORKER_COUNT, _synthetic_pair, meets_budget,
                                    process_group, run_pipeline)


def test_synthetic_pair_shape_and_dtype():
    a, b = _synthetic_pair(0, PIXELS_PER_GROUP)
    assert a.shape == (PIXELS_PER_GROUP,)
    assert a.dtype.name == "uint16"
    assert b.shape == a.shape


def test_synthetic_pair_deterministic():
    a1, b1 = _synthetic_pair(3, PIXELS_PER_GROUP)
    a2, b2 = _synthetic_pair(3, PIXELS_PER_GROUP)
    assert (a1 == a2).all() and (b1 == b2).all()


def test_process_group_stats():
    stats = process_group((0, PIXELS_PER_GROUP))
    assert stats["group_id"] == 0
    assert stats["pixels"] == PIXELS_PER_GROUP
    assert 0 <= stats["saturated_fraction_a"] <= 1
    assert stats["rms_diff"] >= 0
    assert not math.isnan(stats["mean_a"])


def test_worker_count_is_four():
    # requirement: four-core machine -> fixed four-process pool
    assert WORKER_COUNT == 4


def test_pipeline_throughput_budget():
    results, elapsed = run_pipeline(group_count=GROUP_COUNT,
                                    pixels=PIXELS_PER_GROUP,
                                    workers=WORKER_COUNT)
    assert len(results) == GROUP_COUNT
    assert [r["group_id"] for r in results] == list(range(GROUP_COUNT))
    assert meets_budget(elapsed, BUDGET_SECONDS), (
        f"{elapsed:.3f}s exceeds {BUDGET_SECONDS}s budget")


def test_pipeline_second_run_is_warm_and_stable():
    r1, t1 = run_pipeline()
    r2, t2 = run_pipeline()
    assert [x["mean_a"] for x in r1] == [x["mean_a"] for x in r2]
    assert meets_budget(t2, BUDGET_SECONDS)
