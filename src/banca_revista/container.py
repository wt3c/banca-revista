"""Inspeção e extração de ZIP/RAR/7z que agrupam quadrinhos, livros em imagens ou outros pacotes."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from banca_revista.archive import (
    IMAGE_EXTENSIONS,
    PDF_SIGNATURE,
    ConversionError,
    detect_archive_format,
    list_rar_entries,
    natural_key,
    open_rar_member,
)
from banca_revista.sevenzip import list_7z_entries, open_7z_member

# Livros (EPUB/MOBI) e pacotes aninhados também saem do contêiner; cada um é reavaliado na rodada seguinte.
COMIC_EXTENSIONS = frozenset({".cbr", ".cbz", ".pdf", ".epub", ".mobi", ".7z", ".zip", ".rar"})
MOBI_SIGNATURE = b"BOOKMOBI"
MOBI_SIGNATURE_OFFSET = 60
_HTML_EXTENSIONS = frozenset({".html", ".htm", ".xhtml"})
# Data fixa: o mesmo ZIP de origem gera sempre o mesmo .cbz, o que permite reaproveitar a extração.
_FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class ContainerInspection:
    """ZIP, RAR ou 7z cujo conteúdo são quadrinhos, não páginas."""

    source: Path
    archive_format: str
    members: tuple[str, ...]
    # Membro "<pasta>.cbz" -> entradas do ZIP que formam aquela edição (ZIP de várias edições em pastas).
    folders: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Cópias do mesmo título em formato menos preferido (ex.: EPUB ao lado do CBZ); ficam só no contêiner.
    ignored: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtractedComic:
    """Quadrinho publicado ao lado do contêiner; ``reused`` indica arquivo idêntico preexistente."""

    member: str
    path: Path
    reused: bool


# Mesmo título em vários formatos: fica o de menor valor; empate ou formato fora da tabela é ambíguo.
_FORMAT_PREFERENCE = {".cbr": 0, ".cbz": 0, ".pdf": 1, ".epub": 2, ".mobi": 3}


def find_comic_entries(names: Iterable[str]) -> tuple[str, ...]:
    """Seleciona os quadrinhos em ordem natural; vazio significa quadrinho comum (há imagens ou nada)."""
    return select_comic_entries(names)[0]


def select_comic_entries(names: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Devolve (quadrinhos escolhidos, duplicatas ignoradas por formato menos preferido)."""
    comics: list[str] = []
    has_images = False
    targets: dict[str, str] = {}
    for raw_name in names:
        path = PurePosixPath(raw_name.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts:
            raise ConversionError(f"entrada insegura no arquivo: {raw_name!r}")
        if raw_name.endswith(("/", "\\")) or "__MACOSX" in path.parts:
            continue
        suffix = path.suffix.casefold()
        if suffix in IMAGE_EXTENSIONS:
            has_images = True
        elif suffix in COMIC_EXTENSIONS:
            comics.append(raw_name)
    if has_images:
        # Imagens mandam: o arquivo é um quadrinho comum e o fluxo de conversão decide sobre os extras.
        return (), ()
    ignored: list[str] = []
    for raw_name in comics:
        key = PurePosixPath(raw_name.replace("\\", "/")).stem.casefold()
        if key in targets:
            kept, dropped = _pick_preferred(targets[key], raw_name)
            targets[key] = kept
            ignored.append(dropped)
            continue
        targets[key] = raw_name
    selected = sorted(targets.values(), key=natural_key)
    return tuple(selected), tuple(sorted(ignored, key=natural_key))


def _pick_preferred(first: str, second: str) -> tuple[str, str]:
    """Devolve (mantido, ignorado); recusa quando nenhum dos dois é claramente preferível."""
    ranks = [
        _FORMAT_PREFERENCE.get(PurePosixPath(name.replace("\\", "/")).suffix.casefold()) for name in (first, second)
    ]
    if None in ranks or ranks[0] == ranks[1]:
        raise ConversionError(f"quadrinhos produziriam a mesma saída: {first!r} e {second!r}")
    return (first, second) if ranks[0] < ranks[1] else (second, first)


def inspect_container(path: Path, *, unrar: str = "unrar", sevenzip: str = "7z") -> ContainerInspection | None:
    """Lista o conteúdo sem escrever nada; ``None`` quando não há quadrinhos dentro."""
    source = path.resolve(strict=True)
    archive_format = detect_archive_format(source)
    if archive_format == "zip":
        try:
            with zipfile.ZipFile(source) as archive:
                names = archive.namelist()
        except zipfile.BadZipFile as error:
            raise ConversionError(f"ZIP corrompido: {error}") from error
    elif archive_format == "7z":
        names = list_7z_entries(source, sevenzip=sevenzip)
    else:
        names = list_rar_entries(source, unrar=unrar)
    members, ignored = select_comic_entries(names)
    if members:
        return ContainerInspection(source=source, archive_format=archive_format, members=members, ignored=ignored)
    if archive_format == "zip" and (folders := find_issue_folders(names)):
        return ContainerInspection(source=source, archive_format="zip", members=tuple(folders), folders=folders)
    return None


def find_issue_folders(names: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Agrupa por pasta de topo um ZIP com várias edições; vazio quando é um quadrinho só.

    Exige duas ou mais pastas de topo com imagens, nenhuma imagem na raiz e nenhum HTML (EPUB e pacotes
    HTML têm fluxo próprio). Cada pasta vira o membro ``"<pasta>.cbz"``.
    """
    groups: dict[str, list[str]] = {}
    with_images: set[str] = set()
    for raw_name in names:
        path = PurePosixPath(raw_name.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts:
            raise ConversionError(f"entrada insegura no arquivo: {raw_name!r}")
        if raw_name.endswith(("/", "\\")) or "__MACOSX" in path.parts:
            continue
        suffix = path.suffix.casefold()
        if suffix in _HTML_EXTENSIONS:
            return {}
        if len(path.parts) == 1:
            if suffix in IMAGE_EXTENSIONS:
                return {}
            continue
        groups.setdefault(path.parts[0], []).append(raw_name)
        if suffix in IMAGE_EXTENSIONS:
            with_images.add(path.parts[0])
    if len(with_images) < 2:
        return {}
    return {
        f"{folder}.cbz": tuple(sorted(groups[folder], key=natural_key))
        for folder in sorted(with_images, key=natural_key)
    }


def extract_container(
    inspection: ContainerInspection,
    destination_dir: Path,
    *,
    unrar: str = "unrar",
    sevenzip: str = "7z",
) -> tuple[ExtractedComic, ...]:
    """Extrai cada quadrinho de forma atômica, sem sobrescrever nem alterar o contêiner."""
    destination = destination_dir.resolve(strict=True)
    extracted: list[ExtractedComic] = []
    if inspection.folders:
        with zipfile.ZipFile(inspection.source) as archive:
            for member in inspection.members:
                write = partial(_write_folder_cbz, archive, member, inspection.folders[member])
                extracted.append(_publish_member(write, member, destination))
    elif inspection.archive_format == "zip":
        with zipfile.ZipFile(inspection.source) as archive:
            for member in inspection.members:
                if archive.getinfo(member).flag_bits & 0x1:
                    raise ConversionError(f"quadrinho protegido por senha no ZIP: {member}")
                extracted.append(_extract_member(partial(archive.open, member), member, destination))
    elif inspection.archive_format == "7z":
        # Poucos quadrinhos por contêiner: ler cada um pelo stream evita extrair o pacote inteiro na origem.
        for member in inspection.members:
            opener = partial(open_7z_member, inspection.source, member, sevenzip=sevenzip)
            extracted.append(_extract_member(opener, member, destination))
    else:
        for member in inspection.members:
            opener = partial(open_rar_member, inspection.source, member, unrar=unrar)
            extracted.append(_extract_member(opener, member, destination))
    return tuple(extracted)


def _extract_member(
    open_stream: Callable[[], AbstractContextManager[BinaryIO]],
    member: str,
    destination_dir: Path,
) -> ExtractedComic:
    def write(output: BinaryIO) -> None:
        # O stream precisa fechar antes da publicação: é no fechamento que o unrar informa erro de CRC.
        with open_stream() as stream:
            shutil.copyfileobj(stream, output, 1024 * 1024)

    return _publish_member(write, member, destination_dir)


def _write_folder_cbz(archive: zipfile.ZipFile, member: str, entries: tuple[str, ...], output: BinaryIO) -> None:
    prefix = member.removesuffix(".cbz") + "/"
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as cbz:
        for entry in entries:
            info = archive.getinfo(entry)
            if info.flag_bits & 0x1:
                raise ConversionError(f"entrada protegida por senha no ZIP: {entry}")
            target = zipfile.ZipInfo(entry.replace("\\", "/").removeprefix(prefix), date_time=_FIXED_ZIP_DATE)
            target.external_attr = 0o644 << 16
            with archive.open(info) as source, cbz.open(target, "w") as destination:
                shutil.copyfileobj(source, destination, 1024 * 1024)


def _publish_member(write: Callable[[BinaryIO], None], member: str, destination_dir: Path) -> ExtractedComic:
    """Grava em temporário, valida e publica por hard link: nunca sobrescreve, reaproveita se idêntico."""
    target = destination_dir / PurePosixPath(member.replace("\\", "/")).name
    descriptor, temporary_name = tempfile.mkstemp(prefix=".banca-", suffix=".tmp", dir=destination_dir)
    temporary = Path(temporary_name)
    try:
        try:
            with os.fdopen(descriptor, "wb") as output:
                write(output)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as error:
            if isinstance(error, ConversionError):
                raise
            raise ConversionError(f"falha ao extrair {member!r}: {error}") from error
        _validate_comic(temporary, member)
        try:
            os.link(temporary, target)
        except FileExistsError:
            if _sha256(target) != _sha256(temporary):
                raise ConversionError(f"{target.name} já existe com conteúdo diferente em {destination_dir}") from None
            return ExtractedComic(member=member, path=target, reused=True)
        return ExtractedComic(member=member, path=target, reused=False)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def is_mobi(path: Path) -> bool:
    """MOBI/AZW traz ``BOOKMOBI`` no cabeçalho PalmDB, no deslocamento 60."""
    with path.open("rb") as stream:
        stream.seek(MOBI_SIGNATURE_OFFSET)
        return stream.read(len(MOBI_SIGNATURE)) == MOBI_SIGNATURE


def _validate_comic(path: Path, member: str) -> None:
    if PurePosixPath(member).suffix.casefold() == ".mobi":
        if not is_mobi(path):
            raise ConversionError(f"o conteúdo de {member!r} não é MOBI")
        return
    if PurePosixPath(member).suffix.casefold() == ".pdf":
        with path.open("rb") as stream:
            if not stream.read(len(PDF_SIGNATURE)).startswith(PDF_SIGNATURE):
                raise ConversionError(f"o conteúdo de {member!r} não é PDF")
        return
    try:
        detect_archive_format(path)
    except ConversionError as error:
        raise ConversionError(f"o conteúdo de {member!r} não é ZIP, RAR nem 7z") from error
