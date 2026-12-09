"""Throughput pipeline for paired 12-megapixel samples.

Each group is a pair of 12 MP images of the same gray patch. Workers run in a
fixed four-process pool (regardless of host core count), synthesize the pair
from a deterministic tiled pattern, and return summary statistics used by the
comparison view. Nothing depends on display units, so unit switching never
re-enters this pipeline.
"""

from __future__ import annotations

import math
import multiprocessing as mp
import time
from dataclasses import dataclass, asdict

import numpy as np

PIXELS_PER_GROUP = 12_000_000
WORKER_COUNT = 4
GROUP_COUNT = 50
BUDGET_SECONDS = 6.0


@dataclass(frozen=True)
class PairStats:
    group_id: int
    mean_a: float
    mean_b: float
    delta_mean: float
    rms_diff: float
    saturated_fraction_a: float
    saturated_fraction_b: float
    pixels: int


def _synthetic_pair(group_id: int, pixels: int) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic tiled gray pair so every worker gets the same fixture."""
    tile = 256 * 1024
    repeats = int(math.ceil(pixels / tile))
    seed = 1000 + group_id
    base = np.tile(
        np.random.default_rng(seed).integers(60, 190, size=tile, dtype=np.uint16),
        repeats,
    )[:pixels]
    drift = np.random.default_rng(seed + 1).integers(-3, 4, size=tile, dtype=np.int16)
    img_a = base
    img_b = np.clip(
        img_a.astype(np.int16) + np.tile(drift, repeats)[:pixels], 0, 4095
    ).astype(np.uint16)
    return img_a, img_b


def process_group(args: tuple[int, int]) -> dict:
    group_id, pixels = args
    img_a, img_b = _synthetic_pair(group_id, pixels)
    a = img_a.astype(np.float64)
    b = img_b.astype(np.float64)
    diff = a - b
    sat = 4095
    stats = PairStats(
        group_id=group_id,
        mean_a=float(a.mean()),
        mean_b=float(b.mean()),
        delta_mean=float(a.mean() - b.mean()),
        rms_diff=float(np.sqrt(np.mean(diff * diff))),
        saturated_fraction_a=float(np.count_nonzero(img_a >= sat) / pixels),
        saturated_fraction_b=float(np.count_nonzero(img_b >= sat) / pixels),
        pixels=pixels,
    )
    return asdict(stats)


def run_pipeline(group_count: int = GROUP_COUNT,
                 pixels: int = PIXELS_PER_GROUP,
                 workers: int = WORKER_COUNT) -> tuple[list[dict], float]:
    args = [(gid, pixels) for gid in range(group_count)]
    start = time.perf_counter()
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=workers) as pool:
        results = pool.map(process_group, args, chunksize=max(1, group_count // (workers * 4)))
    elapsed = time.perf_counter() - start
    results.sort(key=lambda r: r["group_id"])
    return results, elapsed


def meets_budget(elapsed: float, budget: float = BUDGET_SECONDS) -> bool:
    return elapsed <= budget
