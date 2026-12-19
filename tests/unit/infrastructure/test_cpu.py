"""The scan pool is capped by idle CPU and a conservative core share."""

import akin_video_finder.infrastructure.cpu as cpu


def test_a_busy_machine_gets_one_worker(monkeypatch):
    monkeypatch.setattr(cpu.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(cpu, "free_cpu_fraction", lambda: 0.1)
    assert cpu.resolve_worker_count(4) == 1


def test_an_idle_eight_core_machine_gets_two_workers(monkeypatch):
    monkeypatch.setattr(cpu.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(cpu, "free_cpu_fraction", lambda: 1.0)
    assert cpu.resolve_worker_count(4) == 2


def test_the_configured_value_is_an_upper_bound(monkeypatch):
    monkeypatch.setattr(cpu.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(cpu, "free_cpu_fraction", lambda: 1.0)
    assert cpu.resolve_worker_count(2) == 2


def test_the_cap_never_drops_below_one(monkeypatch):
    monkeypatch.setattr(cpu.os, "cpu_count", lambda: 1)
    monkeypatch.setattr(cpu, "free_cpu_fraction", lambda: 0.0)
    assert cpu.resolve_worker_count(4) == 1
