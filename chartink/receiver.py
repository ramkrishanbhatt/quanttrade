#!/usr/bin/env python3
"""Local-only capture receiver for the QuantTrade browser-readability test.

It listens only on 127.0.0.1 and writes captures to a local SQLite file.
It never sends orders, credentials, or data to an external service.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "captures.sqlite3"
HOST = "127.0.0.1"
PORT = 8765


def init_database() -> None:
    with sqlite3.connect(DATABASE) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS page_captures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at_utc TEXT NOT NULL,
                page_url TEXT NOT NULL,
                page_title TEXT NOT NULL,
                page_text TEXT NOT NULL,
                tables_json TEXT NOT NULL
            )
            """
        )


def save_capture(payload: dict) -> int:
    required = ("url", "title", "page_text", "tables")
    missing = [field for field in required if field not in payload]
    if missing:
        raise ValueError(f"Missing fields: {', '.join(missing)}")

    received_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.execute(
            """
            INSERT INTO page_captures
            (received_at_utc, page_url, page_title, page_text, tables_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                received_at,
                str(payload["url"]),
                str(payload["title"]),
                str(payload["page_text"]),
                json.dumps(payload["tables"], ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid)


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: HTTPStatus, body: dict) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(encoded)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "database": str(DATABASE)})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/capture":
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            capture_id = save_capture(payload)
            self._json(HTTPStatus.CREATED, {"status": "saved", "capture_id": capture_id})
        except (ValueError, json.JSONDecodeError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def log_message(self, format: str, *args: object) -> None:
        print("[capture]", format % args)


if __name__ == "__main__":
    init_database()
    print(f"Local capture receiver: http://{HOST}:{PORT}")
    print(f"Database: {DATABASE}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
