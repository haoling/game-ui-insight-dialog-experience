"""起動時に ``.env`` を読む(依存を増やさないための小さな実装)。

- 置き場所はカレントディレクトリの ``.env``。``GUIDE_ENV_FILE`` で別のファイルを指定できる
- すでに設定されている環境変数は上書きしない(Docker / k8s で渡した値が勝つ)
- 書式は ``KEY=VALUE`` を1行ずつ。``#`` で始まる行と空行は無視。
  ``export`` は付けても付けなくてもよい
- 値をクォート(' か ")で囲むと、その中身をそのまま使う。
  囲まない値は `` #`` 以降をコメントとして捨てる
"""

from __future__ import annotations

import os
import re
from collections.abc import MutableMapping
from pathlib import Path

_LINE_RE = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*)$")


def parse_dotenv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE_RE.match(line)
        if m is None:
            continue
        value = m["value"].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
            if m["value"].strip()[0] == '"':
                value = value.replace("\\n", "\n").replace('\\"', '"')
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        out[m["key"]] = value
    return out


def load_dotenv(
    path: str | Path | None = None, environ: MutableMapping[str, str] | None = None
) -> Path | None:
    """``.env`` があれば読んで、まだ無い環境変数だけ足す。読んだファイルを返す。"""
    env = os.environ if environ is None else environ
    file = Path(path or env.get("GUIDE_ENV_FILE") or ".env")
    if not file.is_file():
        return None
    for key, value in parse_dotenv(file.read_text(encoding="utf-8-sig")).items():
        env.setdefault(key, value)
    return file
