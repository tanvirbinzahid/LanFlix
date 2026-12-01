"""Rolling history buffers for gauges and the mount-health strip."""
from __future__ import annotations

import threading
from collections import deque


class HistoryStore:
    """Fixed-length ring of samples, thread-safe, JSON-snapshot friendly."""

    def __init__(self, capacity: int = 240):
        self._cap = capacity
        self._lock = threading.Lock()
        self.cpu: deque[int] = deque(maxlen=capacity)
        self.ram: deque[int] = deque(maxlen=capacity)
        self.disk: deque[int] = deque(maxlen=capacity)
        self.mount: deque[int] = deque(maxlen=capacity)   # 1 healthy / 0 not

    def record(self, cpu: int, ram: int, disk: int, mount_ok: bool):
        with self._lock:
            self.cpu.append(int(cpu))
            self.ram.append(int(ram))
            self.disk.append(int(disk))
            self.mount.append(1 if mount_ok else 0)

    def snapshot(self) -> dict[str, list]:
        with self._lock:
            return {
                "cpu": list(self.cpu),
                "ram": list(self.ram),
                "disk": list(self.disk),
                "mount": list(self.mount),
            }
