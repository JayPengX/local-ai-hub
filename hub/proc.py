"""Process helpers: spawn hidden, kill whole trees, and tie children to a job object
so that nothing keeps holding the GPU if the hub itself dies."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from pathlib import Path

import psutil

log = logging.getLogger("hub.proc")

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


class _JobObject:
    """A Windows job object with KILL_ON_JOB_CLOSE: closing the hub kills its children."""

    def __init__(self) -> None:
        self.handle = None
        if not IS_WINDOWS:
            return
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            return

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(ctypes.c_void_p(handle), 9, ctypes.byref(info),
                                         ctypes.sizeof(info))
        if ok:
            self.handle = handle

    def add(self, pid: int) -> None:
        if not self.handle:
            return
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS
        if h:
            if not k32.AssignProcessToJobObject(ctypes.c_void_p(self.handle), ctypes.c_void_p(h)):
                log.debug("could not add pid %s to job object", pid)
            k32.CloseHandle(ctypes.c_void_p(h))


_job: _JobObject | None = None


def job() -> _JobObject:
    global _job
    if _job is None:
        _job = _JobObject()
    return _job


def spawn(cmd: list[str] | str, *, cwd: Path, env: dict[str, str], log_path: Path) -> subprocess.Popen:
    """Start a hidden background process, appending its output to ``log_path``."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > 5_000_000:
        log_path.replace(log_path.with_suffix(log_path.suffix + ".1"))
    out = open(log_path, "ab", buffering=0)  # noqa: SIM115 - owned by the child
    full_env = {**os.environ, **env}
    flags = (CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP) if IS_WINDOWS else 0
    proc = subprocess.Popen(
        cmd, cwd=str(cwd), env=full_env, stdout=out, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, creationflags=flags,
    )
    out.close()
    job().add(proc.pid)
    return proc


def kill_tree(pid: int, timeout: float = 10.0) -> None:
    """Terminate a process and all of its descendants."""
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = parent.children(recursive=True) + [parent]
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=timeout)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=5)


KNOWN_LOCATIONS = {
    "ollama": [r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"],
    "cloudflared": [r"%ProgramFiles(x86)%\cloudflared\cloudflared.exe",
                    r"%ProgramFiles%\cloudflared\cloudflared.exe"],
}


def resolve_exe(exe: str, base: Path) -> str:
    """Find an executable: absolute/relative path, PATH, or a known install location."""
    import shutil

    p = Path(exe)
    if p.is_absolute() and p.exists():
        return str(p)
    if (base / p).exists() and (p.parent != Path(".")):
        return str(base / p)
    found = shutil.which(exe)
    if found:
        return found
    for cand in KNOWN_LOCATIONS.get(p.stem.lower(), []):
        c = Path(os.path.expandvars(cand))
        if c.exists():
            return str(c)
    return exe


def find_processes(names: set[str]) -> list[psutil.Process]:
    out = []
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() in names:
            out.append(p)
    return out
