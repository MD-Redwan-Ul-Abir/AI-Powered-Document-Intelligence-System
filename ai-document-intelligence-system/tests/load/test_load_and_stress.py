"""Pytest wrapper asserting Ready-Steady-Stress SLAs, contention safety, and rate limits."""

from __future__ import annotations

from tests.load.stress_runner import run_load_suite


async def test_ready_steady_stress_and_optimistic_lock_contention() -> None:
    """Execute staged load suite and verify zero 5xx errors and strict lock integrity."""
    report = await run_load_suite(
        warmup_requests=30,
        steady_requests=120,
        stress_requests=240,
    )

    for stage in report.stages:
        assert stage.success_rate_percent == 100.0
        assert all(code < 500 for code in stage.status_counts)
        assert stage.p99_ms < 2000.0

    contention = report.optimistic_lock_contention
    assert contention.total_concurrent_patches == 20
    assert contention.succeeded_200 == 1
    assert contention.conflicts_409 == 19
    assert contention.other_statuses == {}
    assert contention.final_version == 2

    assert report.rate_limit_429_triggered == 15
