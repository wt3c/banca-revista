"""Seleção de páginas de livros em imagens, sem alterar o arquivo."""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from banca_revista.archive import IMAGE_EXTENSIONS, ConversionError, natural_key

_HTML_EXTENSIONS = frozenset({".html", ".htm", ".xhtml"})
_SPINE_DOCUMENT_EXTENSIONS = _HTML_EXTENSIONS | {".svg"}
_HTML_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html", "image/svg+xml"})
_CONTAINER = "META-INF/container.xml"
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_TEXT_BREAK_TAGS = frozenset(
    {
        "address",
        "article",
        "blockquote",
        "br",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "p",
        "section",
        "td",
        "tr",
    }
)


def _members(names: Sequence[str]) -> dict[str, str]:
    members: dict[str, str] = {}
    for name in names:
        normalized = name.replace("\\", "/")
        path = PurePosixPath(normalized)
        if path.is_absolute() or ".." in path.parts or (len(normalized) > 1 and normalized[1] == ":"):
            raise ConversionError(f"entrada insegura no arquivo: {name!r}")
        if not normalized.endswith("/"):
            members.setdefault(posixpath.normpath(normalized), name)
    return members


def _suffix(name: str) -> str:
    return PurePosixPath(name).suffix.casefold()


def _resolve(document: str, reference: str, members: dict[str, str]) -> str:
    try:
        url = urlsplit(reference)
    except ValueError as error:
        raise ConversionError(f"referência inválida em {document}: {reference!r}") from error
    path = unquote(url.path).replace("\\", "/")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(document.replace("\\", "/")), path))
    if (
        url.scheme
        or url.netloc
        or path.startswith("/")
        or resolved == ".."
        or resolved.startswith("../")
        or (len(path) > 1 and path[1] == ":")
    ):
        raise ConversionError(f"referência insegura em {document}: {reference!r}")
    if resolved not in members:
        raise ConversionError(f"referência inexistente em {document}: {reference!r}")
    return members[resolved]


def _xml(name: str, read: Callable[[str], bytes]) -> ET.Element:
    try:
        return ET.fromstring(read(name))
    except ET.ParseError as error:
        raise ConversionError(f"XML inválido: {name}") from error


# Blocos que o template de saída HTML do Calibre põe em toda página: título/autor, navegação e sumário.
_CALIBRE_CHROME_CLASSES = frozenset({"calibreMeta", "calibreEbNav", "calibreEbNavTop", "calibreToc", "calibreTocIndex"})


class _PageParser(HTMLParser):
    """Coleta referências e texto visível de um documento HTML tolerante."""

    def __init__(self, *, calibre: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.calibre = calibre
        self.references: list[str] = []
        self.text: list[str] = []
        self.stack: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _TEXT_BREAK_TAGS:
            self.text.append(" ")
        attributes = dict(attrs)
        reference = None
        if tag == "img":
            reference = attributes.get("src")
        elif tag == "image":
            reference = attributes.get("href") or attributes.get("xlink:href")
        elif tag == "object":
            reference = attributes.get("data")
        if reference and _suffix(unquote(urlsplit(reference).path)) in IMAGE_EXTENSIONS:
            self.references.append(reference)
        classes = set((attributes.get("class") or "").split())
        ignored = (
            tag in {"script", "style"}
            or any(skip for _, skip in self.stack)
            or (self.calibre and not classes.isdisjoint(_CALIBRE_CHROME_CLASSES))
        )
        if tag not in _VOID_TAGS:
            self.stack.append((tag, ignored))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _TEXT_BREAK_TAGS:
            self.text.append(" ")
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if any(tag == "body" for tag, _ in self.stack) and not any(skip for _, skip in self.stack):
            self.text.append(data)


def _document_pages(
    name: str, read: Callable[[str], bytes], members: dict[str, str], *, calibre: bool = False
) -> list[str]:
    parser = _PageParser(calibre=calibre)
    try:
        parser.feed(read(name).decode("utf-8-sig"))
        parser.close()
    except (UnicodeError, ValueError) as error:
        raise ConversionError(f"documento HTML inválido: {name}") from error
    if len(" ".join("".join(parser.text).split())) > 80:
        raise ConversionError(f"documento contém texto; não é um livro só de imagens: {name}")
    return [_resolve(name.replace("\\", "/"), reference, members) for reference in parser.references]


def _pages(pages: Sequence[str]) -> tuple[str, ...]:
    # Só a repetição imediata é a mesma página (ex.: capa do titlepage seguida da página 1); uma imagem que volta
    # mais adiante é página legítima e fica, para a contagem continuar igual à da origem.
    result = tuple(page for index, page in enumerate(pages) if index == 0 or pages[index - 1] != page)
    if not result:
        raise ConversionError("nenhuma página-imagem foi encontrada no livro")
    return result


def epub_image_members(
    names: Sequence[str], read: Callable[[str], bytes], *, include_cover: bool = True
) -> tuple[str, ...]:
    """Ordena as páginas pelo spine do EPUB e inclui a capa ausente dele.

    Com ``include_cover=False``, a página de capa do guide e a capa dos metadados ficam de fora: é o caso do EPUB
    que o Calibre gera de um MOBI, em que a capa é a imagem EXTH (cópia recomprimida da página 1) e não uma página.
    """
    members = _members(names)
    if _CONTAINER not in members:
        raise ConversionError("EPUB sem META-INF/container.xml")
    container = _xml(members[_CONTAINER], read)
    rootfile = container.find(".//{*}rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ConversionError("EPUB sem caminho do OPF")
    opf_name = _resolve("", rootfile.attrib["full-path"], members)
    opf = _xml(opf_name, read)
    manifest = {
        item.attrib["id"]: (item.get("href", ""), item.get("media-type", ""))
        for item in opf.findall("./{*}manifest/{*}item")
        if "id" in item.attrib
    }
    skipped = set()
    if not include_cover:
        skipped = {
            _resolve(opf_name, reference.get("href", "").partition("#")[0], members)
            for reference in opf.findall("./{*}guide/{*}reference")
            if reference.get("type", "").casefold() == "cover" and reference.get("href")
        }
    pages: list[str] = []
    for itemref in opf.findall("./{*}spine/{*}itemref"):
        idref = itemref.get("idref", "")
        if idref not in manifest:
            raise ConversionError(f"item do spine ausente no manifest: {idref!r}")
        href, media_type = manifest[idref]
        name = _resolve(opf_name, href, members)
        if name in skipped:
            continue
        if media_type in _HTML_MEDIA_TYPES or _suffix(name) in _SPINE_DOCUMENT_EXTENSIONS:
            pages.extend(_document_pages(name, read, members))
        elif _suffix(name) in IMAGE_EXTENSIONS:
            pages.append(name)
        else:
            raise ConversionError(f"item do spine não suportado: {name} ({media_type or 'sem tipo'})")
    for meta in opf.findall("./{*}metadata/{*}meta") if include_cover else ():
        if meta.get("name") != "cover":
            continue
        cover_id = meta.get("content", "")
        if cover_id not in manifest:
            raise ConversionError(f"capa ausente no manifest: {cover_id!r}")
        cover = _resolve(opf_name, manifest[cover_id][0], members)
        if _suffix(cover) in IMAGE_EXTENSIONS and cover not in pages:
            pages.insert(0, cover)
        break
    return _pages(pages)


def is_html_image_package(names: Sequence[str]) -> bool:
    """Reconhece um pacote de HTML, CSS e imagens apenas pelos nomes."""
    members = _members(names)
    suffixes = {_suffix(name) for name in members}
    return (
        _CONTAINER not in members
        and bool(suffixes & _HTML_EXTENSIONS)
        and bool(suffixes & IMAGE_EXTENSIONS)
        and suffixes <= _HTML_EXTENSIONS | IMAGE_EXTENSIONS | {".css"}
    )


def html_package_image_members(names: Sequence[str], read: Callable[[str], bytes]) -> tuple[str, ...]:
    """Ordena páginas de HTML do Calibre; uma única imagem órfã é a capa, mais de uma é erro."""
    members = _members(names)
    if not is_html_image_package(names):
        raise ConversionError("o arquivo não é um pacote HTML de imagens")
    documents = sorted(
        (name for name in members.values() if _suffix(name) in _HTML_EXTENSIONS),
        key=lambda name: (natural_key(name), name),
    )
    pages: list[str] = []
    for document in documents:
        pages.extend(_document_pages(document, read, members, calibre=True))
    referenced = set(pages)
    orphans = sorted(
        (name for name in members.values() if _suffix(name) in IMAGE_EXTENSIONS and name not in referenced),
        key=lambda name: (natural_key(name), name),
    )
    if len(orphans) > 1:
        raise ConversionError(f"imagens fora das páginas HTML: {', '.join(orphans)}")
    # A saída HTML do Calibre grava a imagem de capa em images/ sem página que a mostre.
    return _pages([*orphans, *pages])
