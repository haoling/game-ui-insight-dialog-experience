"""神経につなぐための合言葉(GUIDE_TOKEN)。

神経を別のPCで動かすと、同じネットワークの誰でもダッシュボード・画面のフレーム・頭の呼び出し
(=お金)に触れるようになる。合言葉を決めておくと、それを知っているものだけがつなげる。

合言葉は次のどれかで渡す(先に見つかったものを使う):

1. ``Authorization: Bearer <合言葉>`` ヘッダ(目・Mod・プラグイン)
2. クッキー ``guide_token``(ダッシュボードと口のページ。一度 ``/dashboard?token=<合言葉>`` で
   開くと付く)
3. クエリ ``?token=<合言葉>``(ヘッダを付けられないクライアント向け)

``/healthz`` だけは合言葉なしで答える(k8s の生存確認や、つながるかの確認用)。
"""

from __future__ import annotations

import hmac
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode

from starlette.types import ASGIApp, Receive, Scope, Send

COOKIE = "guide_token"
OPEN_PATHS = frozenset({"/healthz"})
COOKIE_PAGES = frozenset({"/dashboard", "/mouth"})
"""``?token=`` 付きで開くと、合言葉をクッキーにしてアドレス欄から消すページ。"""
COOKIE_MAX_AGE = 60 * 60 * 24 * 365

_DENIED_TEXT = (
    "この神経には合言葉(GUIDE_TOKEN)が設定されています。\n"
    "ダッシュボードは /dashboard?token=<合言葉> で一度開くと、"
    "このブラウザでは次から合言葉なしで開けます。\n"
    "目・Mod・プラグインは --token か GUIDE_TOKEN(Modは hub.token)に"
    "同じ合言葉を設定してください。\n"
)


def _headers(scope: Scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers", []):
        out[k.decode("latin-1").lower()] = v.decode("latin-1")
    return out


def _cookie(header: str, name: str) -> str | None:
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return unquote(v)
    return None


def _query_token(scope: Scope) -> str | None:
    qs = parse_qs(scope.get("query_string", b"").decode("latin-1"))
    values = qs.get("token")
    return values[0] if values else None


def presented(scope: Scope) -> tuple[str | None, str | None]:
    """リクエストが出した合言葉と、その出どころ(header / cookie / query)。"""
    h = _headers(scope)
    auth = h.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), "header"
    c = _cookie(h.get("cookie", ""), COOKIE)
    if c:
        return c, "cookie"
    q = _query_token(scope)
    if q:
        return q, "query"
    return None, None


class TokenGuard:
    """合言葉を知らないリクエストとWSを断る ASGI ミドルウェア。"""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    def _ok(self, given: str | None) -> bool:
        return given is not None and hmac.compare_digest(given.encode(), self.token.encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or scope.get("path") in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        given, where = presented(scope)
        if not self._ok(given):
            if scope["type"] == "websocket":
                # accept 前に閉じると、ハンドシェイクが 403 で断られる
                await send({"type": "websocket.close", "code": 1008})
                return
            await _respond(send, 401, _DENIED_TEXT.encode())
            return
        if (
            scope["type"] == "http"
            and where == "query"
            and scope.get("method") == "GET"
            and scope.get("path") in COOKIE_PAGES
        ):
            # ブラウザで ?token= 付きで開いたら、クッキーにしてアドレス欄から合言葉を消す
            await _redirect_with_cookie(scope, send, self.token)
            return
        await self.app(scope, receive, send)


async def _respond(send: Send, status: int, body: bytes, headers: list[Any] | None = None) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
                *(headers or []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _redirect_with_cookie(scope: Scope, send: Send, token: str) -> None:
    qs = parse_qs(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
    qs.pop("token", None)
    rest = urlencode([(k, v) for k, vs in qs.items() for v in vs])
    location = scope.get("path", "/") + (f"?{rest}" if rest else "")
    cookie = (
        f"{COOKIE}={quote(token, safe='')}; Path=/; Max-Age={COOKIE_MAX_AGE};"
        " HttpOnly; SameSite=Strict"
    )
    if scope.get("scheme") == "https":
        cookie += "; Secure"
    await _respond(
        send,
        303,
        b"",
        [(b"location", location.encode("latin-1")), (b"set-cookie", cookie.encode("latin-1"))],
    )
