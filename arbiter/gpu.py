"""Read real VRAM numbers from the NVIDIA driver (NVML, falling back to nvidia-smi)."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass


@dataclass
class GpuInfo:
    name: str
    total_mb: int
    used_mb: int

    @property
    def free_mb(self) -> int:
        return self.total_mb - self.used_mb

    def as_dict(self) -> dict:
        return {"name": self.name, "total_mb": self.total_mb, "used_mb": self.used_mb,
                "free_mb": self.free_mb}


def _nvml() -> GpuInfo | None:
    try:
        import pynvml  # provided by the nvidia-ml-py package
    except ImportError:
        return None
    try:
        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            name = pynvml.nvmlDeviceGetName(h)
            if isinstance(name, bytes):
                name = name.decode()
            return GpuInfo(name=name, total_mb=int(mem.total // 2**20), used_mb=int(mem.used // 2**20))
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        return None


def _smi() -> GpuInfo | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip().splitlines()
        name, total, used = [x.strip() for x in out[0].split(",")]
        return GpuInfo(name=name, total_mb=int(float(total)), used_mb=int(float(used)))
    except Exception:
        return None


def gpu_info() -> GpuInfo | None:
    """Current VRAM use of GPU 0, or ``None`` when no NVIDIA GPU is visible."""
    return _nvml() or _smi()
