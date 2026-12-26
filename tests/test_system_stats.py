"""System-stats readers: container cgroup v2/v1 with host /proc fallback."""
import os

from modules.api.server import _read_cgroup_cpu, _read_cgroup_mem


def test_cgroup_v2_cpu_and_mem(tmp_path):
    root = tmp_path / "cg"
    root.mkdir()
    (root / "cpu.stat").write_text("usage_usec 1000000\nnr_periods 0\n")
    (root / "cpu.max").write_text("200000 100000\n")  # 2-core quota
    (root / "memory.current").write_text("500000000\n")
    (root / "memory.max").write_text("1000000000\n")

    usage, cores = _read_cgroup_cpu(str(root))
    assert (usage, cores) == (1_000_000, 2)

    used, limit = _read_cgroup_mem(str(root))
    assert (used, limit) == (500_000_000, 1_000_000_000)


def test_cgroup_unlimited_memory_reports_no_limit(tmp_path):
    root = tmp_path / "cg"
    root.mkdir()
    (root / "memory.current").write_text("123\n")
    (root / "memory.max").write_text("max\n")

    used, limit = _read_cgroup_mem(str(root))
    assert (used, limit) == (123, None)


def test_cgroup_v1_fallback(tmp_path):
    root = tmp_path / "cg"
    (root / "cpu").mkdir(parents=True)
    (root / "memory").mkdir()
    (root / "cpu" / "cpuacct.usage").write_text("2000000000\n")  # ns -> 2_000_000 us
    (root / "cpu" / "cpu.cfs_quota_us").write_text("100000\n")
    (root / "cpu" / "cpu.cfs_period_us").write_text("100000\n")
    (root / "memory" / "memory.usage_in_bytes").write_text("777\n")
    (root / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712\n")  # unlimited sentinel

    usage, cores = _read_cgroup_cpu(str(root))
    assert (usage, cores) == (2_000_000, 1)

    used, limit = _read_cgroup_mem(str(root))
    assert (used, limit) == (777, None)


def test_no_cgroup_files_returns_none(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    assert _read_cgroup_cpu(str(root)) is None
    assert _read_cgroup_mem(str(root)) is None
