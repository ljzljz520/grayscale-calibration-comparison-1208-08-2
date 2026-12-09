"""Domain model: gray swatches, dual observations, ranked tone steps, blind pairs."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .units import Calibration, to_density

# Two readings are the same brightness when their canonical density differs by
# less than this tolerance; the same tolerance decides whether a step is a
# "significant" difference.
TIE_TOLERANCE_D = 0.012


@dataclass(frozen=True)
class Reading:
    """One observation of a swatch, in the unit the instrument produced."""

    value: float
    unit: str
    saturated: bool = False

    def density(self, cal: Calibration | None) -> float:
        return to_density(self.value, self.unit, cal)


@dataclass(frozen=True)
class Swatch:
    """One gray patch with two side-by-side observations of the same target."""

    swatch_id: str
    name: str
    observations: tuple[Reading, Reading]
    cals: tuple[Calibration | None, Calibration | None]
    # Reference interval [low, high] that every tone step adjacent to this
    # swatch's rank is expected to fall inside (in density units).
    step_interval: tuple[float, float] | None = None

    def canonical(self) -> tuple[float, float]:
        return tuple(r.density(c) for r, c in zip(self.observations, self.cals))

    def density(self) -> float:
        """Representative density: mean of both observations in canonical units."""
        a, b = self.canonical()
        return (a + b) / 2.0

    def disagreement(self) -> float:
        a, b = self.canonical()
        return abs(a - b)


@dataclass(frozen=True)
class Step:
    """An adjacent pair in the brightness order."""

    lower_swatch_id: str   # brighter swatch (lower density)
    upper_swatch_id: str   # darker swatch (higher density)
    step_d: float
    tied: bool
    interval: tuple[float, float] | None
    inside_interval: bool | None


@dataclass(frozen=True)
class RankedSet:
    order: tuple[str, ...]                     # swatch ids, bright -> dark
    ranks: dict[str, int]                      # swatch id -> rank, ties share a rank
    steps: tuple[Step, ...]
    densities: dict[str, float]

    @property
    def tie_groups(self) -> list[tuple[str, ...]]:
        groups: list[tuple[str, ...]] = []
        current: list[str] = []
        for sid in self.order:
            if current and self.ranks[sid] != self.ranks[current[-1]]:
                groups.append(tuple(current))
                current = []
            current.append(sid)
        if current:
            groups.append(tuple(current))
        return [g for g in groups if len(g) > 1]


def rank_swatches(swatches: list[Swatch],
                  tolerance: float = TIE_TOLERANCE_D) -> RankedSet:
    """Order swatches bright -> dark by canonical density, grouping true ties.

    Ranks are computed after sorting so equal-density swatches share one rank;
    the visible order is therefore invariant under display-unit switching as
    long as the underlying densities do not change. Within a tie group the
    natural input order is preserved so the layout is deterministic even when
    noise inverts the raw densities by a fraction of the tolerance.
    """
    indexed = list(enumerate(swatches))
    indexed.sort(key=lambda pair: (pair[1].density(), pair[0]))

    # Merge transitively: every neighbor within tolerance joins the same group.
    groups: list[list[tuple[int, Swatch]]] = []
    for item in indexed:
        if groups and abs(item[1].density() - groups[-1][-1][1].density()) <= tolerance:
            groups[-1].append(item)
        else:
            groups.append([item])

    ordered: list[Swatch] = []
    ranks: dict[str, int] = {}
    for rank, group in enumerate(groups):
        group.sort(key=lambda pair: pair[0])
        for _, swatch in group:
            ranks[swatch.swatch_id] = rank
            ordered.append(swatch)

    order = tuple(s.swatch_id for s in ordered)
    densities = {s.swatch_id: s.density() for s in ordered}

    steps: list[Step] = []
    for brighter, darker in zip(ordered, ordered[1:]):
        step = darker.density() - brighter.density()
        tied = abs(step) <= tolerance
        # Each real step's reference interval is mounted on its darker swatch;
        # the tie step itself has no interval by construction.
        interval = darker.step_interval
        inside: bool | None = None
        if interval is not None and not tied:
            low, high = interval
            inside = low <= step <= high
        steps.append(Step(
            lower_swatch_id=brighter.swatch_id,
            upper_swatch_id=darker.swatch_id,
            step_d=step,
            tied=tied,
            interval=interval,
            inside_interval=inside,
        ))
    return RankedSet(order=order, ranks=ranks, steps=tuple(steps), densities=densities)


# ---------------------------------------------------------------------------
# Blind swatches: two meter ranges, saturation at the bright end
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BlindReading:
    swatch_id: str
    range_id: str
    value: float
    unit: str
    cal: Calibration | None
    saturated: bool

    def density(self) -> float:
        if self.saturated:
            return math.nan
        return to_density(self.value, self.unit, self.cal)


@dataclass(frozen=True)
class PairVerdict:
    left_id: str
    right_id: str
    range_id: str
    comparable: bool
    relation: str            # "left_brighter", "right_brighter", "tied", "indeterminate"
    delta_d: float
    reason: str


def _verdict(left_id: str, right_id: str, range_id: str,
             da: float, db: float, sat_a: bool, sat_b: bool,
             tolerance: float) -> PairVerdict:
    if sat_a and sat_b:
        return PairVerdict(left_id, right_id, range_id, False, "indeterminate",
                           math.nan, "both readings saturated in this range")
    if sat_a != sat_b:
        return PairVerdict(left_id, right_id, range_id, False, "indeterminate",
                           math.nan, "one reading saturated: order unknowable")
    delta = db - da  # positive -> b is darker, so a is brighter
    if abs(delta) <= tolerance:
        relation = "tied"
    else:
        relation = "left_brighter" if delta > 0 else "right_brighter"
    return PairVerdict(left_id, right_id, range_id, True, relation, delta,
                       "both readings inside range")


def compare_blind_pair(a: list[BlindReading], b: list[BlindReading],
                       tolerance: float = TIE_TOLERANCE_D) -> list[PairVerdict]:
    """Compare two blind swatches on every meter range they share.

    A combination is un-orderable whenever a saturation flag makes the true
    density unknown on one or both sides.
    """
    by_range_a = {r.range_id: r for r in a}
    by_range_b = {r.range_id: r for r in b}
    verdicts: list[PairVerdict] = []
    for range_id in sorted(set(by_range_a) & set(by_range_b)):
        ra, rb = by_range_a[range_id], by_range_b[range_id]
        verdicts.append(_verdict(
            ra.swatch_id, rb.swatch_id, range_id,
            ra.density() if not ra.saturated else math.nan,
            rb.density() if not rb.saturated else math.nan,
            ra.saturated, rb.saturated, tolerance,
        ))
    return verdicts


# ---------------------------------------------------------------------------
# Versioned sample lists and incremental republishing
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SampleEntry:
    swatch_id: str
    rank: int
    density: float
    cal_id: str


@dataclass(frozen=True)
class SampleList:
    list_id: str
    cal_id: str
    entries: tuple[SampleEntry, ...]

    def by_id(self) -> dict[str, SampleEntry]:
        return {e.swatch_id: e for e in self.entries}


def build_sample_list(list_id: str, cal_id: str,
                      ranked: RankedSet, swatches: list[Swatch]) -> SampleList:
    # The calibration-bearing record is the raw-dn observation (index 1);
    # the density-native record carries no calibration.
    primary_cal = {s.swatch_id: next((c for c in s.cals if c is not None), None)
                   for s in swatches}
    entries = tuple(
        SampleEntry(
            swatch_id=sid,
            rank=ranked.ranks[sid],
            density=ranked.densities[sid],
            cal_id=(primary_cal[sid].cal_id if primary_cal[sid] else cal_id),
        )
        for sid in ranked.order
    )
    return SampleList(list_id=list_id, cal_id=cal_id, entries=entries)


@dataclass(frozen=True)
class ListRevision:
    new_list: SampleList
    changed_entries: tuple[SampleEntry, ...]   # only entries that truly changed
    affected_ranks: tuple[int, ...]            # ranks whose membership moved
    previous: SampleList                       # retained for review


def republish_after_calibration(new_list: SampleList,
                                old_list: SampleList,
                                tolerance: float = TIE_TOLERANCE_D) -> ListRevision:
    """Publish only entries whose value/rank actually changed.

    Entries whose rank is unchanged and whose density moved less than the
    tolerance are considered unchanged and are omitted from the republished
    sample set; the full previous list stays available untouched.
    """
    old = old_list.by_id()
    changed: list[SampleEntry] = []
    affected: set[int] = set()
    for entry in new_list.entries:
        prev = old.get(entry.swatch_id)
        if prev is None:
            changed.append(entry)
            affected.add(entry.rank)
            continue
        rank_moved = prev.rank != entry.rank
        value_moved = abs(prev.density - entry.density) > tolerance
        if rank_moved or value_moved:
            changed.append(entry)
            affected.add(entry.rank)
            if rank_moved:
                affected.add(prev.rank)
    return ListRevision(
        new_list=new_list,
        changed_entries=tuple(changed),
        affected_ranks=tuple(sorted(affected)),
        previous=old_list,
    )
