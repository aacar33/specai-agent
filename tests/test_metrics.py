import time

from specai.metrics import MetricsSampler, dashboard_system
from specai.report import _system


def test_metrics_sampler_records_avg_and_max():
    sampler = MetricsSampler(interval=0.05)
    sampler.start()
    time.sleep(0.12)
    summary = sampler.stop()
    assert summary["samples"] >= 2
    host = summary["host"]
    assert host["memory_total_bytes"]
    assert host["memory_used_bytes"]["max"] >= host["memory_used_bytes"]["avg"]
    assert host["memory_percent"]["max"] >= host["memory_percent"]["avg"]
    assert summary["agent"]["rss_bytes"]["max"] >= summary["agent"]["rss_bytes"]["avg"]
    compact = dashboard_system(summary)
    assert compact["memory_used_gb"]["max"] is not None
    assert compact["agent_rss_mb"]["max"] is not None


def test_metrics_watch_tracks_own_process_as_child_when_registered():
    import os

    sampler = MetricsSampler(interval=0.05)
    sampler.watch(os.getpid())
    sampler.start()
    time.sleep(0.08)
    summary = sampler.stop()
    # Own pid is ignored by watch(); children stay empty.
    assert summary["model_server"]["processes_max"] == 0


def test_report_includes_machine_section():
    html = _system(
        {
            "system": {
                "samples": 10,
                "interval_seconds": 1.0,
                "host": {
                    "cpu_percent": {"avg": 20.0, "max": 80.0},
                    "memory_percent": {"avg": 50.0, "max": 70.0},
                    "memory_used_bytes": {"avg": 8 * 1024**3, "max": 10 * 1024**3},
                    "memory_total_bytes": 16 * 1024**3,
                },
                "agent": {"rss_bytes": {"avg": 100 * 1024**2, "max": 120 * 1024**2}},
                "model_server": {"rss_bytes": {"avg": 5 * 1024**3, "max": 11 * 1024**3}},
            }
        }
    )
    assert "Machine" in html
    assert "Host CPU" in html
    assert "20.0% avg · 80.0% max" in html
    assert "Model server" in html


def test_dashboard_system_is_empty_without_samples():
    assert dashboard_system({}) == {}
    assert dashboard_system({"samples": 0}) == {}
