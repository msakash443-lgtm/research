"""The process that parses one untrusted PDF or DOCX (X.300.2). `document_parser` starts it by path.

Arguments: kind (`pdf` or `docx`), page or paragraph cap, memory limit in bytes, CPU limit in seconds. The document
arrives on stdin; one JSON object leaves on stdout: the extracted text, or the `FullTextError` it was refused with.

The limits are set before the document is read, by the process on itself, and cannot be raised again. If they cannot
be set it stops, so a document is never parsed without them. On Linux it also cannot write files.
"""

import json
import os
import sys
from pathlib import Path

EXIT_OUT_OF_MEMORY = 3


def _limit_posix(memory_bytes: int, cpu_seconds: int) -> None:
    import resource

    for which, value in (
        (resource.RLIMIT_AS, memory_bytes),
        (resource.RLIMIT_CPU, cpu_seconds),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
    ):
        hard = resource.getrlimit(which)[1]
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)  # the host may already allow less
        resource.setrlimit(which, (value, value))


def _limit_windows(memory_bytes: int, cpu_seconds: int) -> None:
    """Put this process in a job object, the only way to cap memory on Windows. It may not start other processes."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),  # in 100 ns
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    process_time, active_process, process_memory = 0x2, 0x8, 0x100
    extended_limit_information = 9

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = process_time | active_process | process_memory
    limits.BasicLimitInformation.PerProcessUserTimeLimit = cpu_seconds * 10_000_000
    limits.BasicLimitInformation.ActiveProcessLimit = 1
    limits.ProcessMemoryLimit = memory_bytes
    job = kernel32.CreateJobObjectW(None, None)
    if (
        not job
        or not kernel32.SetInformationJobObject(job, extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits))
        or not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def _reply(kind: str, cap: int) -> bytes:
    from app.fulltext import FullTextError, extract_pdf_text

    data = sys.stdin.buffer.read()
    try:
        if kind == "pdf":
            full = extract_pdf_text(data, max_pages=cap)
        else:
            from app.docx_text import extract_docx_text

            full = extract_docx_text(data, max_paragraphs=cap)
    except FullTextError as exc:
        reply = {"error": type(exc).__name__, "message": str(exc)[:500]}
    else:
        reply = {
            "text": full.text,
            "pages": [[p.number, p.label, p.start, p.end] for p in full.pages],
            "sections": [[s.title, s.name, s.page, s.start] for s in full.sections],
            "empty_pages": full.empty_pages,
            "sha256": full.sha256,
        }
    # A PDF can yield lone surrogates; `surrogatepass` carries them over unchanged, and json.loads reads them back.
    return json.dumps(reply, ensure_ascii=False).encode("utf-8", "surrogatepass")


def main() -> None:
    kind, cap, memory_bytes, cpu_seconds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
    (_limit_windows if sys.platform == "win32" else _limit_posix)(memory_bytes, cpu_seconds)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # `python -I` leaves the application off the path
    try:
        sys.stdout.buffer.write(_reply(kind, cap))
        sys.stdout.buffer.flush()
    except MemoryError:
        os._exit(EXIT_OUT_OF_MEMORY)  # nothing that needs memory may run now


if __name__ == "__main__":
    main()
