"""テスト用に Minecraft 風の画面を合成する。

本物のスクリーンショットや Mojang の素材はリポジトリに入れられないので、検出器が頼る
「色の値と配置」だけを本物(1.21.1)と同じにして描く。文字は四角の並びで代用する。
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

Image = NDArray[np.uint8]

W, H = 960, 540


def _rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)


def _noise(img: NDArray[np.float32], amount: float, seed: int) -> NDArray[np.float32]:
    return img + _rng(seed).normal(0, amount, img.shape).astype(np.float32)


def world(kind: str, seed: int = 0, w: int = W, h: int = H) -> Image:
    img = np.zeros((h, w, 3), dtype=np.float32)
    rng = _rng(seed)
    match kind:
        case "plains":
            for yy in range(h // 2):
                t = yy / (h / 2)
                img[yy] = (120 + 50 * t, 165 + 35 * t, 255)
            img[h // 2 :] = (95, 159, 53)
            img[h // 2 + h // 6 :, : w // 3] = (134, 96, 67)  # 土
            img = _noise(img, 10, seed)
        case "cave":
            img[:] = 125
            img = _noise(img, 18, seed)
            for _ in range(12):
                x, y = rng.integers(0, w), rng.integers(0, h)
                img[max(0, y - 40) : y + 40, max(0, x - 60) : x + 60] = 18
        case "nether":
            img[:] = (110, 45, 45)
            img[: h // 3] = (51, 8, 8)
            img = _noise(img, 12, seed)
            img[h - h // 6 :, w // 4 : w // 2] = (207, 92, 20)
        case "desert":
            img[: h // 3] = (140, 180, 255)
            img[h // 3 :] = (219, 207, 163)
            img = _noise(img, 8, seed)
        case "night":
            img[: h // 2] = (10, 12, 30)
            img[h // 2 :] = (30, 40, 25)
            img = _noise(img, 6, seed)
        case "stone_wall":
            # 目の前が一面の灰色の石(無彩色の行ができる)
            img[:] = 118
            img = _noise(img, 6, seed)
        case _:
            raise ValueError(kind)
    img[h // 2 - 4 : h // 2 + 4, w // 2 - 1 : w // 2 + 1] = 230  # 照準
    return np.clip(img, 0, 255).astype(np.uint8)


def _text(img: Image, x: int, y: int, n: int, scale: int, color: tuple[int, int, int]) -> None:
    """文字の代わりに、幅5・高さ7(GUI座標)の四角を n 個並べる。影も付ける。"""
    for i in range(n):
        x0 = x + i * 6 * scale
        shadow = tuple(c // 4 for c in color)
        img[y + scale : y + 8 * scale, x0 + scale : x0 + 6 * scale] = shadow
        img[y : y + 7 * scale, x0 : x0 + 5 * scale] = color


def _button(img: Image, x: int, y: int, scale: int, fill: int, label: int) -> None:
    bw, bh = 200 * scale, 20 * scale
    img[y : y + bh, x : x + bw] = 0
    img[y + scale : y + bh - scale, x + scale : x + bw - scale] = fill
    img[y + scale : y + 2 * scale, x + scale : x + bw - scale] = min(255, fill + 50)
    tw = label * 6 * scale
    _text(img, x + (bw - tw) // 2, y + 6 * scale, label, scale, (255, 255, 255))


def death_screen(base: Image, scale: int = 2, disabled: bool = False) -> Image:
    h, w = base.shape[:2]
    y = ((np.arange(h, dtype=np.float32) + 0.5) / h)[:, None, None]
    a = (0x60 + (0xA0 - 0x60) * y) / 255.0
    color: NDArray[np.float32] = np.concatenate(
        [0x50 + (0x80 - 0x50) * y, 0x30 * y, 0x30 * y], axis=2, dtype=np.float32
    )
    out: NDArray[np.float32] = base.astype(np.float32) * (1 - a) + color * a
    img: Image = np.clip(np.round(out), 0, 255).astype(np.uint8)
    gw, gh = w // scale, h // scale
    # 題字(2倍の大きさ)と点数
    _text(img, (w - 9 * 12 * scale) // 2, 60 * scale, 9, 2 * scale, (255, 255, 255))
    _text(img, (w - 10 * 6 * scale) // 2, 100 * scale, 10, scale, (255, 255, 255))
    fill = 44 if disabled else 111
    bx = (gw // 2 - 100) * scale
    _button(img, bx, (gh // 4 + 72) * scale, scale, fill, 7)
    _button(img, bx, (gh // 4 + 96) * scale, scale, fill, 12)
    return img


def pause_menu(base: Image, scale: int = 2) -> Image:
    """ゲームメニュー(暗い幕+ボタン)。死亡画面と間違えてはいけない。"""
    h, w = base.shape[:2]
    out = base.astype(np.float32) * 0.25 + 16 * 0.75
    img = np.clip(out, 0, 255).astype(np.uint8)
    gw, gh = w // scale, h // scale
    for i in range(5):
        _button(img, (gw // 2 - 102) * scale, (gh // 4 + 8 + 24 * i) * scale, scale, 111, 10)
    return img


def toast(
    base: Image,
    scale: int = 2,
    kind: str = "advancement",
    slot: int = 0,
    visible: float = 1.0,
) -> Image:
    """右上のトースト。kind は advancement / challenge / recipe。"""
    img = base.copy()
    h, w = img.shape[:2]
    tw, th = 160 * scale, 32 * scale
    x = w - int(tw * visible)
    y = slot * th
    if kind == "recipe":
        bg, border = 222, 170
    else:
        bg, border = 33, 85
    box = np.zeros((th, tw, 3), dtype=np.uint8)
    box[:] = 0
    box[scale : th - scale, scale : tw - scale] = border
    box[2 * scale : th - 2 * scale, 2 * scale : tw - 2 * scale] = bg
    title = {"advancement": (255, 255, 0), "challenge": (255, 136, 255), "recipe": (80, 0, 80)}
    _text(box, 30 * scale, 7 * scale, 17, scale, title[kind])
    _text(box, 30 * scale, 18 * scale, 12, scale, (255, 255, 255))
    box[8 * scale : 24 * scale, 8 * scale : 24 * scale] = (60, 160, 90)  # アイテムの絵
    vis = box[:, : w - x] if x > w - tw else box
    img[y : y + th, x : x + vis.shape[1]] = vis[: max(0, min(th, h - y))]
    return img
