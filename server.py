"""Latenzoptimierter Referenz-Server für die Frontend↔API-Kommunikation.

Rein Python-Stdlib (kein pip install nötig). Demonstriert die im
Konzept (docs/KONZEPT.md) beschriebenen Techniken:

* HTTP/1.1 Keep-Alive       — spart pro Request einen kompletten TCP-Handshake
* TCP_NODELAY               — deaktiviert Nagle, kleine Antworten gehen sofort raus
* Chunked Streaming (NDJSON)— erste Bytes nach wenigen ms statt nach Sekunden
* Server-Sent Events (SSE)  — Server-Push ohne Polling
* gzip ab Schwellwert       — nur wenn es sich lohnt (CPU-Zeit vs. Transferzeit)
* ETag / Cache-Control      — statische Assets kommen aus dem Browser-Cache

Start:  python server.py  [PORT]   (Default 8000)
"""

from __future__ import annotations

import gzip
import hashlib
import json
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

STATIC_DIR = Path(__file__).parent / "static"

# gzip lohnt sich erst, wenn die Ersparnis die CPU-Zeit übersteigt.
GZIP_MIN_BYTES = 1024

# Obergrenzen gegen versehentliche/böswillige Riesen-Anfragen.
MAX_BODY_BYTES = 1_048_576
MAX_ROWS = 100_000

# Zeilen pro Chunk beim Streaming: klein genug für flüssiges inkrementelles
# Rendering, groß genug, dass flush()-Syscalls nicht dominieren.
STREAM_BATCH_ROWS = 64


def make_row(i: int) -> dict:
    """Ein Beispiel-Datensatz — Platzhalter für die echten (langen) Nutzdaten."""
    return {
        "id": i,
        "ts": round(time.time(), 3),
        "label": f"Datensatz {i}",
        "value": (i * 37) % 1000,
    }


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.1 aktiviert Keep-Alive — ohne diese Zeile schließt http.server
    # nach jeder Antwort die Verbindung und jeder Request zahlt den
    # TCP-Handshake neu (1 RTT, mit TLS 2–3 RTTs).
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        # Nagle aus: kleine Pakete (JSON-Antworten, SSE-Events) werden sofort
        # gesendet statt auf weitere Daten zu warten (bis zu ~40 ms Ersparnis).
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    # ------------------------------------------------------------- Routing

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        route = url.path

        if route == "/" or route == "/index.html":
            self.serve_static("index.html", "text/html; charset=utf-8")
        elif route == "/api/data":
            self.api_data_buffered(query)
        elif route == "/api/data/stream":
            self.api_data_stream(query)
        elif route == "/api/events":
            self.api_events(query)
        else:
            self.send_json({"error": "not found"}, status=404)

    def do_POST(self) -> None:
        if urlparse(self.path).path == "/api/echo":
            self.api_echo()
        else:
            self.send_json({"error": "not found"}, status=404)

    # ----------------------------------------------------------- Endpunkte

    def api_echo(self) -> None:
        """Baseline: klassisches Request/Response mit kleinem JSON-Body."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self.send_json({"error": "body too large"}, status=413)
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.send_json({"error": "invalid json"}, status=400)
            return
        self.send_json({"echo": body, "server_ts": time.time()})

    def api_data_buffered(self, query: dict) -> None:
        """Kompletter Datensatz als ein JSON-Dokument (Vergleichs-Endpunkt).

        Der Client sieht das erste Byte erst, wenn ALLE Zeilen erzeugt und
        serialisiert sind — bei langen Daten dominiert das die gefühlte Latenz.
        """
        rows = self._rows_param(query)
        if rows is None:
            return
        payload = [make_row(i) for i in range(rows)]
        self.send_json({"rows": payload})

    def api_data_stream(self, query: dict) -> None:
        """Dieselben Daten als NDJSON-Stream (eine JSON-Zeile pro Datensatz).

        Chunked Transfer-Encoding: das erste Byte verlässt den Server, sobald
        die erste Zeile fertig ist. Das Frontend rendert inkrementell.
        """
        rows = self._rows_param(query)
        if rows is None:
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # Die erste Zeile geht sofort raus (minimale TTFB), danach werden
        # Zeilen zu Chunks gebatcht — ein flush() pro Zeile würde die
        # Gesamtdauer durch Syscall-Overhead vervielfachen.
        batch: list[bytes] = []
        for i in range(rows):
            batch.append(json.dumps(make_row(i)).encode() + b"\n")
            if i == 0 or len(batch) >= STREAM_BATCH_ROWS:
                self._write_chunk(b"".join(batch))
                batch.clear()
        if batch:
            self._write_chunk(b"".join(batch))
        self._write_chunk(b"")  # Abschluss-Chunk

    def api_events(self, query: dict) -> None:
        """Server-Sent Events: Push-Kanal über normales HTTP.

        Auto-Reconnect und Event-IDs bringt der Browser (EventSource) mit.
        ?count=N begrenzt die Events (für Demo/Tests), Default 10.
        """
        count = min(int((query.get("count") or ["10"])[0]), 1000)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for i in range(count):
                data = json.dumps({"tick": i, "ts": round(time.time(), 3)})
                self._write_chunk(f"id: {i}\ndata: {data}\n\n".encode())
                time.sleep(0.5)
            self._write_chunk(b"")
        except (BrokenPipeError, ConnectionResetError):
            pass  # Client hat den Tab geschlossen — normal bei SSE

    # -------------------------------------------------------------- Helfer

    def _rows_param(self, query: dict) -> int | None:
        try:
            rows = int((query.get("rows") or ["1000"])[0])
        except ValueError:
            self.send_json({"error": "rows must be an integer"}, status=400)
            return None
        if not 0 < rows <= MAX_ROWS:
            self.send_json({"error": f"rows must be 1..{MAX_ROWS}"}, status=400)
            return None
        return rows

    def _write_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def send_json(self, obj: dict, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        raw = self._maybe_gzip(raw)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _maybe_gzip(self, raw: bytes) -> bytes:
        accepts = "gzip" in (self.headers.get("Accept-Encoding") or "")
        if accepts and len(raw) >= GZIP_MIN_BYTES:
            self.send_header("Content-Encoding", "gzip")
            return gzip.compress(raw, compresslevel=6)
        return raw

    def serve_static(self, name: str, content_type: str) -> None:
        path = STATIC_DIR / name
        if not path.is_file():
            self.send_json({"error": "not found"}, status=404)
            return
        raw = path.read_bytes()
        etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")  # revalidieren, nicht neu laden
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"{self.address_string()} {fmt % args}\n")


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Server läuft auf http://localhost:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
