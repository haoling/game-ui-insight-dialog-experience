"""ログファイルを tail -F のように追いかける。

Windows でゲームがログを回せる(latest.log を圧縮して作り直す)ように、ファイルを開きっぱなしに
しない。毎回 開く → 前回の位置から読む → 閉じる を繰り返す。
ファイルが縮んだり別のファイルに置き換わったりしたら、先頭から読み直す。

``.gz``(ゲームが回した過去のログ。例 ``2026-12-18-1.log.gz``)は増えないので、
最初の poll で全部を返し、あとは何も返さない。
"""

from __future__ import annotations

import asyncio
import gzip
import os
from collections.abc import AsyncIterator
from pathlib import Path


class LogTail:
    def __init__(self, path: str | Path, *, from_start: bool = False) -> None:
        self.path = Path(path)
        self._pos: int | None = 0 if from_start else None  # None = 最初に見たときの末尾から
        self._ident: tuple[int, int] | None = None
        self._buf = b""
        self._archive_done = False

    @property
    def is_archive(self) -> bool:
        """圧縮された過去のログ(.gz)なら True。追いかけずに一度だけ全部読む。"""
        return self.path.suffix.lower() == ".gz"

    def _poll_archive(self) -> list[str]:
        if self._archive_done:
            return []
        try:
            data = gzip.decompress(self.path.read_bytes())
        except FileNotFoundError:
            return []
        self._archive_done = True
        return [ln.rstrip("\r") for ln in data.decode("utf-8", errors="replace").split("\n") if ln]

    def poll(self) -> list[str]:
        """いま増えている分の行を返す(改行で終わっていない最後の行は次回に回す)。"""
        if self.is_archive:
            return self._poll_archive()
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return []
        ident = (st.st_dev, st.st_ino)
        if self._pos is None:
            self._pos, self._ident = st.st_size, ident
            return []
        if (self._ident is not None and ident != self._ident) or st.st_size < self._pos:
            # 回された(作り直された)。新しいファイルの先頭から
            self._pos, self._buf = 0, b""
        self._ident = ident
        if st.st_size == self._pos:
            return []
        try:
            with self.path.open("rb") as f:
                f.seek(self._pos)
                chunk = f.read()
        except FileNotFoundError:
            return []
        self._pos += len(chunk)
        data = self._buf + chunk
        *lines, self._buf = data.split(b"\n")
        return [ln.decode("utf-8", errors="replace").rstrip("\r") for ln in lines]

    async def follow(self, interval: float = 0.25) -> AsyncIterator[str]:
        while True:
            for line in self.poll():
                yield line
            await asyncio.sleep(interval)


def default_minecraft_log() -> Path:
    """公式ランチャーの latest.log。Modパックのランチャー(CurseForge / Prism など)は
    インスタンスのフォルダの logs/latest.log を指定する。"""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / ".minecraft"
    elif (mac := Path.home() / "Library" / "Application Support" / "minecraft").exists():
        base = mac
    else:
        base = Path.home() / ".minecraft"
    return base / "logs" / "latest.log"
