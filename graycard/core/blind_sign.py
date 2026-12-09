"""Projector grayscale blind-signature module (放映机灰阶盲签模块).

The module sits on the gray-card comparison bench and answers the workflow
described by the calibration team:

* Two projectors (机台 ``PJ-01`` / ``PJ-02``) trial-project the same named
  film headers (同名片头). Each calibration technician picks the *last tone
  level* they can still see and issues a notarized blind signature (公证盲签).
  The deterministic fixture contains exactly 24 tickets = 2 machines x 12
  headers.
* A zero-difference control duplicates one projection into two signal paths.
  200 cross blind sessions are simulated; the mean paired gap of the two
  sides' distinguishable levels must stay below 0.25 级 (quarter level).
* An independent projection sample shifted exactly one level darker must be
  classified as ``darker`` (偏暗) on every scramble seed.
* Presentation order, anonymous header codes and reviewer seats are all
  permuted. De-blinding through the sealed code maps reconstructs the real
  machine/header join, and the resulting pass list is byte-for-byte identical
  to the 24 notarized tickets (canonical tuple comparison).
* Every issued reference film replays the dark layers through the signed last
  visible level and reproduces that level from its own ladder threshold.
* An acceptor-signed ladder ticket freezes its original measurement batch.
  Adjusting one dark tier on the same projector before handover only creates
  a new current batch; the old ticket keeps its batch. A new sample without
  dark-tier overlap suspends the missing tier. Once an independent gray film
  is added, reconciliation compares ordering, misjudged tiers and ticket
  attribution between the sealed truth and the new qualification window.
* A thread-safe reference store plus a dispatcher serves four concurrent
  halls; every sample-button press returns the correct reference film well
  inside the 180 ms budget (the deployment target is a dual-core host).

The module is pure stdlib apart from the canonical density helpers in
:mod:`graycard.core.units`, so the acceptance tests run without numpy.

Sign convention (important): ladder level indices grow from bright (``L00``,
low density) to dark (``Lnn``, high density). A projection signal shifted
``shift_levels > 0`` is one or more steps *darker*
(``D_sample(i) = D_ref(i) + shift_levels * STEP_D``). The reviewer's last
visible index moves the opposite way: a darker projection hides the darkest
patches, so ``rating_delta = -shift_levels``.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

from .models import TIE_TOLERANCE_D
from .units import RAW_DN, Calibration, density_to_reflect_pct

# ---------------------------------------------------------------------------
# Domain constants (the numeric acceptance contract lives here)
# ---------------------------------------------------------------------------

LEVEL_COUNT = 12                       # tone levels per header ladder, L00..L11
LEVEL_STEP_D = 0.12                    # canonical density per one tone level
BRIGHT_DENSITY_D = 0.20                # density of L00
TIER_IDS: tuple[str, ...] = tuple(f"L{i:02d}" for i in range(LEVEL_COUNT))

MACHINE_IDS: tuple[str, ...] = ("PJ-01", "PJ-02")
HEADER_IDS: tuple[str, ...] = tuple(f"HD-{i:02d}" for i in range(1, 13))
HEADER_NAMES: dict[str, str] = {h: f"同名片头 {int(h[-2:]):02d}" for h in HEADER_IDS}
TECHNICIAN_BY_MACHINE: dict[str, str] = {"PJ-01": "CAL-01", "PJ-02": "CAL-02"}

NOTARY_SEED = 20261209
NOTARY_TICKET_COUNT = len(MACHINE_IDS) * len(HEADER_IDS)  # 24 公证盲签

SEAT_IDS: tuple[str, ...] = ("SEAT-1", "SEAT-2", "SEAT-3", "SEAT-4")
HALL_IDS: tuple[str, ...] = ("HALL-1", "HALL-2", "HALL-3", "HALL-4")
DEPLOY_CORE_COUNT = 2                  # 双核部署目标
CONCURRENT_HALL_COUNT = 4              # 同时复审的 4 个厅

ZERO_DIFF_SESSIONS = 200               # 交叉盲评 200 场
ZERO_DIFF_LIMIT_LEVELS = 0.25          # 均值差必须低于四分之一级
ZERO_DIFF_JITTER_PROB = 0.05           # per-channel integer perception jitter

PASS_LEVEL_TOLERANCE = 0.5             # integer levels: exact recovery required
BIAS_NOTICE_LEVELS = 0.5               # |shift| at/above this is a real bias
DARK_SHIFT_PROBE_LEVELS = 1.0          # 真偏暗一级的独立放映样
PROBE_SEED_COUNT = 24
PROBE_NOISE_SIGMA_D = 0.002

MISJUDGE_LEVEL_TOLERANCE = 0.5        # density error above half a level is a 误判档
ADJUSTED_DARK_TIER_INDEX = 10          # 交班前调整的那一处暗阶 L10
HB_BRIGHT_FIT_COUNT = 5                # 高亮度校准只使用 L00..L04
HB_CURVATURE = 0.30                    # dark-end response nonlinearity of the HB-only segment

SAMPLE_BUDGET_MS = 180.0               # 取样按钮端到端预算

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_SUSPENDED = "suspended"
DIRECTION_DARKER = "darker"
DIRECTION_BRIGHTER = "brighter"
DIRECTION_NONE = "none"

SOURCE_FULL_LADDER = "full_ladder"
SOURCE_HANDOVER_ADJUSTED = "handover_adjusted"
SOURCE_HB_EXTRAPOLATION = "high_brightness_extrapolation"
SOURCE_INDEPENDENT_FILM = "independent_gray_film"


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------

def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def seal_digest(**fields: Any) -> str:
    """Deterministic tamper-evident seal over a record's canonical fields."""
    return hashlib.sha256(canonical_json(fields).encode("utf-8")).hexdigest()


def ladder_densities(level_count: int = LEVEL_COUNT,
                      step_d: float = LEVEL_STEP_D,
                      bright_d: float = BRIGHT_DENSITY_D) -> tuple[float, ...]:
    """Canonical densities of a bright->dark tone ladder (index = level)."""
    return tuple(round(bright_d + i * step_d, 9) for i in range(level_count))


def tier_id(index: int) -> str:
    return f"L{index:02d}"


def gray_byte_for_density(density: float) -> int:
    """Monotone 8-bit gray used only by the rendered reference film."""
    reflectance = 10.0 ** (-density)
    return max(0, min(255, int(round(255.0 * reflectance))))


def last_visible_index(densities: Sequence[float], dark_limit_d: float) -> int:
    """Highest ladder index whose density is still at/below the dark cutoff.

    Densities are monotone bright->dark; the viewer can distinguish every
    patch up to ``dark_limit_d`` and loses the first patch beyond it.
    """
    idx = -1
    for i, density in enumerate(densities):
        if density <= dark_limit_d + 1e-12:
            idx = i
        else:
            break
    return idx


def rank_tier_values(values: Mapping[int, float],
                     tolerance: float = TIE_TOLERANCE_D
                     ) -> tuple[tuple[str, ...], dict[str, int], tuple[tuple[str, ...], ...]]:
    """Rank tier indices by density (bright->dark), sharing ranks within ties.

    Within a tie group the natural tier index order is preserved so results are
    deterministic. Returns ``(order_ids, rank_by_tier_id, tie_groups)``.
    """
    indexed = sorted(values.items(), key=lambda item: (item[1], item[0]))
    groups: list[list[int]] = []
    for index, density in indexed:
        if groups and abs(density - values[groups[-1][-1]]) <= tolerance:
            groups[-1].append(index)
        else:
            groups.append([index])

    order: list[str] = []
    ranks: dict[str, int] = {}
    tie_groups: list[tuple[str, ...]] = []
    for rank, group in enumerate(groups):
        group_sorted = sorted(group)
        if len(group_sorted) > 1:
            tie_groups.append(tuple(tier_id(i) for i in group_sorted))
        for index in group_sorted:
            tid = tier_id(index)
            ranks[tid] = rank
            order.append(tid)
    return tuple(order), ranks, tuple(tie_groups)


@dataclass(frozen=True)
class OrderDiff:
    tier: str
    ref_rank: int | None
    sample_rank: int | None
    kind: str  # rank_move | tie_introduced | tie_broken | missing


@dataclass(frozen=True)
class OrderComparison:
    ref_order: tuple[str, ...]
    sample_order: tuple[str, ...]
    ref_ranks: dict[str, int]
    sample_ranks: dict[str, int]
    ref_ties: tuple[tuple[str, ...], ...]
    sample_ties: tuple[tuple[str, ...], ...]
    diffs: tuple[OrderDiff, ...]

    @property
    def identical(self) -> bool:
        return not self.diffs


def compare_orders(ref_values: Mapping[int, float],
                   sample_values: Mapping[int, float],
                   tolerance: float = TIE_TOLERANCE_D) -> OrderComparison:
    """Compare two tier->density maps over the tiers present in both."""
    common = sorted(set(ref_values) & set(sample_values))
    ref_map = {i: ref_values[i] for i in common}
    sample_map = {i: sample_values[i] for i in common}
    ref_order, ref_ranks, ref_ties = rank_tier_values(ref_map, tolerance)
    sample_order, sample_ranks, sample_ties = rank_tier_values(sample_map, tolerance)

    def tie_signature(ties: Sequence[tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        sig: dict[str, tuple[str, ...]] = {}
        for group in ties:
            for tid in group:
                sig[tid] = group
        return sig

    ref_tie_sig = tie_signature(ref_ties)
    sample_tie_sig = tie_signature(sample_ties)
    diffs: list[OrderDiff] = []
    for tid in ref_order:
        rr, sr = ref_ranks.get(tid), sample_ranks.get(tid)
        ref_group = ref_tie_sig.get(tid)
        sample_group = sample_tie_sig.get(tid)
        kind = None
        if ref_group is None and sample_group is not None:
            kind = "tie_introduced"
        elif ref_group is not None and sample_group is None:
            kind = "tie_broken"
        elif rr != sr:
            kind = "rank_move"
        if kind is not None:
            diffs.append(OrderDiff(tier=tid, ref_rank=rr, sample_rank=sr, kind=kind))
    return OrderComparison(ref_order, sample_order, ref_ranks, sample_ranks,
                           ref_ties, sample_ties, tuple(diffs))


def ols_affine(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    """Least-squares fit ``y = gain * x + offset`` (pure stdlib)."""
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    var_x = sum((x - mx) ** 2 for x in xs)
    if var_x == 0:
        return 0.0, my
    gain = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var_x
    return gain, my - gain * mx


# ---------------------------------------------------------------------------
# 24 notarized blind signatures (公证盲签)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NotarizedTicket:
    ticket_id: str
    machine_id: str
    header_id: str
    header_name: str
    signed_level: int
    reviewer_id: str
    seat_id: str
    batch_id: str
    seq: int
    seal: str

    def identity(self) -> tuple[str, str]:
        return self.machine_id, self.header_id

    def canonical_record(self) -> tuple[str, str, str, int]:
        """The exact tuple the verified pass list is compared against."""
        return (self.ticket_id, self.machine_id, self.header_id, self.signed_level)

    def verify_seal(self) -> bool:
        expected = seal_digest(
            kind="notary-blind-sign", ticket_id=self.ticket_id,
            machine_id=self.machine_id, header_id=self.header_id,
            signed_level=self.signed_level, reviewer_id=self.reviewer_id,
            seat_id=self.seat_id, batch_id=self.batch_id)
        return hmac_equal(expected, self.seal)


def hmac_equal(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    mismatch = 0
    for x, y in zip(a, b):
        mismatch |= ord(x) ^ ord(y)
    return mismatch == 0


class NotaryArchive:
    """Immutable archive of the 24 notarized blind signatures."""

    def __init__(self, tickets: Sequence[NotarizedTicket]) -> None:
        self._tickets: tuple[NotarizedTicket, ...] = tuple(tickets)
        self._by_id: dict[str, NotarizedTicket] = {t.ticket_id: t for t in self._tickets}
        self._by_machine_header: dict[tuple[str, str], NotarizedTicket] = {
            t.identity(): t for t in self._tickets}
        if len(self._by_id) != len(self._tickets):
            raise ValueError("duplicate ticket_id in notary archive")
        if len(self._by_machine_header) != len(self._tickets):
            raise ValueError("duplicate (machine, header) in notary archive")

    @property
    def tickets(self) -> tuple[NotarizedTicket, ...]:
        return self._tickets

    def __len__(self) -> int:
        return len(self._tickets)

    def get(self, ticket_id: str) -> NotarizedTicket:
        return self._by_id[ticket_id]

    def by_machine_header(self, machine_id: str, header_id: str) -> NotarizedTicket:
        return self._by_machine_header[(machine_id, header_id)]

    def by_machine(self, machine_id: str) -> tuple[NotarizedTicket, ...]:
        return tuple(t for t in self._tickets if t.machine_id == machine_id)

    def canonical_records(self) -> tuple[tuple[str, str, str, int], ...]:
        """The 24 notarized pass keys in canonical real-machine order."""
        return tuple(sorted(t.canonical_record() for t in self._tickets))

    def machine_header_levels(self) -> tuple[tuple[str, str, int], ...]:
        return tuple(sorted((t.machine_id, t.header_id, t.signed_level)
                             for t in self._tickets))

    def seals_valid(self) -> bool:
        return all(t.verify_seal() for t in self._tickets)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_count": len(self),
            "tickets": [
                {
                    "ticket_id": t.ticket_id,
                    "machine_id": t.machine_id,
                    "header_id": t.header_id,
                    "header_name": t.header_name,
                    "signed_level": t.signed_level,
                    "reviewer_id": t.reviewer_id,
                    "seat_id": t.seat_id,
                    "batch_id": t.batch_id,
                    "seq": t.seq,
                    "seal": t.seal,
                    "seal_short": t.seal[:12],
                }
                for t in sorted(self._tickets, key=lambda x: x.seq)
            ],
        }


def build_notary_archive(seed: int = NOTARY_SEED,
                         machines: Sequence[str] = MACHINE_IDS,
                         headers: Sequence[str] = HEADER_IDS) -> NotaryArchive:
    """Deterministically mint the 24 notarized blind signatures.

    Signed levels vary with machine/header but always leave the two darkest
    tiers (L10/L11) free for the handover/bias scenarios.
    """
    rng = random.Random(seed)
    tickets: list[NotarizedTicket] = []
    seq = 0
    for machine_index, machine_id in enumerate(machines):
        reviewer = TECHNICIAN_BY_MACHINE.get(machine_id, f"CAL-{machine_index + 1:02d}")
        for header_index, header_id in enumerate(headers):
            seq += 1
            base = 4 + ((header_index * 5 + machine_index * 3) % 6)  # 4..9
            level = base + rng.choice((-1, 0, 0, 0, 1))
            level = min(LEVEL_COUNT - 3, max(2, level))              # 3..9
            seat_id = SEAT_IDS[(header_index + machine_index) % len(SEAT_IDS)]
            batch_id = f"MB-{machine_id}-A"
            ticket_id = f"NB-{seq:03d}"
            seal = seal_digest(
                kind="notary-blind-sign", ticket_id=ticket_id,
                machine_id=machine_id, header_id=header_id,
                signed_level=level, reviewer_id=reviewer,
                seat_id=seat_id, batch_id=batch_id)
            tickets.append(NotarizedTicket(
                ticket_id=ticket_id, machine_id=machine_id, header_id=header_id,
                header_name=HEADER_NAMES.get(header_id, header_id),
                signed_level=level, reviewer_id=reviewer, seat_id=seat_id,
                batch_id=batch_id, seq=seq, seal=seal))
    return NotaryArchive(tickets)


# ---------------------------------------------------------------------------
# Scrambling (order / anonymous header codes / seats) and blind verification
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PresentationSlot:
    slot: int                       # 1-based position in the scrambled order
    ticket_id: str                  # sealed link to the notarized ticket
    header_code: str                # anonymous 片头编号 shown to reviewers
    machine_code: str               # anonymous 机台/通道 code
    seat_id: str                    # seat assigned in this rearranged run
    reviewer_id: str
    rating_level: int              # last visible level picked by the reviewer


@dataclass(frozen=True)
class ScrambledTrial:
    seed: int
    slots: tuple[PresentationSlot, ...]
    header_code_map: dict[str, str]   # blind header code -> real header_id
    machine_code_map: dict[str, str]  # blind machine code -> real machine_id
    order: tuple[str, ...]            # ticket ids in scrambled presentation order


def _unique_codes(rng: random.Random, prefix: str, count: int) -> list[str]:
    codes: set[str] = set()
    out: list[str] = []
    while len(out) < count:
        code = f"{prefix}-{rng.randrange(0x1000, 0xFFFF):04X}"
        if code not in codes:
            codes.add(code)
            out.append(code)
    return out


def scramble_trial(archive: NotaryArchive, seed: int,
                   *, rating_overrides: Mapping[str, int] | None = None,
                   seats: Sequence[str] = SEAT_IDS) -> ScrambledTrial:
    """Permute presentation order, blind header/machine codes and seats.

    The returned trial keeps the sealed code maps that let the verification
    side join every blinded slot back to its real (machine, header) ticket.
    """
    rng = random.Random(seed)
    tickets = list(archive.tickets)
    rng.shuffle(tickets)

    header_ids = sorted({t.header_id for t in archive.tickets})
    machine_ids = sorted({t.machine_id for t in archive.tickets})
    header_codes = _unique_codes(rng, "HC", len(header_ids))
    machine_codes = _unique_codes(rng, "MC", len(machine_ids))
    header_code_map = dict(zip(header_codes, header_ids))
    machine_code_map = dict(zip(machine_codes, machine_ids))
    header_code_for = {h: c for c, h in header_code_map.items()}
    machine_code_for = {m: c for c, m in machine_code_map.items()}

    seat_cycle = [seats[i % len(seats)] for i in range(len(tickets))]
    rng.shuffle(seat_cycle)

    overrides = dict(rating_overrides or {})
    slots: list[PresentationSlot] = []
    for position, ticket in enumerate(tickets):
        rating = overrides.get(ticket.ticket_id, ticket.signed_level)
        slots.append(PresentationSlot(
            slot=position + 1,
            ticket_id=ticket.ticket_id,
            header_code=header_code_for[ticket.header_id],
            machine_code=machine_code_for[ticket.machine_id],
            seat_id=seat_cycle[position],
            reviewer_id=ticket.reviewer_id,
            rating_level=rating,
        ))
    return ScrambledTrial(
        seed=seed, slots=tuple(slots),
        header_code_map=header_code_map, machine_code_map=machine_code_map,
        order=tuple(t.ticket_id for t in tickets))


@dataclass(frozen=True)
class PassEntry:
    ticket_id: str
    machine_id: str
    header_id: str
    signed_level: int
    rating_level: int
    verified_level: int
    seat_id: str
    header_code: str
    machine_code: str
    delta_levels: float
    status: str
    reason: str

    def canonical_record(self) -> tuple[str, str, str, int]:
        return (self.ticket_id, self.machine_id, self.header_id, self.signed_level)


@dataclass(frozen=True)
class AuditReport:
    seed: int
    total: int
    passed: int
    failed: int
    entries: tuple[PassEntry, ...]
    pass_keys: tuple[tuple[str, str, str, int], ...]
    notary_keys: tuple[tuple[str, str, str, int], ...]
    exact_match: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed, "total": self.total, "passed": self.passed,
            "failed": self.failed, "exact_match": self.exact_match,
            "pass_keys": [list(k) for k in self.pass_keys],
            "notary_keys": [list(k) for k in self.notary_keys],
            "entries": [e.__dict__ for e in self.entries],
        }


def verify_trial(trial: ScrambledTrial, archive: NotaryArchive,
                 tolerance: float = PASS_LEVEL_TOLERANCE) -> AuditReport:
    """De-blind every slot through the sealed maps and check against notary."""
    entries: list[PassEntry] = []
    for slot in trial.slots:
        header_id = trial.header_code_map[slot.header_code]
        machine_id = trial.machine_code_map[slot.machine_code]
        ticket = archive.by_machine_header(machine_id, header_id)
        if ticket.ticket_id != slot.ticket_id:
            raise ValueError(
                f"sealed link mismatch at slot {slot.slot}: "
                f"{slot.ticket_id} vs resolved {ticket.ticket_id}")
        delta = slot.rating_level - ticket.signed_level
        if abs(delta) <= tolerance:
            entry = PassEntry(
                ticket_id=ticket.ticket_id, machine_id=machine_id,
                header_id=header_id, signed_level=ticket.signed_level,
                rating_level=slot.rating_level,
                verified_level=slot.rating_level, seat_id=slot.seat_id,
                header_code=slot.header_code, machine_code=slot.machine_code,
                delta_levels=float(delta), status=STATUS_PASS,
                reason="盲评分级与公证盲签一致")
        else:
            entry = PassEntry(
                ticket_id=ticket.ticket_id, machine_id=machine_id,
                header_id=header_id, signed_level=ticket.signed_level,
                rating_level=slot.rating_level,
                verified_level=ticket.signed_level, seat_id=slot.seat_id,
                header_code=slot.header_code, machine_code=slot.machine_code,
                delta_levels=float(delta), status=STATUS_FAIL,
                reason=f"盲评末级 {slot.rating_level} 与签认 {ticket.signed_level} "
                       f"相差 {delta:+d} 级，超出 ±{tolerance:g} 级容差")
        entries.append(entry)

    entries.sort(key=lambda e: (e.machine_id, e.header_id, e.ticket_id))
    pass_keys = tuple(e.canonical_record() for e in entries if e.status == STATUS_PASS)
    notary_keys = archive.canonical_records()
    failed = sum(1 for e in entries if e.status == STATUS_FAIL)
    exact = (failed == 0 and len(pass_keys) == len(notary_keys)
             and pass_keys == notary_keys)
    return AuditReport(
        seed=trial.seed, total=len(entries), passed=len(pass_keys), failed=failed,
        entries=tuple(entries), pass_keys=pass_keys, notary_keys=notary_keys,
        exact_match=exact)


@dataclass(frozen=True)
class ScrambleStressReport:
    seeds: tuple[int, ...]
    runs: int
    exact_matches: int
    all_exact: bool
    bad_seeds: tuple[int, ...]
    canonical_pass_keys: tuple[tuple[str, str, str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seeds": list(self.seeds), "runs": self.runs,
            "exact_matches": self.exact_matches, "all_exact": self.all_exact,
            "bad_seeds": list(self.bad_seeds),
            "canonical_pass_keys": [list(k) for k in self.canonical_pass_keys],
        }


# ---------------------------------------------------------------------------
# Zero-difference control: one projection copied to two signal paths
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ControlSession:
    session_id: int
    base_level: int
    left_level: int
    right_level: int
    seat_left: str
    seat_right: str

    @property
    def diff(self) -> int:
        return self.left_level - self.right_level


@dataclass(frozen=True)
class ZeroDiffReport:
    sessions: int
    mean_diff: float            # mean(left - right), signed
    mean_level_gap: float       # |mean(left) - mean(right)| == |mean_diff|
    mean_abs_diff: float
    max_abs_diff: int
    limit_levels: float
    passed: bool
    sessions_data: tuple[ControlSession, ...] = ()

    def to_dict(self, include_sessions: bool = False) -> dict[str, Any]:
        data = {
            "sessions": self.sessions,
            "mean_diff": self.mean_diff,
            "mean_level_gap": self.mean_level_gap,
            "mean_abs_diff": self.mean_abs_diff,
            "max_abs_diff": self.max_abs_diff,
            "limit_levels": self.limit_levels,
            "passed": self.passed,
        }
        if include_sessions:
            data["sessions"] = [s.__dict__ for s in self.sessions_data]
        return data


def evaluate_level_pairs(left: Sequence[int], right: Sequence[int],
                         limit_levels: float = ZERO_DIFF_LIMIT_LEVELS
                         ) -> ZeroDiffReport:
    """Statistical core of the zero-difference acceptance check."""
    if len(left) != len(right) or not left:
        raise ValueError("left/right level sequences must be non-empty and equal")
    diffs = [a - b for a, b in zip(left, right)]
    mean_diff = sum(diffs) / len(diffs)
    mean_abs = sum(abs(d) for d in diffs) / len(diffs)
    return ZeroDiffReport(
        sessions=len(diffs), mean_diff=mean_diff,
        mean_level_gap=abs(mean_diff), mean_abs_diff=mean_abs,
        max_abs_diff=max(abs(d) for d in diffs),
        limit_levels=limit_levels,
        passed=abs(mean_diff) < limit_levels)


def run_zero_diff_control(sessions: int = ZERO_DIFF_SESSIONS,
                          seed: int = NOTARY_SEED + 1,
                          jitter_prob: float = ZERO_DIFF_JITTER_PROB,
                          seats: Sequence[str] = SEAT_IDS,
                          limit_levels: float = ZERO_DIFF_LIMIT_LEVELS
                          ) -> ZeroDiffReport:
    """Cross blind evaluation of 200 sessions on duplicated identical signals.

    Each session shares one true base level across both copied channels; the
    only differences are independent bounded perception jitter and rotated
    seats/reviewers. The jitter is symmetric so the signed mean gap is
    centered on zero and the mean absolute gap stays well under 1/4 level.
    """
    rng = random.Random(seed)
    records: list[ControlSession] = []
    left_levels: list[int] = []
    right_levels: list[int] = []

    def pick() -> int:
        if rng.random() < jitter_prob:
            return rng.choice((-1, 1))
        return 0

    for session_id in range(1, sessions + 1):
        base = 4 + rng.randrange(6)  # 4..9, leaves jitter inside the ladder
        left = base + pick()
        right = base + pick()
        seat_left = seats[rng.randrange(len(seats))]
        seat_right = seats[rng.randrange(len(seats))]
        records.append(ControlSession(session_id, base, left, right,
                                       seat_left, seat_right))
        left_levels.append(left)
        right_levels.append(right)

    report = evaluate_level_pairs(left_levels, right_levels, limit_levels)
    return replace(report, sessions_data=tuple(records))


# ---------------------------------------------------------------------------
# Seat-change bias analysis (评审换座位引起的灰阶偏向)
# ---------------------------------------------------------------------------

# Deterministic seat effects on the picked last-visible index, in tone levels.
# The off-axis fourth seat systematically shifts the pick by one level; the
# audit must estimate and remove this term before attributing bias to a machine.
SEAT_PICK_SHIFT_LEVELS: dict[str, int] = {
    "SEAT-1": 0,
    "SEAT-2": 0,
    "SEAT-3": 0,
    "SEAT-4": 1,
}
SEAT_BIAS_FLAG_LEVELS = 0.5


@dataclass(frozen=True)
class SeatBiasStat:
    seat_id: str
    samples: int
    mean_delta_levels: float       # mean(rating - reference signed level)
    flagged: bool                  # |mean delta| >= flag threshold


@dataclass(frozen=True)
class SeatBiasReport:
    stats: tuple[SeatBiasStat, ...]
    max_abs_bias_levels: float
    flagged_seats: tuple[str, ...]
    corrected_exact: bool          # rounding rating - seat bias recovers truth
    corrected_mismatches: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "stats": [s.__dict__ for s in self.stats],
            "max_abs_bias_levels": self.max_abs_bias_levels,
            "flagged_seats": list(self.flagged_seats),
            "corrected_exact": self.corrected_exact,
            "corrected_mismatches": self.corrected_mismatches,
        }


def analyze_seat_bias(observations: Sequence[tuple[str, int, int]],
                      flag_levels: float = SEAT_BIAS_FLAG_LEVELS
                      ) -> SeatBiasReport:
    """Estimate per-seat rating drift vs the sealed reference level.

    ``observations`` are ``(seat_id, reviewer_picked_level, reference_level)``.
    The correction ``round(rating - mean_seat_delta)`` must recover every
    reference level when the seat model explains the drift.
    """
    groups: dict[str, list[int]] = {}
    for seat_id, rating, reference in observations:
        groups.setdefault(seat_id, []).append(rating - reference)

    stats: list[SeatBiasStat] = []
    means: dict[str, float] = {}
    for seat_id in sorted(groups):
        deltas = groups[seat_id]
        mean_delta = statistics.mean(deltas)
        means[seat_id] = mean_delta
        stats.append(SeatBiasStat(
            seat_id=seat_id, samples=len(deltas),
            mean_delta_levels=round(mean_delta, 4),
            flagged=abs(mean_delta) >= flag_levels))

    mismatches = 0
    for seat_id, rating, reference in observations:
        corrected = int(round(rating - means.get(seat_id, 0.0)))
        if corrected != reference:
            mismatches += 1

    max_abs = max((abs(s.mean_delta_levels) for s in stats), default=0.0)
    flagged = tuple(s.seat_id for s in stats if s.flagged)
    return SeatBiasReport(
        stats=tuple(stats), max_abs_bias_levels=round(max_abs, 4),
        flagged_seats=flagged, corrected_exact=mismatches == 0,
        corrected_mismatches=mismatches)


def run_seat_bias_study(archive: NotaryArchive | None = None) -> SeatBiasReport:
    """Balanced panel: every notarized signature is re-rated from every seat.

    The fourth seat carries a deterministic one-level pick shift; the analyzer
    estimates the per-seat term and its correction recovers every signed level.
    """
    archive = archive or build_notary_archive()
    observations: list[tuple[str, int, int]] = []
    for ticket in archive.tickets:
        for seat_id in SEAT_IDS:
            rating = ticket.signed_level + SEAT_PICK_SHIFT_LEVELS[seat_id]
            observations.append((seat_id, rating, ticket.signed_level))
    return analyze_seat_bias(observations)


# ---------------------------------------------------------------------------
# Independent projection sample bias detection (one level darker)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BiasVerdict:
    direction: str              # darker | brighter | none
    shift_levels: float         # positive => sample is darker than reference
    delta_density: float
    consistency: float         # fraction of aligned tiers agreeing within 0.5 level
    confidence: float
    method: str

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def estimate_ladder_shift_levels(reference_densities: Sequence[float],
                                 sample_densities: Sequence[float],
                                 step_d: float = LEVEL_STEP_D) -> float:
    """Robust median of per-tier density shifts expressed in tone levels."""
    n = min(len(reference_densities), len(sample_densities))
    shifts = [(sample_densities[i] - reference_densities[i]) / step_d
              for i in range(n)]
    return statistics.median(shifts)


def detect_projection_bias(reference_densities: Sequence[float],
                           sample_densities: Sequence[float],
                           step_d: float = LEVEL_STEP_D,
                           notice_levels: float = BIAS_NOTICE_LEVELS
                           ) -> BiasVerdict:
    """Classify a sample ladder against the sealed reference ladder."""
    shift = estimate_ladder_shift_levels(reference_densities, sample_densities, step_d)
    n = min(len(reference_densities), len(sample_densities))
    per_tier = [(sample_densities[i] - reference_densities[i]) / step_d for i in range(n)]
    consistency = sum(1 for x in per_tier if abs(x - shift) <= 0.5) / max(1, n)
    if shift >= notice_levels:
        direction = DIRECTION_DARKER
    elif shift <= -notice_levels:
        direction = DIRECTION_BRIGHTER
    else:
        direction = DIRECTION_NONE
    confidence = round(min(1.0, consistency * min(1.0, abs(shift) / 0.75)), 4)
    return BiasVerdict(
        direction=direction, shift_levels=round(shift, 4),
        delta_density=round(shift * step_d, 6), consistency=round(consistency, 4),
        confidence=confidence,
        method="median aligned tier density shift")


def bias_from_threshold_picks(reference_levels: Sequence[int],
                              observed_levels: Sequence[int]
                              ) -> BiasVerdict:
    """Infer projector bias from last-visible-index picks.

    A darker projection makes the last visible index smaller, so the signal
    shift in levels is ``mean(reference - observed)``.
    """
    if len(reference_levels) != len(observed_levels) or not reference_levels:
        raise ValueError("level sequences must be non-empty and equal length")
    signal_shift = statistics.mean(r - o for r, o in zip(reference_levels, observed_levels))
    direction = (DIRECTION_DARKER if signal_shift >= BIAS_NOTICE_LEVELS
                 else DIRECTION_BRIGHTER if signal_shift <= -BIAS_NOTICE_LEVELS
                 else DIRECTION_NONE)
    return BiasVerdict(direction=direction, shift_levels=round(signal_shift, 4),
                       delta_density=round(signal_shift * LEVEL_STEP_D, 6),
                       consistency=1.0,
                       confidence=round(min(1.0, abs(signal_shift) / 1.0), 4),
                       method="threshold index inversion (darker -> smaller index)")


def build_shifted_sample(reference_densities: Sequence[float] | None = None,
                         shift_levels: float = DARK_SHIFT_PROBE_LEVELS,
                         seed: int | None = None,
                         noise_sigma_d: float = PROBE_NOISE_SIGMA_D
                         ) -> tuple[tuple[float, ...], random.Random | None]:
    """Build an independent projection sample shifted by ``shift_levels``."""
    reference = tuple(reference_densities or ladder_densities())
    rng = random.Random(seed) if seed is not None else None
    sample = []
    for density in reference:
        value = density + shift_levels * LEVEL_STEP_D
        if rng is not None and noise_sigma_d:
            value += rng.gauss(0.0, noise_sigma_d)
        sample.append(round(value, 9))
    return tuple(sample), rng


@dataclass(frozen=True)
class BiasProbeReport:
    target_shift_levels: float
    runs: int
    direction_counts: dict[str, int]
    stable_dark: bool
    mean_estimated_shift: float
    min_estimated_shift: float
    max_estimated_shift: float
    verdicts: tuple[BiasVerdict, ...]
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_shift_levels": self.target_shift_levels, "runs": self.runs,
            "direction_counts": self.direction_counts, "stable_dark": self.stable_dark,
            "mean_estimated_shift": self.mean_estimated_shift,
            "min_estimated_shift": self.min_estimated_shift,
            "max_estimated_shift": self.max_estimated_shift,
            "passed": self.passed,
            "verdicts": [v.to_dict() for v in self.verdicts],
        }


def run_independent_bias_probe(dark_shift_levels: float = DARK_SHIFT_PROBE_LEVELS,
                               runs: int = PROBE_SEED_COUNT,
                               seed: int = NOTARY_SEED + 2,
                               ) -> BiasProbeReport:
    """Repeatedly probe a truly one-level-darker independent sample."""
    reference = ladder_densities()
    verdicts: list[BiasVerdict] = []
    for run in range(runs):
        sample, _ = build_shifted_sample(
            reference, dark_shift_levels, seed=seed + run)
        verdicts.append(detect_projection_bias(reference, sample))
    shifts = [v.shift_levels for v in verdicts]
    counts: dict[str, int] = {DIRECTION_DARKER: 0, DIRECTION_BRIGHTER: 0, DIRECTION_NONE: 0}
    for verdict in verdicts:
        counts[verdict.direction] += 1
    mean_shift = statistics.mean(shifts)
    stable_dark = counts[DIRECTION_DARKER] == runs and abs(mean_shift - dark_shift_levels) < 0.25
    return BiasProbeReport(
        target_shift_levels=dark_shift_levels, runs=runs, direction_counts=counts,
        stable_dark=stable_dark, mean_estimated_shift=round(mean_shift, 4),
        min_estimated_shift=round(min(shifts), 4),
        max_estimated_shift=round(max(shifts), 4),
        verdicts=tuple(verdicts),
        passed=stable_dark)


# ---------------------------------------------------------------------------
# Issued reference samples and replay fidelity (参照样签发与回放)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LevelLayer:
    level: int
    tier: str
    density: float
    reflect_pct: float
    gray_byte: int


@dataclass(frozen=True)
class ReferenceGrayFilm:
    """The issued reference gray film for one (machine, header) signature."""

    ref_id: str
    ticket_id: str
    machine_id: str
    header_id: str
    signed_level: int
    batch_id: str
    densities: tuple[float, ...]
    step_d: float
    seal: str

    def dark_cutoff_density(self) -> float:
        # Half a step above the signed last patch: the next patch is one full
        # step darker and must fall beyond the viewer's cutoff.
        return self.densities[self.signed_level] + 0.5 * self.step_d

    def reproduced_level(self) -> int:
        """The last level the ladder itself reproduces at the signed cutoff."""
        return last_visible_index(self.densities, self.dark_cutoff_density())

    def replay_layers(self) -> tuple[LevelLayer, ...]:
        """All dark-level layers recognized at signing, bright..last visible."""
        layers = []
        for level, density in enumerate(self.densities):
            if level > self.signed_level:
                break
            layers.append(LevelLayer(
                level=level, tier=tier_id(level), density=density,
                reflect_pct=round(density_to_reflect_pct(density), 4),
                gray_byte=gray_byte_for_density(density)))
        return tuple(layers)

    def svg(self, patch_w: int = 40, band_h: int = 56, label_h: int = 26) -> str:
        width = LEVEL_COUNT * patch_w
        height = band_h + label_h + 12
        marker_x = self.signed_level * patch_w
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="reference gray film {self.ref_id}">',
            f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        ]
        for level, density in enumerate(self.densities):
            gray = gray_byte_for_density(density)
            x = level * patch_w
            parts.append(
                f'<rect x="{x}" y="8" width="{patch_w}" height="{band_h}" '
                f'fill="rgb({gray},{gray},{gray})" stroke="#333" stroke-width="0.5"/>')
            parts.append(
                f'<text x="{x + patch_w / 2:.0f}" y="{band_h + 24}" '
                f'text-anchor="middle" font-size="10" fill="#1f2430" '
                f'font-family="monospace">{tier_id(level)}</text>')
        parts.append(
            f'<rect x="{marker_x + 1}" y="7" width="{patch_w - 2}" height="{band_h + 2}" '
            f'fill="none" stroke="#d0202f" stroke-width="2.5"/>')
        parts.append(
            f'<text x="{marker_x + patch_w / 2:.0f}" y="{height - 4}" '
            f'text-anchor="middle" font-size="11" fill="#d0202f" '
            f'font-weight="bold" font-family="sans-serif">最后可辨 {tier_id(self.signed_level)}</text>')
        parts.append("</svg>")
        return "".join(parts)

    def pgm(self, patch_w: int = 32, band_h: int = 48) -> bytes:
        """Deterministic P5 grayscale raster of the full ladder."""
        grays = [gray_byte_for_density(d) for d in self.densities]
        row = b"".join(bytes((g,)) * patch_w for g in grays)
        header = f"P5\n{LEVEL_COUNT * patch_w} {band_h}\n255\n".encode("ascii")
        return header + row * band_h

    def to_dict(self, include_svg: bool = True) -> dict[str, Any]:
        data = {
            "ref_id": self.ref_id, "ticket_id": self.ticket_id,
            "machine_id": self.machine_id, "header_id": self.header_id,
            "signed_level": self.signed_level,
            "signed_tier": tier_id(self.signed_level),
            "batch_id": self.batch_id, "seal": self.seal,
            "reproduced_level": self.reproduced_level(),
            "layers": [layer.__dict__ for layer in self.replay_layers()],
            "pgm_bytes": len(self.pgm()),
        }
        if include_svg:
            data["svg"] = self.svg()
        return data


def issue_reference_sample(ticket: NotarizedTicket,
                           densities: Sequence[float] | None = None
                           ) -> ReferenceGrayFilm:
    """Issue the immutable reference film for a notarized signature."""
    ladder = tuple(densities or ladder_densities())
    ref_id = f"REF-{ticket.ticket_id}"
    seal = seal_digest(kind="reference-sample", ref_id=ref_id,
                       ticket_id=ticket.ticket_id, machine_id=ticket.machine_id,
                       header_id=ticket.header_id, signed_level=ticket.signed_level,
                       densities=ladder)
    return ReferenceGrayFilm(
        ref_id=ref_id, ticket_id=ticket.ticket_id, machine_id=ticket.machine_id,
        header_id=ticket.header_id, signed_level=ticket.signed_level,
        batch_id=ticket.batch_id, densities=ladder, step_d=LEVEL_STEP_D, seal=seal)


class ReferenceRegistry:
    """Archive of issued reference films, retrievable per machine (按机台调出)."""

    def __init__(self) -> None:
        self._films: dict[tuple[str, str], ReferenceGrayFilm] = {}
        self._by_ref: dict[str, ReferenceGrayFilm] = {}

    def add(self, film: ReferenceGrayFilm) -> None:
        key = (film.machine_id, film.header_id)
        if key in self._films:
            raise ValueError(f"reference already issued for {key}")
        self._films[key] = film
        self._by_ref[film.ref_id] = film

    def get(self, machine_id: str, header_id: str) -> ReferenceGrayFilm | None:
        return self._films.get((machine_id, header_id))

    def get_ref(self, ref_id: str) -> ReferenceGrayFilm | None:
        return self._by_ref.get(ref_id)

    def by_machine(self, machine_id: str) -> tuple[ReferenceGrayFilm, ...]:
        return tuple(f for key, f in sorted(self._films.items())
                     if key[0] == machine_id)

    @property
    def films(self) -> tuple[ReferenceGrayFilm, ...]:
        return tuple(f for _, f in sorted(self._films.items()))

    def __len__(self) -> int:
        return len(self._films)


def build_reference_registry(archive: NotaryArchive) -> ReferenceRegistry:
    registry = ReferenceRegistry()
    for ticket in archive.tickets:
        registry.add(issue_reference_sample(ticket))
    return registry


# ---------------------------------------------------------------------------
# Thread-safe sample store and four-hall / 180 ms dispatcher
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SamplePayload:
    svg: str
    pgm: bytes
    gray_strips: tuple[int, ...]


@dataclass(frozen=True)
class SampleDelivery:
    request_id: str
    hall_id: str
    machine_id: str
    header_id: str
    ref_id: str
    signed_level: int
    signed_tier: str
    latency_ms: float
    payload_bytes: int
    correct: bool
    svg: str

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class ReferenceSampleStore:
    """Pre-rendered, thread-safe reference film store.

    All 24 films and their rendered payloads are warmed at construction so
    the button press hot path is an O(1) lookup plus immutable object creation.
    """

    def __init__(self, registry: ReferenceRegistry) -> None:
        self._registry = registry
        self._payloads: dict[str, SamplePayload] = {}
        self._lock = threading.RLock()
        self.prewarm()

    def prewarm(self) -> int:
        with self._lock:
            for film in self._registry.films:
                if film.ref_id not in self._payloads:
                    self._payloads[film.ref_id] = SamplePayload(
                        svg=film.svg(), pgm=film.pgm(),
                        gray_strips=tuple(gray_byte_for_density(d) for d in film.densities))
            return len(self._payloads)

    def payload(self, ref_id: str) -> SamplePayload:
        return self._payloads[ref_id]

    def fetch(self, hall_id: str, machine_id: str, header_id: str,
              request_id: str | None = None) -> SampleDelivery:
        film = self._registry.get(machine_id, header_id)
        if film is None:
            raise KeyError(f"no reference film for machine={machine_id} header={header_id}")
        payload = self._payloads[film.ref_id]
        correct = (film.reproduced_level() == film.signed_level
                   and payload.gray_strips[film.signed_level]
                   == gray_byte_for_density(film.densities[film.signed_level]))
        return SampleDelivery(
            request_id=request_id or f"{hall_id}:{film.ref_id}",
            hall_id=hall_id, machine_id=machine_id, header_id=header_id,
            ref_id=film.ref_id, signed_level=film.signed_level,
            signed_tier=tier_id(film.signed_level), latency_ms=0.0,
            payload_bytes=len(payload.svg.encode("utf-8")) + len(payload.pgm),
            correct=correct, svg=payload.svg)


class SampleDispatcher:
    """Times every sample-button press against the 180 ms budget."""

    def __init__(self, store: ReferenceSampleStore,
                 budget_ms: float = SAMPLE_BUDGET_MS,
                 hall_count: int = CONCURRENT_HALL_COUNT,
                 core_count: int = DEPLOY_CORE_COUNT) -> None:
        self.store = store
        self.budget_ms = budget_ms
        self.hall_count = hall_count
        self.core_count = core_count

    def press(self, hall_id: str, machine_id: str, header_id: str,
              request_id: str | None = None) -> SampleDelivery:
        started = time.perf_counter()
        delivery = self.store.fetch(hall_id, machine_id, header_id, request_id)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return replace(delivery, latency_ms=round(elapsed_ms, 4))

    def run_hall_review(self, rounds: int = 1, presses_per_hall: int = 4,
                        align: bool = True) -> "HallStressReport":
        """Run ``hall_count`` concurrent halls pressing the sample button.

        A barrier aligns the first press of every hall so the measurement
        captures true simultaneous contention on the dual-core target.
        """
        films = self.store._registry.films  # noqa: SLF001 - read-only tuple
        barrier = threading.Barrier(self.hall_count) if align else None
        deliveries: list[SampleDelivery] = []
        per_hall: dict[str, list[float]] = {h: [] for h in HALL_IDS[:self.hall_count]}
        lock = threading.Lock()

        def worker(hall_index: int) -> None:
            hall_id = HALL_IDS[hall_index]
            if barrier is not None:
                barrier.wait()
            for round_index in range(rounds):
                for press_index in range(presses_per_hall):
                    offset = (hall_index * 6 + round_index * 3 + press_index) % len(films)
                    film = films[offset]
                    request_id = f"{hall_id}-r{round_index}-p{press_index}"
                    delivery = self.press(hall_id, film.machine_id, film.header_id, request_id)
                    with lock:
                        deliveries.append(delivery)
                        per_hall[hall_id].append(delivery.latency_ms)

        threads = [threading.Thread(target=worker, args=(h,), daemon=True)
                   for h in range(self.hall_count)]
        started = time.perf_counter()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        wall_ms = (time.perf_counter() - started) * 1000.0

        latencies = sorted(d.latency_ms for d in deliveries)
        n = len(latencies)
        p95 = latencies[min(n - 1, math.ceil(0.95 * n) - 1)] if n else 0.0
        max_ms = max(latencies, default=0.0)
        mean_ms = statistics.mean(latencies) if latencies else 0.0
        all_correct = all(d.correct for d in deliveries)
        per_hall_max = {h: round(max(values), 4) if values else 0.0
                        for h, values in per_hall.items()}
        within_budget = max_ms < self.budget_ms
        return HallStressReport(
            hall_count=self.hall_count, core_count=self.core_count,
            rounds=rounds, presses_per_hall=presses_per_hall, total=n,
            latencies_ms=tuple(round(x, 4) for x in latencies),
            max_latency_ms=round(max_ms, 4), p95_latency_ms=round(p95, 4),
            mean_latency_ms=round(mean_ms, 4), wall_ms=round(wall_ms, 4),
            budget_ms=self.budget_ms, within_budget=within_budget,
            all_correct=all_correct, per_hall_max=per_hall_max,
            passed=within_budget and all_correct and n == self.hall_count * rounds * presses_per_hall)


@dataclass(frozen=True)
class HallStressReport:
    hall_count: int
    core_count: int
    rounds: int
    presses_per_hall: int
    total: int
    latencies_ms: tuple[float, ...]
    max_latency_ms: float
    p95_latency_ms: float
    mean_latency_ms: float
    wall_ms: float
    budget_ms: float
    within_budget: bool
    all_correct: bool
    per_hall_max: dict[str, float]
    passed: bool

    def to_dict(self, include_latencies: bool = False) -> dict[str, Any]:
        data = {
            "hall_count": self.hall_count, "core_count": self.core_count,
            "rounds": self.rounds, "presses_per_hall": self.presses_per_hall,
            "total": self.total, "max_latency_ms": self.max_latency_ms,
            "p95_latency_ms": self.p95_latency_ms,
            "mean_latency_ms": self.mean_latency_ms, "wall_ms": self.wall_ms,
            "budget_ms": self.budget_ms, "within_budget": self.within_budget,
            "all_correct": self.all_correct, "per_hall_max": self.per_hall_max,
            "passed": self.passed,
        }
        if include_latencies:
            data["latencies_ms"] = list(self.latencies_ms)
        return data


# ---------------------------------------------------------------------------
# Frozen ladder tickets, handover dark-tier adjustment, HB-only conversion,
# qualification windows with suspension, and independent-film reconciliation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MeasurementBatch:
    batch_id: str
    machine_id: str
    source: str
    densities: tuple[float, ...]
    note: str = ""


@dataclass(frozen=True)
class LadderTicket:
    ticket_id: str
    machine_id: str
    segment_id: str
    acceptor: str
    batch: MeasurementBatch           # the signed measurement batch, frozen
    covered_tiers: tuple[str, ...]
    seal: str

    def verify_seal(self) -> bool:
        expected = seal_digest(
            kind="ladder-ticket", ticket_id=self.ticket_id,
            machine_id=self.machine_id, segment_id=self.segment_id,
            acceptor=self.acceptor, batch_id=self.batch.batch_id,
            source=self.batch.source, densities=list(self.batch.densities),
            covered=list(self.covered_tiers))
        return hmac_equal(expected, self.seal)


@dataclass(frozen=True)
class TierAdjustment:
    machine_id: str
    tier_index: int
    tier: str
    delta_levels: int
    old_density: float
    new_density: float
    old_batch_id: str
    new_batch_id: str


class MachineRig:
    """Current calibration state of one projector; history is append-only."""

    def __init__(self, machine_id: str, batch: MeasurementBatch) -> None:
        self.machine_id = machine_id
        self._current = batch
        self.history: list[MeasurementBatch] = [batch]
        self.adjustments: list[TierAdjustment] = []

    @property
    def current_batch(self) -> MeasurementBatch:
        return self._current

    def adjust_dark_tier(self, tier_index: int = ADJUSTED_DARK_TIER_INDEX,
                         delta_levels: int = 1,
                         step_d: float = LEVEL_STEP_D,
                         new_batch_id: str | None = None) -> MeasurementBatch:
        old = self._current
        densities = list(old.densities)
        old_density = densities[tier_index]
        new_density = round(old_density + delta_levels * step_d, 9)
        densities[tier_index] = new_density
        new_batch = MeasurementBatch(
            batch_id=new_batch_id or f"{old.batch_id}-ADJ-T{tier_index:02d}",
            machine_id=self.machine_id, source=SOURCE_HANDOVER_ADJUSTED,
            densities=tuple(densities),
            note=f"交班前暗阶 {tier_id(tier_index)} 调整 {delta_levels:+d} 级")
        self._current = new_batch
        self.history.append(new_batch)
        self.adjustments.append(TierAdjustment(
            machine_id=self.machine_id, tier_index=tier_index,
            tier=tier_id(tier_index), delta_levels=delta_levels,
            old_density=old_density, new_density=new_density,
            old_batch_id=old.batch_id, new_batch_id=new_batch.batch_id))
        return new_batch


def high_brightness_derived_ladder(
        *, level_count: int = LEVEL_COUNT, step_d: float = LEVEL_STEP_D,
        bright_d: float = BRIGHT_DENSITY_D, bright_fit_count: int = HB_BRIGHT_FIT_COUNT,
        curvature: float = HB_CURVATURE, seed: int = NOTARY_SEED + 3,
        dn_base: float = 1000.0, dn_scale: float = 3000.0) -> tuple[tuple[float, ...], Calibration]:
    """Derive a full dark ladder from a HIGH-BRIGHTNESS-only affine calibration.

    The instrument response carries a deterministic dark-end curvature, so an
    affine fit using only the bright tiers extrapolates with growing error at
    the dark end. This is exactly the "仅使用由高亮度校准推得的换算值" segment.
    """
    true_density = ladder_densities(level_count, step_d, bright_d)
    rng = random.Random(seed)
    raw_dn = []
    for density in true_density:
        response = (dn_base + dn_scale * density
                    + curvature * 1000.0 * (density - 0.8) ** 2
                    + rng.gauss(0.0, 2.0))
        raw_dn.append(response)
    gain, offset = ols_affine(raw_dn[:bright_fit_count], true_density[:bright_fit_count])
    calibration = Calibration(
        cal_id="cal-high-brightness-only", gain=gain, offset=offset,
        saturated_dn=4095.0)
    derived = tuple(round(calibration.raw_to_density(dn), 9) for dn in raw_dn)
    return derived, calibration


@dataclass(frozen=True)
class QualificationWindow:
    """New sample's qualification coverage against a reference ticket."""

    window_id: str
    side_id: str
    ticket_id: str
    machine_id: str
    segment_id: str
    source: str
    measured: dict[int, float]      # tier index -> measured canonical density
    note: str = ""

    @property
    def covered(self) -> tuple[int, ...]:
        return tuple(sorted(self.measured))

    @property
    def missing_dark_tiers(self) -> tuple[int, ...]:
        return tuple(i for i in range(LEVEL_COUNT) if i not in self.measured)


@dataclass(frozen=True)
class IndependentGrayFilm:
    """Certified independent gray film used as the reconciliation arbiter."""

    film_id: str
    densities: tuple[float, ...]
    seal: str


@dataclass(frozen=True)
class MisjudgedTier:
    tier: str
    side_id: str
    ticket_id: str
    machine_id: str
    segment_id: str
    source: str
    measured_density: float
    truth_density: float
    error_levels: float
    direction: str
    reason: str


@dataclass(frozen=True)
class SideComparison:
    side_id: str
    ticket_id: str
    machine_id: str
    segment_id: str
    source: str
    covered_tiers: tuple[str, ...]
    suspended_tiers: tuple[str, ...]
    order: tuple[str, ...]
    order_diffs: tuple[OrderDiff, ...]
    misjudged: tuple[MisjudgedTier, ...]
    matches_truth_order: bool


@dataclass(frozen=True)
class ReconciliationReport:
    film_id: str | None
    sealed_ticket_id: str
    sealed_matches_film: bool
    sides: tuple[SideComparison, ...]
    suspended_tiers: tuple[str, ...]
    misjudged_tiers: tuple[MisjudgedTier, ...]
    attribution: dict[str, tuple[str, ...]]
    suspended_attribution: dict[str, tuple[str, ...]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "film_id": self.film_id,
            "sealed_ticket_id": self.sealed_ticket_id,
            "sealed_matches_film": self.sealed_matches_film,
            "suspended_tiers": list(self.suspended_tiers),
            "misjudged_tiers": [m.__dict__ for m in self.misjudged_tiers],
            "attribution": {k: list(v) for k, v in self.attribution.items()},
            "suspended_attribution": {k: list(v) for k, v in self.suspended_attribution.items()},
            "sides": [
                {
                    "side_id": s.side_id, "ticket_id": s.ticket_id,
                    "machine_id": s.machine_id, "segment_id": s.segment_id,
                    "source": s.source,
                    "covered_tiers": list(s.covered_tiers),
                    "suspended_tiers": list(s.suspended_tiers),
                    "order": list(s.order),
                    "matches_truth_order": s.matches_truth_order,
                    "order_diffs": [d.__dict__ for d in s.order_diffs],
                    "misjudged": [m.__dict__ for m in s.misjudged],
                }
                for s in self.sides
            ],
        }


def _compare_side(side_id: str, ticket_id: str, machine_id: str, segment_id: str,
                  source: str, measured: Mapping[int, float],
                  truth: Mapping[int, float],
                  misjudge_tol: float) -> SideComparison:
    covered = tuple(sorted(measured))
    covered_ids = tuple(tier_id(i) for i in covered)
    suspended = tuple(tier_id(i) for i in range(LEVEL_COUNT) if i not in measured)
    comparison = compare_orders(truth, measured)
    # compare_orders only covers common keys; both maps here share ``covered``.
    misjudged: list[MisjudgedTier] = []
    for index in covered:
        measured_d = measured[index]
        truth_d = truth[index]
        error_levels = (measured_d - truth_d) / LEVEL_STEP_D
        if abs(error_levels) > misjudge_tol:
            direction = DIRECTION_DARKER if error_levels > 0 else DIRECTION_BRIGHTER
            misjudged.append(MisjudgedTier(
                tier=tier_id(index), side_id=side_id, ticket_id=ticket_id,
                machine_id=machine_id, segment_id=segment_id, source=source,
                measured_density=round(measured_d, 6),
                truth_density=round(truth_d, 6),
                error_levels=round(error_levels, 3), direction=direction,
                reason=(f"{source} 换算在 {tier_id(index)} 较封存真值偏"
                        f"{'暗' if direction == DIRECTION_DARKER else '亮'} "
                        f"{abs(error_levels):.2f} 级")))
    return SideComparison(
        side_id=side_id, ticket_id=ticket_id, machine_id=machine_id,
        segment_id=segment_id, source=source, covered_tiers=covered_ids,
        suspended_tiers=suspended, order=comparison.sample_order,
        order_diffs=comparison.diffs, misjudged=tuple(misjudged),
        matches_truth_order=comparison.identical)


def reconcile_ladders(sealed_ticket: LadderTicket,
                      windows: Sequence[QualificationWindow],
                      film: IndependentGrayFilm | None = None,
                      misjudge_tol_levels: float = MISJUDGE_LEVEL_TOLERANCE
                      ) -> ReconciliationReport:
    """Compare sealed truth vs new qualification windows after the film is in.

    Ordering, misjudged tiers and ticket attribution are all computed on stable
    tier ids (never on presentation position). Tiers absent from a window are
    reported as suspended rather than judged.
    """
    if film is not None:
        truth_densities = film.densities
        film_id = film.film_id
    else:
        truth_densities = sealed_ticket.batch.densities
        film_id = None
    truth_map = {i: d for i, d in enumerate(truth_densities)}
    sealed_map = {i: d for i, d in enumerate(sealed_ticket.batch.densities)}

    sealed_comparison = compare_orders(truth_map, sealed_map)
    sealed_matches_film = sealed_comparison.identical and (
        film is None or all(abs(sealed_ticket.batch.densities[i] - film.densities[i]) < 1e-6
                            for i in range(LEVEL_COUNT)))

    sides: list[SideComparison] = [
        _compare_side("sealed-frozen-batch", sealed_ticket.ticket_id,
                      sealed_ticket.machine_id, sealed_ticket.segment_id,
                      sealed_ticket.batch.source, sealed_map, truth_map,
                      misjudge_tol_levels)
    ]
    suspended_set: set[str] = set()
    attribution: dict[str, list[str]] = {}
    suspended_attribution: dict[str, list[str]] = {}
    all_misjudged: list[MisjudgedTier] = []

    for window in windows:
        side = _compare_side(window.side_id, window.ticket_id, window.machine_id,
                             window.segment_id, window.source, window.measured,
                             truth_map, misjudge_tol_levels)
        sides.append(side)
        for tier in side.suspended_tiers:
            suspended_set.add(tier)
            suspended_attribution.setdefault(tier, []).append(window.ticket_id)
        for finding in side.misjudged:
            all_misjudged.append(finding)
            attribution.setdefault(finding.tier, []).append(finding.ticket_id)

    return ReconciliationReport(
        film_id=film_id, sealed_ticket_id=sealed_ticket.ticket_id,
        sealed_matches_film=sealed_matches_film, sides=tuple(sides),
        suspended_tiers=tuple(sorted(suspended_set)),
        misjudged_tiers=tuple(all_misjudged),
        attribution={k: tuple(v) for k, v in sorted(attribution.items())},
        suspended_attribution={k: tuple(v) for k, v in sorted(suspended_attribution.items())})


@dataclass(frozen=True)
class HandoverScenario:
    old_ticket: LadderTicket
    rig: MachineRig
    hb_ticket: LadderTicket
    hb_calibration: Calibration
    partial_window: QualificationWindow
    hb_window: QualificationWindow
    film: IndependentGrayFilm
    report: ReconciliationReport
    batch_drift: OrderComparison
    checks: dict[str, bool]

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": self.checks,
            "old_ticket": {
                "ticket_id": self.old_ticket.ticket_id,
                "machine_id": self.old_ticket.machine_id,
                "segment_id": self.old_ticket.segment_id,
                "acceptor": self.old_ticket.acceptor,
                "batch_id": self.old_ticket.batch.batch_id,
                "source": self.old_ticket.batch.source,
                "seal_valid": self.old_ticket.verify_seal(),
                "densities": list(self.old_ticket.batch.densities),
            },
            "adjustment": [a.__dict__ for a in self.rig.adjustments],
            "current_batch_id": self.rig.current_batch.batch_id,
            "hb_calibration": {"cal_id": self.hb_calibration.cal_id,
                               "gain": self.hb_calibration.gain,
                               "offset": self.hb_calibration.offset},
            "film": {"film_id": self.film.film_id, "seal": self.film.seal},
            "batch_drift": {
                "ref_order": list(self.batch_drift.ref_order),
                "sample_order": list(self.batch_drift.sample_order),
                "diffs": [d.__dict__ for d in self.batch_drift.diffs],
            },
            "reconciliation": self.report.to_dict(),
        }


def build_handover_scenario(seed: int = NOTARY_SEED + 4) -> HandoverScenario:
    """Construct the full shift-handover / HB-only / independent-film story."""
    canonical = ladder_densities()

    # 1) Acceptor-signed old ladder ticket frozen to the original batch A.
    old_batch = MeasurementBatch(
        batch_id="MB-M01-A", machine_id="PJ-01", source=SOURCE_FULL_LADDER,
        densities=canonical, note="验收人签认的原测量批（全色阶直读）")
    old_ticket = LadderTicket(
        ticket_id="LT-M01-OLD", machine_id="PJ-01", segment_id="SEG-MAIN",
        acceptor="ACCEPTOR-WANG", batch=old_batch, covered_tiers=TIER_IDS,
        seal=seal_digest(kind="ladder-ticket", ticket_id="LT-M01-OLD",
                         machine_id="PJ-01", segment_id="SEG-MAIN",
                         acceptor="ACCEPTOR-WANG", batch_id="MB-M01-A",
                         source=SOURCE_FULL_LADDER, densities=list(canonical),
                         covered=list(TIER_IDS)))

    # 2) Same projector adjusts one dark tier before handover -> current batch B.
    rig = MachineRig("PJ-01", old_batch)
    rig.adjust_dark_tier(ADJUSTED_DARK_TIER_INDEX, delta_levels=1,
                         new_batch_id="MB-M01-B")

    # 3) Another segment uses only the high-brightness-derived conversion.
    hb_densities, hb_cal = high_brightness_derived_ladder(seed=seed)
    hb_batch = MeasurementBatch(
        batch_id="MB-HB-ONLY", machine_id="PJ-02",
        source=SOURCE_HB_EXTRAPOLATION, densities=hb_densities,
        note="仅采用高亮度校准推得的仿射换算，暗段为外推值")
    hb_ticket = LadderTicket(
        ticket_id="LT-HB-01", machine_id="PJ-02", segment_id="SEG-HB",
        acceptor="CAL-02", batch=hb_batch, covered_tiers=TIER_IDS,
        seal=seal_digest(kind="ladder-ticket", ticket_id="LT-HB-01",
                         machine_id="PJ-02", segment_id="SEG-HB",
                         acceptor="CAL-02", batch_id="MB-HB-ONLY",
                         source=SOURCE_HB_EXTRAPOLATION, densities=list(hb_densities),
                         covered=list(TIER_IDS)))

    # 4) The new sample on PJ-01 only overlaps L00..L09: dark tiers missing.
    partial_measured = {
        i: rig.current_batch.densities[i]
        for i in range(ADJUSTED_DARK_TIER_INDEX)  # 0..9
    }
    partial_window = QualificationWindow(
        window_id="QW-NS-M01", side_id="new-sample-NS-M01",
        ticket_id=old_ticket.ticket_id, machine_id="PJ-01",
        segment_id="SEG-MAIN", source=SOURCE_HANDOVER_ADJUSTED,
        measured=partial_measured,
        note="新试样暗端无重叠，L10/L11 挂起")

    # 5) The HB segment window carries the extrapolated full dark ladder.
    hb_window = QualificationWindow(
        window_id="QW-SEG-HB", side_id="segment-SEG-HB",
        ticket_id=hb_ticket.ticket_id, machine_id="PJ-02",
        segment_id="SEG-HB", source=SOURCE_HB_EXTRAPOLATION,
        measured={i: d for i, d in enumerate(hb_densities)},
        note="高亮度校准外推的新资格窗")

    # 6) Independent gray film is supplemented as certified full-range truth.
    film = IndependentGrayFilm(
        film_id="GF-INDEP-01", densities=canonical,
        seal=seal_digest(kind="independent-gray-film", film_id="GF-INDEP-01",
                         densities=list(canonical)))

    report = reconcile_ladders(old_ticket, [partial_window, hb_window], film)
    batch_drift = compare_orders(
        {i: d for i, d in enumerate(old_ticket.batch.densities)},
        {i: d for i, d in enumerate(rig.current_batch.densities)})

    hb_misjudged_tiers = {m.tier for m in report.misjudged_tiers
                          if m.ticket_id == hb_ticket.ticket_id}
    adjusted_diff_tiers = {d.tier for d in batch_drift.diffs}
    checks = {
        "old_ticket_seal_valid": old_ticket.verify_seal(),
        "old_batch_frozen_to_a": old_ticket.batch.batch_id == "MB-M01-A"
        and old_ticket.batch.densities == canonical,
        "old_batch_unchanged_after_adjustment":
            old_ticket.batch.densities == ladder_densities(),
        "one_dark_tier_adjusted":
            len(rig.adjustments) == 1
            and rig.adjustments[0].tier == tier_id(ADJUSTED_DARK_TIER_INDEX)
            and abs(rig.current_batch.densities[ADJUSTED_DARK_TIER_INDEX]
                    - (canonical[ADJUSTED_DARK_TIER_INDEX] + LEVEL_STEP_D)) < 1e-9,
        "adjustment_visible_in_ordering":
            tier_id(ADJUSTED_DARK_TIER_INDEX) in adjusted_diff_tiers,
        "missing_dark_overlap_suspended":
            report.suspended_tiers == (tier_id(ADJUSTED_DARK_TIER_INDEX),
                                       tier_id(ADJUSTED_DARK_TIER_INDEX + 1)),
        "suspension_attributed_to_old_ticket":
            report.suspended_attribution.get(tier_id(ADJUSTED_DARK_TIER_INDEX))
            == (old_ticket.ticket_id,),
        "sealed_truth_matches_independent_film": report.sealed_matches_film,
        "hb_segment_has_misjudged_dark_tiers":
            bool(hb_misjudged_tiers & {tier_id(i) for i in range(9, LEVEL_COUNT)}),
        "hb_misjudgment_attributed":
            all(report.attribution.get(t) == (hb_ticket.ticket_id,)
                for t in hb_misjudged_tiers),
    }
    return HandoverScenario(
        old_ticket=old_ticket, rig=rig, hb_ticket=hb_ticket,
        hb_calibration=hb_cal, partial_window=partial_window,
        hb_window=hb_window, film=film, report=report,
        batch_drift=batch_drift, checks=checks)


# ---------------------------------------------------------------------------
# Facade: the projector blind-sign module mounted on the comparison bench
# ---------------------------------------------------------------------------

class BlindSignBench:
    """One-stop facade for the projector grayscale blind-signature module."""

    def __init__(self, archive: NotaryArchive | None = None) -> None:
        self.archive = archive or build_notary_archive()
        self.registry = build_reference_registry(self.archive)
        self.store = ReferenceSampleStore(self.registry)
        self.dispatcher = SampleDispatcher(self.store)
        self._handover: HandoverScenario | None = None
        self._handover_lock = threading.Lock()

    # -- 24 notarized tickets ------------------------------------------------
    def notary_state(self) -> dict[str, Any]:
        return {
            "ticket_count": len(self.archive),
            "machines": list(MACHINE_IDS), "headers": list(HEADER_IDS),
            "seats": list(SEAT_IDS), "halls": list(HALL_IDS),
            "core_count": DEPLOY_CORE_COUNT,
            "zero_diff_sessions": ZERO_DIFF_SESSIONS,
            "zero_diff_limit_levels": ZERO_DIFF_LIMIT_LEVELS,
            "sample_budget_ms": SAMPLE_BUDGET_MS,
            "seals_valid": self.archive.seals_valid(),
            "archive": self.archive.to_dict(),
        }

    # -- scramble + exact pass list -----------------------------------------
    def audit(self, seed: int = 0,
              tolerance: float = PASS_LEVEL_TOLERANCE) -> AuditReport:
        return verify_trial(scramble_trial(self.archive, seed), self.archive, tolerance)

    # Aliases used by callers that prefer the workflow vocabulary.
    def scramble_and_verify(self, seed: int = 0) -> AuditReport:
        return self.audit(seed)

    def run_blind_audit(self, seed: int = 0) -> AuditReport:
        return self.audit(seed)

    def run_scramble_stress(self, seeds: Sequence[int] = range(100)
                            ) -> ScrambleStressReport:
        seed_tuple = tuple(seeds)
        reports = [self.audit(seed) for seed in seed_tuple]
        bad = tuple(r.seed for r in reports if not r.exact_match)
        return ScrambleStressReport(
            seeds=seed_tuple, runs=len(seed_tuple),
            exact_matches=sum(1 for r in reports if r.exact_match),
            all_exact=not bad, bad_seeds=bad,
            canonical_pass_keys=reports[0].pass_keys if reports else ())

    # -- zero-difference control --------------------------------------------
    def zero_diff_control(self, sessions: int = ZERO_DIFF_SESSIONS,
                          seed: int = NOTARY_SEED + 1) -> ZeroDiffReport:
        return run_zero_diff_control(sessions=sessions, seed=seed)

    def run_zero_diff_control(self, sessions: int = ZERO_DIFF_SESSIONS,
                              seed: int = NOTARY_SEED + 1) -> ZeroDiffReport:
        return self.zero_diff_control(sessions, seed)

    def check_zero_difference(self, sessions: int = ZERO_DIFF_SESSIONS,
                               seed: int = NOTARY_SEED + 1) -> ZeroDiffReport:
        return self.zero_diff_control(sessions, seed)

    # -- bias probe ----------------------------------------------------------
    def bias_probe(self, dark_shift_levels: float = DARK_SHIFT_PROBE_LEVELS,
                    runs: int = PROBE_SEED_COUNT) -> BiasProbeReport:
        return run_independent_bias_probe(dark_shift_levels, runs=runs)

    def probe_dark_sample(self) -> BiasProbeReport:
        return self.bias_probe(DARK_SHIFT_PROBE_LEVELS)

    def detect_sample_bias(self, reference_densities: Sequence[float],
                            sample_densities: Sequence[float]) -> BiasVerdict:
        return detect_projection_bias(reference_densities, sample_densities)

    # -- seat-change bias study ---------------------------------------------
    def seat_bias_study(self) -> SeatBiasReport:
        return run_seat_bias_study(self.archive)

    # -- reference samples ---------------------------------------------------
    def reference(self, machine_id: str, header_id: str) -> ReferenceGrayFilm | None:
        return self.registry.get(machine_id, header_id)

    def references_by_machine(self, machine_id: str) -> tuple[ReferenceGrayFilm, ...]:
        return self.registry.by_machine(machine_id)

    def replay_reference(self, machine_id: str, header_id: str) -> dict[str, Any]:
        film = self.registry.get(machine_id, header_id)
        if film is None:
            raise KeyError(f"no reference for {machine_id}/{header_id}")
        return {"film": film.to_dict(), "reproduced_level": film.reproduced_level(),
                "fidelity_ok": film.reproduced_level() == film.signed_level}

    # -- handover / reconciliation ------------------------------------------
    def handover(self) -> HandoverScenario:
        if self._handover is None:
            with self._handover_lock:
                if self._handover is None:
                    self._handover = build_handover_scenario()
        return self._handover

    def handover_report(self) -> dict[str, Any]:
        return self.handover().to_dict()

    def reconcile(self) -> ReconciliationReport:
        return self.handover().report

    # -- concurrent sampling ------------------------------------------------
    def sample(self, hall_id: str, machine_id: str, header_id: str,
               request_id: str | None = None) -> SampleDelivery:
        return self.dispatcher.press(hall_id, machine_id, header_id, request_id)

    def press_sample_button(self, hall_id: str, machine_id: str, header_id: str,
                            request_id: str | None = None) -> SampleDelivery:
        return self.sample(hall_id, machine_id, header_id, request_id)

    def four_hall_stress(self, rounds: int = 1,
                         presses_per_hall: int = 4) -> HallStressReport:
        return self.dispatcher.run_hall_review(rounds=rounds,
                                               presses_per_hall=presses_per_hall)

    def run_four_hall_review(self, rounds: int = 1,
                             presses_per_hall: int = 4) -> HallStressReport:
        return self.four_hall_stress(rounds, presses_per_hall)

    # -- whole-contract acceptance summary ----------------------------------
    def acceptance_summary(self, scramble_seeds: int = 100) -> dict[str, Any]:
        stress = self.run_scramble_stress(range(scramble_seeds))
        control = self.zero_diff_control()
        bias = self.bias_probe()
        seat = self.seat_bias_study()
        handover = self.handover()
        stress_halls = self.four_hall_stress(presses_per_hall=4)
        replay_ok = all(f.reproduced_level() == f.signed_level
                        for f in self.registry.films)
        criteria = {
            "notary_count_24": len(self.archive) == NOTARY_TICKET_COUNT,
            "notary_seals_valid": self.archive.seals_valid(),
            "scramble_pass_list_exact_24": stress.all_exact
            and len(stress.canonical_pass_keys) == NOTARY_TICKET_COUNT,
            "zero_diff_mean_below_quarter_level": control.passed
            and control.mean_abs_diff < ZERO_DIFF_LIMIT_LEVELS,
            "dark_one_level_detected_stably": bias.passed,
            "seat_bias_offaxis_detected_and_corrected": seat.corrected_exact
            and seat.flagged_seats == ("SEAT-4",),
            "reference_replay_fidelity": replay_ok,
            "handover_checks_all_true": all(handover.checks.values()),
            "four_hall_sample_within_180ms": stress_halls.passed,
        }
        return {
            "criteria": criteria,
            "all_pass": all(criteria.values()),
            "metrics": {
                "scramble_runs": stress.runs,
                "scramble_exact_matches": stress.exact_matches,
                "zero_diff": control.to_dict(),
                "bias": bias.to_dict(),
                "seat_bias": seat.to_dict(),
                "handover_checks": handover.checks,
                "hall_stress": stress_halls.to_dict(),
            },
        }


# Module-level convenience constructors / checks (hedge for direct imports).
def build_blind_sign_bench(archive: NotaryArchive | None = None) -> BlindSignBench:
    return BlindSignBench(archive)


build_bench = build_blind_sign_bench
build_blind_sign_module = build_blind_sign_bench
ProjectorBlindSignModule = BlindSignBench
BlindSignModule = BlindSignBench
BlindSignatureBench = BlindSignBench
