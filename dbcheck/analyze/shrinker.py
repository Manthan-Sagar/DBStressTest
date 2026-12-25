"""Binary-search (ddmin) concurrency shrinker and 2/3 reproduction confirmation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class ShrinkResult:
    minimal_concurrency: int
    repro_hits: int
    repro_trials: int
    status: str  # "CONFIRMED" | "FLAKY_RACE"
    sample_detail: Any = None


async def shrink_concurrency(
    initial_concurrency: int,
    trial_fn: Callable[[int], Awaitable[tuple[bool, Any]]],
    confirm_trials: int = 3,
    min_concurrency: int = 2,
) -> ShrinkResult:
    """Shrink failing concurrency downward (e.g., 20 -> 10 -> 5 -> 3 -> 2) and confirm >=2/3."""
    if initial_concurrency < min_concurrency:
        min_concurrency = max(1, initial_concurrency)

    # First confirm at initial concurrency with up to `confirm_trials` runs.
    hits = 0
    last_detail: Any = None
    for _ in range(confirm_trials):
        failed, detail = await trial_fn(initial_concurrency)
        if failed:
            hits += 1
            last_detail = detail

    if hits == 0:
        return ShrinkResult(
            minimal_concurrency=initial_concurrency,
            repro_hits=0,
            repro_trials=confirm_trials,
            status="FLAKY_RACE",
            sample_detail=last_detail,
        )

    best_n = initial_concurrency
    best_hits = hits
    best_detail = last_detail

    # Binary search downward between [min_concurrency, best_n - 1]
    lo = min_concurrency
    hi = best_n - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if mid < min_concurrency:
            break
        mid_hits = 0
        mid_detail: Any = None
        for _ in range(confirm_trials):
            failed, detail = await trial_fn(mid)
            if failed:
                mid_hits += 1
                mid_detail = detail
            # Early stop if we already have >= 2 confirmations.
            if mid_hits >= 2:
                break
        if mid_hits >= 1:
            best_n = mid
            best_hits = mid_hits
            best_detail = mid_detail
            hi = mid - 1
        else:
            lo = mid + 1

    # Re-confirm exact best_n with full confirm_trials if we only saw 1 hit during search.
    if best_hits < 2:
        re_hits = 0
        for _ in range(confirm_trials):
            failed, detail = await trial_fn(best_n)
            if failed:
                re_hits += 1
                best_detail = detail
        best_hits = re_hits

    status = "CONFIRMED" if best_hits >= 2 else "FLAKY_RACE"
    return ShrinkResult(
        minimal_concurrency=best_n,
        repro_hits=best_hits,
        repro_trials=confirm_trials,
        status=status,
        sample_detail=best_detail,
    )
