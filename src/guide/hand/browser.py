"""本人のChromeのゲーム画面(Canvas)を見つけて、撮って、押して、本人のクリックを記録する。

つなぎ方は Playwright の拡張(Playwright Extension)経由の ``extension://chrome``。
本人が接続画面で渡したタブしか触れない。DMM のブラウザゲームのように、ゲームが別ドメインの
iframe の中にあっても、Playwright は iframe の中まで入れる(ページに入れた JavaScript では入れない)。

座標はいつも Canvas の大きさに対する割合(0〜1)で持つ。ページの拡大率やウィンドウの大きさが
変わっても、同じ割合なら同じ場所を指す。押すときは Chrome に直接入力を入れるので、本物の
マウスカーソルは動かず、Chrome を手前に出す必要もない。

URL の ?以降には認証の値が入っていることがある(DMM の iframe など)ので、表示・記録には
``strip_url`` を通した origin+path だけを使う。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from playwright.async_api import Browser, BrowserContext, Frame, Locator, Page, Playwright

log = logging.getLogger("guide.hand")

CLIENT_NAME = "GUIDE"
TAB_GROUP_TITLE = "GUIDE"
MIN_CANVAS_SIDE = 200
"""これより小さい Canvas はゲーム画面とみなさない(広告やアイコン)。"""
BINDING = "__guideHandClick"


def strip_url(url: str) -> str:
    """表示・記録用に、URL から ?以降と#以降を落とす(認証の値が入っていることがあるため)。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if not parts.scheme:
        return url.split("?", 1)[0].split("#", 1)[0]
    if parts.scheme in ("about", "data", "blob", "javascript"):
        return f"{parts.scheme}:"
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


@dataclass(frozen=True)
class Box:
    """ページの表示領域の中での位置と大きさ(CSSピクセル)。"""

    x: float
    y: float
    width: float
    height: float

    @property
    def area(self) -> float:
        return self.width * self.height

    def point(self, nx: float, ny: float) -> tuple[float, float]:
        """割合(0〜1)を、この枠の中のページ座標にする。枠の外は断る。"""
        if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            raise ValueError(f"座標は0〜1の割合で指定する: ({nx}, {ny})")
        return self.x + nx * self.width, self.y + ny * self.height

    def normalize(self, px: float, py: float) -> tuple[float, float]:
        """ページ座標を、この枠に対する割合にする(枠の外なら0〜1の外になる)。"""
        return (px - self.x) / self.width, (py - self.y) / self.height


def crop_jpeg(image: bytes, box: Box, *, css_width: float, quality: int = 85) -> bytes:
    """表示領域全体の画像から box(CSSピクセル)を切り抜いて JPEG にする。

    画像は端末の画素(Windows の拡大率 125% なら CSS の1.25倍)なので、css_width との比で合わせる。
    """
    from PIL import Image

    with Image.open(io.BytesIO(image)) as img:
        ratio = img.width / css_width if css_width > 0 else 1.0
        left = max(0, round(box.x * ratio))
        top = max(0, round(box.y * ratio))
        right = min(img.width, round((box.x + box.width) * ratio))
        bottom = min(img.height, round((box.y + box.height) * ratio))
        out = io.BytesIO()
        img.crop((left, top, right, bottom)).convert("RGB").save(out, "JPEG", quality=quality)
        return out.getvalue()


def connect_headers(*, token: str | None, background: bool) -> dict[str, str]:
    """``extension://`` で接続するときの設定(ヘッダーの形で渡すが、送られはしない)。"""
    headers = {
        "x-playwright-extension-client-name": CLIENT_NAME,
        "x-playwright-extension-tab-group-title": TAB_GROUP_TITLE,
        "x-playwright-extension-tab-group-color": "purple",
    }
    if background:
        headers["x-playwright-extension-background"] = "true"
    if token:
        headers["x-playwright-extension-token"] = token
    return headers


def extension_url(channel: str = "chrome", profile: str | None = None) -> str:
    return f"extension://{channel}/{profile}" if profile else f"extension://{channel}"


async def connect(
    pw: Playwright,
    *,
    channel: str = "chrome",
    profile: str | None = None,
    token: str | None = None,
    background: bool = False,
    timeout_ms: float = 120_000,
) -> Browser:
    """本人のChromeにつなぐ。トークンが無ければ、Chrome に接続画面が出て本人がタブを選ぶ。"""
    return await pw.chromium.connect_over_cdp(
        extension_url(channel, profile),
        timeout=timeout_ms,
        headers=connect_headers(token=token, background=background),
    )


def all_pages(browser: Browser) -> list[Page]:
    pages: list[Page] = []
    for context in browser.contexts:
        pages.extend(context.pages)
    return pages


def pick_page(pages: list[Page], match: str = "") -> Page | None:
    """URL(?より前)に match を含む最初のタブ。match が空なら最初のタブ。"""
    for page in pages:
        if match in strip_url(page.url):
            return page
    return None


_ENGINE_JS = """() => {
  const w = window, found = [];
  const v = (x) => (x === undefined || x === null) ? '' : ' ' + String(x);
  if (w.PIXI) found.push('PixiJS' + v(w.PIXI.VERSION));
  if (w.cc && (w.cc.ENGINE_VERSION || w.cc.game)) found.push('Cocos' + v(w.cc.ENGINE_VERSION));
  if (w.Phaser) found.push('Phaser' + v(w.Phaser.VERSION));
  if (w.createUnityInstance || w.UnityLoader || w.unityInstance) found.push('Unity WebGL');
  if (w.egret) found.push('Egret');
  if (w.Laya) found.push('LayaAir');
  if (w.createjs) found.push('CreateJS');
  if (w.THREE) found.push('three.js' + v(w.THREE.REVISION));
  if (w.spine) found.push('Spine');
  if (w.Live2DCubismCore) found.push('Live2D Cubism');
  if (w.BABYLON) found.push('Babylon.js');
  if (w.pc && w.pc.version) found.push('PlayCanvas' + v(w.pc.version));
  return found;
}"""

_CANVAS_JS = """() => [...document.querySelectorAll('canvas')].map((c) => ({
  width: c.width, height: c.height, cssWidth: c.clientWidth, cssHeight: c.clientHeight,
}))"""


@dataclass(frozen=True)
class GameCanvas:
    """見つけたゲーム画面。frame の中の index 番目の canvas。"""

    page: Page
    frame: Frame
    index: int
    box: Box

    @property
    def locator(self) -> Locator:
        return self.frame.locator("canvas").nth(self.index)

    async def refresh(self) -> GameCanvas:
        """位置が変わっていてもよいように、枠を測り直す。"""
        box = await self.locator.bounding_box()
        if box is None:
            raise RuntimeError("ゲーム画面が見えなくなった")
        return GameCanvas(self.page, self.frame, self.index, Box(**box))

    async def shot(self, *, quality: int = 85) -> bytes:
        """ゲーム画面だけを JPEG で撮る(ほかのタブやデスクトップは写らない)。

        見えている範囲を丸ごと撮って、ゲームの枠を手元で切り抜く。Chrome に枠だけを撮らせる
        やり方は2つとも使わない:
        - 要素のスクショ(``locator.screenshot``)は画面外まで撮れるように描画領域を一瞬広げる
          (captureBeyondViewport)ので、撮るたびに本人の画面がちらつく
        - 一部を切り抜いて撮らせる(clip)と、その後しばらく別ドメインの iframe に入る
          クリックの位置がずれる(Chromium で再現。押す手には致命的)
        カーソルを隠すためのスタイルも全フレームに差し込まない(caret="initial")。
        """
        box = (await self.refresh()).box
        raw = await self.page.screenshot(type="png", animations="allow", caret="initial")
        css_width = cast(float, await self.page.evaluate("window.innerWidth"))
        return crop_jpeg(raw, box, css_width=css_width, quality=quality)

    async def click(self, nx: float, ny: float) -> tuple[float, float]:
        """割合で指定した場所を押す。押したページ座標を返す。"""
        current = await self.refresh()
        x, y = current.box.point(nx, ny)
        await self.page.mouse.click(x, y)
        return x, y

    async def drag(
        self, nx0: float, ny0: float, nx1: float, ny1: float, *, steps: int = 12
    ) -> None:
        """割合で指定した場所から場所へ、押したまま動かす(スクロールの代わり)。"""
        current = await self.refresh()
        x0, y0 = current.box.point(nx0, ny0)
        x1, y1 = current.box.point(nx1, ny1)
        mouse = self.page.mouse
        await mouse.move(x0, y0)
        await mouse.down()
        await mouse.move(x1, y1, steps=steps)
        await asyncio.sleep(0.15)  # 勢いでさらに流れないように、止めてから離す
        await mouse.up()

    async def mark(self, points: list[tuple[float, float]], label: str = "") -> None:
        """AIが押そうとしている場所を、Chrome の画面に重ねて見せる(試しで本人が押すとき)。

        ゲームの外側のページに、クリックを通す(pointer-events: none)印を重ねるだけで、
        ゲームには触らない。撮る前に unmark で消す(印が画面の判断に混ざらないように)。
        """
        current = await self.refresh()
        spots = [list(current.box.point(nx, ny)) for nx, ny in points]
        await self.page.evaluate(_MARK_JS, [spots, label])

    async def unmark(self) -> None:
        await self.page.evaluate(_UNMARK_JS)

    async def engines(self) -> list[str]:
        return cast(list[str], await self.frame.evaluate(_ENGINE_JS))


async def find_canvas(page: Page) -> GameCanvas | None:
    """ページ(と中の iframe すべて)から、見えている中でいちばん大きい Canvas を探す。"""
    best: GameCanvas | None = None
    for frame in page.frames:
        try:
            count = await frame.locator("canvas").count()
        except Exception as e:  # 読み込み直し中の iframe など
            log.debug("frame %s: %s", strip_url(frame.url), e)
            continue
        for i in range(count):
            try:
                raw = await frame.locator("canvas").nth(i).bounding_box()
            except Exception:
                continue
            if raw is None:
                continue
            box = Box(**raw)
            if box.width < MIN_CANVAS_SIDE or box.height < MIN_CANVAS_SIDE:
                continue
            if best is None or box.area > best.box.area:
                best = GameCanvas(page, frame, i, box)
    return best


async def wait_for_canvas(
    page: Page, *, timeout: float = 15.0, interval: float = 0.5
) -> GameCanvas | None:
    """ゲーム画面が見つかるまで探し直す。

    つないだ直後は、別ドメインの iframe(DMM のゲーム本体など)がまだ Playwright に
    見えていないことがあるので、すぐには諦めない。
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        game = await find_canvas(page)
        if game is not None or loop.time() >= deadline:
            return game
        await asyncio.sleep(interval)


async def probe(page: Page, *, timeout: float = 15.0) -> dict[str, Any]:
    """ゲーム画面がどこにあって何で描かれているかを調べる(認証の値は出さない)。"""
    game = await wait_for_canvas(page, timeout=timeout)
    frames: list[dict[str, Any]] = []
    for frame in page.frames:
        entry: dict[str, Any] = {"url": strip_url(frame.url), "name": frame.name}
        try:
            entry["canvases"] = await frame.evaluate(_CANVAS_JS)
        except Exception as e:
            entry["error"] = str(e).splitlines()[0]
        frames.append(entry)
    result: dict[str, Any] = {
        "page": strip_url(page.url),
        "visibility": await page.evaluate("document.visibilityState"),
        "frames": frames,
        "game": None,
    }
    if game is not None:
        result["game"] = {
            "frame": strip_url(game.frame.url),
            "index": game.index,
            "box": asdict(game.box),
            "engines": await game.engines(),
        }
    return result


_MARK_JS = """([spots, label]) => {
  document.getElementById('__guide_hand_mark')?.remove();
  const root = document.createElement('div');
  root.id = '__guide_hand_mark';
  root.style.cssText = 'position:fixed;left:0;top:0;width:0;height:0;z-index:2147483647;'
    + 'pointer-events:none;';
  spots.forEach(([x, y], i) => {
    const ring = document.createElement('div');
    ring.style.cssText = `position:fixed;left:${x - 22}px;top:${y - 22}px;width:44px;height:44px;`
      + 'border:4px solid #ff2d55;border-radius:50%;box-shadow:0 0 0 3px #fff8,0 0 12px #ff2d55;'
      + 'pointer-events:none;box-sizing:border-box;';
    root.appendChild(ring);
    if (i === 0 && label) {
      const tag = document.createElement('div');
      tag.textContent = label;
      tag.style.cssText = `position:fixed;left:${x + 28}px;top:${y - 14}px;max-width:320px;`
        + 'padding:4px 8px;background:#ff2d55;color:#fff;font:bold 14px sans-serif;'
        + 'border-radius:6px;pointer-events:none;white-space:nowrap;overflow:hidden;'
        + 'text-overflow:ellipsis;';
      root.appendChild(tag);
    }
  });
  if (spots.length > 1) {
    const [[x0, y0], [x1, y1]] = spots;
    const len = Math.hypot(x1 - x0, y1 - y0), ang = Math.atan2(y1 - y0, x1 - x0);
    const line = document.createElement('div');
    line.style.cssText = `position:fixed;left:${x0}px;top:${y0 - 2}px;width:${len}px;height:4px;`
      + 'background:#ff2d55;transform-origin:0 50%;pointer-events:none;'
      + `transform:rotate(${ang}rad);`;
    root.appendChild(line);
  }
  document.documentElement.appendChild(root);
}"""

_UNMARK_JS = "() => document.getElementById('__guide_hand_mark')?.remove()"


_LISTEN_JS = """([index, binding]) => {
  if (window.__guideHandListening) return false;
  window.__guideHandListening = true;
  document.addEventListener('pointerdown', (e) => {
    const c = document.querySelectorAll('canvas')[index];
    if (!c) return;
    const r = c.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    if (x < 0 || x > 1 || y < 0 || y > 1) return;
    window[binding]({x, y, button: e.button, pointer: e.pointerType});
  }, true);
  return true;
}"""


def last_step(path: Path) -> int:
    """記録済みの steps.jsonl の最後の手の番号(無ければ0)。"""
    if not path.exists():
        return 0
    last = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(ValueError, TypeError, KeyError):
            last = max(last, int(json.loads(line)["step"]))
    return last


class ClickWatcher:
    """本人がゲーム画面を押すのを待つ(操作係の試しで、AIの指示どおりに押してもらう)。"""

    def __init__(self, game: GameCanvas) -> None:
        self.game = game
        self._clicks: asyncio.Queue[tuple[float, float]] = asyncio.Queue()
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        context: BrowserContext = self.game.page.context
        await context.expose_binding(BINDING, self._on_click)  # pyright: ignore[reportUnknownMemberType]
        await self.game.frame.evaluate(_LISTEN_JS, [self.game.index, BINDING])
        self.game.page.on("framenavigated", self._on_navigated)

    def _on_navigated(self, frame: Frame) -> None:
        if frame is self.game.frame:
            task = asyncio.ensure_future(self._listen_later())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _listen_later(self) -> None:
        with contextlib.suppress(Exception):
            await self.game.frame.wait_for_load_state()
            await self.game.frame.evaluate(_LISTEN_JS, [self.game.index, BINDING])

    def _on_click(self, _source: Any, data: dict[str, Any]) -> None:
        self._clicks.put_nowait((float(data["x"]), float(data["y"])))

    def clear(self) -> None:
        while not self._clicks.empty():
            self._clicks.get_nowait()

    async def wait_click(self, timeout: float) -> tuple[float, float] | None:
        try:
            return await asyncio.wait_for(self._clicks.get(), timeout)
        except TimeoutError:
            return None


class ClickRecorder:
    """本人がゲーム画面を押すたびに、押した場所(割合)と前後の画面を残す。「見せて覚える」の素。

    出力: ``out/steps.jsonl``(1行1手)と ``out/NNNN-before.jpg`` / ``NNNN-after.jpg``、
    ``out/meta.json``(ゲーム画面の場所と描画エンジン)。
    前の画面は before_interval 秒おきに撮っている最新の1枚、後の画面は after_delay 秒待って撮る。
    """

    def __init__(
        self,
        game: GameCanvas,
        out: Path,
        *,
        before_interval: float = 0.5,
        after_delay: float = 1.0,
        on_step: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.game = game
        self.out = out
        self.before_interval = before_interval
        self.after_delay = after_delay
        self.on_step = on_step
        self.steps = 0
        self._last: bytes | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        self.steps = last_step(self.out / "steps.jsonl")  # 同じフォルダなら続きの番号から
        meta = {
            "page": strip_url(self.game.page.url),
            "frame": strip_url(self.game.frame.url),
            "box": asdict(self.game.box),
            "engines": await self.game.engines(),
            "started": datetime.now(UTC).isoformat(),
        }
        (self.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
        context: BrowserContext = self.game.page.context
        await context.expose_binding(BINDING, self._on_click)  # pyright: ignore[reportUnknownMemberType]
        await self._listen()
        self.game.page.on("framenavigated", self._on_navigated)
        self._last = await self.game.shot()

    async def _listen(self) -> None:
        await self.game.frame.evaluate(_LISTEN_JS, [self.game.index, BINDING])

    def _on_navigated(self, frame: Frame) -> None:
        if frame is self.game.frame:
            self._spawn(self._listen_later())

    async def _listen_later(self) -> None:
        with contextlib.suppress(Exception):
            await self.game.frame.wait_for_load_state()
            await self._listen()

    def _on_click(self, _source: Any, data: dict[str, Any]) -> None:
        before = self._last
        self._spawn(self._record(data, before))

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _record(self, data: dict[str, Any], before: bytes | None) -> None:
        async with self._lock:
            self.steps += 1
            n = self.steps
        stem = f"{n:04d}"
        step: dict[str, Any] = {
            "step": n,
            "t": datetime.now(UTC).isoformat(),
            "x": round(float(data["x"]), 4),
            "y": round(float(data["y"]), 4),
            "button": data.get("button", 0),
            "pointer": data.get("pointer", ""),
            "before": None,
            "after": None,
        }
        if before is not None:
            (self.out / f"{stem}-before.jpg").write_bytes(before)
            step["before"] = f"{stem}-before.jpg"
        await asyncio.sleep(self.after_delay)
        try:
            after = await self.game.shot()
            (self.out / f"{stem}-after.jpg").write_bytes(after)
            step["after"] = f"{stem}-after.jpg"
            self._last = after
        except Exception as e:
            log.warning("押した後の画面を撮れなかった: %s", e)
        with (self.out / "steps.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(step, ensure_ascii=False) + "\n")
        if self.on_step is not None:
            self.on_step(step)

    async def run(self, stop: asyncio.Event) -> None:
        """stop が立つまで、前の画面を撮り続ける。"""
        while not stop.is_set():
            try:
                self._last = await self.game.shot()
            except Exception as e:
                log.debug("撮れなかった: %s", e)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self.before_interval)
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
