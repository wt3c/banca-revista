from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from banca_revista.archive import ConversionError
from banca_revista.cbr import convert_to_cbr
from banca_revista.container import extract_container, find_comic_entries, inspect_container

# "Há" com "a" cirílico (U+0430), como no ZIP real do Wolverine.
HA = "H\u0430"

requires_rar = pytest.mark.skipif(
    not shutil.which("rar") or not shutil.which("unrar"), reason="rar e unrar não instalados"
)


def _cbz_bytes(page: bytes = b"\xff\xd8\xffpage") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("001.jpg", page)
    return buffer.getvalue()


def _write_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_find_comic_entries_sorts_naturally_and_ignores_extras() -> None:
    names = ["serie/issue 10.cbr", "serie/issue 2.CBZ", "serie/issue 1.pdf", "serie/", "info.txt", "__MACOSX/x.cbr"]

    assert find_comic_entries(names) == ("serie/issue 1.pdf", "serie/issue 2.CBZ", "serie/issue 10.cbr")


def test_find_comic_entries_returns_empty_for_image_archive() -> None:
    assert find_comic_entries(["001.jpg", "002.png", "ComicInfo.xml"]) == ()


def test_find_comic_entries_treats_images_with_extra_comic_as_regular_archive() -> None:
    assert find_comic_entries(["001.jpg", "creditos.pdf", "creditos.cbr"]) == ()


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["../issue.cbr"], "insegura"),
        (["/abs/issue.cbr"], "insegura"),
        (["a/Issue.cbr", "b/issue.CBR"], "mesma saída"),
    ],
)
def test_find_comic_entries_rejects_ambiguous_or_unsafe_names(names: list[str], message: str) -> None:
    with pytest.raises(ConversionError, match=message):
        find_comic_entries(names)


def test_inspect_container_returns_none_for_image_zip(tmp_path: Path) -> None:
    source = _write_zip(tmp_path / "comic.zip", {"001.jpg": b"\xff\xd8\xffpage"})

    assert inspect_container(source) is None


def test_inspect_container_lists_comics_inside_zip_without_writing(tmp_path: Path) -> None:
    source = _write_zip(
        tmp_path / "Rainha.zip",
        {"[X]Rainha_02.cbz": _cbz_bytes(), "[X]Rainha_01.cbz": _cbz_bytes(), "leia.txt": b"x"},
    )

    inspection = inspect_container(source)

    assert inspection is not None
    assert inspection.archive_format == "zip"
    assert inspection.members == ("[X]Rainha_01.cbz", "[X]Rainha_02.cbz")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["Rainha.zip"]


def test_extract_zip_container_writes_each_comic_next_to_source(tmp_path: Path) -> None:
    pdf = b"%PDF-1.4 issue 1"
    cbz = _cbz_bytes()
    source = _write_zip(tmp_path / "Wolverine.zip", {f"w/{HA} #01.pdf": pdf, f"w/{HA} #02.cbz": cbz})
    original_hash = _sha256(source)
    inspection = inspect_container(source)
    assert inspection is not None

    extracted = extract_container(inspection, tmp_path)

    assert [(item.member, item.path.name, item.reused) for item in extracted] == [
        (f"w/{HA} #01.pdf", f"{HA} #01.pdf", False),
        (f"w/{HA} #02.cbz", f"{HA} #02.cbz", False),
    ]
    assert (tmp_path / f"{HA} #01.pdf").read_bytes() == pdf
    assert (tmp_path / f"{HA} #02.cbz").read_bytes() == cbz
    assert _sha256(source) == original_hash
    assert sorted(path.name for path in tmp_path.iterdir()) == [f"{HA} #01.pdf", f"{HA} #02.cbz", "Wolverine.zip"]


def test_extract_container_reuses_identical_file_and_never_overwrites(tmp_path: Path) -> None:
    source = _write_zip(tmp_path / "pack.zip", {"a.cbz": _cbz_bytes(b"\xff\xd8\xffa"), "b.cbz": _cbz_bytes()})
    inspection = inspect_container(source)
    assert inspection is not None
    extract_container(inspection, tmp_path)

    again = extract_container(inspection, tmp_path)

    assert [item.reused for item in again] == [True, True]

    different = tmp_path / "b.cbz"
    different.write_bytes(_cbz_bytes(b"\xff\xd8\xffoutra"))
    before = _sha256(different)
    with pytest.raises(ConversionError, match="já existe com conteúdo diferente"):
        extract_container(inspection, tmp_path)
    assert _sha256(different) == before
    assert not list(tmp_path.glob(".banca-*"))


def test_extract_container_rejects_member_with_wrong_content(tmp_path: Path) -> None:
    source = _write_zip(tmp_path / "pack.zip", {"fake.pdf": b"not a pdf"})
    inspection = inspect_container(source)
    assert inspection is not None

    with pytest.raises(ConversionError, match="não é PDF"):
        extract_container(inspection, tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["pack.zip"]


@requires_rar
def test_inspect_and_extract_rar_container(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "issue 2.cbz").write_bytes(_cbz_bytes(b"\xff\xd8\xff2"))
    (staging / "issue 1.pdf").write_bytes(b"%PDF-1.4 um")
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "pack.rar"
    subprocess.run(
        ["rar", "a", "-idq", "-ep1", "--", str(source), str(staging / "issue 2.cbz"), str(staging / "issue 1.pdf")],
        check=True,
    )

    inspection = inspect_container(source)
    assert inspection is not None
    assert inspection.archive_format == "rar"
    assert inspection.members == ("issue 1.pdf", "issue 2.cbz")

    extract_container(inspection, source_dir)

    assert (source_dir / "issue 1.pdf").read_bytes() == b"%PDF-1.4 um"
    assert (source_dir / "issue 2.cbz").read_bytes() == (staging / "issue 2.cbz").read_bytes()


def test_find_comic_entries_rejects_same_format_members_that_share_output_name() -> None:
    with pytest.raises(ConversionError, match="mesma saída"):
        find_comic_entries(["a/edicao.cbz", "b/Edicao.CBZ"])


def test_find_comic_entries_prefers_comic_format_over_ebook_with_same_name() -> None:
    names = ["Nix/Nix Vol. 03.epub", "Nix/Nix Vol. 03.cbz", "Nix/Nix Vol. 01.epub", "x.pdf", "X.mobi"]

    assert find_comic_entries(names) == ("Nix/Nix Vol. 01.epub", "Nix/Nix Vol. 03.cbz", "x.pdf")


def test_inspect_container_reports_ignored_duplicates(tmp_path: Path) -> None:
    source = _write_zip(
        tmp_path / "Nix.7z.zip", {"Nix/Nix Vol. 03.cbz": _cbz_bytes(), "Nix/Nix Vol. 03.epub": b"PK epub"}
    )

    inspection = inspect_container(source)

    assert inspection is not None
    assert inspection.members == ("Nix/Nix Vol. 03.cbz",)
    assert inspection.ignored == ("Nix/Nix Vol. 03.epub",)


def test_extract_zip_with_unsupported_compression_raises_conversion_error(tmp_path: Path) -> None:
    source = _write_zip(tmp_path / "pack.zip", {"issue.cbz": _cbz_bytes()})
    data = bytearray(source.read_bytes())
    # O CBZ interno também tem cabeçalhos ZIP: o local externo é o primeiro e o central externo, o último.
    for position in (data.index(b"PK\x03\x04") + 8, data.rindex(b"PK\x01\x02") + 10):
        data[position : position + 2] = (99).to_bytes(2, "little")
    source.write_bytes(bytes(data))
    inspection = inspect_container(source)
    assert inspection is not None

    with pytest.raises(ConversionError, match=r"issue\.cbz"):
        extract_container(inspection, tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["pack.zip"]


def test_extract_zip_with_corrupted_deflate_data_raises_conversion_error(tmp_path: Path) -> None:
    # Reproduz o ZIP real do Hulk: o zlib falha com "invalid stored block lengths" no meio da leitura.
    source = tmp_path / "pack.zip"
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("issue.cbz", _cbz_bytes())
    with zipfile.ZipFile(source) as archive:
        info = archive.getinfo("issue.cbz")
    data = bytearray(source.read_bytes())
    name_length = int.from_bytes(data[info.header_offset + 26 : info.header_offset + 28], "little")
    extra_length = int.from_bytes(data[info.header_offset + 28 : info.header_offset + 30], "little")
    start = info.header_offset + 30 + name_length + extra_length
    # Bloco "stored" com LEN e NLEN que não se complementam.
    data[start : start + 5] = b"\x00\x00\x00\x00\x00"
    source.write_bytes(bytes(data))
    inspection = inspect_container(source)
    assert inspection is not None

    with pytest.raises(ConversionError, match=r"issue\.cbz"):
        extract_container(inspection, tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["pack.zip"]


@requires_rar
def test_extract_corrupted_rar_member_publishes_nothing(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    payload = _cbz_bytes(b"\xff\xd8\xff" + bytes(range(256)) * 64)
    (staging / "issue.cbz").write_bytes(payload)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "pack.rar"
    subprocess.run(["rar", "a", "-idq", "-m0", "-ep1", "--", str(source), str(staging / "issue.cbz")], check=True)
    data = bytearray(source.read_bytes())
    middle = data.index(payload) + len(payload) // 2
    data[middle] ^= 0xFF
    source.write_bytes(bytes(data))
    inspection = inspect_container(source)
    assert inspection is not None

    with pytest.raises(ConversionError):
        extract_container(inspection, source_dir)
    assert sorted(path.name for path in source_dir.iterdir()) == ["pack.rar"]


@requires_rar
def test_convert_rar_with_images_and_extra_pdf_keeps_previous_behavior(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "001.jpg").write_bytes(b"\xff\xd8\xffpage")
    (staging / "creditos.pdf").write_bytes(b"%PDF-1.4")
    source = tmp_path / "comic.cbr"
    subprocess.run(["rar", "a", "-idq", "-ep1", "--", str(source), *map(str, staging.iterdir())], check=True)

    result = convert_to_cbr(source, tmp_path / "out" / "comic.cbr")

    assert result.page_count == 1


@pytest.mark.parametrize(
    "member", ["pack/livro.epub", "pack/livro.mobi", "pack/vol.7z", "pack/vol.zip", "pack/vol.rar"]
)
def test_find_comic_entries_accepts_ebooks_and_nested_archives(member: str) -> None:
    assert find_comic_entries([member, "pack/"]) == (member,)


def test_extract_container_accepts_mobi_by_signature(tmp_path: Path) -> None:
    mobi = b"\0" * 60 + b"BOOKMOBI" + b"\0" * 32
    source = _write_zip(tmp_path / "kamui.zip", {"Kamui 01.mobi": mobi})
    container = inspect_container(source)
    assert container is not None

    extracted = extract_container(container, tmp_path)

    assert [comic.path.read_bytes() for comic in extracted] == [mobi]


def test_extract_container_rejects_mobi_without_signature(tmp_path: Path) -> None:
    source = _write_zip(tmp_path / "kamui.zip", {"Kamui 01.mobi": b"not a mobi"})
    container = inspect_container(source)
    assert container is not None

    with pytest.raises(ConversionError, match="não é"):
        extract_container(container, tmp_path)
    assert not (tmp_path / "Kamui 01.mobi").exists()


def test_inspect_container_treats_zip_with_issue_folders_as_container(tmp_path: Path) -> None:
    source = _write_zip(
        tmp_path / "omnibus.cbr",
        {
            "1.Issue #1 (2018)/001.jpg": b"\xff\xd8\xffa",
            "1.Issue #1 (2018)/sub/002.jpg": b"\xff\xd8\xffb",
            "2.Issue #2 (2018)/001.jpg": b"\xff\xd8\xffc",
            "2.Issue #2 (2018)/scan.nfo": b"info",
        },
    )

    container = inspect_container(source)

    assert container is not None
    assert container.members == ("1.Issue #1 (2018).cbz", "2.Issue #2 (2018).cbz")
    assert not any(path.suffix == ".cbz" for path in tmp_path.iterdir())


@pytest.mark.parametrize(
    "members",
    [
        {"001.jpg": b"x", "cap 1/002.jpg": b"y", "cap 2/003.jpg": b"z"},
        {"cap 1/001.jpg": b"x", "cap 1/002.jpg": b"y"},
    ],
)
def test_inspect_container_keeps_single_comic_zips(tmp_path: Path, members: dict[str, bytes]) -> None:
    assert inspect_container(_write_zip(tmp_path / "comic.cbz", members)) is None


def test_extract_issue_folders_writes_one_cbz_per_folder_idempotently(tmp_path: Path) -> None:
    source = _write_zip(
        tmp_path / "omnibus.cbr",
        {
            "1.Issue #1/001.jpg": b"\xff\xd8\xffa",
            "1.Issue #1/sub/002.jpg": b"\xff\xd8\xffb",
            "2.Issue #2/001.jpg": b"\xff\xd8\xffc",
        },
    )
    container = inspect_container(source)
    assert container is not None

    first = extract_container(container, tmp_path)
    second = extract_container(container, tmp_path)

    assert [comic.path.name for comic in first] == ["1.Issue #1.cbz", "2.Issue #2.cbz"]
    assert [comic.reused for comic in first] == [False, False]
    assert [comic.reused for comic in second] == [True, True]
    with zipfile.ZipFile(tmp_path / "1.Issue #1.cbz") as archive:
        assert archive.namelist() == ["001.jpg", "sub/002.jpg"]
        assert archive.read("sub/002.jpg") == b"\xff\xd8\xffb"
