"""知識メモ: 調査係が調べたことを、ゲームごと・話題ごとの Markdown に出典付きで残す。

置き場所は ``knowledge/<ゲーム名>/<話題>.md``(GUIDE_KNOWLEDGE_DIR)。人が開いて直してもよい。
ページの丸写しはしない。要点と出典URL、調べた日だけを書く。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(name: str) -> str:
    """ファイル名に使えない文字を - に直す(Windows でも作れる名前にする)。"""
    s = _UNSAFE.sub("-", name.strip()).strip(" .-")
    return s[:80] or "general"


@dataclass(frozen=True)
class Point:
    """調べて分かったこと1つと、その出典。"""

    text: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Note:
    topic: str
    updated: date | None
    path: Path

    def age_days(self, today: date) -> int | None:
        return None if self.updated is None else (today - self.updated).days


_UPDATED = re.compile(r"^updated:\s*(\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE)


class Knowledge:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, game: str) -> Path:
        return self.root / safe_name(game)

    def notes(self, game: str) -> list[Note]:
        """そのゲームの知識メモの一覧(話題の名前順)。"""
        d = self._dir(game)
        if not d.is_dir():
            return []
        out: list[Note] = []
        for f in sorted(d.glob("*.md")):
            if f.name.startswith("_"):
                continue  # _profile.md など、話題ではないもの
            m = _UPDATED.search(f.read_text(encoding="utf-8", errors="replace")[:500])
            updated = date.fromisoformat(m.group(1)) if m else None
            out.append(Note(topic=f.stem, updated=updated, path=f))
        return out

    def read(self, game: str, topic: str) -> str | None:
        f = self._dir(game) / f"{safe_name(topic)}.md"
        return f.read_text(encoding="utf-8") if f.is_file() else None

    def write(self, game: str, topic: str, points: list[Point], today: date) -> Path:
        """話題のメモを書き直す(新しく調べた分が古い分に代わる)。"""
        d = self._dir(game)
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{safe_name(topic)}.md"
        lines = ["---", f"topic: {topic}", f"game: {game}", f"updated: {today.isoformat()}", "---"]
        lines.append("")
        for p in points:
            refs = " ".join(f"[出典{i + 1}]({u})" for i, u in enumerate(p.sources))
            lines.append(f"- {p.text}" + (f" {refs}" if refs else ""))
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f
