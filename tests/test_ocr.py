from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from banca_revista.ocr import (
    OCR_MAX_SIDE,
    OcrError,
    OcrReport,
    PageOcr,
    _run_command,
    analyze_cbr,
    author_candidates,
    find_isbn,
    infer_candidates,
)


def test_find_isbn_prefers_valid_isbn13() -> None:
    text = "código 9784088768120 e ISBN4-08-876812-4"

    assert find_isbn(text) == "9784088768120"


def test_find_isbn_rejects_invalid_check_digit() -> None:
    assert find_isbn("ISBN 9784088768121") is None


def test_author_candidates_do_not_claim_editorial_labels() -> None:
    texts = ("Tsutomu Takahashi\nPlanet Manga\nSIDOOH 1",)

    assert author_candidates(texts) == ("Tsutomu Takahashi",)


def test_infer_candidates_keeps_evidence_and_confidence() -> None:
    pages = [
        PageOcr(page="(000).jpg", full_text="SIDOOH", author_region_texts=("Tsutomu Takahashi",)),
        PageOcr(page="(200).jpg", full_text="9784088768120"),
    ]

    candidates = infer_candidates("SIDOOH - Volume 01 [Packs de HQs].cbr", pages)

    assert [(item.field, item.value) for item in candidates] == [
        ("title", "SIDOOH"),
        ("volume", "01"),
        ("isbn", "9784088768120"),
        ("author_candidate", "Tsutomu Takahashi"),
    ]
    assert candidates[2].page == "(200).jpg"
    assert candidates[3].confidence < candidates[2].confidence


def test_report_serializes_path_as_json_string(tmp_path: Path) -> None:
    report = OcrReport(source=tmp_path / "comic.cbr", pages=(), candidates=())

    assert json.loads(report.to_json())["source"] == str(tmp_path / "comic.cbr")


needs_ocr_tools = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("rar", "unrar", "tesseract", "magick")),
    reason="rar, unrar, tesseract e magick necessários",
)


def test_run_command_raises_ocr_error_on_timeout() -> None:
    with pytest.raises(OcrError, match=r"excedeu 0\.2 s"):
        _run_command(["sleep", "5"], tool="sleep", timeout=0.2)


@needs_ocr_tools
def test_analyze_cbr_feeds_tesseract_only_downscaled_pages(tmp_path: Path) -> None:
    pages = tmp_path / "pages"
    pages.mkdir()
    subprocess.run(["magick", "-size", "4000x3053", "plasma:", os.fspath(pages / "002.jpg")], check=True)
    subprocess.run(["magick", "-size", "800x1200", "xc:white", os.fspath(pages / "001.jpg")], check=True)
    source = tmp_path / "comic.cbr"
    subprocess.run(
        ["rar", "a", "-ep1", "-idq", os.fspath(source), os.fspath(pages / "001.jpg"), os.fspath(pages / "002.jpg")],
        check=True,
    )
    log = tmp_path / "sizes.log"
    wrapper = tmp_path / "tesseract-spy"
    wrapper.write_text(
        f'#!/bin/sh\nmagick identify -format "%w %h\\n" "$1" >> "{log}"\nexec "{shutil.which("tesseract")}" "$@"\n'
    )
    wrapper.chmod(0o755)

    analyze_cbr(source, tesseract=os.fspath(wrapper))

    sizes = [tuple(map(int, line.split())) for line in log.read_text().splitlines()]
    assert sizes, "tesseract não foi chamado"
    assert max(max(size) for size in sizes) <= OCR_MAX_SIDE
