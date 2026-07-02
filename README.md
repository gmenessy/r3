# Frontend ↔ REST-API: latenzoptimierte Kommunikation

Referenz-Implementierung für die Kommunikation zwischen einem Webfrontend
und einem REST-basierten Backend mit Fokus auf **maximale Geschwindigkeit
und minimale Latenz** — insbesondere bei langen Antwortdaten.

Konzept und Begründung der Entscheidungen: [docs/KONZEPT.md](docs/KONZEPT.md).

## Quickstart

Keine Abhängigkeiten außer Python ≥ 3.10 (reine Stdlib).

```sh
python server.py            # Server auf http://localhost:8000
python scripts/bench.py     # Latenz-Benchmark (Server muss laufen)
```

Die Demo-Seite unter `http://localhost:8000/` misst live im Browser:
Time-to-First-Byte, Zeit bis zur ersten gerenderten Zeile und Gesamtdauer —
für gepufferte und gestreamte Übertragung derselben Daten.

## Was umgesetzt ist

| Technik | Wo | Effekt |
|---|---|---|
| HTTP/1.1 Keep-Alive | `server.py` | spart TCP-Handshake pro Request |
| TCP_NODELAY | `server.py` | kleine Antworten gehen sofort raus |
| NDJSON-Streaming (chunked) | `GET /api/data/stream` | erste Daten nach ms statt nach Gesamtdauer |
| Server-Sent Events | `GET /api/events` | Server-Push ohne Polling |
| gzip ab 1 KB | `server.py` | 5–10× kleinere JSON-Transfers |
| ETag / 304 | statische Assets | Browser-Cache statt Neuladen |
| Inkrementelles Rendering | `static/index.html` | `fetch` + `ReadableStream`, Zeile für Zeile |

## Messergebnis (localhost, 5000 Zeilen, Median über 20 Läufe)

| Variante | Time-to-First-Byte | gesamt |
|---|---|---|
| gepuffert, neue Verbindung je Request | 13,3 ms | 13,6 ms |
| gepuffert, Keep-Alive | 12,4 ms | 12,5 ms |
| **gestreamt, Keep-Alive** | **0,5 ms** | 25,5 ms |

Der Stream liefert das erste Byte ~25× schneller; die etwas höhere
Gesamtdauer ist der Preis des Chunked-Encodings. Für die *gefühlte*
Latenz zählt bei langen Daten die erste gerenderte Zeile — und die
kommt gestreamt nach unter einer Millisekunde statt nach der
kompletten Übertragung. Über echte Netzwerke (RTT 20–100 ms statt
localhost) wächst der Vorsprung entsprechend.

## API

| Endpunkt | Methode | Zweck |
|---|---|---|
| `/api/echo` | POST | Roundtrip-Baseline (JSON rein, JSON raus) |
| `/api/data?rows=N` | GET | lange Daten gepuffert (Vergleich) |
| `/api/data/stream?rows=N` | GET | dieselben Daten als NDJSON-Stream |
| `/api/events?count=N` | GET | SSE-Push (Demo: N Ticks im 500-ms-Takt) |
