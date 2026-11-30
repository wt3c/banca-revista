"""Conversão segura de PDF, ZIP, RAR, 7-Zip, EPUB e MOBI para CBR verdadeiro."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from banca_revista.archive import (
    IMAGE_EXTENSIONS,
    PDF_SIGNATURE,
    RAR4_SIGNATURE,
    RAR5_SIGNATURE,
    SEVENZIP_SIGNATURE,
    ZIP_SIGNATURES,
    ConversionError,
    inspect_rar,
    natural_key,
    open_rar_member,
)
from banca_revista.container import COMIC_EXTENSIONS, inspect_container, is_mobi
from banca_revista.ebook import epub_image_members, html_package_image_members, is_html_image_package
from banca_revista.metadata import ComicMetadata, parse_comic_metadata, read_rar_comment
from banca_revista.sevenzip import extract_7z_pages, inspect_7z

_CONTAINER_HINT = "contêiner de quadrinhos: use o comando batch, que extrai cada arquivo antes de converter"
_IGNORED_ZIP_EXTENSIONS = frozenset({".diz", ".nfo", ".txt", ".xml"})
_EPUB_MIMETYPE = b"application/epub+zip"
# Calibre converte MOBI de mangá em poucos segundos; o limite só impede que um travamento pare o lote.
EBOOK_CONVERT_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class PdfInspection:
    """Informações necessárias para escolher extração ou renderização."""

    page_count: int
    title: str | None
    author: str | None
    encrypted: bool
    lossless_images: bool


@dataclass(frozen=True)
class PdfImage:
    """Imagem enumerada pelo Poppler."""

    page: int
    image_type: str
    encoding: str


@dataclass(frozen=True)
class CbrConversionResult:
    """Resumo verificável de uma conversão concluída."""

    source: Path
    output: Path
    input_format: str
    page_count: int
    first_page: str
    strategy: str


def detect_cbr_source(path: Path) -> str:
    """Detecta PDF, ZIP, EPUB, MOBI, RAR ou 7-Zip pelo conteúdo, sem confiar na extensão."""
    with path.open("rb") as stream:
        signature = stream.read(8)
    if signature.startswith(PDF_SIGNATURE):
        return "pdf"
    if signature.startswith(ZIP_SIGNATURES):
        return "epub" if _is_epub(path) else "zip"
    if is_mobi(path):
        return "mobi"
    if signature.startswith((RAR4_SIGNATURE, RAR5_SIGNATURE)):
        return "rar"
    if signature.startswith(SEVENZIP_SIGNATURE):
        return "7z"
    raise ConversionError(f"a origem não é PDF, ZIP, EPUB, MOBI, RAR nem 7z: {path}")


def _is_epub(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.read("mimetype").strip() == _EPUB_MIMETYPE
    except (KeyError, zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error):
        # Membro ilegível (cifrado, compressão desconhecida, corrompido): segue como ZIP e a conversão relata o erro.
        return False


def convert_to_cbr(
    source: Path,
    output: Path,
    *,
    pdf_mode: str = "auto",
    dpi: int = 200,
    rar: str = "rar",
    unrar: str = "unrar",
    pdfinfo: str = "pdfinfo",
    pdfimages: str = "pdfimages",
    pdftoppm: str = "pdftoppm",
    sevenzip: str = "7z",
    ebook_convert: str = "ebook-convert",
) -> CbrConversionResult:
    """Converte PDF, ZIP, EPUB, MOBI, RAR ou 7-Zip em novo CBR atômico, preservando a origem."""
    original = source.resolve(strict=True)
    destination = output.resolve()
    input_format = detect_cbr_source(original)
    _validate_destination(destination)
    if pdf_mode not in {"auto", "lossless", "render"}:
        raise ConversionError("pdf_mode deve ser auto, lossless ou render")
    if not 72 <= dpi <= 600:
        raise ConversionError("o DPI deve estar entre 72 e 600")
    _require_executable(rar)
    _require_executable(unrar)
    if input_format in {"rar", "7z"} and inspect_container(original, unrar=unrar, sevenzip=sevenzip) is not None:
        raise ConversionError(f"o {input_format.upper()} é um {_CONTAINER_HINT}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{destination.stem}-", dir=destination.parent) as temporary_name:
        temporary = Path(temporary_name)
        pages_dir = temporary / "pages"
        pages_dir.mkdir()
        if input_format == "pdf":
            inspection = inspect_pdf(original, pdfinfo=pdfinfo, pdfimages=pdfimages)
            staged, hashes, strategy = _stage_pdf(
                original,
                inspection,
                pages_dir,
                mode=pdf_mode,
                dpi=dpi,
                pdfimages=pdfimages,
                pdftoppm=pdftoppm,
            )
            metadata = ComicMetadata(
                title=inspection.title or original.stem,
                authors=(inspection.author,) if inspection.author else (),
            )
        elif input_format == "zip":
            staged, hashes, strategy = _stage_zip(original, pages_dir)
            metadata = ComicMetadata(title=original.stem)
        elif input_format == "epub":
            staged, hashes = _stage_epub(original, pages_dir)
            strategy = "epub-images"
            metadata = ComicMetadata(title=original.stem)
        elif input_format == "mobi":
            staged, hashes = _stage_mobi(original, pages_dir, ebook_convert=ebook_convert)
            strategy = "mobi-ebook-convert"
            metadata = ComicMetadata(title=original.stem)
        elif input_format == "7z":
            staged, hashes = _stage_7z(original, pages_dir, sevenzip=sevenzip)
            strategy = "7z-normalized"
            metadata = ComicMetadata(title=original.stem)
        else:
            staged, hashes = _stage_rar(original, pages_dir, unrar=unrar)
            strategy = "cbr-normalized"
            metadata = _read_existing_metadata(original, fallback_title=original.stem, rar=rar)

        archive = temporary / "result.rar"
        _create_rar(archive, staged, metadata, rar=rar, temporary=temporary)
        _validate_cbr(archive, staged, hashes, unrar=unrar)
        _publish_without_overwrite(archive, destination)

    return CbrConversionResult(
        source=original,
        output=destination,
        input_format=input_format,
        page_count=len(staged),
        first_page=staged[0].name,
        strategy=strategy,
    )


def count_source_pages(source: Path, *, unrar: str = "unrar", pdfinfo: str = "pdfinfo", sevenzip: str = "7z") -> int:
    """Conta as páginas que ``convert_to_cbr`` publicaria, sem extrair nem escrever nada."""
    input_format = detect_cbr_source(source)
    if input_format == "pdf":
        inspection = inspect_pdf(source, pdfinfo=pdfinfo)
        if inspection.encrypted:
            raise ConversionError("PDF protegido por senha não é suportado")
        return inspection.page_count
    if input_format == "zip":
        with zipfile.ZipFile(source) as archive:
            return len(_zip_pages(archive)[0])
    if input_format == "epub":
        with zipfile.ZipFile(source) as archive:
            return len(epub_image_members(archive.namelist(), archive.read))
    if input_format == "mobi":
        # Contar exigiria converter o MOBI inteiro; sem contagem, a saída existente não é dada por válida.
        raise ConversionError("MOBI só tem páginas contadas na conversão")
    if input_format == "7z":
        return len(inspect_7z(source, sevenzip=sevenzip, flatten=False).pages)
    return len(inspect_rar(source, unrar=unrar, flatten=False).pages)


def inspect_pdf(path: Path, *, pdfinfo: str = "pdfinfo", pdfimages: str = "pdfimages") -> PdfInspection:
    """Inspeciona PDF e decide se uma imagem JPEG integral existe por página."""
    _require_executable(pdfinfo)
    _require_executable(pdfimages)
    info_result = _run([pdfinfo, os.fspath(path)], tool="pdfinfo", text=True)
    info = _parse_key_values(info_result.stdout)
    try:
        page_count = int(info["Pages"])
    except (KeyError, ValueError) as error:
        raise ConversionError("pdfinfo não informou uma quantidade válida de páginas") from error
    if page_count < 1:
        raise ConversionError("o PDF não possui páginas")
    encrypted = info.get("Encrypted", "no").casefold() != "no"
    image_result = _run([pdfimages, "-list", os.fspath(path)], tool="pdfimages", text=True)
    images = parse_pdfimages_list(image_result.stdout)
    lossless = pdf_lossless_eligible(page_count, images)
    return PdfInspection(
        page_count=page_count,
        title=info.get("Title") or None,
        author=info.get("Author") or None,
        encrypted=encrypted,
        lossless_images=lossless,
    )


def parse_pdfimages_list(output: str) -> tuple[PdfImage, ...]:
    """Analisa a tabela estável produzida por ``pdfimages -list``."""
    images: list[PdfImage] = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 9 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        images.append(PdfImage(page=int(fields[0]), image_type=fields[2].casefold(), encoding=fields[8].casefold()))
    return tuple(images)


def pdf_lossless_eligible(page_count: int, images: tuple[PdfImage, ...]) -> bool:
    """Exige exatamente uma imagem JPEG normal para cada página."""
    return len(images) == page_count and all(
        image.page == index and image.image_type == "image" and image.encoding == "jpeg"
        for index, image in enumerate(images, start=1)
    )


def classify_zip_entries(names: Iterable[str]) -> tuple[str, ...]:
    """Seleciona as imagens do ZIP e rejeita contêineres de quadrinhos ou conteúdo ambíguo."""
    images: list[str] = []
    comics: list[str] = []
    unexpected: list[str] = []
    names = list(names)
    image_stems = {
        PurePosixPath(name.replace("\\", "/")).with_suffix("").as_posix().casefold()
        for name in names
        if PurePosixPath(name).suffix.casefold() in IMAGE_EXTENSIONS
    }
    for raw_name in names:
        normalized = raw_name.replace("\\", "/")
        path = PurePosixPath(normalized)
        if path.is_absolute() or ".." in path.parts:
            raise ConversionError(f"entrada insegura no ZIP: {raw_name!r}")
        # Arquivo de trabalho do Photoshop ao lado da página já exportada (ex.: 004.psd e 004.jpg).
        if path.suffix.casefold() == ".psd" and path.with_suffix("").as_posix().casefold() in image_stems:
            continue
        if raw_name.endswith("/") or "__MACOSX" in path.parts or path.name.casefold() == "thumbs.db":
            continue
        suffix = path.suffix.casefold()
        if suffix in IMAGE_EXTENSIONS:
            images.append(raw_name)
        elif suffix in COMIC_EXTENSIONS:
            comics.append(raw_name)
        elif suffix not in _IGNORED_ZIP_EXTENSIONS:
            unexpected.append(raw_name)
    if unexpected or (images and comics):
        detail = unexpected[0] if unexpected else "imagens e quadrinhos no mesmo ZIP"
        raise ConversionError(f"conteúdo ZIP ambíguo: {detail}")
    if comics:
        raise ConversionError(f"o ZIP é um {_CONTAINER_HINT}")
    if not images:
        raise ConversionError("o ZIP não contém imagens")
    images.sort(key=natural_key)
    return tuple(images)


def _stage_pdf(
    source: Path,
    inspection: PdfInspection,
    pages_dir: Path,
    *,
    mode: str,
    dpi: int,
    pdfimages: str,
    pdftoppm: str,
) -> tuple[list[Path], dict[str, str], str]:
    if inspection.encrypted:
        raise ConversionError("PDF protegido por senha não é suportado")
    use_lossless = inspection.lossless_images and mode != "render"
    if mode == "lossless" and not inspection.lossless_images:
        raise ConversionError("o PDF não possui exatamente uma imagem JPEG por página")
    extracted_dir = pages_dir.parent / "pdf-extracted"
    extracted_dir.mkdir()
    prefix = extracted_dir / "page"
    if use_lossless:
        _run([pdfimages, "-j", os.fspath(source), os.fspath(prefix)], tool="pdfimages")
        strategy = "pdf-lossless"
    else:
        _require_executable(pdftoppm)
        _run(
            [
                pdftoppm,
                "-jpeg",
                "-r",
                str(dpi),
                "-jpegopt",
                "quality=92,optimize=y",
                os.fspath(source),
                os.fspath(prefix),
            ],
            tool="pdftoppm",
        )
        strategy = f"pdf-render-{dpi}dpi"
    extracted = sorted(
        (path for path in extracted_dir.iterdir() if path.is_file()), key=lambda path: natural_key(path.name)
    )
    if len(extracted) != inspection.page_count:
        raise ConversionError(
            f"o PDF possui {inspection.page_count} páginas, mas a conversão produziu {len(extracted)} imagens"
        )
    return (*_stage_files(extracted, pages_dir), strategy)


def _zip_pages(archive: zipfile.ZipFile) -> tuple[tuple[str, ...], str]:
    names = [info.filename for info in archive.infolist()]
    if is_html_image_package(names):
        # Livro exportado pelo Calibre como HTML: a ordem vem das páginas, não do nome das imagens.
        return html_package_image_members(names, archive.read), "html-images"
    return classify_zip_entries(names), "zip-images"


def _stage_zip(source: Path, pages_dir: Path) -> tuple[list[Path], dict[str, str], str]:
    with zipfile.ZipFile(source) as archive:
        _test_zip(archive)
        names, strategy = _zip_pages(archive)
        staged, hashes = _stage_zip_members(archive, names, pages_dir)
    return staged, hashes, strategy


def _stage_epub(source: Path, pages_dir: Path, *, include_cover: bool = True) -> tuple[list[Path], dict[str, str]]:
    with zipfile.ZipFile(source) as archive:
        _test_zip(archive)
        members = epub_image_members(archive.namelist(), archive.read, include_cover=include_cover)
        return _stage_zip_members(archive, members, pages_dir)


def _stage_mobi(source: Path, pages_dir: Path, *, ebook_convert: str) -> tuple[list[Path], dict[str, str]]:
    _require_executable(ebook_convert)
    epub = pages_dir.parent / "mobi.epub"
    _run(
        # Sem capa no MOBI, o Calibre fabricaria uma com o título em texto: seria uma página que não existe.
        [ebook_convert, os.fspath(source), os.fspath(epub), "--no-default-epub-cover"],
        tool="ebook-convert",
        timeout=EBOOK_CONVERT_TIMEOUT_SECONDS,
        env=system_tool_env(),
    )
    # A capa EXTH do MOBI vira titlepage no EPUB; as páginas do MOBI são só o fluxo de leitura.
    return _stage_epub(epub, pages_dir, include_cover=False)


def system_tool_env() -> dict[str, str]:
    """Ambiente sem o venv ativo, para ferramentas do sistema escritas em Python.

    O ``ebook-convert`` usa ``#!/usr/bin/env python3``: com o ``.venv/bin`` do ``uv run`` no PATH, ele rodaria no
    Python do projeto, não no do sistema para o qual o Calibre foi empacotado.
    """
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    if sys.prefix != sys.base_prefix:
        venv_bin = os.path.realpath(Path(sys.prefix) / "bin")
        paths = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(path for path in paths if os.path.realpath(path or ".") != venv_bin)
    return env


def _test_zip(archive: zipfile.ZipFile) -> None:
    bad_member = archive.testzip()
    if bad_member is not None:
        raise ConversionError(f"o ZIP falhou na validação CRC: {bad_member}")


def _stage_zip_members(
    archive: zipfile.ZipFile, names: Iterable[str], pages_dir: Path
) -> tuple[list[Path], dict[str, str]]:
    staged: list[Path] = []
    hashes: dict[str, str] = {}
    for name in names:
        with archive.open(name) as stream:
            _stage_stream(stream, Path(name).suffix, pages_dir, staged, hashes)
    return staged, hashes


def _stage_rar(source: Path, pages_dir: Path, *, unrar: str) -> tuple[list[Path], dict[str, str]]:
    staged: list[Path] = []
    hashes: dict[str, str] = {}
    inspection = inspect_rar(source, unrar=unrar, flatten=False)
    for page in inspection.pages:
        with open_rar_member(source, page.source_name, unrar=unrar) as stream:
            _stage_stream(stream, Path(page.output_name).suffix, pages_dir, staged, hashes)
    return staged, hashes


def _stage_7z(source: Path, pages_dir: Path, *, sevenzip: str) -> tuple[list[Path], dict[str, str]]:
    inspection = inspect_7z(source, sevenzip=sevenzip, flatten=False)
    extracted_dir = pages_dir.parent / "7z-extracted"
    extracted_dir.mkdir()
    return _stage_files(extract_7z_pages(inspection, extracted_dir, sevenzip=sevenzip), pages_dir)


def _stage_files(files: list[Path], pages_dir: Path) -> tuple[list[Path], dict[str, str]]:
    staged: list[Path] = []
    hashes: dict[str, str] = {}
    for source in files:
        with source.open("rb") as stream:
            _stage_stream(stream, source.suffix, pages_dir, staged, hashes)
    return staged, hashes


def _stage_stream(
    stream: BinaryIO,
    extension: str,
    pages_dir: Path,
    staged: list[Path],
    hashes: dict[str, str],
) -> None:
    suffix = extension.casefold()
    if suffix not in IMAGE_EXTENSIONS:
        raise ConversionError(f"formato de imagem não suportado: {extension}")
    destination = pages_dir / f"{len(staged) + 1:06d}{suffix}"
    digest = hashlib.sha256()
    with destination.open("wb") as output:
        while chunk := stream.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
    if destination.stat().st_size == 0:
        raise ConversionError(f"imagem vazia encontrada: {destination.name}")
    staged.append(destination)
    hashes[destination.name] = digest.hexdigest()


def _create_rar(archive: Path, pages: list[Path], metadata: ComicMetadata, *, rar: str, temporary: Path) -> None:
    comment = temporary / "ComicBookInfo.json"
    comment.write_text(metadata.to_comment(), encoding="utf-8")
    command = [
        rar,
        "a",
        "-ma5",
        "-m0",
        "-idq",
        "-ep1",
        f"-w{temporary}",
        f"-z{comment}",
        "--",
        os.fspath(archive),
        *(os.fspath(page) for page in pages),
    ]
    _run(command, tool="rar")
    if not archive.is_file():
        raise ConversionError("o rar não criou o arquivo CBR esperado")


def _validate_cbr(archive: Path, pages: list[Path], expected_hashes: dict[str, str], *, unrar: str) -> None:
    inspection = inspect_rar(archive, unrar=unrar)
    _validate_unencrypted(archive, inspection.pages[0].source_name, unrar=unrar)
    expected_names = [page.name for page in pages]
    actual_names = [page.output_name for page in inspection.pages]
    if actual_names != expected_names:
        raise ConversionError("a ordem ou os nomes das páginas mudaram durante a criação do CBR")
    for name in actual_names:
        digest = hashlib.sha256()
        with open_rar_member(archive, name, unrar=unrar) as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        if digest.hexdigest() != expected_hashes[name]:
            raise ConversionError(f"o conteúdo da página mudou durante a criação do CBR: {name}")


def _validate_unencrypted(archive: Path, first_page: str, *, unrar: str) -> None:
    """Confirma que uma senha arbitrária não é necessária para ler a primeira página."""
    try:
        result = subprocess.run(
            [unrar, "p", "-inul", "-p__banca_sem_senha__", "--", os.fspath(archive), first_page],
            check=False,
            capture_output=True,
        )
    except FileNotFoundError as error:
        raise ConversionError("o executável unrar não foi encontrado") from error
    if result.returncode != 0:
        raise ConversionError("o CBR gerado está protegido por senha")


def _validate_destination(destination: Path) -> None:
    if destination.suffix.casefold() != ".cbr":
        raise ConversionError("o arquivo de saída deve usar a extensão .cbr")
    if destination.exists():
        raise ConversionError(f"o arquivo de saída já existe: {destination}")


def _parse_key_values(output: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            values[key.strip()] = value.strip()
    return values


def _run(
    command: list[str],
    *,
    tool: str,
    text: bool = False,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=text, timeout=timeout, env=env)
    except FileNotFoundError as error:
        raise ConversionError(f"o executável {tool} não foi encontrado") from error
    except subprocess.TimeoutExpired as error:
        raise ConversionError(f"{tool} excedeu {timeout} s") from error
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode(errors="replace")
        stdout = result.stdout if text else result.stdout.decode(errors="replace")
        detail = stderr.strip() or stdout.strip() or f"código {result.returncode}"
        raise ConversionError(f"falha ao executar {tool}: {detail}")
    return result


def _require_executable(executable: str) -> None:
    if shutil.which(executable) is None:
        raise ConversionError(f"o executável {executable} não foi encontrado")


def _publish_without_overwrite(temporary: Path, destination: Path) -> None:
    try:
        os.link(temporary, destination)
    except FileExistsError as error:
        raise ConversionError(f"o arquivo de saída já existe: {destination}") from error


def _read_existing_metadata(source: Path, *, fallback_title: str, rar: str) -> ComicMetadata:
    try:
        parsed = parse_comic_metadata(read_rar_comment(source, rar=rar))
    except (ConversionError, UnicodeDecodeError):
        parsed = None
    return parsed or ComicMetadata(title=fallback_title)
