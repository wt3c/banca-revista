"""Seleção de páginas EPUB e HTML usando arquivos ZIP reais."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from zipfile import ZipFile

import pytest

from banca_revista.archive import ConversionError
from banca_revista.ebook import epub_image_members, html_package_image_members, is_html_image_package

Selector = Callable[[list[str], Callable[[str], bytes]], tuple[str, ...]]


def _select(tmp_path: Path, files: dict[str, str | bytes], select: Selector) -> tuple[str, ...]:
    path = tmp_path / "livro.zip"
    with ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    with ZipFile(path) as archive:
        return select(archive.namelist(), archive.read)


def _epub(manifest: str, spine: str, *, metadata: str = "") -> dict[str, str | bytes]:
    return {
        "META-INF/container.xml": (
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>'
        ),
        "OEBPS/book.opf": (
            '<package xmlns="http://www.idpf.org/2007/opf">'
            f"<metadata>{metadata}</metadata><manifest>{manifest}</manifest>"
            f"<spine>{spine}</spine></package>"
        ),
    }


def _single_epub(body: str) -> dict[str, str | bytes]:
    files = _epub(
        '<item id="page" href="text/page.xhtml" media-type="application/xhtml+xml"/>',
        '<itemref idref="page"/>',
    )
    files["OEBPS/text/page.xhtml"] = f"<html><body>{body}</body></html>"
    return files


def test_epub_spine_order_and_duplicates(tmp_path: Path) -> None:
    files = _epub(
        '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="z" href="z.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="direct" href="3.png" media-type="image/png"/>',
        '<itemref idref="z"/><itemref idref="a"/><itemref idref="direct"/>',
    )
    files.update(
        {
            "OEBPS/a.xhtml": '<body><img src="1.jpg"><img src="2.jpg"></body>',
            "OEBPS/z.xhtml": '<body><img src="2.jpg"></body>',
            "OEBPS/1.jpg": b"first",
            "OEBPS/2.jpg": b"second",
            "OEBPS/3.png": b"third",
        }
    )
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/2.jpg", "OEBPS/1.jpg", "OEBPS/2.jpg", "OEBPS/3.png")


@pytest.mark.parametrize("attribute", ["xlink:href", "href"])
def test_epub_svg_image(tmp_path: Path, attribute: str) -> None:
    files = _single_epub(f'<svg><image {attribute}="../images/1.jpg"/></svg>')
    files["OEBPS/images/1.jpg"] = b"image"
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/images/1.jpg",)


@pytest.mark.parametrize("in_spine", [False, True])
def test_epub_metadata_cover(tmp_path: Path, in_spine: bool) -> None:
    files = _epub(
        '<item id="page" href="page.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="cover" href="cover.jpg" media-type="image/jpeg"/>',
        '<itemref idref="page"/>',
        metadata='<meta name="cover" content="cover"/>',
    )
    cover_tag = '<img src="cover.jpg">' if in_spine else ""
    files.update(
        {
            "OEBPS/page.xhtml": f'<body><img src="page.jpg">{cover_tag}</body>',
            "OEBPS/cover.jpg": b"cover",
            "OEBPS/page.jpg": b"page",
        }
    )
    expected = ("OEBPS/page.jpg", "OEBPS/cover.jpg") if in_spine else ("OEBPS/cover.jpg", "OEBPS/page.jpg")
    assert _select(tmp_path, files, epub_image_members) == expected


def test_encoded_relative_reference_and_object(tmp_path: Path) -> None:
    files = _single_epub(
        '<img src="../images/p%C3%A1gina%201.jpg?size=2#page">'
        '<object data="../images/2.PNG#image"></object>'
        '<object data="ignored.pdf"></object>'
    )
    files.update({"OEBPS/images/página 1.jpg": b"one", "OEBPS/images/2.PNG": b"two"})
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/images/página 1.jpg", "OEBPS/images/2.PNG")


@pytest.mark.parametrize("kind", ["epub", "html"])
def test_visible_text_rejected(tmp_path: Path, kind: str) -> None:
    body = f'<p>{"texto " * 20}</p><img src="1.jpg">'
    if kind == "epub":
        files = _single_epub(body)
        files["OEBPS/text/1.jpg"] = b"image"
        select = epub_image_members
        document = "OEBPS/text/page.xhtml"
    else:
        files = {"page.html": f"<body>{body}</body>", "1.jpg": b"image"}
        select = html_package_image_members
        document = "page.html"
    with pytest.raises(ConversionError, match=f"contém texto; não é um livro só de imagens: {document}"):
        _select(tmp_path, files, select)


@pytest.mark.parametrize("select", [epub_image_members, html_package_image_members])
def test_broken_image_reference(tmp_path: Path, select: Selector) -> None:
    files = (
        _single_epub('<img src="missing.jpg">')
        if select is epub_image_members
        else {"page.html": '<body><img src="missing.jpg"></body>', "other.jpg": b"image"}
    )
    with pytest.raises(ConversionError, match="referência inexistente"):
        _select(tmp_path, files, select)


def test_calibre_metadata_navigation_and_natural_order(tmp_path: Path) -> None:
    files = {
        "l8hpc8_files/text/part10.html": '<body><img src="../images/2.jpeg"></body>',
        "l8hpc8_files/text/part2.html": (
            "<html><head><title>head ignored</title></head><body>"
            f'<div class="extra calibreMeta"><h1>{"Título " * 20}</h1><p>{"Autor " * 20}</p></div>'
            f'<div class="calibreEbNavTop calibre1"><a>{"Anterior " * 20}</a></div>'
            f'<div class="calibreToc"><ul><li>{"Capítulo " * 20}</li></ul></div>'
            f'<div class="calibreTocIndex"><h2>{"Sumário " * 20}</h2></div>'
            f'<div class="calibreEbNav"><a>{"Próximo " * 20}</a></div>'
            f"<script>{'script ' * 20}</script><style>{'style ' * 20}</style>"
            '<img src="../images/1.jpeg"><img src="../images/1.jpeg"></body></html>'
        ),
        "l8hpc8_files/text/part1.html": "<body>   </body>",
        "l8hpc8_files/images/1.jpeg": b"one",
        "l8hpc8_files/images/2.jpeg": b"two",
        "l8hpc8_files/style.css": "body {}",
        "l8hpc8_files/": b"",
    }
    assert _select(tmp_path, files, html_package_image_members) == (
        "l8hpc8_files/images/1.jpeg",
        "l8hpc8_files/images/2.jpeg",
    )


def test_calibre_single_orphan_image_is_the_cover(tmp_path: Path) -> None:
    # A saída HTML do Calibre guarda a capa em images/ sem página que a referencie (visto no Beowulf).
    files = {"page.html": '<body><img src="1.jpg"></body>', "1.jpg": b"one", "9.jpg": b"cover"}

    assert _select(tmp_path, files, html_package_image_members) == ("9.jpg", "1.jpg")


def test_calibre_rejects_more_than_one_orphan_image(tmp_path: Path) -> None:
    files = {"page.html": '<body><img src="1.jpg"></body>', "1.jpg": b"one", "2.jpg": b"two", "3.jpg": b"three"}
    with pytest.raises(ConversionError, match=r"imagens fora das páginas HTML: 2\.jpg, 3\.jpg"):
        _select(tmp_path, files, html_package_image_members)


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, True), ({"extra.txt": "text"}, False), ({"META-INF/container.xml": ""}, False)],
)
def test_html_package_detection(tmp_path: Path, extra: dict[str, str], expected: bool) -> None:
    files = {"page.XHTML": "<body></body>", "1.JPG": b"image", "style.css": "", "folder/": "", **extra}
    path = tmp_path / "package.zip"
    with ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    with ZipFile(path) as archive:
        assert is_html_image_package(archive.namelist()) is expected


@pytest.mark.parametrize("names", [[], ["page.html"], ["1.jpg"]])
def test_html_package_requires_documents_and_images(names: list[str]) -> None:
    assert not is_html_image_package(names)


@pytest.mark.parametrize("name", ["../x.jpg", "/x.jpg", "folder/../x.jpg", "..\\x.jpg", "C:/x.jpg"])
@pytest.mark.parametrize("select", [epub_image_members, html_package_image_members])
def test_unsafe_entry(tmp_path: Path, name: str, select: Selector) -> None:
    with pytest.raises(ConversionError, match="entrada insegura"):
        _select(tmp_path, {name: b"image"}, select)


def test_detector_rejects_unsafe_entry() -> None:
    with pytest.raises(ConversionError, match="entrada insegura"):
        is_html_image_package(["../x.jpg", "page.html"])


@pytest.mark.parametrize("reference", ["../../../x.jpg", "/x.jpg", "https://example.org/x.jpg"])
def test_unsafe_reference(tmp_path: Path, reference: str) -> None:
    with pytest.raises(ConversionError, match="referência insegura"):
        _select(tmp_path, _single_epub(f'<img src="{reference}">'), epub_image_members)


def test_no_pages(tmp_path: Path) -> None:
    with pytest.raises(ConversionError, match="nenhuma página"):
        _select(tmp_path, _single_epub(""), epub_image_members)


def test_text_threshold_collapses_whitespace(tmp_path: Path) -> None:
    files = _single_epub(f'<p>{"a" * 80}   \n </p><img src="1.jpg">')
    files["OEBPS/text/1.jpg"] = b"image"
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/text/1.jpg",)


def test_malformed_xml(tmp_path: Path) -> None:
    with pytest.raises(ConversionError, match="XML inválido"):
        _select(tmp_path, {"META-INF/container.xml": "<broken>"}, epub_image_members)


def test_epub_keeps_non_consecutive_repeated_page(tmp_path: Path) -> None:
    files = _epub(
        '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c" href="c.xhtml" media-type="application/xhtml+xml"/>',
        '<itemref idref="a"/><itemref idref="b"/><itemref idref="c"/>',
    )
    files.update(
        {
            "OEBPS/a.xhtml": '<body><img src="1.jpg"></body>',
            "OEBPS/b.xhtml": '<body><img src="2.jpg"></body>',
            "OEBPS/c.xhtml": '<body><img src="1.jpg"></body>',
            "OEBPS/1.jpg": b"one",
            "OEBPS/2.jpg": b"two",
        }
    )
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/1.jpg", "OEBPS/2.jpg", "OEBPS/1.jpg")


def test_epub_reads_svg_documents_in_spine(tmp_path: Path) -> None:
    files = _epub(
        '<item id="p" href="p.svg" media-type="image/svg+xml"/>',
        '<itemref idref="p"/>',
    )
    files.update(
        {
            "OEBPS/p.svg": '<svg xmlns="http://www.w3.org/2000/svg"><image xlink:href="1.jpg"/></svg>',
            "OEBPS/1.jpg": b"one",
        }
    )
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/1.jpg",)


def test_epub_rejects_unknown_spine_item(tmp_path: Path) -> None:
    files = _epub('<item id="x" href="x.bin" media-type="application/octet-stream"/>', '<itemref idref="x"/>')
    files["OEBPS/x.bin"] = b"?"
    with pytest.raises(ConversionError, match="item do spine não suportado"):
        _select(tmp_path, files, epub_image_members)


def test_epub_can_skip_generated_cover_page(tmp_path: Path) -> None:
    files = _epub(
        '<item id="t" href="titlepage.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c" href="cover.jpg" media-type="image/jpeg"/>',
        '<itemref idref="t"/><itemref idref="a"/>',
        metadata='<meta name="cover" content="c"/>',
    )
    opf = str(files["OEBPS/book.opf"])
    files["OEBPS/book.opf"] = opf.replace(
        "</package>", '<guide><reference type="cover" href="titlepage.xhtml"/></guide></package>'
    )
    files.update(
        {
            "OEBPS/titlepage.xhtml": '<body><img src="cover.jpg"></body>',
            "OEBPS/a.xhtml": '<body><img src="1.jpg"></body>',
            "OEBPS/cover.jpg": b"cover",
            "OEBPS/1.jpg": b"one",
        }
    )
    assert _select(tmp_path, files, epub_image_members) == ("OEBPS/cover.jpg", "OEBPS/1.jpg")
    assert _select(tmp_path, files, partial(epub_image_members, include_cover=False)) == ("OEBPS/1.jpg",)
