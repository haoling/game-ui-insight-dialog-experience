# pyright: basic
import os
from pathlib import Path

from guide.eye.tail import LogTail


def test_starts_at_end_by_default_and_follows(tmp_path: Path) -> None:
    f = tmp_path / "latest.log"
    f.write_bytes(b"old 1\nold 2\n")
    t = LogTail(f)
    assert t.poll() == []
    with f.open("ab") as w:
        w.write("新しい行\npart".encode())
    assert t.poll() == ["新しい行"]
    with f.open("ab") as w:
        w.write(b"ial\r\n")
    assert t.poll() == ["partial"]


def test_from_start_and_missing_file(tmp_path: Path) -> None:
    f = tmp_path / "latest.log"
    t = LogTail(f, from_start=True)
    assert t.poll() == []
    f.write_bytes(b"a\nb\n")
    assert t.poll() == ["a", "b"]


def test_rotation_reads_new_file_from_start(tmp_path: Path) -> None:
    f = tmp_path / "latest.log"
    f.write_bytes(b"one\ntwo\nthree\n")
    t = LogTail(f, from_start=True)
    assert t.poll() == ["one", "two", "three"]
    os.replace(tmp_path / "latest.log", tmp_path / "2026-12-18-1.log")
    (tmp_path / "new.log").write_bytes(b"fresh\n")
    os.replace(tmp_path / "new.log", f)
    assert t.poll() == ["fresh"]


def test_truncation_reads_from_start(tmp_path: Path) -> None:
    f = tmp_path / "latest.log"
    f.write_bytes(b"long line here\n")
    t = LogTail(f, from_start=True)
    t.poll()
    f.write_bytes(b"x\n")
    assert t.poll() == ["x"]


def test_gz_archive_is_read_once_from_start(tmp_path: Path) -> None:
    import gzip

    f = tmp_path / "2026-12-18-1.log.gz"
    f.write_bytes(gzip.compress("一行目\r\n二行目\n".encode()))
    t = LogTail(f)  # from_start でなくても全部読む
    assert t.is_archive
    assert t.poll() == ["一行目", "二行目"]
    assert t.poll() == []
    assert LogTail(tmp_path / "missing.log.gz").poll() == []
