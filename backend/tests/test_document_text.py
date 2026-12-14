"""Untrusted documents are read in a limited child process (#72)."""

import json
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from docx import Document

import document_text
from document_text import DocumentTextError, read_document


MODULE_PATH = Path(document_text.__file__).resolve()


def _text_pdf(pages):
    """A minimal PDF whose pages show the given lines in Helvetica."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{4 + index * 2} 0 R" for index in range(len(pages)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, page in enumerate(pages):
        lines = [b"BT /F1 12 Tf 72 720 Td 14 TL"]
        lines += [f"({line}) Tj T*".encode("latin-1") for line in page.split("\n")]
        stream = b"\n".join([*lines, b"ET"])
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + index * 2} 0 R >>".encode()
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    output += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(output)


@pytest.fixture(autouse=True)
def _default_limits(monkeypatch):
    for name, *_ in document_text._SETTINGS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(document_text, "_slots", None)


def _docx(path, paragraphs, cells=()):
    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if cells:
        table = document.add_table(rows=1, cols=len(cells))
        for cell, value in zip(table.rows[0].cells, cells):
            cell.text = value
    document.save(path)
    return path


def test_reads_docx_paragraphs_and_optionally_tables(tmp_path):
    path = _docx(tmp_path / "resume.docx", ["Maya Rao", "", "maya@example.test"], ["Python", "SQL"])

    plain = read_document(path, max_chars=1_000)
    assert plain.blocks == ["Maya Rao", "", "maya@example.test"]
    assert plain.complete

    with_tables = read_document(path, max_chars=1_000, include_tables=True, skip_blank=True)
    assert with_tables.blocks == ["Maya Rao", "maya@example.test", "Python", "SQL"]


def test_reads_pdf_pages_up_to_the_page_limit(tmp_path, monkeypatch):
    path = tmp_path / "resume.pdf"
    path.write_bytes(_text_pdf(["Asha Verma\nasha@example.test", "Second page"]))

    document = read_document(path, max_chars=1_000)
    assert [block.split() for block in document.blocks] == [
        ["Asha", "Verma", "asha@example.test"],
        ["Second", "page"],
    ]
    assert (document.pages_total, document.pages_read, document.complete) == (2, 2, True)

    monkeypatch.setenv("DOCUMENT_PARSE_MAX_PAGES", "1")
    limited = read_document(path, max_chars=1_000)
    assert len(limited.blocks) == 1
    assert (limited.pages_total, limited.pages_read, limited.complete) == (2, 1, False)


def test_text_beyond_the_character_budget_is_cut(tmp_path):
    path = _docx(tmp_path / "long.docx", ["Maya Rao", "", "maya@example.test"])

    document = read_document(path, max_chars=12)

    # Joined with newlines, the kept text is exactly the budget.
    assert "\n".join(document.blocks) == "Maya Rao\n\nma"
    assert document.truncated and not document.complete


def test_a_file_the_parser_rejects_is_unreadable(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.7\nnot really a pdf\n%%EOF\n")

    with pytest.raises(DocumentTextError) as raised:
        read_document(path, max_chars=1_000)

    assert raised.value.reason == "unreadable"
    assert "valid PDF or DOCX" in str(raised.value)


def test_other_file_types_never_reach_a_parser(tmp_path, monkeypatch):
    monkeypatch.setattr(
        document_text.subprocess, "Popen", lambda *_a, **_k: pytest.fail("child started")
    )

    with pytest.raises(DocumentTextError) as raised:
        read_document(tmp_path / "notes.txt", max_chars=1_000)

    assert raised.value.reason == "unsupported"


@pytest.mark.parametrize(
    ("value", "message"),
    [("lots", "must be an integer"), ("64", "must be between 128 and 4096")],
)
def test_invalid_limits_are_refused(monkeypatch, value, message):
    monkeypatch.setenv("DOCUMENT_PARSE_MEMORY_MB", value)

    with pytest.raises(RuntimeError, match=f"DOCUMENT_PARSE_MEMORY_MB {message}"):
        document_text.parse_limits()


def _misbehaving_child(monkeypatch, tmp_path, body):
    """Run the real child entry point with ``_extract`` replaced by ``body``."""
    script = tmp_path / "misbehaving_child.py"
    script.write_text(
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('document_text', {str(MODULE_PATH)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "def misbehave(request):\n"
        + textwrap.indent(body, "    ")
        + "\nmodule._extract = misbehave\n"
        "module._child_main()\n"
    )
    monkeypatch.setattr(
        document_text, "_child_command", lambda: [sys.executable, "-I", "-B", str(script)]
    )
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7\n%%EOF\n")
    return resume


def test_a_reader_that_hangs_is_killed_at_the_time_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCUMENT_PARSE_TIMEOUT_SECONDS", "2")
    resume = _misbehaving_child(monkeypatch, tmp_path, "import time\ntime.sleep(60)")

    started = time.monotonic()
    with pytest.raises(DocumentTextError) as raised:
        read_document(resume, max_chars=1_000)

    assert raised.value.reason == "too_slow"
    assert time.monotonic() - started < 10


def test_a_reader_that_spins_is_stopped_at_the_cpu_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCUMENT_PARSE_CPU_SECONDS", "1")
    monkeypatch.setenv("DOCUMENT_PARSE_TIMEOUT_SECONDS", "60")
    resume = _misbehaving_child(monkeypatch, tmp_path, "while True:\n    pass")

    started = time.monotonic()
    with pytest.raises(DocumentTextError) as raised:
        read_document(resume, max_chars=1_000)

    assert raised.value.reason == "too_slow"
    assert time.monotonic() - started < 30


def test_a_reader_that_allocates_too_much_memory_fails_cleanly(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCUMENT_PARSE_MEMORY_MB", "256")
    resume = _misbehaving_child(monkeypatch, tmp_path, "return {'x': bytearray(1024 ** 3)}")

    with pytest.raises(DocumentTextError) as raised:
        read_document(resume, max_chars=1_000)

    assert raised.value.reason == "too_large"


@pytest.mark.parametrize(
    "body",
    [
        "with open(request['path'] + '.copy', 'wb') as handle:\n    handle.write(b'x')",
        "module._refuse_network()\nimport socket\nsocket.create_connection(('127.0.0.1', 9))",
    ],
    ids=["write a file", "open a connection"],
)
def test_a_reader_cannot_write_files_or_use_the_network(monkeypatch, tmp_path, body):
    resume = _misbehaving_child(monkeypatch, tmp_path, body)

    with pytest.raises(DocumentTextError) as raised:
        read_document(resume, max_chars=1_000)

    assert raised.value.reason == "unreadable"
    assert not (tmp_path / "resume.pdf.copy").exists() or (tmp_path / "resume.pdf.copy").stat().st_size == 0


def test_garbage_from_the_reader_is_not_trusted(monkeypatch, tmp_path):
    resume = _misbehaving_child(
        monkeypatch,
        tmp_path,
        "import sys\nsys.stdout.buffer.write(b'not json')\nsys.stdout.buffer.flush()\nraise SystemExit(0)",
    )

    with pytest.raises(DocumentTextError) as raised:
        read_document(resume, max_chars=1_000)

    assert raised.value.reason == "failed"


def test_reads_beyond_the_concurrency_limit_wait_then_report_busy(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCUMENT_PARSE_MAX_CONCURRENT", "1")
    monkeypatch.setattr(document_text, "_SLOT_WAIT_FACTOR", 0.1)
    release = threading.Event()
    entered = threading.Event()

    def slow_child(_request, _limits):
        entered.set()
        release.wait(10)
        return document_text.DocumentText(["done"], False, None, None)

    monkeypatch.setattr(document_text, "_run_child", slow_child)
    path = tmp_path / "resume.docx"
    first = {}
    reader = threading.Thread(target=lambda: first.update(doc=read_document(path, max_chars=10)))
    reader.start()
    assert entered.wait(5)

    with pytest.raises(DocumentTextError) as raised:
        read_document(path, max_chars=10)
    assert raised.value.reason == "busy"

    release.set()
    reader.join(5)
    assert first["doc"].blocks == ["done"]
    # The slot is free again.
    assert read_document(path, max_chars=10).blocks == ["done"]


def test_a_slow_document_does_not_stall_the_eventlet_worker(tmp_path):
    """The API worker keeps serving while a reader spins, as under gunicorn."""
    script = tmp_path / "eventlet_probe.py"
    child = tmp_path / "spinning_child.py"
    child.write_text("while True:\n    pass\n")
    # Escaped as JSON, this is far more than a pipe buffer holds.
    large = _docx(tmp_path / "large.docx", ["Café résumé naïve façade"] * 2_000)
    script.write_text(
        textwrap.dedent(
            f"""
            import eventlet
            eventlet.monkey_patch()

            import json, os, sys, time
            sys.path.insert(0, {str(MODULE_PATH.parent)!r})
            os.environ["DOCUMENT_PARSE_TIMEOUT_SECONDS"] = "2"
            import document_text

            large = document_text.read_document({str(large)!r}, max_chars=30_000)
            document_text._child_command = lambda: [sys.executable, "-I", "-B", {str(child)!r}]
            ticks = []

            def ticker():
                while True:
                    ticks.append(time.monotonic())
                    eventlet.sleep(0.01)

            eventlet.spawn(ticker)
            eventlet.sleep(0)
            started = time.monotonic()
            try:
                document_text.read_document({str(tmp_path / "resume.pdf")!r}, max_chars=100)
                reason = None
            except document_text.DocumentTextError as error:
                reason = error.reason
            finished = time.monotonic()
            during = [tick for tick in ticks if started <= tick <= finished]
            gaps = [b - a for a, b in zip(during, during[1:])]
            print(json.dumps({{
                "large_chars": len("\\n".join(large.blocks)),
                "large_truncated": large.truncated,
                "reason": reason,
                "elapsed": finished - started,
                "ticks": len(during),
                "longest_gap": max(gaps, default=0),
            }}))
            """
        )
    )

    completed = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=60, check=True
    )
    result = json.loads(completed.stdout.strip().splitlines()[-1])

    # A large document is read in full under eventlet, up to the budget.
    assert 29_900 < result["large_chars"] <= 30_000
    assert result["large_truncated"]
    assert result["reason"] == "too_slow"
    assert 1.5 <= result["elapsed"] < 10
    # The worker kept running its other green threads the whole time.
    assert result["ticks"] > 50
    assert result["longest_gap"] < 0.5
