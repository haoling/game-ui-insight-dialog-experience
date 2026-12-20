"""読み上げる前の文の下ごしらえ。"""

from __future__ import annotations

import re

_URL = re.compile(r"https?://\S+")
_MARKDOWN = re.compile(r"[*_`#>|~]+")
# 絵文字・記号(読み上げると「〜マーク」などと読まれたり、黙って間が空いたりする)
_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U0000fe0f\U0000200d\U0001f1e6-\U0001f1ff]"
)
_SPACES = re.compile(r"[ \t\u3000]+")
# ここで区切る(区切り文字は前の文に残す)
_SENTENCE_END = re.compile("(?<=[。\uff01\uff1f!?♪…])|\n+")  # 全角の感嘆符・疑問符も

MAX_CHUNK = 120
"""1回に作る声の長さの上限(文字)。長いと最初の声が出るまで待たされる。"""
MIN_CHUNK = 12
"""これより短い文は次の文とまとめる(「うん。」だけを1回にすると、つなぎ目の間が目立つ)。"""


def clean(text: str) -> str:
    """URL・Markdown の記号・絵文字を除く。"""
    text = _URL.sub("リンク", text)
    text = _MARKDOWN.sub("", text)
    text = _EMOJI.sub("", text)
    return _SPACES.sub(" ", text).strip()


def chunks(text: str) -> list[str]:
    """文ごとに分ける。最初の1文を早く鳴らし、そのあいだに次を作るため。"""
    out: list[str] = []
    buf = ""
    for part in _SENTENCE_END.split(clean(text)):
        part = part.strip()
        if not part:
            continue
        while len(part) > MAX_CHUNK:  # 句点の無い長い文は、読点か上限で切る
            cut = part.rfind("、", 0, MAX_CHUNK)
            cut = cut + 1 if cut > 0 else MAX_CHUNK
            if buf:
                out.append(buf)
                buf = ""
            out.append(part[:cut])
            part = part[cut:].strip()
        buf = f"{buf}{part}" if buf else part
        if len(buf) >= MIN_CHUNK:
            out.append(buf)
            buf = ""
    if buf:
        if out and len(out[-1]) + len(buf) <= MAX_CHUNK:
            out[-1] += buf
        else:
            out.append(buf)
    return out
