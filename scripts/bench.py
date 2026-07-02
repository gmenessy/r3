"""Latenz-Benchmark: gepufferte vs. gestreamte API-Antworten.

Misst pro Variante Time-to-First-Byte (TTFB) und Gesamtdauer, jeweils
über eine wiederverwendete Keep-Alive-Verbindung und mit frischer
Verbindung pro Request — damit ist der Effekt beider Techniken einzeln
sichtbar.

Nutzung:  python scripts/bench.py [host] [port] [rows] [runs]
"""

from __future__ import annotations

import http.client
import statistics
import sys
import time


def measure(host: str, port: int, path: str, conn: http.client.HTTPConnection | None):
    """Ein Request; liefert (ttfb_ms, total_ms). conn=None → frische Verbindung."""
    own = conn is None
    if own:
        conn = http.client.HTTPConnection(host, port)
    t0 = time.perf_counter()
    conn.request("GET", path)
    res = conn.getresponse()
    first = res.read(1)  # erstes Byte
    ttfb = (time.perf_counter() - t0) * 1000
    while first and res.read(65536):
        pass  # Rest des Bodys konsumieren
    total = (time.perf_counter() - t0) * 1000
    if own:
        conn.close()
    return ttfb, total


def bench(host: str, port: int, path: str, runs: int, reuse: bool):
    conn = http.client.HTTPConnection(host, port) if reuse else None
    measure(host, port, path, conn)  # Warmup (Verbindungsaufbau, Caches)
    samples = [measure(host, port, path, conn) for _ in range(runs)]
    if conn:
        conn.close()
    ttfbs = sorted(s[0] for s in samples)
    totals = sorted(s[1] for s in samples)
    return ttfbs, totals


def fmt(values: list[float]) -> str:
    p95 = values[min(len(values) - 1, int(len(values) * 0.95))]
    return f"median {statistics.median(values):7.1f} ms · p95 {p95:7.1f} ms"


def main() -> None:
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
    rows = int(sys.argv[3]) if len(sys.argv) > 3 else 5000
    runs = int(sys.argv[4]) if len(sys.argv) > 4 else 20

    cases = [
        ("gepuffert /api/data", f"/api/data?rows={rows}"),
        ("gestreamt /api/data/stream", f"/api/data/stream?rows={rows}"),
    ]
    print(f"{rows} Zeilen, {runs} Läufe pro Variante gegen {host}:{port}\n")
    for label, path in cases:
        for reuse in (False, True):
            conn_label = "Keep-Alive " if reuse else "neue Verb."
            ttfbs, totals = bench(host, port, path, runs, reuse)
            print(f"{label:28} [{conn_label}]  TTFB: {fmt(ttfbs)}  |  gesamt: {fmt(totals)}")
        print()


if __name__ == "__main__":
    main()
