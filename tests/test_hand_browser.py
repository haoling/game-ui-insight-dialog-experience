"""手の試作(guide.hand.browser)。

ブラウザを使う試験は、別ドメインの iframe の中に Canvas があるページ(DMM のブラウザゲームと
同じ形)を手元のHTTPサーバーで出して、Chromium で確かめる。Chromium が見つからなければ飛ばす
(GUIDE_TEST_CHROMIUM で実行ファイルを指定できる)。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.async_api import Page, async_playwright

from guide.hand.browser import (
    Box,
    ClickRecorder,
    connect_headers,
    extension_url,
    find_canvas,
    pick_page,
    probe,
    strip_url,
    wait_for_canvas,
)


def test_strip_url_drops_query_and_fragment() -> None:
    assert (
        strip_url("https://osapi.games.dmm.com/gadgets/ifr?st=secret&url=x#rpc")
        == "https://osapi.games.dmm.com/gadgets/ifr"
    )
    assert strip_url("about:blank") == "about:"
    assert strip_url("data:text/html,<p>secret</p>") == "data:"
    assert strip_url("relative/path?x=1") == "relative/path"


def test_box_point_and_normalize_round_trip() -> None:
    box = Box(x=192, y=76, width=1136, height=640)
    assert box.point(0.5, 0.5) == (760, 396)
    assert box.point(0, 0) == (192, 76)
    assert box.normalize(*box.point(0.25, 0.75)) == (0.25, 0.75)
    with pytest.raises(ValueError):
        box.point(1.2, 0.5)


def test_connect_headers_keep_token_only_when_given() -> None:
    plain = connect_headers(token=None, background=False)
    assert "x-playwright-extension-token" not in plain
    assert "x-playwright-extension-background" not in plain
    assert plain["x-playwright-extension-client-name"] == "GUIDE"
    full = connect_headers(token="t0k", background=True)
    assert full["x-playwright-extension-token"] == "t0k"
    assert full["x-playwright-extension-background"] == "true"


def test_extension_url() -> None:
    assert extension_url() == "extension://chrome"
    assert extension_url("msedge", "Profile 1") == "extension://msedge/Profile 1"


class _FakePage:
    def __init__(self, url: str) -> None:
        self.url = url


def test_pick_page_matches_without_query() -> None:
    pages = [
        _FakePage("https://example.com/?q=games.dmm"),
        _FakePage("https://play.games.dmm.com/game/X"),
    ]
    assert pick_page(pages, "games.dmm") is pages[1]  # type: ignore[arg-type]
    assert pick_page(pages, "") is pages[0]  # type: ignore[arg-type]
    assert pick_page(pages, "nothing") is None  # type: ignore[arg-type]


# ---- ブラウザを使う試験 ----

_GAME_HTML = """<!doctype html><html><body style="margin:0;background:#000">
<canvas id="ad" width="100" height="40" style="display:block"></canvas>
<canvas id="game" width="1136" height="640" style="width:568px;height:320px"></canvas>
<script>
  window.PIXI = {VERSION: '7.4.2'};
  window.clicks = [];
  const c = document.getElementById('game'), g = c.getContext('2d');
  g.fillStyle = '#204080'; g.fillRect(0, 0, c.width, c.height);
  c.addEventListener('pointerdown', (e) => {
    const r = c.getBoundingClientRect();
    const x = (e.clientX - r.left) * c.width / r.width;
    const y = (e.clientY - r.top) * c.height / r.height;
    window.clicks.push([Math.round(x), Math.round(y)]);
    g.fillStyle = '#e0a020'; g.fillRect(x - 40, y - 40, 80, 80);
  });
</script></body></html>"""


def _outer_html(port: int) -> str:
    # 外のページは 127.0.0.1、ゲームは localhost(別サイト)に置く
    return f"""<!doctype html><html><body style="margin:0">
<div style="height:50px">header</div>
<iframe id="game_frame" src="http://localhost:{port}/game.html?st=secret"
  style="display:block;border:0;width:700px;height:360px;margin-left:30px"></iframe>
</body></html>"""


@pytest.fixture(scope="module")
def site() -> Iterator[int]:
    holder: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = _GAME_HTML if self.path.startswith("/game.html") else _outer_html(holder["port"])
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    holder["port"] = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield holder["port"]
    server.shutdown()


def _chromium() -> str | None:
    env = os.environ.get("GUIDE_TEST_CHROMIUM")
    if env:
        return env
    for p in sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")):
        return str(p)
    return None


@pytest.fixture
async def page(site: int) -> AsyncIterator[Page]:
    exe = _chromium()
    if exe is None:
        pytest.skip("Chromium が無い")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=exe, args=["--site-per-process", "--no-sandbox"]
        )
        p = await browser.new_page(viewport={"width": 800, "height": 500})
        await p.goto(f"http://127.0.0.1:{site}/outer.html")
        frame = p.frame_locator("#game_frame").locator("#game")
        await frame.wait_for()
        yield p
        await browser.close()


async def _game_frame_clicks(page: Page) -> list[list[int]]:
    frame = next(f for f in page.frames if "game.html" in f.url)
    return await frame.evaluate("window.clicks")


async def test_find_canvas_in_cross_site_iframe(page: Page) -> None:
    game = await find_canvas(page)
    assert game is not None
    assert strip_url(game.frame.url).endswith("/game.html")
    assert game.index == 1  # 小さい広告の canvas は選ばない
    assert (game.box.x, game.box.width, game.box.height) == (30, 568, 320)
    assert game.box.y == 50 + 40  # 見出しと広告の下
    assert await game.engines() == ["PixiJS 7.4.2"]


async def test_probe_hides_query(page: Page) -> None:
    result = await probe(page)
    text = json.dumps(result)
    assert "secret" not in text
    assert result["game"]["frame"].endswith("/game.html")
    assert result["visibility"] == "visible"


async def test_click_uses_canvas_ratio(page: Page) -> None:
    game = await find_canvas(page)
    assert game is not None
    await game.click(0.5, 0.5)
    await game.click(0.25, 0.75)
    assert await _game_frame_clicks(page) == [[568, 320], [284, 480]]


async def test_click_lands_right_after_a_shot(page: Page) -> None:
    # Chromium は一部を切り抜いて撮らせた後、別ドメインの iframe へのクリックがずれる。
    # 撮ってすぐ押しても正しい場所に入ること
    game = await find_canvas(page)
    assert game is not None
    await game.shot()
    await game.click(0.5, 0.5)
    await game.shot()
    await game.click(0.25, 0.75)
    assert await _game_frame_clicks(page) == [[568, 320], [284, 480]]


def test_crop_jpeg_scales_css_box_to_device_pixels() -> None:
    from io import BytesIO

    from PIL import Image

    from guide.hand.browser import crop_jpeg

    buf = BytesIO()
    Image.new("RGB", (1000, 500), "white").save(buf, "PNG")
    out = crop_jpeg(buf.getvalue(), Box(x=40, y=20, width=200, height=100), css_width=800)
    with Image.open(BytesIO(out)) as img:
        assert img.size == (250, 125)  # 拡大率 125%


async def test_shot_is_only_the_game(page: Page) -> None:
    game = await find_canvas(page)
    assert game is not None
    data = await game.shot()
    assert data[:2] == b"\xff\xd8"  # JPEG
    from io import BytesIO

    from PIL import Image

    img = Image.open(BytesIO(data))
    assert img.size == (568, 320)


async def test_recorder_keeps_user_clicks(page: Page, tmp_path: Path) -> None:
    game = await find_canvas(page)
    assert game is not None
    rec = ClickRecorder(game, tmp_path, before_interval=0.1, after_delay=0.2)
    await rec.start()
    stop = asyncio.Event()
    runner = asyncio.ensure_future(rec.run(stop))
    await asyncio.sleep(0.3)
    # 本人のクリックの代わり(ページ座標で押す。手順書には割合で残る)
    await page.mouse.click(*(await game.refresh()).box.point(0.25, 0.5))
    await asyncio.sleep(0.6)
    stop.set()
    await runner
    lines = (tmp_path / "steps.jsonl").read_text().splitlines()
    assert len(lines) == 1
    step = json.loads(lines[0])
    assert (step["x"], step["y"]) == (0.25, 0.5)
    assert (tmp_path / step["before"]).exists()
    assert (tmp_path / step["after"]).exists()
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert "secret" not in json.dumps(meta)
    assert meta["engines"] == ["PixiJS 7.4.2"]


async def test_click_watcher_waits_for_the_player(page: Page) -> None:
    from guide.hand.browser import ClickWatcher

    game = await find_canvas(page)
    assert game is not None
    watcher = ClickWatcher(game)
    await watcher.start()
    assert await watcher.wait_click(0.2) is None
    await page.mouse.click(*(await game.refresh()).box.point(0.75, 0.25))
    assert await watcher.wait_click(2) == (0.75, 0.25)
    # ドラッグも同じ割合の座標で始まる(スクロールの手)
    await game.drag(0.2, 0.5, 0.8, 0.5)
    assert await watcher.wait_click(2) == (pytest.approx(0.2), pytest.approx(0.5))


async def test_mark_shows_the_spot_and_lets_clicks_through(page: Page) -> None:
    from guide.hand.browser import ClickWatcher

    game = await find_canvas(page)
    assert game is not None
    watcher = ClickWatcher(game)
    await watcher.start()
    await game.mark([(0.75, 0.25), (0.75, 0.75)], "1/2 品物")
    assert await page.locator("#__guide_hand_mark").count() == 1
    # 印の上から押しても、ゲームに届く
    await page.mouse.click(*(await game.refresh()).box.point(0.75, 0.25))
    assert await watcher.wait_click(2) == (0.75, 0.25)
    await game.unmark()
    assert await page.locator("#__guide_hand_mark").count() == 0


async def test_wait_for_canvas_retries_until_the_game_appears(page: Page) -> None:
    # 遅れて差し込まれる iframe(つないだ直後にまだ見えていないゲーム本体の代わり)
    await page.evaluate("document.getElementById('game_frame').remove()")
    assert await wait_for_canvas(page, timeout=0.3, interval=0.1) is None
    port = page.url.split(":")[2].split("/")[0]
    await page.evaluate(
        """(port) => setTimeout(() => {
            const f = document.createElement('iframe');
            f.src = `http://localhost:${port}/game.html`;
            f.style.cssText = 'display:block;border:0;width:700px;height:400px';
            document.body.appendChild(f);
        }, 500)""",
        port,
    )
    game = await wait_for_canvas(page, timeout=10, interval=0.1)
    assert game is not None
    assert strip_url(game.frame.url).endswith("/game.html")


def test_last_step_continues_numbering(tmp_path: Path) -> None:
    from guide.hand.browser import last_step

    path = tmp_path / "steps.jsonl"
    assert last_step(path) == 0
    path.write_text('{"step": 1}\n{"step": 31}\n\n', encoding="utf-8")
    assert last_step(path) == 31
