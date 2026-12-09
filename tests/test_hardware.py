from __future__ import annotations

from devai.utils.hardware import (
    HardwareSnapshot,
    available_ram_mb,
    has_ram_headroom,
    process_rss_mb,
    read_meminfo,
    recommend_model_class,
)


def test_read_meminfo_parses_bytes():
    info = read_meminfo()
    if not info:
        # Non-Linux fallback: nothing to assert beyond graceful behaviour.
        return
    assert info["MemTotal"] > 0
    assert info["MemAvailable"] <= info["MemTotal"]
    assert info["MemTotal"] > 100 * 1024 * 1024


def test_available_ram_is_positive():
    if not read_meminfo():
        return
    assert available_ram_mb() > 0


def test_has_ram_headroom_threshold():
    assert has_ram_headroom(0) is True
    assert has_ram_headroom(10**9) is False or available_ram_mb() == 0


def test_process_rss_scan_returns_dict():
    found = process_rss_mb(("python", "ollama"))
    assert isinstance(found, dict)
    for pid, (name, rss) in found.items():
        assert pid > 0
        assert isinstance(name, str)
        assert rss >= 0


def test_snapshot_has_expected_fields():
    snap = HardwareSnapshot.capture()
    data = snap.to_dict()
    for key in ("cpu_model", "ram_total_mb", "ram_available_mb", "disk_free_gb", "arch"):
        assert key in data
    assert snap.logical_threads >= 1


def test_model_guidance_scales_with_free_ram():
    assert "0.5B" in recommend_model_class(900)
    assert "0.5B" in recommend_model_class(2000)
    assert "3B" in recommend_model_class(6000)
