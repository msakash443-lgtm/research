"""Text of an untrusted PDF or DOCX, parsed outside the calling process (X.300.2).

`read_pdf` and `read_docx` are the only way the API and the worker parse a document. Each parse runs in its own
short-lived process (`document_parser_child.py`) under a time, memory and output limit, and at most
`DOCUMENT_PARSE_MAX_CONCURRENT` run at once per API or worker process. The child gets no application settings or
secrets in its environment, but it runs as the same user: this bounds what a document can use up, it is not a sandbox.

A parsed text is kept in memory and reused for the same bytes and the same cap. Callers still read the stored file
first, so a withdrawn or missing file is never answered from memory, and a changed file has a different hash.

Failures: a document that cannot be read, or that hits a limit, raises a `FullTextError`. `ParserUnavailable` means
the parser failed, not the document: the API answers 503 and a worker task is retried.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import threading
from collections import OrderedDict
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

from app.config import Settings, get_settings
from app.document_parser_child import EXIT_OUT_OF_MEMORY
from app.docx_text import DocxTooLong, DocxUnreadable
from app.fulltext import (
    FullText,
    FullTextError,
    NoExtractableText,
    Page,
    PdfEncrypted,
    PdfTooManyPages,
    PdfUnreadable,
    Section,
)

CHILD = Path(__file__).with_name("document_parser_child.py")
# All the child inherits: enough to start Python, nothing the application is configured with.
CHILD_ENV_KEYS = ("SYSTEMROOT", "PATH", "LD_LIBRARY_PATH")
REUSE_MAX_BYTES = 64 * 1024 * 1024

_DOCUMENT_ERRORS = {
    error.__name__: error
    for error in (PdfUnreadable, PdfEncrypted, PdfTooManyPages, NoExtractableText, DocxUnreadable, DocxTooLong)
}


class ParseLimitExceeded(FullTextError):
    """The document needs more time, memory or output than one parse may use."""


class ParserUnavailable(Exception):
    """The parser could not run or stopped without an answer; says nothing about the document."""


class _Reuse:
    """The most recently used parser replies, kept as bytes so that their size is known, up to `max_bytes`."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._replies: OrderedDict[tuple[str, int, str], bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[str, int, str]) -> bytes | None:
        with self._lock:
            reply = self._replies.get(key)
            if reply is not None:
                self._replies.move_to_end(key)
            return reply

    def put(self, key: tuple[str, int, str], reply: bytes) -> None:
        with self._lock:
            if key in self._replies or len(reply) > self.max_bytes:
                return
            self._replies[key] = reply
            self._size += len(reply)
            while self._size > self.max_bytes:
                self._size -= len(self._replies.popitem(last=False)[1])

    def clear(self) -> None:
        with self._lock:
            self._replies.clear()
            self._size = 0


_reuse = _Reuse(REUSE_MAX_BYTES)


@lru_cache(maxsize=1)
def _slots() -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(get_settings().document_parse_max_concurrent)


def read_pdf(data: bytes, *, max_pages: int) -> FullText:
    """`fulltext.extract_pdf_text` in a limited process."""
    return _read("pdf", data, max_pages)


def read_docx(data: bytes, *, max_paragraphs: int) -> FullText:
    """`docx_text.extract_docx_text` in a limited process."""
    return _read("docx", data, max_paragraphs)


def _read(kind: str, data: bytes, cap: int) -> FullText:
    sha256 = hashlib.sha256(data).hexdigest()
    key = (kind, cap, sha256)
    reply = _reuse.get(key)
    if reply is not None:
        return _full_text(json.loads(reply))
    settings = get_settings()
    slots = _slots()
    if not slots.acquire(timeout=settings.document_parse_timeout_seconds):
        raise ParserUnavailable("Too many documents are being read at the moment; try again shortly.")
    try:
        # Someone else may have parsed the same file while this call waited.
        reply = _reuse.get(key) or _run(kind, data, cap, settings)
    finally:
        slots.release()
    parsed = json.loads(reply)
    if "error" in parsed:
        raise _DOCUMENT_ERRORS[parsed["error"]](parsed["message"])
    if parsed["sha256"] != sha256:
        raise ParserUnavailable("The document parser answered for different bytes.")
    _reuse.put(key, reply)
    return _full_text(parsed)


def _full_text(parsed: dict) -> FullText:
    return FullText(
        text=parsed["text"],
        pages=tuple(Page(*page) for page in parsed["pages"]),
        sections=tuple(Section(*section) for section in parsed["sections"]),
        empty_pages=tuple(parsed["empty_pages"]),
        sha256=parsed["sha256"],
    )


def _run(kind: str, data: bytes, cap: int, settings: Settings) -> bytes:
    """One child process, from start to exit. It is dead when this returns or raises."""
    timeout = settings.document_parse_timeout_seconds
    max_output = settings.document_parse_max_output_bytes
    # The clock below stops a slow parse. The CPU limit is for a child that outlives this process.
    argv = [
        sys.executable, "-I", "-B", str(CHILD), kind, str(cap),
        str(settings.document_parse_memory_mb * 1024 * 1024), str(math.ceil(timeout) + 5),
    ]
    try:
        child = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # a traceback can quote the document
            env={name: os.environ[name] for name in CHILD_ENV_KEYS if name in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise ParserUnavailable("The document parser could not be started.") from exc

    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        child.kill()

    clock = threading.Timer(timeout, stop)
    clock.daemon = True
    with child:
        try:
            clock.start()
            # The child reads all of stdin before it writes, so writing first cannot deadlock. A write fails only
            # when the child is gone, and its exit status then says why.
            with suppress(OSError):
                child.stdin.write(data)
            with suppress(OSError):
                child.stdin.close()
            output = child.stdout.read(max_output + 1)
            if len(output) > max_output:
                raise ParseLimitExceeded(f"its text is larger than {max_output} bytes (DOCUMENT_PARSE_MAX_OUTPUT_BYTES)")
            status = child.wait()
        finally:
            clock.cancel()
            child.kill()
    if status == 0:
        return output
    if timed_out.is_set():
        raise ParseLimitExceeded(f"reading it took longer than {timeout:g} seconds (DOCUMENT_PARSE_TIMEOUT_SECONDS)")
    if status == EXIT_OUT_OF_MEMORY:
        raise ParseLimitExceeded(
            f"reading it needs more than {settings.document_parse_memory_mb} MB of memory (DOCUMENT_PARSE_MEMORY_MB)"
        )
    raise ParserUnavailable(f"The document parser stopped without an answer (exit status {status}).")
