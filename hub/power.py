"""Keep the PC awake while the hub is On, with a Windows power request.

The request shows up in ``powercfg /requests`` as "Local AI Hub is On". When it
is cleared, normal sleep rules apply again.
"""

from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger("hub.power")

POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 0x1
PowerRequestSystemRequired = 1


class _ReasonContext(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("Flags", ctypes.c_ulong),
                ("SimpleReasonString", ctypes.c_wchar_p)]


class KeepAwake:
    def __init__(self, reason: str = "Local AI Hub is On") -> None:
        self.reason = reason
        self._handle = None
        self._fallback = False

    @property
    def active(self) -> bool:
        return self._handle is not None or self._fallback

    def enable(self) -> None:
        if self.active or sys.platform != "win32":
            return
        k32 = ctypes.windll.kernel32
        ctx = _ReasonContext(POWER_REQUEST_CONTEXT_VERSION, POWER_REQUEST_CONTEXT_SIMPLE_STRING,
                             self.reason)
        k32.PowerCreateRequest.restype = ctypes.c_void_p
        h = k32.PowerCreateRequest(ctypes.byref(ctx))
        if h and h != ctypes.c_void_p(-1).value and k32.PowerSetRequest(
                ctypes.c_void_p(h), PowerRequestSystemRequired):
            self._handle = h
            log.info("power request set: PC stays awake while the hub is On")
            return
        # Fallback: thread execution state (only lasts while this thread lives).
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        self._fallback = True
        log.info("using SetThreadExecutionState fallback")

    def disable(self) -> None:
        if sys.platform != "win32":
            return
        k32 = ctypes.windll.kernel32
        if self._handle is not None:
            k32.PowerClearRequest(ctypes.c_void_p(self._handle), PowerRequestSystemRequired)
            k32.CloseHandle(ctypes.c_void_p(self._handle))
            self._handle = None
            log.info("power request cleared")
        if self._fallback:
            k32.SetThreadExecutionState(0x80000000)
            self._fallback = False
