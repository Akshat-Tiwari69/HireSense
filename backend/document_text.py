"""Read text from untrusted PDF and DOCX files in a separate, limited process.

Resumes (public and bulk uploads) and question banks come from outside, and a
pathological or hostile file can make pypdf or python-docx run for minutes or
use gigabytes. Parsing in the API process would slow down the worker that
serves every request and live proctoring session, and could get it killed. So each file is read by a short-lived child Python process:

- It has a CPU-time limit, an address-space (memory) limit and a wall-clock
  timeout, after which it is killed. It cannot write files or dump core, and
  Python-level network calls fail. It also inherits the service's systemd
  sandbox. These limits contain resource use; they are not a boundary against
  an exploit in native code.
- It returns at most ``max_chars`` characters and reads at most
  ``DOCUMENT_PARSE_MAX_PAGES`` PDF pages.
- The API process only waits on a pipe, so other
  requests keep being served. At most ``DOCUMENT_PARSE_MAX_CONCURRENT`` files
  are read at once; further reads wait for a slot.

Settings, read from the environment (see backend/.env.example):
DOCUMENT_PARSE_TIMEOUT_SECONDS, DOCUMENT_PARSE_CPU_SECONDS,
DOCUMENT_PARSE_MEMORY_MB, DOCUMENT_PARSE_MAX_PAGES and
DOCUMENT_PARSE_MAX_CONCURRENT.

Running this file as a script is the child side; it only uses the standard
library, pypdf and python-docx.
"""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path


logger = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = ('.pdf', '.docx')

# (environment variable, default, minimum, maximum)
_SETTINGS = {
    'timeout_seconds': ('DOCUMENT_PARSE_TIMEOUT_SECONDS', 20, 2, 300),
    'cpu_seconds': ('DOCUMENT_PARSE_CPU_SECONDS', 15, 1, 300),
    'memory_mb': ('DOCUMENT_PARSE_MEMORY_MB', 512, 128, 4096),
    'max_pages': ('DOCUMENT_PARSE_MAX_PAGES', 100, 1, 2000),
    'max_concurrent': ('DOCUMENT_PARSE_MAX_CONCURRENT', 2, 1, 16),
}

# Waiting for a free slot longer than this reports the reader as busy.
_SLOT_WAIT_FACTOR = 3

MESSAGES = {
    'unsupported': 'Only PDF and DOCX files can be read.',
    'unreadable': 'The file could not be read as a valid PDF or DOCX document.',
    'too_large': 'The file is too large or complex to read.',
    'too_slow': 'The file took too long to read.',
    'busy': 'Too many files are being read right now. Please try again in a minute.',
    'failed': 'The file could not be read.',
}


class DocumentTextError(Exception):
    """A document could not be read; ``reason`` is one of MESSAGES' keys."""

    def __init__(self, reason, message=None):
        super().__init__(message or MESSAGES.get(reason, MESSAGES['failed']))
        self.reason = reason


@dataclass(frozen=True)
class ParseLimits:
    timeout_seconds: int
    cpu_seconds: int
    memory_mb: int
    max_pages: int
    max_concurrent: int


@dataclass(frozen=True)
class DocumentText:
    """Text blocks (PDF pages, or DOCX paragraphs then table cells) in order."""

    blocks: list
    truncated: bool
    pages_total: int | None
    pages_read: int | None

    @property
    def complete(self):
        """True when no characters or pages were left out."""
        return not self.truncated and self.pages_read == self.pages_total


def parse_limits():
    """The configured limits; raises RuntimeError for an invalid setting."""
    values = {}
    for field, (name, default, minimum, maximum) in _SETTINGS.items():
        raw = os.environ.get(name, '').strip() or str(default)
        try:
            value = int(raw)
        except ValueError as error:
            raise RuntimeError(f'{name} must be an integer') from error
        if not minimum <= value <= maximum:
            raise RuntimeError(f'{name} must be between {minimum} and {maximum}')
        values[field] = value
    return ParseLimits(**values)


_slots_lock = threading.Lock()
_slots = None


def _reader_slots(limits):
    global _slots
    with _slots_lock:
        if _slots is None or _slots[0] != limits.max_concurrent:
            _slots = (limits.max_concurrent, threading.BoundedSemaphore(limits.max_concurrent))
        return _slots[1]


def _child_command():
    # -I ignores PYTHON* variables and the user site, -B writes no bytecode.
    return [sys.executable, '-I', '-B', str(Path(__file__).resolve())]


def _kill(process):
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        process.kill()


def _run_child(request, limits):
    started = time.monotonic()
    # Escaped JSON uses at most 12 bytes for a character.
    output_limit = request['max_chars'] * 12 + 65_536
    process = subprocess.Popen(
        _child_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={},
        cwd='/',
        close_fds=True,
        start_new_session=True,
    )
    output = bytearray()
    overflow = threading.Event()

    def drain():
        while chunk := process.stdout.read(65_536):
            output.extend(chunk)
            if len(output) > output_limit:
                overflow.set()
                _kill(process)
                return

    # A thread drains the output, and stops a reader that writes too much, while
    # wait() keeps the time limit.
    reader = threading.Thread(target=drain, name='document-reader-output', daemon=True)
    reader.start()
    try:
        with contextlib.suppress(BrokenPipeError):
            process.stdin.write(json.dumps(request).encode('ascii'))
            process.stdin.close()
        process.wait(timeout=limits.timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.wait()
        reader.join(5)
        logger.warning(
            '[DOCUMENT] Reading stopped after the %ss time limit', limits.timeout_seconds
        )
        raise DocumentTextError('too_slow') from None
    except BaseException:
        _kill(process)
        with contextlib.suppress(Exception):
            process.wait()
        raise
    finally:
        with contextlib.suppress(OSError):
            process.stdin.close()
    reader.join(5)
    with contextlib.suppress(OSError):
        process.stdout.close()

    elapsed = time.monotonic() - started
    if overflow.is_set() or reader.is_alive():
        logger.warning('[DOCUMENT] Reader output was too large or never ended')
        raise DocumentTextError('failed')
    if process.returncode != 0:
        killed_by = -process.returncode if process.returncode < 0 else None
        if killed_by in (signal.SIGXCPU, signal.SIGKILL):
            logger.warning('[DOCUMENT] Reading stopped at the %ss CPU limit', limits.cpu_seconds)
            raise DocumentTextError('too_slow')
        logger.warning(
            '[DOCUMENT] Reader exited with status %s after %.1fs', process.returncode, elapsed
        )
        raise DocumentTextError('failed')
    try:
        result = json.loads(bytes(output))
    except ValueError:
        raise DocumentTextError('failed') from None
    if not isinstance(result, dict):
        raise DocumentTextError('failed')
    if not result.get('ok'):
        reason = result.get('error')
        logger.info(
            '[DOCUMENT] File not read (%s, %s)', reason, str(result.get('detail'))[:80]
        )
        raise DocumentTextError(reason if reason in MESSAGES else 'failed')
    return DocumentText(
        blocks=[str(block) for block in result.get('blocks') or []],
        truncated=bool(result.get('truncated')),
        pages_total=result.get('pages_total'),
        pages_read=result.get('pages_read'),
    )


def read_document(path, *, max_chars, include_tables=False, skip_blank=False, wait_seconds=None):
    """Read a PDF or DOCX file's text in a limited child process.

    ``wait_seconds`` is how long to wait for a free reader, by default long
    enough for the ones before it to finish.

    Raises DocumentTextError when the file cannot be read within the limits.
    """
    path = Path(path).resolve()
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise DocumentTextError('unsupported')
    limits = parse_limits()
    request = {
        'path': str(path),
        'max_chars': int(max_chars),
        'max_pages': limits.max_pages,
        'include_tables': bool(include_tables),
        'skip_blank': bool(skip_blank),
        'memory_mb': limits.memory_mb,
        'cpu_seconds': limits.cpu_seconds,
    }
    slots = _reader_slots(limits)
    if wait_seconds is None:
        wait_seconds = limits.timeout_seconds * _SLOT_WAIT_FACTOR
    if not slots.acquire(timeout=wait_seconds):
        logger.warning('[DOCUMENT] No free reader slot; reporting busy')
        raise DocumentTextError('busy')
    try:
        return _run_child(request, limits)
    finally:
        slots.release()


# ---------------------------------------------------------------------------
# Child side. Runs as ``python -I -B document_text.py`` with the request on stdin.
# ---------------------------------------------------------------------------

def _die_with_parent():
    """Ask Linux to kill this reader if the API worker that started it dies."""
    with contextlib.suppress(Exception):
        import ctypes

        pr_set_pdeathsig = 1
        ctypes.CDLL(None, use_errno=True).prctl(pr_set_pdeathsig, signal.SIGKILL)


def _apply_limits(memory_mb, cpu_seconds):
    import resource

    memory = int(memory_mb) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    # SIGXCPU at the soft limit, SIGKILL a second later.
    resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds), int(cpu_seconds) + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _refuse_network():
    import socket

    def refused(*_args, **_kwargs):
        raise OSError('network access is disabled while reading documents')

    for name in ('socket', 'create_connection', 'create_server', 'getaddrinfo', 'socketpair', 'fromfd'):
        setattr(socket, name, refused)


class _Collector:
    def __init__(self, max_chars, skip_blank):
        self.blocks = []
        self.remaining = max_chars
        self.skip_blank = skip_blank
        self.truncated = False

    def add(self, text):
        """Keep a block; returns False once the character budget is spent."""
        text = text or ''
        if self.skip_blank and not text.strip():
            return True
        # Count the separator a caller will join blocks with.
        cost = len(text) + (1 if self.blocks else 0)
        if cost > self.remaining:
            self.truncated = True
            keep = max(0, self.remaining - (1 if self.blocks else 0))
            if keep:
                self.blocks.append(text[:keep])
            self.remaining = 0
            return False
        self.blocks.append(text)
        self.remaining -= cost
        return True


def _extract(request):
    path = request['path']
    collector = _Collector(int(request['max_chars']), bool(request.get('skip_blank')))
    pages_total = pages_read = None
    suffix = Path(path).suffix.lower()
    if suffix == '.pdf':
        from pypdf import PdfReader

        _refuse_network()
        with open(path, 'rb') as handle:
            reader = PdfReader(handle)
            pages = reader.pages
            pages_total = len(pages)
            pages_read = 0
            for index in range(min(pages_total, int(request['max_pages']))):
                pages_read += 1
                if not collector.add(pages[index].extract_text()):
                    break
    elif suffix == '.docx':
        from docx import Document

        _refuse_network()
        document = Document(path)
        for paragraph in document.paragraphs:
            if not collector.add(paragraph.text):
                break
        if request.get('include_tables') and not collector.truncated:
            for table in document.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if not collector.add(cell.text):
                            break
                    if collector.truncated:
                        break
                if collector.truncated:
                    break
    else:
        return {'ok': False, 'error': 'unsupported'}
    return {
        'ok': True,
        'blocks': collector.blocks,
        'truncated': collector.truncated,
        'pages_total': pages_total,
        'pages_read': pages_read,
    }


def _child_main():
    _die_with_parent()
    request = json.loads(sys.stdin.buffer.read(65_536))
    _apply_limits(request['memory_mb'], request['cpu_seconds'])
    try:
        result = _extract(request)
    except MemoryError:
        result = {'ok': False, 'error': 'too_large', 'detail': 'MemoryError'}
    except RecursionError:
        result = {'ok': False, 'error': 'too_large', 'detail': 'RecursionError'}
    except Exception as error:  # noqa: BLE001 - any parser failure means unreadable
        result = {'ok': False, 'error': 'unreadable', 'detail': type(error).__name__}
    try:
        output = json.dumps(result, ensure_ascii=True).encode('ascii')
    except MemoryError:
        output = b'{"ok": false, "error": "too_large", "detail": "MemoryError"}'
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()


if __name__ == '__main__':
    _child_main()
