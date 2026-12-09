"""CLI: run the projector grayscale blind-signature acceptance contract.

Usage:
    python graycard/scripts/blind_sign_check.py

Exits 0 only when every numeric/structural criterion from the task brief
holds (24 notarized tickets, <0.25 level zero-diff gap over 200 sessions,
stable one-level-darker detection, scramble-exact pass list, reference
replay fidelity, frozen batch / suspension / reconciliation findings and
four-hall sample delivery under 180 ms).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from graycard.core.blind_sign import (  # noqa: E402
    NOTARY_TICKET_COUNT, SAMPLE_BUDGET_MS, ZERO_DIFF_LIMIT_LEVELS,
    BlindSignBench,
)


def main() -> int:
    bench = BlindSignBench()
    summary = bench.acceptance_summary(scramble_seeds=100)
    metrics = summary["metrics"]

    print("== 放映机灰阶盲签模块 · 验收 ==")
    print(f"公证盲签: {len(bench.archive)} 张 "
          f"(期望 {NOTARY_TICKET_COUNT})，封印有效={bench.archive.seals_valid()}")

    stress_runs = metrics["scramble_runs"]
    stress_exact = metrics["scramble_exact_matches"]
    print(f"搅乱重排核验: {stress_exact}/{stress_runs} 种子"
          f" 与 24 张公证盲签分毫不差 "
          f"(all_exact={summary['criteria']['scramble_pass_list_exact_24']})")

    zd = metrics["zero_diff"]
    print(f"零差对照 {zd['sessions']} 场: mean_diff={zd['mean_diff']:+.4f} 级, "
          f"mean_abs={zd['mean_abs_diff']:.4f}, max_abs={zd['max_abs_diff']} "
          f"(阈值 {ZERO_DIFF_LIMIT_LEVELS}) -> {'PASS' if zd['passed'] else 'FAIL'}")

    bias = metrics["bias"]
    print(f"偏暗一级探针: {bias['direction_counts']}，"
          f"估测偏移均值={bias['mean_estimated_shift']:+.3f} 级 -> "
          f"{'PASS' if bias['passed'] else 'FAIL'}")

    hc = metrics["handover_checks"]
    for name, ok in hc.items():
        print(f"  交接对账 {name}: {'PASS' if ok else 'FAIL'}")

    hall = metrics["hall_stress"]
    print(f"4 厅并发取样: total={hall['total']} max={hall['max_latency_ms']:.3f} ms "
          f"p95={hall['p95_latency_ms']:.3f} ms (预算 {SAMPLE_BUDGET_MS} ms) "
          f"correct={hall['all_correct']} -> {'PASS' if hall['passed'] else 'FAIL'}")

    print("\nCriteria:")
    for name, ok in summary["criteria"].items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")

    print("\nOVERALL:", "ALL PASS" if summary["all_pass"] else "HAS FAILURE")
    return 0 if summary["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
