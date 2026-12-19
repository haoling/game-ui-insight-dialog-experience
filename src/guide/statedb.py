"""状態ストアの保存先(SQLite)。

- ``stores``: session_id ごとの状態ストア(ゴール・facts・進捗・recent・最近の出来事)。
  丸ごとJSONで1行
- ``game_events``: 届いた game.log と観察係の観察を全部(状態ストアの events は最近の数件だけ)
- ``capture_policy``: ウィンドウごとの「撮ってよいか」の判定(システムモデルに何度も聞かないため)

神経を再起動しても、同じ session_id のセッションはここから状態を読み直して続きから始まる。
書き込みは小さく回数も少ないので、セッションの受信箱タスクから同期で書く。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from guide.protocol import Envelope
from guide.state import StateStore

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    session_id TEXT PRIMARY KEY,
    game TEXT,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS game_events (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    game TEXT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    notable INTEGER NOT NULL,
    text TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS game_events_session_ts ON game_events (session_id, ts);
CREATE TABLE IF NOT EXISTS capture_policy (
    key TEXT PRIMARY KEY,
    allow INTEGER NOT NULL,
    reason TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    game TEXT
);
"""


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


class StateDB:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(capture_policy)")}
        if "game" not in cols:  # 前の版で作ったファイル
            self._conn.execute("ALTER TABLE capture_policy ADD COLUMN game TEXT")
        self._conn.commit()

    def load(self, session_id: str) -> StateStore | None:
        row = self._conn.execute(
            "SELECT data FROM stores WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return None
        return StateStore.from_json(json.loads(row["data"]))

    def save(self, session_id: str, store: StateStore) -> None:
        self._conn.execute(
            "INSERT INTO stores (session_id, game, data, updated_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(session_id) DO UPDATE SET"
            " game = excluded.game, data = excluded.data, updated_at = excluded.updated_at",
            (session_id, store.game, _dumps(store.to_json()), datetime.now(UTC).isoformat()),
        )
        self._conn.commit()

    def add_event(self, env: Envelope, kind: str, notable: bool, text: str) -> bool:
        """game.log を1件記録する。同じ id はすでにあれば何もせず False。"""
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO game_events"
            " (id, session_id, game, ts, kind, notable, text, payload)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                env.id,
                env.session_id,
                env.game,
                env.ts.isoformat(),
                kind,
                int(notable),
                text,
                _dumps(env.payload),
            ),
        )
        self._conn.commit()
        return cur.rowcount == 1

    def events(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """新しい順に返す。"""
        rows = self._conn.execute(
            "SELECT id, ts, game, kind, notable, text, payload FROM game_events"
            " WHERE session_id = ? ORDER BY ts DESC, id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "ts": r["ts"],
                "game": r["game"],
                "kind": r["kind"],
                "notable": bool(r["notable"]),
                "text": r["text"],
                "payload": json.loads(r["payload"]),
            }
            for r in rows
        ]

    def capture_decision(self, key: str) -> tuple[bool, str, str, str | None] | None:
        """覚えている「撮ってよいか」。(allow, reason, decided_by, game)。無ければ None。"""
        row = self._conn.execute(
            "SELECT allow, reason, decided_by, game FROM capture_policy WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return bool(row["allow"]), str(row["reason"]), str(row["decided_by"]), row["game"]

    def capture_games(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT game FROM capture_policy WHERE game IS NOT NULL AND game != ''"
        ).fetchall()
        return [str(r["game"]) for r in rows]

    def remember_capture(
        self, key: str, allow: bool, reason: str, decided_by: str, game: str | None = None
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO capture_policy"
            " (key, allow, reason, decided_by, updated_at, game) VALUES (?, ?, ?, ?, ?, ?)",
            # ゲームではない画面は '' で覚える(NULL はゲーム名を覚える前の古い記録)
            (key, int(allow), reason, decided_by, datetime.now(UTC).isoformat(), game or ""),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
