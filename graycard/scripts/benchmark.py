"""CLI: run the 50-group x 12 MP paired-sample benchmark and print the verdict."""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from graycard.core.pipeline import (BUDGET_SECONDS, GROUP_COUNT, PIXELS_PER_GROUP,
                                    WORKER_COUNT, meets_budget, run_pipeline)


def main() -> int:
    print(f"groups={GROUP_COUNT} pixels/group={PIXELS_PER_GROUP:,} "
          f"workers={WORKER_COUNT} budget={BUDGET_SECONDS}s")
    results, elapsed = run_pipeline()
    total_pixels = GROUP_COUNT * PIXELS_PER_GROUP
    print(f"processed {total_pixels:,} pixels per image x2 in {elapsed:.3f}s "
          f"({total_pixels * 2 / elapsed / 1e6:.0f} MP/s aggregate)")
    print("verdict:", "PASS" if meets_budget(elapsed) else "FAIL")
    for r in results[:3]:
        print(" sample", r)
    return 0 if meets_budget(elapsed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
