from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from banca_revista.archive import ConversionError, open_rar_member
from banca_revista.cbr import (
    PdfImage,
    _run,
    classify_zip_entries,
    convert_to_cbr,
    detect_cbr_source,
    pdf_lossless_eligible,
    system_tool_env,
)


def test_detect_cbr_source_uses_signature(tmp_path: Path) -> None:
    pdf = tmp_path / "disguised.zip"
    pdf.write_bytes(b"%PDF-1.4\n")

    assert detect_cbr_source(pdf) == "pdf"


def test_classify_zip_images_sorts_naturally() -> None:
    entries = classify_zip_entries(["volume/10.jpg", "volume/2.jpg", "volume/1.jpg", "ComicInfo.xml"])

    assert entries == ("volume/1.jpg", "volume/2.jpg", "volume/10.jpg")


@pytest.mark.parametrize("names", [["series/issue 1.cbr"], ["series/issue 1.cbz"], ["series/issue 1.pdf"]])
def test_classify_zip_rejects_comic_container(names: list[str]) -> None:
    with pytest.raises(ConversionError, match="contêiner de quadrinhos"):
        classify_zip_entries(names)


@pytest.mark.parametrize("names", [["../cover.jpg"], ["cover.jpg", "issue.cbr"], ["document.docx"], []])
def test_classify_zip_rejects_unsafe_or_ambiguous_content(names: list[str]) -> None:
    with pytest.raises(ConversionError):
        classify_zip_entries(names)


@pytest.mark.skipif(not shutil.which("rar") or not shutil.which("unrar"), reason="rar e unrar não instalados")
def test_convert_to_cbr_refuses_comic_container(tmp_path: Path) -> None:
    source = tmp_path / "pack.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("issue 1.pdf", b"%PDF-1.4")

    with pytest.raises(ConversionError, match="contêiner de quadrinhos"):
        convert_to_cbr(source, tmp_path / "pack.cbr")
    assert not (tmp_path / "pack.cbr").exists()


def test_pdf_lossless_requires_one_jpeg_per_page() -> None:
    images = (
        PdfImage(page=1, image_type="image", encoding="jpeg"),
        PdfImage(page=2, image_type="image", encoding="jpeg"),
    )

    assert pdf_lossless_eligible(2, images)
    assert not pdf_lossless_eligible(3, images)
    assert not pdf_lossless_eligible(2, (*images, PdfImage(page=2, image_type="smask", encoding="image")))


@pytest.mark.skipif(not shutil.which("rar") or not shutil.which("unrar"), reason="rar e unrar não instalados")
def test_convert_zip_images_creates_true_cbr_in_natural_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "comic.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("volume/10.jpg", b"\xff\xd8\xffpage-10")
        archive.writestr("volume/2.jpg", b"\xff\xd8\xffpage-2")
    output = tmp_path / "comic.cbr"

    result = convert_to_cbr(source, output)

    assert result.input_format == "zip"
    assert result.strategy == "zip-images"
    assert result.page_count == 2
    password_probe = subprocess.run(
        ["unrar", "t", "-idq", "-pwrong-password", "--", str(output)],
        check=False,
        capture_output=True,
    )
    assert password_probe.returncode == 0
    with open_rar_member(output, "000001.jpg") as first:
        assert first.read() == b"\xff\xd8\xffpage-2"
    with open_rar_member(output, "000002.jpg") as second:
        assert second.read() == b"\xff\xd8\xffpage-10"
    assert list(tmp_path.glob("__rar_*")) == []


def test_detect_cbr_source_recognizes_epub_and_mobi(tmp_path: Path) -> None:
    epub = tmp_path / "book.zip"
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("OEBPS/page.xhtml", "<html/>")
    mobi = tmp_path / "book.bin"
    mobi.write_bytes(b"\0" * 60 + b"BOOKMOBI" + b"\0" * 32)

    assert detect_cbr_source(epub) == "epub"
    assert detect_cbr_source(mobi) == "mobi"


def test_classify_zip_ignores_psd_that_duplicates_an_image() -> None:
    names = ["07/004.jpg", "07/004.psd", "07/003.jpg", "07/cover.png"]

    assert classify_zip_entries(names) == ("07/003.jpg", "07/004.jpg", "07/cover.png")


def test_classify_zip_rejects_psd_without_matching_image() -> None:
    with pytest.raises(ConversionError, match="ambíguo"):
        classify_zip_entries(["07/003.jpg", "07/004.psd"])


_OPF = """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata/>
  <manifest>
    <item id="b" href="text/b.xhtml" media-type="application/xhtml+xml"/>
    <item id="a" href="text/a.xhtml" media-type="application/xhtml+xml"/>
    <item id="i1" href="images/1.jpg" media-type="image/jpeg"/>
    <item id="i2" href="images/2.jpg" media-type="image/jpeg"/>
  </manifest>
  <spine><itemref idref="b"/><itemref idref="a"/></spine>
  <guide><reference type="text" title="Início" href="text/b.xhtml"/></guide>
</package>"""
_CONTAINER_XML = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def _write_image_epub(path: Path, page_1: bytes = b"\xff\xd8\xffpage-1", page_2: bytes = b"\xff\xd8\xffpage-2") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", _CONTAINER_XML)
        archive.writestr("OEBPS/content.opf", _OPF)
        archive.writestr("OEBPS/text/a.xhtml", '<html><body><img src="../images/1.jpg"/></body></html>')
        archive.writestr("OEBPS/text/b.xhtml", '<html><body><img src="../images/2.jpg"/></body></html>')
        archive.writestr("OEBPS/images/1.jpg", page_1)
        archive.writestr("OEBPS/images/2.jpg", page_2)
    return path


@pytest.mark.skipif(not shutil.which("rar") or not shutil.which("unrar"), reason="rar e unrar não instalados")
def test_convert_epub_follows_spine_order(tmp_path: Path) -> None:
    source = _write_image_epub(tmp_path / "Kamui 01.epub")
    output = tmp_path / "Kamui 01.cbr"

    result = convert_to_cbr(source, output)

    assert (result.input_format, result.strategy, result.page_count) == ("epub", "epub-images", 2)
    with open_rar_member(output, "000001.jpg") as first:
        assert first.read() == b"\xff\xd8\xffpage-2"


@pytest.mark.skipif(not shutil.which("rar") or not shutil.which("unrar"), reason="rar e unrar não instalados")
def test_convert_calibre_html_package(tmp_path: Path) -> None:
    source = tmp_path / "Beowulf.cbr"
    # Classes do template real de saída HTML do Calibre (visto em "Beowulf (Santiago Garcia).cbr").
    meta = (
        '<div class="calibreMeta"><div class="calibreMetaTitle"><h1><a href="x.html">Beowulf - Volume Único</a>'
        '</h1></div><div class="calibreMetaAuthor">Santiago García</div></div>'
    )
    toc = "".join(f"<li><a>{chapter}</a></li>" for chapter in ("Folha de rosto", "1. MONSTRO", "2. MÃE", "EPÍLOGO"))
    nav = '<a class="calibreAPrev">previous page</a><a class="calibreAHome">start</a><a class="calibreANext">next</a>'
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "x.html",
            f'<html><body>{meta}<div class="calibreMain"><div class="calibreEbookContent">'
            f'<div class="calibreTocIndex"><h2>Table of contents</h2><ul>{toc}</ul></div></div>'
            f'<div class="calibreEbNav">{nav}</div></div></body></html>',
        )
        archive.writestr("x_files/basic.css", "body {}")
        for index in (1, 2, 10):
            archive.writestr(
                f"x_files/text/part{index}.html",
                f'<html><body>{meta}<div class="calibreMain"><div class="calibreEbNavTop">{nav}</div>'
                f'<div class="calibreEbookContent"><img src="../images/{index:05d}.jpeg"/></div>'
                f'<div class="calibreToc"><ul>{toc}</ul></div><div class="calibreEbNav">{nav}</div></div>'
                "</body></html>",
            )
            archive.writestr(f"x_files/images/{index:05d}.jpeg", f"\xff\xd8\xffpage-{index}".encode("latin-1"))
    output = tmp_path / "out.cbr"

    result = convert_to_cbr(source, output)

    assert (result.input_format, result.strategy, result.page_count) == ("zip", "html-images", 3)
    with open_rar_member(output, "000003.jpeg") as last:
        assert last.read().endswith(b"page-10")


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("rar", "unrar", "ebook-convert", "magick")),
    reason="rar, unrar, ebook-convert e magick necessários",
)
def test_convert_mobi_through_ebook_convert(tmp_path: Path) -> None:
    pages = tmp_path / "pages"
    pages.mkdir()
    for name, color in (("1.jpg", "red"), ("2.jpg", "blue")):
        subprocess.run(["magick", "-size", "600x900", f"xc:{color}", str(pages / name)], check=True)
    epub = _write_image_epub(tmp_path / "book.epub", (pages / "1.jpg").read_bytes(), (pages / "2.jpg").read_bytes())
    mobi = tmp_path / "Kamui 01.mobi"
    # Como nos MOBIs reais, a capa EXTH é uma cópia recomprimida da página 1; ela não pode virar página extra.
    subprocess.run(
        ["ebook-convert", str(epub), str(mobi), "--cover", str(pages / "1.jpg")],
        check=True,
        capture_output=True,
        env=system_tool_env(),
    )
    output = tmp_path / "Kamui 01.cbr"

    result = convert_to_cbr(mobi, output)

    assert (result.input_format, result.strategy) == ("mobi", "mobi-ebook-convert")
    assert result.page_count == 2


def test_run_raises_conversion_error_on_timeout() -> None:
    with pytest.raises(ConversionError, match=r"sleep excedeu 0\.2 s"):
        _run(["sleep", "5"], tool="sleep", timeout=0.2)


def test_system_tool_env_hides_active_virtualenv() -> None:
    venv_bin = str(Path(sys.prefix) / "bin")

    env = system_tool_env()

    assert sys.prefix != sys.base_prefix, "a suíte roda dentro do venv do uv"
    assert venv_bin not in env["PATH"].split(os.pathsep)
    assert "VIRTUAL_ENV" not in env


def test_detect_cbr_source_treats_unreadable_mimetype_as_zip(tmp_path: Path) -> None:
    source = tmp_path / "locked.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
    # O zipfile zera o bit de cifragem ao gravar; marca-o nos cabeçalhos local (offset 6) e central (offset 8).
    data = bytearray(source.read_bytes())
    data[6] |= 0x1
    data[data.index(b"PK\x01\x02") + 8] |= 0x1
    source.write_bytes(bytes(data))

    assert detect_cbr_source(source) == "zip"
