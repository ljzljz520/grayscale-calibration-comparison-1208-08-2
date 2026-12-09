"""Application services: calibration switching, rescaling comparison, blind verdicts."""

from __future__ import annotations

from .fixtures import UPDATED_CAL_ID, build_blind, build_swatches, updated_calibrations
from .blind_sign import BlindSignBench, build_blind_sign_bench
from .models import (BlindReading, ListRevision, RankedSet, SampleList, Swatch,
                     TIE_TOLERANCE_D, build_sample_list, compare_blind_pair,
                     rank_swatches, republish_after_calibration)
from .units import from_density


class ReferenceError(AssertionError):
    pass


class GrayCardService:
    """In-memory application state used by the web UI and the test suite."""

    def __init__(self) -> None:
        self._base_swatches: list[Swatch] = build_swatches()
        self._swatches: list[Swatch] = [s for s in self._base_swatches]
        self._cal_id = "cal-batch-A"
        self._lists: dict[str, SampleList] = {}
        first = build_sample_list("list-001", self._cal_id,
                                  rank_swatches(self._swatches), self._swatches)
        self._lists[first.list_id] = first
        self._revisions: list[ListRevision] = []
        self.blind: dict[str, list[BlindReading]] = build_blind()
        # Projector grayscale blind-signature module (24 notarized tickets,
        # zero-diff control, scramble audit, reference samples, handover
        # reconciliation and the four-hall sample dispatcher).
        self.blind_sign: BlindSignBench = build_blind_sign_bench()

    # -- calibrated set ----------------------------------------------------
    @property
    def swatches(self) -> list[Swatch]:
        return self._swatches

    def ranked(self) -> RankedSet:
        return rank_swatches(self._swatches)

    def calibration_id(self) -> str:
        return self._cal_id

    def display_values(self, unit: str) -> dict[str, tuple[float, float]]:
        """Render both observations of every swatch in one display unit.

        Canonical densities never change here, so the ranking computed from
        them is identical regardless of which unit is displayed. The
        density-native record has no calibration and therefore has no raw-dn
        representation; it renders as NaN in that unit.
        """
        out = {}
        for s in self._swatches:
            vals = []
            for d, cal in zip(s.canonical(), s.cals):
                if unit == "raw_dn" and cal is None:
                    vals.append(float("nan"))
                else:
                    vals.append(from_density(d, unit, cal))
            out[s.swatch_id] = tuple(vals)
        return out

    def apply_calibration_b(self) -> ListRevision:
        """Switch every swatch to calibration batch B and republish incrementally."""
        new_cals = updated_calibrations()
        old_list = self.latest_list()

        # Each swatch looks up its own recalibration keyed per swatch. The
        # density-native record needs no calibration; only the raw-dn record
        # is re-mapped through batch B.
        recalibrated = []
        for i, s in enumerate(self._base_swatches):
            key = f"cal-batch-A#swatch-{i:02d}"
            updated = new_cals[key]
            recalibrated.append(Swatch(
                swatch_id=s.swatch_id, name=s.name,
                observations=s.observations,
                cals=(None, updated),
                step_interval=s.step_interval,
            ))
        self._swatches = recalibrated
        self._cal_id = UPDATED_CAL_ID

        new_ranked = self.ranked()
        new_list = build_sample_list(
            f"list-{len(self._lists) + 1:03d}", self._cal_id,
            new_ranked, self._swatches,
        )
        revision = republish_after_calibration(new_list, old_list)
        self._revisions.append(revision)
        self._lists[new_list.list_id] = new_list

        # Ranks only republish where membership or values actually moved.
        assert all(e.swatch_id in {s.swatch_id for s in self._swatches}
                   for e in revision.changed_entries)
        return revision

    def reset_calibration(self) -> None:
        self._swatches = [s for s in self._base_swatches]
        self._cal_id = "cal-batch-A"

    # -- the global-rescale counterexample ---------------------------------
    def global_scale_rerank(self, factor: float = 1.07) -> list[tuple[str, float]]:
        """Naive handling of a unit + calibration-batch change: convert every
        raw code value with one global multiplier and ignore the per-swatch
        affine offsets that batch B actually specifies.

        The correct path re-maps each raw reading through that swatch's own
        (gain, offset); dropping the offsets leaves a per-swatch residual. For
        the true-tie pair the two residuals differ (their batch-A offsets
        differ), so the equal-brightness swatches get pushed apart and the
        naive pipeline hands them different ranks.
        """
        new_cals = updated_calibrations()
        out: list[tuple[str, float]] = []
        for i, s in enumerate(self._base_swatches):
            key = f"cal-batch-A#swatch-{i:02d}"
            batch_b = new_cals[key]
            base_cal = s.cals[1]
            raw_dn = s.observations[1].value
            # correct batch-B density would be: batch_b.raw_to_density(raw_dn)
            naive = factor * base_cal.gain * raw_dn  # offset term dropped
            residual = batch_b.offset - base_cal.offset
            out.append((s.swatch_id, naive + residual))
        return out

    def global_scale_tie_broken(self, factor: float = 1.07) -> bool:
        scaled = dict(self.global_scale_rerank(factor))
        a, b = "G10", "G11"  # the known equal-brightness pair
        return abs(scaled[a] - scaled[b]) > TIE_TOLERANCE_D

    # -- blind set ----------------------------------------------------------
    def blind_verdict(self, left_id: str, right_id: str):
        return compare_blind_pair(self.blind[left_id], self.blind[right_id])

    def blind_matrix(self) -> dict[str, dict[str, list[dict]]]:
        ids = sorted(self.blind)
        matrix: dict[str, dict[str, list[dict]]] = {}
        for a in ids:
            matrix[a] = {}
            for b in ids:
                if a == b:
                    continue
                matrix[a][b] = [v.__dict__.copy()
                                for v in compare_blind_pair(self.blind[a],
                                                            self.blind[b])]
        return matrix

    # -- sample lists -------------------------------------------------------
    def latest_list(self) -> SampleList:
        return self._lists[sorted(self._lists)[-1]]

    def get_list(self, list_id: str) -> SampleList:
        return self._lists[list_id]

    def list_versions(self) -> list[str]:
        return sorted(self._lists)

    @property
    def revisions(self) -> list[ListRevision]:
        return self._revisions

    # -- reference checks ---------------------------------------------------
    def assert_reference_intervals(self) -> None:
        """Both observations, back in canonical units, must satisfy every
        reference interval across adjacent tone steps (ties excluded)."""
        ranked = self.ranked()
        for step in ranked.steps:
            if step.tied:
                continue
            if not step.inside_interval:
                raise ReferenceError(
                    f"step {step.lower_swatch_id}->{step.upper_swatch_id} "
                    f"= {step.step_d:.4f} outside {step.interval}")

    def assert_tie_intact(self) -> None:
        ranked = self.ranked()
        ties = [set(g) for g in ranked.tie_groups]
        if {"G10", "G11"} not in ties:
            raise ReferenceError(f"equal-brightness pair misjudged, ties={ties}")
        for group in ties:
            ds = [ranked.densities[s] for s in group]
            if max(ds) - min(ds) > TIE_TOLERANCE_D:
                raise ReferenceError("tie group exceeds tolerance")

    # -- projector grayscale blind-sign module -----------------------------
    def blind_sign_state(self) -> dict:
        return self.blind_sign.notary_state()

    def blind_sign_audit(self, seed: int = 0) -> dict:
        return self.blind_sign.audit(seed).to_dict()

    def blind_sign_scramble_stress(self, seeds: int = 100) -> dict:
        return self.blind_sign.run_scramble_stress(range(seeds)).to_dict()

    def blind_zero_diff(self, sessions: int = 200, seed: int | None = None) -> dict:
        kwargs = {"sessions": sessions}
        if seed is not None:
            kwargs["seed"] = seed
        return self.blind_sign.zero_diff_control(**kwargs).to_dict()

    def blind_bias_probe(self) -> dict:
        return self.blind_sign.bias_probe().to_dict()

    def blind_seat_bias(self) -> dict:
        return self.blind_sign.seat_bias_study().to_dict()

    def blind_reconciliation(self) -> dict:
        return self.blind_sign.handover_report()

    def blind_sample(self, hall_id: str, machine_id: str, header_id: str,
                     request_id: str | None = None) -> dict:
        return self.blind_sign.sample(hall_id, machine_id, header_id,
                                      request_id).to_dict()

    def blind_hall_stress(self, rounds: int = 1, presses_per_hall: int = 4) -> dict:
        return self.blind_sign.four_hall_stress(rounds, presses_per_hall).to_dict()
