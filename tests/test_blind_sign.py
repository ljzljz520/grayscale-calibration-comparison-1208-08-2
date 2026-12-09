"""Acceptance tests for the projector grayscale blind-signature module.

Every numeric contract from the task brief is exercised here:
  * 24 notarized blind signatures (2 machines x 12 headers);
  * 200-session zero-difference control with mean gap < 0.25 level;
  * stable detection of an independent sample exactly one level darker;
  * scramble of order / header codes / seats -> pass list identical to the
    24 notarized tickets under canonical (machine, header, level) comparison;
  * issued reference films reproduce the signed last visible level;
  * old ladder ticket freezes its batch, dark-tier adjustment is isolated to
    the current batch, missing dark overlap suspends the tier, and the
    independent-film reconciliation reports ordering / misjudged tiers /
    ticket attribution;
  * four concurrent halls receive the correct reference within 180 ms.
"""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from graycard.core.blind_sign import (
    HALL_IDS, LEVEL_COUNT, MACHINE_IDS, HEADER_IDS, NOTARY_TICKET_COUNT,
    SAMPLE_BUDGET_MS, ZERO_DIFF_LIMIT_LEVELS, BlindSignBench,
    analyze_seat_bias, build_handover_scenario, build_notary_archive,
    build_reference_registry, build_shifted_sample, compare_orders,
    detect_projection_bias, evaluate_level_pairs, run_independent_bias_probe,
    run_seat_bias_study, run_zero_diff_control, scramble_trial, verify_trial,
    tier_id,
)
from graycard.core.service import GrayCardService
from graycard.web.server import Handler


@pytest.fixture(scope="module")
def bench():
    return BlindSignBench()


# ---------------------------------------------------------------------------
# 24 notarized blind signatures
# ---------------------------------------------------------------------------

def test_archive_contains_exactly_24_tickets(bench):
    assert len(bench.archive) == NOTARY_TICKET_COUNT == 24
    assert len(MACHINE_IDS) * len(HEADER_IDS) == 24
    assert {t.machine_id for t in bench.archive.tickets} == set(MACHINE_IDS)
    assert {t.header_id for t in bench.archive.tickets} == set(HEADER_IDS)
    # every machine/header pair has exactly one ticket
    keys = [(t.machine_id, t.header_id) for t in bench.archive.tickets]
    assert len(set(keys)) == 24
    assert bench.archive.seals_valid() is True


def test_notary_seal_tamper_is_detected(bench):
    ticket = bench.archive.tickets[0]
    from dataclasses import replace
    tampered = replace(ticket, seal="0" * len(ticket.seal))
    assert tampered.verify_seal() is False
    assert ticket.verify_seal() is True


def test_alias_modules_expose_same_facade():
    import graycard.core.blind_signature as bs1
    import graycard.core.projector as bs2
    import graycard.core.projector_blind as bs3
    for module in (bs1, bs2, bs3):
        assert module.BlindSignBench is BlindSignBench
        assert module.build_blind_sign_bench is not None


def test_service_mounts_the_blind_sign_module():
    svc = GrayCardService()
    assert isinstance(svc.blind_sign, BlindSignBench)
    assert len(svc.blind_sign.archive) == 24
    report = svc.blind_sign_audit(seed=3)
    assert report["exact_match"] is True
    assert report["passed"] == 24


# ---------------------------------------------------------------------------
# Scramble order / header codes / seats -> exact pass list
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("seed", [0, 1, 7, 42, 12345, 20261209])
def test_scrambled_audit_matches_notary_exactly(bench, seed):
    report = bench.audit(seed)
    assert report.total == 24
    assert report.passed == 24
    assert report.failed == 0
    assert report.exact_match is True
    assert report.pass_keys == report.notary_keys == bench.archive.canonical_records()
    # the canonical list is ordered by real machine then header, not slot
    machines = [k[1] for k in report.pass_keys]
    assert machines == sorted(machines)


def test_scramble_stress_all_seeds_exact(bench):
    stress = bench.run_scramble_stress(range(50))
    assert stress.runs == 50
    assert stress.exact_matches == 50
    assert stress.all_exact is True
    assert stress.bad_seeds == ()
    assert len(stress.canonical_pass_keys) == 24


def test_scramble_actually_permutes_all_three_dimensions(bench):
    archive = bench.archive
    canonical_order = tuple(t.ticket_id for t in sorted(archive.tickets, key=lambda t: t.seq))
    orders = {scramble_trial(archive, seed).order for seed in range(20)}
    assert len(orders) > 1                       # presentation order is shuffled
    assert canonical_order not in orders or len(orders) > 1

    trial = scramble_trial(archive, seed=11)
    assert len(trial.header_code_map) == len(HEADER_IDS) == 12
    assert len(trial.machine_code_map) == len(MACHINE_IDS) == 2
    # each anonymous header code hides one header shared by two machines
    code_usage: dict[str, int] = {}
    seat_counts: dict[str, int] = {}
    for slot in trial.slots:
        code_usage[slot.header_code] = code_usage.get(slot.header_code, 0) + 1
        seat_counts[slot.seat_id] = seat_counts.get(slot.seat_id, 0) + 1
    assert set(code_usage.values()) == {2}
    assert sum(seat_counts.values()) == 24
    assert all(count == 6 for count in seat_counts.values())  # balanced 4 seats


def test_pass_list_is_invariant_under_rescrambling(bench):
    keys = {bench.audit(seed).pass_keys for seed in range(30)}
    assert len(keys) == 1
    assert keys.pop() == bench.archive.canonical_records()


def test_verification_catches_a_rating_tamper(bench):
    target = bench.archive.tickets[5]
    trial = scramble_trial(bench.archive, seed=3,
                           rating_overrides={target.ticket_id: target.signed_level + 1})
    report = verify_trial(trial, bench.archive)
    assert report.exact_match is False
    assert report.failed == 1
    failed = next(e for e in report.entries if e.status == "fail")
    assert failed.ticket_id == target.ticket_id
    assert failed.delta_levels == 1.0
    assert "相差" in failed.reason


def test_verification_rejects_sealed_link_mismatch(bench):
    trial = scramble_trial(bench.archive, seed=0)
    slots = list(trial.slots)
    slots[0] = type(slots[0])(**{**slots[0].__dict__, "ticket_id": "NB-999"})
    with pytest.raises(ValueError):
        verify_trial(type(trial)(**{**trial.__dict__, "slots": tuple(slots)}),
                     bench.archive)


# ---------------------------------------------------------------------------
# Zero-difference control: 200 sessions, mean gap < quarter level
# ---------------------------------------------------------------------------

def test_zero_diff_control_200_sessions_under_quarter_level():
    report = run_zero_diff_control(sessions=200, seed=20261209 + 1)
    assert report.sessions == 200
    assert len(report.sessions_data) == 200
    assert abs(report.mean_diff) < ZERO_DIFF_LIMIT_LEVELS == 0.25
    assert report.mean_abs_diff < 0.25
    assert report.passed is True


@pytest.mark.parametrize("seed", range(25))
def test_zero_diff_control_robust_across_seeds(seed):
    report = run_zero_diff_control(sessions=200, seed=1000 + seed)
    assert abs(report.mean_diff) < 0.25, seed
    assert report.mean_abs_diff < 0.25, seed
    assert report.passed


def test_zero_diff_without_jitter_is_perfect_identity():
    report = run_zero_diff_control(sessions=200, seed=1, jitter_prob=0.0)
    assert report.mean_diff == 0.0
    assert report.mean_abs_diff == 0.0
    assert report.max_abs_diff == 0
    assert report.passed


def test_evaluate_level_pairs_statistics():
    ok = evaluate_level_pairs([0, 1, 0], [0, 0, 1])
    assert ok.mean_diff == pytest.approx(0.0)
    assert ok.mean_abs_diff == pytest.approx(2 / 3)
    assert ok.passed is True
    biased = evaluate_level_pairs([1] * 200, [0] * 200)
    assert biased.mean_diff == 1.0
    assert biased.passed is False
    with pytest.raises(ValueError):
        evaluate_level_pairs([1], [1, 2])


def test_bench_zero_diff_matches_contract(bench):
    report = bench.zero_diff_control()
    assert report.sessions == 200
    assert report.passed


# ---------------------------------------------------------------------------
# True one-level-darker independent sample
# ---------------------------------------------------------------------------

def test_dark_one_level_sample_detected_stably():
    report = run_independent_bias_probe(dark_shift_levels=1.0, runs=24)
    assert report.runs == 24
    assert report.direction_counts == {"darker": 24, "brighter": 0, "none": 0}
    assert report.stable_dark is True
    assert report.passed is True
    assert abs(report.mean_estimated_shift - 1.0) < 0.25
    assert report.min_estimated_shift > 0.75


def test_darker_direction_and_magnitude_from_ladder_alignment():
    ref = build_notary_archive()  # just to keep imports honest; ladder below
    from graycard.core.blind_sign import ladder_densities
    reference = ladder_densities()
    sample, _ = build_shifted_sample(reference, shift_levels=1.0, seed=7)
    verdict = detect_projection_bias(reference, sample)
    assert verdict.direction == "darker"
    assert abs(verdict.shift_levels - 1.0) < 0.1
    assert verdict.delta_density == pytest.approx(0.12, abs=0.01)
    assert verdict.consistency == 1.0


def test_brighter_and_zero_shift_classification():
    from graycard.core.blind_sign import ladder_densities
    ref = ladder_densities()
    darker = detect_projection_bias(ref, tuple(d - 0.12 for d in ref))
    assert darker.direction == "brighter"
    same = detect_projection_bias(ref, ref)
    assert same.direction == "none"
    assert same.shift_levels == 0.0


def test_threshold_pick_mapping_darker_means_smaller_index():
    from graycard.core.blind_sign import bias_from_threshold_picks
    verdict = bias_from_threshold_picks([7, 8, 6, 9], [6, 7, 5, 8])
    # every observed last index is one smaller -> projection is one level darker
    assert verdict.direction == "darker"
    assert verdict.shift_levels == 1.0


def test_bench_bias_probe_end_to_end(bench):
    report = bench.bias_probe()
    assert report.passed is True
    assert report.direction_counts["darker"] == report.runs


# ---------------------------------------------------------------------------
# Seat-change bias study
# ---------------------------------------------------------------------------

def test_seat_bias_study_detects_and_corrects_offaxis_seat():
    report = run_seat_bias_study()
    assert len(report.stats) == 4
    by_seat = {s.seat_id: s for s in report.stats}
    assert by_seat["SEAT-4"].mean_delta_levels == 1.0
    assert by_seat["SEAT-4"].flagged is True
    assert report.flagged_seats == ("SEAT-4",)
    assert report.corrected_exact is True
    assert report.corrected_mismatches == 0


def test_analyze_seat_bias_clean_panel():
    obs = [("SEAT-1", 7, 7), ("SEAT-2", 7, 7),
           ("SEAT-3", 8, 7), ("SEAT-4", 9, 7)] * 4
    report = analyze_seat_bias(obs, flag_levels=0.5)
    assert report.flagged_seats == ("SEAT-3", "SEAT-4")
    assert report.corrected_exact is True


# ---------------------------------------------------------------------------
# Issued reference samples replay the signed last level
# ---------------------------------------------------------------------------

def test_all_24_reference_films_reproduce_signed_level(bench):
    assert len(bench.registry) == 24
    for ticket in bench.archive.tickets:
        film = bench.registry.get(ticket.machine_id, ticket.header_id)
        assert film is not None
        assert film.ref_id == f"REF-{ticket.ticket_id}"
        assert film.reproduced_level() == ticket.signed_level
        layers = film.replay_layers()
        assert len(layers) == ticket.signed_level + 1
        assert layers[-1].tier == tier_id(ticket.signed_level)
        # densities are monotone bright->dark and reflectance is consistent
        assert [layer.density for layer in layers] == sorted(layer.density for layer in layers)
        assert layers[-1].reflect_pct == pytest.approx(
            100 * 10 ** (-layers[-1].density), abs=0.001)


def test_registry_retrievable_by_machine(bench):
    pj01 = bench.references_by_machine("PJ-01")
    pj02 = bench.references_by_machine("PJ-02")
    assert len(pj01) == 12 and len(pj02) == 12
    assert {f.header_id for f in pj01} == set(HEADER_IDS)
    assert bench.reference("PJ-01", "HD-03").ticket_id == "NB-003"


def test_reference_renderers_emit_svg_and_pgm(bench):
    film = bench.reference("PJ-02", "HD-12")
    svg = film.svg()
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert f"最后可辨 {tier_id(film.signed_level)}" in svg
    assert f'aria-label="reference gray film {film.ref_id}"' in svg
    pgm = film.pgm()
    assert pgm.startswith(b"P5\n384 48\n255\n")
    assert len(pgm) == len(b"P5\n384 48\n255\n") + 384 * 48


def test_bench_replay_endpoint_data(bench):
    data = bench.replay_reference("PJ-01", "HD-01")
    assert data["fidelity_ok"] is True
    assert data["reproduced_level"] == data["film"]["signed_level"]
    with pytest.raises(KeyError):
        bench.replay_reference("PJ-99", "HD-01")


# ---------------------------------------------------------------------------
# Batch freeze, handover adjustment, suspension, independent-film reconcile
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def scenario():
    return build_handover_scenario()


def test_old_ladder_ticket_freezes_original_batch(scenario):
    from graycard.core.blind_sign import ladder_densities
    original = ladder_densities()
    assert scenario.old_ticket.ticket_id == "LT-M01-OLD"
    assert scenario.old_ticket.acceptor == "ACCEPTOR-WANG"
    assert scenario.old_ticket.batch.batch_id == "MB-M01-A"
    assert scenario.old_ticket.batch.densities == original
    assert scenario.old_ticket.verify_seal() is True
    # the rig has since moved to batch B but the old ticket is untouched
    assert scenario.rig.current_batch.batch_id == "MB-M01-B"
    assert scenario.old_ticket.batch.densities == original
    assert scenario.checks["old_batch_frozen_to_a"]
    assert scenario.checks["old_batch_unchanged_after_adjustment"]


def test_handover_adjusts_exactly_one_dark_tier_one_level(scenario):
    from graycard.core.blind_sign import ADJUSTED_DARK_TIER_INDEX, ladder_densities
    original = ladder_densities()
    assert len(scenario.rig.adjustments) == 1
    adj = scenario.rig.adjustments[0]
    assert adj.tier == f"L{ADJUSTED_DARK_TIER_INDEX:02d}" == "L10"
    assert adj.delta_levels == 1
    changed = [i for i in range(LEVEL_COUNT)
               if scenario.rig.current_batch.densities[i] != original[i]]
    assert changed == [ADJUSTED_DARK_TIER_INDEX]
    assert scenario.rig.current_batch.densities[ADJUSTED_DARK_TIER_INDEX] == pytest.approx(
        original[ADJUSTED_DARK_TIER_INDEX] + 0.12, abs=1e-9)
    assert scenario.checks["one_dark_tier_adjusted"]


def test_adjustment_creates_ordering_change_at_dark_tier(scenario):
    diff_tiers = {d.tier for d in scenario.batch_drift.diffs}
    assert "L10" in diff_tiers and "L11" in diff_tiers
    l10 = next(d for d in scenario.batch_drift.diffs if d.tier == "L10")
    assert l10.kind == "tie_introduced"  # L10 shifted onto L11's density
    assert scenario.checks["adjustment_visible_in_ordering"]


def test_missing_dark_overlap_suspends_exactly_dark_tiers(scenario):
    assert scenario.partial_window.covered == tuple(range(10))
    assert scenario.partial_window.missing_dark_tiers == (10, 11)
    assert scenario.report.suspended_tiers == ("L10", "L11")
    assert scenario.report.suspended_attribution["L10"] == ("LT-M01-OLD",)
    assert scenario.report.suspended_attribution["L11"] == ("LT-M01-OLD",)
    # the partial window itself judges nothing at L10/L11
    partial_side = next(s for s in scenario.report.sides
                        if s.side_id == "new-sample-NS-M01")
    assert partial_side.suspended_tiers == ("L10", "L11")
    assert all(m.tier not in ("L10", "L11") for m in partial_side.misjudged)
    assert scenario.checks["missing_dark_overlap_suspended"]
    assert scenario.checks["suspension_attributed_to_old_ticket"]


def test_independent_film_corroborates_sealed_truth(scenario):
    assert scenario.film.film_id == "GF-INDEP-01"
    assert scenario.report.film_id == "GF-INDEP-01"
    assert scenario.report.sealed_matches_film is True
    sealed_side = scenario.report.sides[0]
    assert sealed_side.side_id == "sealed-frozen-batch"
    assert sealed_side.matches_truth_order is True
    assert sealed_side.misjudged == ()
    assert scenario.checks["sealed_truth_matches_independent_film"]


def test_hb_only_segment_misjudges_dark_tiers_with_attribution(scenario):
    mis = scenario.report.misjudged_tiers
    hb = {m.tier: m for m in mis if m.ticket_id == "LT-HB-01"}
    # curvature-driven extrapolation crosses the half-level threshold at L09..L11
    assert set(hb) == {"L09", "L10", "L11"}
    for finding in hb.values():
        assert finding.direction == "darker"
        assert finding.source == "high_brightness_extrapolation"
        assert finding.machine_id == "PJ-02"
        assert finding.segment_id == "SEG-HB"
        assert finding.error_levels > 0.5
    assert scenario.report.attribution["L10"] == ("LT-HB-01",)
    assert scenario.checks["hb_segment_has_misjudged_dark_tiers"]
    assert scenario.checks["hb_misjudgment_attributed"]
    # the HB affine calibration was fitted on bright tiers only
    assert scenario.hb_calibration.cal_id == "cal-high-brightness-only"


def test_reconcile_compares_ordering_and_is_deterministic():
    scenario = build_handover_scenario(seed=99)
    again = build_handover_scenario(seed=99)
    assert scenario.report.to_dict() == again.report.to_dict()
    # generic order comparison detects a injected swap
    ref = {i: 0.2 + i * 0.12 for i in range(4)}
    swapped = dict(ref)
    swapped[2], swapped[3] = ref[3], ref[2]
    comparison = compare_orders(ref, swapped)
    assert comparison.identical is False
    assert {d.tier for d in comparison.diffs} == {"L02", "L03"}


def test_bench_handover_report_serializable(bench):
    report = bench.handover_report()
    assert all(report["checks"].values())
    assert report["reconciliation"]["suspended_tiers"] == ["L10", "L11"]


# ---------------------------------------------------------------------------
# Concurrency: 4 halls, 2-core target, 180 ms sample SLA
# ---------------------------------------------------------------------------

def test_four_hall_barrier_press_all_correct_and_fast(bench):
    deliveries: list = []
    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def worker(hall_index: int):
        hall_id = HALL_IDS[hall_index]
        film = bench.registry.films[hall_index * 6]  # one distinct ref per hall
        barrier.wait()
        try:
            delivery = bench.sample(hall_id, film.machine_id, film.header_id,
                                    request_id=f"barrier-{hall_index}")
            deliveries.append(delivery)
        except Exception as exc:  # pragma: no cover - surfaced via assertions
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert errors == []
    assert len(deliveries) == 4
    for delivery in deliveries:
        assert delivery.correct is True
        assert delivery.latency_ms < SAMPLE_BUDGET_MS
        assert delivery.svg.startswith('<svg ')
        assert delivery.payload_bytes > 0
    # each hall got the reference it requested
    by_hall = {d.hall_id: d for d in deliveries}
    assert {d.ref_id for d in deliveries} == {
        bench.registry.films[i * 6].ref_id for i in range(4)}


def test_hall_stress_report_meets_sla_under_repeated_load(bench):
    report = bench.four_hall_stress(rounds=2, presses_per_hall=8)
    assert report.hall_count == 4
    assert report.core_count == 2
    assert report.total == 4 * 2 * 8
    assert report.all_correct is True
    assert report.within_budget is True
    assert report.max_latency_ms < SAMPLE_BUDGET_MS
    assert report.p95_latency_ms <= report.max_latency_ms
    assert report.passed is True
    assert set(report.per_hall_max) == set(HALL_IDS)


def test_every_reference_key_serves_correct_film(bench):
    for film in bench.registry.films:
        delivery = bench.sample("HALL-1", film.machine_id, film.header_id)
        assert delivery.ref_id == film.ref_id
        assert delivery.signed_tier == tier_id(film.signed_level)
        assert delivery.correct is True


def test_acceptance_summary_all_contract_criteria_pass(bench):
    summary = bench.acceptance_summary(scramble_seeds=100)
    assert summary["all_pass"] is True
    assert all(summary["criteria"].values())
    assert summary["criteria"]["seat_bias_offaxis_detected_and_corrected"] is True
    assert summary["metrics"]["zero_diff"]["sessions"] == 200
    assert summary["metrics"]["seat_bias"]["flagged_seats"] == ["SEAT-4"]


def test_index_page_serves_blind_sign_tab_and_seat_card(server):
    import urllib.request
    with urllib.request.urlopen(server + "/", timeout=10) as resp:
        page = resp.read().decode("utf-8")
    assert 'data-tab="blind-sign"' in page
    assert 'id="tab-blind-sign"' in page
    assert 'id="bs-seat-btn"' in page and 'id="bs-seat-result"' in page
    with urllib.request.urlopen(server + "/app.js", timeout=10) as resp:
        js = resp.read().decode("utf-8")
    assert "bs-seat-btn" in js and "/api/blind-sign/seat-bias" in js


# ---------------------------------------------------------------------------
# HTTP end-to-end through the stdlib server
# ---------------------------------------------------------------------------

@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    yield f"http://{host}:{port}"
    httpd.shutdown()
    httpd.server_close()


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as resp:
        return json.load(resp)


def _post(base, path, body):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def test_http_state_lists_24_tickets(server):
    data = _get(server, "/api/blind-sign/state")
    assert data["ticket_count"] == 24
    assert data["seals_valid"] is True
    assert data["zero_diff_sessions"] == 200
    assert data["sample_budget_ms"] == 180.0
    assert len(data["archive"]["tickets"]) == 24


def test_http_audit_and_stress_endpoints(server):
    audit = _get(server, "/api/blind-sign/audit?seed=99")
    assert audit["exact_match"] is True
    assert audit["passed"] == 24
    stress = _get(server, "/api/blind-sign/stress?seeds=20")
    assert stress["all_exact"] is True
    assert stress["exact_matches"] == 20


def test_http_control_bias_seat_reconcile_endpoints(server):
    control = _get(server, "/api/blind-sign/control?sessions=200")
    assert control["sessions"] == 200
    assert control["passed"] is True
    assert abs(control["mean_diff"]) < 0.25

    bias = _get(server, "/api/blind-sign/bias")
    assert bias["passed"] is True
    assert bias["direction_counts"]["darker"] == bias["runs"]

    seat = _get(server, "/api/blind-sign/seat-bias")
    assert seat["flagged_seats"] == ["SEAT-4"]
    assert seat["corrected_exact"] is True

    reconcile = _get(server, "/api/blind-sign/reconcile")
    assert all(reconcile["checks"].values())
    assert reconcile["reconciliation"]["suspended_tiers"] == ["L10", "L11"]
    assert {m["tier"] for m in reconcile["reconciliation"]["misjudged_tiers"]
            if m["ticket_id"] == "LT-HB-01"} == {"L09", "L10", "L11"}


def test_http_sample_button_returns_correct_svg_fast(server):
    data = _post(server, "/api/blind-sign/sample",
                 {"hall_id": "HALL-2", "machine_id": "PJ-01", "header_id": "HD-07"})
    assert data["hall_id"] == "HALL-2"
    assert data["machine_id"] == "PJ-01"
    assert data["header_id"] == "HD-07"
    assert data["ref_id"] == "REF-NB-007"
    assert data["correct"] is True
    assert data["latency_ms"] < 180.0
    assert data["svg"].startswith("<svg ")
    assert "L0" in data["signed_tier"] or data["signed_tier"].startswith("L")


def test_http_four_hall_concurrent_sample_sla(server):
    results: list = []
    lock = threading.Lock()

    def hit(hall_index):
        body = {"hall_id": HALL_IDS[hall_index], "machine_id": MACHINE_IDS[hall_index % 2],
                "header_id": HEADER_IDS[(hall_index * 3) % 12]}
        data = _post(server, "/api/blind-sign/sample", body)
        with lock:
            results.append((data["latency_ms"], data["correct"], data["ref_id"]))

    threads = [threading.Thread(target=hit, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(results) == 4
    for latency, correct, ref_id in results:
        assert correct is True
        assert latency < 180.0
        assert ref_id.startswith("REF-")

    stress = _get(server, "/api/blind-sign/hall-stress?rounds=1&per_hall=4")
    assert stress["passed"] is True
    assert stress["max_latency_ms"] < 180.0


def test_http_sample_unknown_key_returns_404(server):
    import urllib.error
    with pytest.raises(urllib.error.HTTPError) as exc:
        _post(server, "/api/blind-sign/sample",
              {"hall_id": "HALL-1", "machine_id": "PJ-99", "header_id": "HD-01"})
    assert exc.value.code == 404
