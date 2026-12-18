"""通ったイベントをJSONLに記録する。記録は再生テスト(回帰テスト)の素材になる。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TextIO

from guide.protocol import Envelope


class JsonlRecorder:
    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh: TextIO = path.open("a", encoding="utf-8")

    @property
    def path(self) -> Path:
        return self._path

    def write(self, env: Envelope) -> None:
        self._fh.write(env.model_dump_json() + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def read_jsonl(path: Path) -> Iterator[Envelope]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield Envelope.model_validate_json(line)
