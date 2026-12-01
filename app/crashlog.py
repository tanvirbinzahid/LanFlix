"""Crash stack logger — captures the exact call stack at the next hard crash.

The LANflix GUI has been dying with 0xC00000FD (stack buffer overrun /
recursion) deep inside qwindows.dll (Qt 6.11.1) after long sessions, at a
fixed offset. WER writes no memory dump on this machine, so this module
installs a Windows VECTORED exception handler (pure Win32, no Qt/PySide,
runs before any normal handler) that, on any fatal C*-class exception,
walks the stack with ntdll!RtlCaptureStackBackTrace and writes
  <root>/crash-stack.log
with one line per frame:  seq  address  module+relative-offset

The handler then returns EXCEPTION_CONTINUE_SEARCH so the crash proceeds
normally (run-watchdog.ps1 relaunches the GUI). The handler is deliberately
tiny and allocation-light so it survives even a nearly-exhausted stack.

This is instrumentation only: it changes no app behavior, touches no Qt
state, and never suppresses the exception.
"""
from __future__ import annotations

import ctypes
import time
from pathlib import Path

_INSTALLED = False
# Why install() last failed, for the caller to log. Empty once it succeeds.
LAST_ERROR = ""


def install(log_path: Path) -> bool:
    """Install the VEH. Returns True on success; False (never fatal) if
    the Win32 bits are unavailable — the app runs fine without the logger.

    On failure the reason is left in LAST_ERROR. It is deliberately not
    swallowed silently: this module shipped broken for months precisely
    because a bare `except: return False` hid a typo and a wrong DLL.
    """
    global _INSTALLED, LAST_ERROR
    if _INSTALLED:
        return True
    try:
        k32 = ctypes.windll.kernel32
        # RtlCaptureStackBackTrace lives in ntdll. NOT dbghelp ("CaptureStack
        # BackTrace" is a kernel32 alias that is absent on this Windows build),
        # and it returns USHORT, not ULONG.
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.RtlCaptureStackBackTrace.argtypes = [
            ctypes.c_ulong, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_ulong)]
        ntdll.RtlCaptureStackBackTrace.restype = ctypes.c_ushort

        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 0x00000004
        k32.GetModuleHandleExW.argtypes = [
            ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        k32.GetModuleHandleExW.restype = ctypes.c_void_p
        k32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                           ctypes.c_ulong]
        k32.GetModuleFileNameW.restype = ctypes.c_ulong

        EXCEPTION_CONTINUE_SEARCH = 1
        max_frames = 192
        # Re-entrancy guard: the handler itself can fault (it allocates and
        # calls into the OS). Without this, a fault INSIDE the handler
        # re-enters it, faults again, and loops until the process dies with
        # an empty log — observed during development as 500+ nested calls.
        in_handler = [False]

        # A vectored handler takes exactly ONE argument — PEXCEPTION_POINTERS,
        # i.e. { PEXCEPTION_RECORD ExceptionRecord; PCONTEXT ContextRecord; }.
        # Declaring three parameters (as an earlier version did) makes the
        # callback read garbage, fault inside itself, and re-enter forever.
        @ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
        def _veh(ExceptionInfo):
            if in_handler[0]:
                return EXCEPTION_CONTINUE_SEARCH
            in_handler[0] = True
            try:
                # First pointer-sized field of EXCEPTION_POINTERS is the
                # EXCEPTION_RECORD; its first field is DWORD ExceptionCode.
                rec = ctypes.cast(
                    ExceptionInfo, ctypes.POINTER(ctypes.c_void_p))[0]
                code_u = ctypes.cast(rec, ctypes.POINTER(ctypes.c_ulong))[0]
                # Only log C*-class (fatal) exceptions.
                if (code_u & 0xFFFF0000) != 0xC0000000:
                    return EXCEPTION_CONTINUE_SEARCH
                frames = (ctypes.c_void_p * max_frames)()
                n = ntdll.RtlCaptureStackBackTrace(0, max_frames, frames, None)
                n = min(int(n) if n else 0, max_frames)
                lines = [
                    f"==== {time.strftime('%Y-%m-%d %H:%M:%S')} "
                    f"exception 0x{code_u:08x} "
                    f"pid={k32.GetCurrentProcessId()} frames={n} ===="]
                for i in range(n):
                    addr = ctypes.cast(frames[i], ctypes.c_void_p).value
                    if not addr:
                        continue
                    mod = ctypes.c_void_p()
                    if k32.GetModuleHandleExW(
                            GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
                            ctypes.c_void_p(addr), ctypes.byref(mod)):
                        buf = ctypes.create_unicode_buffer(512)
                        k32.GetModuleFileNameW(mod, buf, 512)
                        base = ctypes.cast(mod, ctypes.c_void_p).value
                        lines.append(
                            f"  {i:3d} 0x{addr:012x}  "
                            f"{buf.value.split(chr(92))[-1]}+0x{addr - base:06x}")
                    else:
                        lines.append(f"  {i:3d} 0x{addr:012x}  <no module>")
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
            except Exception:
                # Nothing useful can be done from inside a fatal handler, and
                # raising here would replace the real crash. Swallow, but the
                # install-time failures above are still reported via LAST_ERROR.
                pass
            finally:
                in_handler[0] = False
            return EXCEPTION_CONTINUE_SEARCH


        # keep a module-level ref so the callback is never GC'd
        globals()["_veh_ref"] = _veh
        ok = k32.AddVectoredExceptionHandler(1, _veh)
        if not ok:
            LAST_ERROR = "AddVectoredExceptionHandler returned NULL"
            return False
        _INSTALLED = True
        LAST_ERROR = ""
        return True
    except Exception as e:
        LAST_ERROR = f"{type(e).__name__}: {e}"
        return False

