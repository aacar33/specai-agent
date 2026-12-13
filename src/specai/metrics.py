"""Host and process resource samples collected during a run."""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def _peak(values: list[float]) -> float | None:
    return round(max(values), 1) if values else None


def _series(values: list[float]) -> dict:
    return {"avg": _mean(values), "max": _peak(values)}


@dataclass
class Sample:
    at: float
    cpu_percent: float | None
    memory_used: int | None
    memory_total: int | None
    agent_rss: int | None
    agent_cpu_percent: float | None
    children_rss: int | None
    children: int


@dataclass
class MetricsSampler:
    """Background sampler for host CPU/memory and the agent plus its child processes."""

    interval: float = 1.0
    samples: list[Sample] = field(default_factory=list)
    _children: set[int] = field(default_factory=set)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _host_times: tuple[int, int] | None = field(default=None, init=False, repr=False)
    _agent_times: tuple[int, int] | None = field(default=None, init=False, repr=False)
    _child_times: dict[int, tuple[int, int]] = field(default_factory=dict, init=False, repr=False)
    _started: float | None = field(default=None, init=False, repr=False)

    def watch(self, pid: int) -> None:
        if pid and pid != os.getpid():
            with self._lock:
                self._children.add(int(pid))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._started = time.monotonic()
        self._sample()
        self._thread = threading.Thread(target=self._loop, name="specai-metrics", daemon=True)
        self._thread.start()

    def stop(self) -> dict:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=self.interval + 1)
        self._thread = None
        self._sample()
        return self.summary()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._sample()

    def _sample(self) -> None:
        now = time.monotonic()
        with self._lock:
            children = list(self._children)
        host_cpu, self._host_times = _host_cpu(self._host_times)
        memory_used, memory_total = _host_memory()
        agent_rss = _process_rss(os.getpid())
        agent_cpu, self._agent_times = _process_cpu(os.getpid(), self._agent_times)
        child_rss = 0
        alive = 0
        for pid in children:
            rss = _process_rss(pid)
            if rss is None:
                with self._lock:
                    self._children.discard(pid)
                self._child_times.pop(pid, None)
                continue
            alive += 1
            child_rss += rss
        sample = Sample(
            at=now,
            cpu_percent=host_cpu,
            memory_used=memory_used,
            memory_total=memory_total,
            agent_rss=agent_rss,
            agent_cpu_percent=agent_cpu,
            children_rss=child_rss if alive else None,
            children=alive,
        )
        with self._lock:
            self.samples.append(sample)

    def summary(self) -> dict:
        with self._lock:
            samples = list(self.samples)
        if not samples:
            return {"samples": 0, "interval_seconds": self.interval}
        total = samples[-1].memory_total or next((item.memory_total for item in samples if item.memory_total), None)
        host_cpu = [item.cpu_percent for item in samples if item.cpu_percent is not None]
        memory_used = [item.memory_used for item in samples if item.memory_used is not None]
        memory_percent = [
            round(100.0 * item.memory_used / item.memory_total, 1)
            for item in samples
            if item.memory_used is not None and item.memory_total
        ]
        agent_rss = [item.agent_rss for item in samples if item.agent_rss is not None]
        agent_cpu = [item.agent_cpu_percent for item in samples if item.agent_cpu_percent is not None]
        model_rss = [item.children_rss for item in samples if item.children_rss is not None]
        children = [item.children for item in samples]
        elapsed = round((samples[-1].at - samples[0].at), 1) if len(samples) > 1 else 0.0
        return {
            "samples": len(samples),
            "interval_seconds": self.interval,
            "elapsed_seconds": elapsed,
            "host": {
                "cpu_percent": _series(host_cpu),
                "memory_used_bytes": {
                    "avg": int(round(sum(memory_used) / len(memory_used))) if memory_used else None,
                    "max": max(memory_used) if memory_used else None,
                },
                "memory_total_bytes": total,
                "memory_percent": _series(memory_percent),
            },
            "agent": {
                "rss_bytes": {
                    "avg": int(round(sum(agent_rss) / len(agent_rss))) if agent_rss else None,
                    "max": max(agent_rss) if agent_rss else None,
                },
                "cpu_percent": _series(agent_cpu),
            },
            "model_server": {
                "rss_bytes": {
                    "avg": int(round(sum(model_rss) / len(model_rss))) if model_rss else None,
                    "max": max(model_rss) if model_rss else None,
                },
                "processes_max": max(children) if children else 0,
            },
        }


def dashboard_system(summary: dict) -> dict:
    """Compact figures for the run summary the dashboard reads."""
    if not summary or not summary.get("samples"):
        return {}
    host = summary.get("host") or {}
    agent = summary.get("agent") or {}
    model = summary.get("model_server") or {}
    return {
        "cpu_percent": host.get("cpu_percent") or {},
        "memory_percent": host.get("memory_percent") or {},
        "memory_used_gb": _bytes_series_gb(host.get("memory_used_bytes") or {}),
        "agent_rss_mb": _bytes_series_mb(agent.get("rss_bytes") or {}),
        "model_rss_mb": _bytes_series_mb(model.get("rss_bytes") or {}),
        "samples": summary.get("samples"),
    }


def _bytes_series_mb(series: dict) -> dict:
    return {
        "avg": round(series["avg"] / (1024 * 1024), 1) if series.get("avg") is not None else None,
        "max": round(series["max"] / (1024 * 1024), 1) if series.get("max") is not None else None,
    }


def _bytes_series_gb(series: dict) -> dict:
    return {
        "avg": round(series["avg"] / (1024**3), 2) if series.get("avg") is not None else None,
        "max": round(series["max"] / (1024**3), 2) if series.get("max") is not None else None,
    }


def _host_memory() -> tuple[int | None, int | None]:
    if sys.platform == "win32":
        return _windows_memory()
    try:
        total = available = None
        with open("/proc/meminfo", encoding="utf-8") as stream:
            for line in stream:
                key, _, value = line.partition(":")
                if key == "MemTotal":
                    total = int(value.strip().split()[0]) * 1024
                elif key == "MemAvailable":
                    available = int(value.strip().split()[0]) * 1024
        if total is not None and available is not None:
            return total - available, total
    except OSError:
        pass
    return None, None


def _host_cpu(previous: tuple[int, int] | None) -> tuple[float | None, tuple[int, int] | None]:
    if sys.platform == "win32":
        return _windows_host_cpu(previous)
    try:
        with open("/proc/stat", encoding="utf-8") as stream:
            parts = stream.readline().split()
        numbers = [int(item) for item in parts[1:8]]
        idle = numbers[3] + numbers[4]
        total = sum(numbers)
        current = (idle, total)
        if previous is None:
            return None, current
        idle_delta = current[0] - previous[0]
        total_delta = current[1] - previous[1]
        if total_delta <= 0:
            return None, current
        return round(100.0 * (1.0 - idle_delta / total_delta), 1), current
    except OSError:
        return None, previous


def _process_rss(pid: int) -> int | None:
    if sys.platform == "win32":
        return _windows_process_rss(pid)
    try:
        with open(f"/proc/{pid}/statm", encoding="utf-8") as stream:
            pages = int(stream.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, IndexError, ValueError):
        return None


def _process_cpu(pid: int, previous: tuple[int, int] | None) -> tuple[float | None, tuple[int, int] | None]:
    if sys.platform == "win32":
        return _windows_process_cpu(pid, previous)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stream:
            parts = stream.read().split()
        total = int(parts[13]) + int(parts[14])
        clock = os.sysconf("SC_CLK_TCK")
        mono = time.monotonic()
        current = (total, int(mono * clock))
        if previous is None:
            return None, current
        work = current[0] - previous[0]
        elapsed = current[1] - previous[1]
        if elapsed <= 0:
            return None, current
        cpus = os.cpu_count() or 1
        return round(100.0 * work / elapsed / cpus, 1), current
    except (OSError, IndexError, ValueError):
        return None, previous


def _windows_memory() -> tuple[int | None, int | None]:
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None, None
    used = int(status.ullTotalPhys - status.ullAvailPhys)
    return used, int(status.ullTotalPhys)


def _filetime_to_int(high: int, low: int) -> int:
    return (int(high) << 32) + int(low)


def _windows_host_cpu(previous: tuple[int, int] | None) -> tuple[float | None, tuple[int, int] | None]:
    import ctypes
    from ctypes import wintypes

    idle = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None, previous
    idle_time = _filetime_to_int(idle.dwHighDateTime, idle.dwLowDateTime)
    total_time = _filetime_to_int(kernel.dwHighDateTime, kernel.dwLowDateTime) + _filetime_to_int(
        user.dwHighDateTime, user.dwLowDateTime
    )
    current = (idle_time, total_time)
    if previous is None:
        return None, current
    idle_delta = current[0] - previous[0]
    total_delta = current[1] - previous[1]
    if total_delta <= 0:
        return None, current
    return round(100.0 * (1.0 - idle_delta / total_delta), 1), current


def _windows_process_handle(pid: int):
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
    if handle:
        return handle
    return ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)


def _windows_process_rss(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    handle = _windows_process_handle(pid)
    if not handle:
        return None
    try:
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return int(counters.WorkingSetSize)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _windows_process_cpu(pid: int, previous: tuple[int, int] | None) -> tuple[float | None, tuple[int, int] | None]:
    import ctypes
    from ctypes import wintypes

    handle = _windows_process_handle(pid)
    if not handle:
        return None, previous
    try:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_time), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None, previous
        work = _filetime_to_int(kernel.dwHighDateTime, kernel.dwLowDateTime) + _filetime_to_int(
            user.dwHighDateTime, user.dwLowDateTime
        )
        # FILETIME is 100ns; wall clock in same units via GetSystemTimeAsFileTime
        now = wintypes.FILETIME()
        ctypes.windll.kernel32.GetSystemTimeAsFileTime(ctypes.byref(now))
        wall = _filetime_to_int(now.dwHighDateTime, now.dwLowDateTime)
        current = (work, wall)
        if previous is None:
            return None, current
        work_delta = current[0] - previous[0]
        wall_delta = current[1] - previous[1]
        if wall_delta <= 0:
            return None, current
        cpus = os.cpu_count() or 1
        return round(100.0 * work_delta / wall_delta / cpus, 1), current
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
