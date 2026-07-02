# Konzept: Frontend ↔ REST-API mit minimaler Latenz

Ziel: maximale Geschwindigkeit bei der Kommunikation zwischen einem
Webfrontend und einem REST-basierten Backend — insbesondere für **lange
Antwortdaten**, bei denen die Übertragungs- und Wartezeit dominiert.

Kernidee: Latenz hat drei unabhängige Stellschrauben. Wer schnell sein
will, muss an allen drei drehen — nicht nur am Server-Code.

```
Gesamtlatenz = Verbindungsaufbau + Wartezeit bis erstes Byte + Übertragung/Rendering
               (Transport)        (Antwortmuster)              (Encoding + Frontend)
```

## 1. Transport: Verbindungen wiederverwenden

| Maßnahme | Ersparnis | Aufwand |
|---|---|---|
| **HTTP/1.1 Keep-Alive** | 1 RTT (TCP) pro Request, mit TLS 2–3 RTTs | trivial — muss nur aktiviert sein |
| **TCP_NODELAY** (Nagle aus) | bis ~40 ms bei kleinen Antworten | eine Socket-Option |
| **HTTP/2** | Multiplexing: keine Head-of-Line-Blockierung zwischen parallelen Requests, Header-Kompression | Reverse-Proxy (nginx/caddy) davor |
| **HTTP/3 / QUIC** | 0-RTT-Reconnects, besser bei Paketverlust (Mobilfunk) | nur via Proxy/CDN sinnvoll |

Der mit Abstand häufigste Fehler ist eine **neue Verbindung pro Request**:
Browser machen Keep-Alive automatisch, aber nur wenn der Server `HTTP/1.1`
spricht und die Verbindung nicht selbst schließt. Der Referenz-Server hier
setzt genau das um ([`server.py`](../server.py), `protocol_version = "HTTP/1.1"`).

## 2. Antwortmuster: Streaming statt Puffern

Das ist der entscheidende Hebel für **lange Daten**. Ein klassisches
REST-Response verhält sich so: Server erzeugt *alles*, serialisiert
*alles*, sendet *dann* — der Nutzer starrt so lange auf einen Spinner.

| Muster | Wann | Erste Daten sichtbar nach |
|---|---|---|
| JSON Request/Response | kleine Antworten (< ~50 KB) | Gesamtdauer |
| **NDJSON-Streaming** (chunked) | lange Listen/Ergebnisse, das Frontend rendert inkrementell | wenigen ms |
| **Server-Sent Events (SSE)** | Server-Push: Live-Updates, Fortschritt, Token-Streaming | wenigen ms, Auto-Reconnect gratis |
| WebSocket | echte Bidirektionalität (Chat, Kollaboration, Games) | wenigen ms |
| Long-Polling | nur als Fallback hinter restriktiven Proxies | variabel |

**Empfehlung:**

- Kleine Antworten → normales JSON, fertig. Streaming lohnt hier nicht.
- **Lange Antworten → NDJSON über chunked encoding.** Bleibt reines REST
  (Cache, Auth, Proxies, curl funktionieren normal), das Frontend liest per
  `fetch` + `ReadableStream` und rendert Zeile für Zeile. Die *gefühlte*
  Latenz fällt von „Gesamtdauer" auf „Zeit bis zur ersten Zeile".
- Push vom Server (Status, Live-Daten) → SSE. Einfacher als WebSocket
  (normales HTTP, `EventSource` im Browser eingebaut, Reconnect + Event-IDs
  gratis) und für unidirektionalen Push völlig ausreichend.
- WebSocket nur, wenn der Client wirklich hochfrequent *senden* muss —
  sonst kauft man sich Verbindungs-Management ohne Gegenwert ein.

## 3. Encoding & Caching

- **gzip ab Schwellwert** (~1 KB): JSON komprimiert typischerweise 5–10×.
  Unterhalb des Schwellwerts kostet Kompression mehr CPU-Zeit als sie
  Transferzeit spart. Brotli ist besser für statische Assets (vorkomprimieren).
- **Kompakte Payloads schlagen kompakte Formate**: Felder weglassen, die das
  Frontend nicht braucht, bringt mehr als der Wechsel zu MessagePack/CBOR.
  Binärformate erst erwägen, wenn Profiling zeigt, dass JSON-Parse im
  Frontend messbar ist (erst ab vielen MB relevant).
- **ETag/304 für Statisches**: HTML/JS/CSS werden nur revalidiert
  (`Cache-Control: no-cache` + ETag) oder mit Content-Hash im Dateinamen
  unbegrenzt gecacht (`immutable`).
- **Keine Kompression auf Streams** mit kleinen Chunks — Puffer der
  Kompressoren zerstören sonst die niedrige Time-to-First-Byte.

## 4. Frontend-Techniken

- `fetch` + `ReadableStream` für inkrementelles Rendering (siehe
  [`static/index.html`](../static/index.html)).
- **Optimistic UI**: bei Schreiboperationen sofort lokal rendern, Request im
  Hintergrund; bei Fehler zurückrollen. Gefühlte Latenz: 0 ms.
- `AbortController`: veraltete Requests (z. B. beim Tippen in einer Suche)
  abbrechen statt Antworten zu verwerfen — spart Bandbreite und Renderzeit.
- Requests **parallel** starten (`Promise.all`), nicht sequenziell awaiten.
- DOM-Batching: gestreamte Zeilen in `requestAnimationFrame`-Batches
  einfügen, wenn es tausende werden.

## 5. Was hier bewusst NICHT optimiert ist

Der Referenz-Server nutzt `http.server` aus der Stdlib — richtig für eine
abhängigkeitsfreie Referenz, nicht für Produktionslast. Die gezeigten
Muster (Keep-Alive, NDJSON, SSE, gzip, ETag) übertragen sich 1:1 auf
Produktions-Stacks; dort zusätzlich:

- ASGI-Server (uvicorn) bzw. kompilierte Backends (Rust/axum, Go) für
  hohe Parallelität,
- nginx/caddy als Terminierung für TLS + HTTP/2/3,
- CDN für statische Assets (kürzeste physische Distanz = kürzeste RTT).

## Messung

`scripts/bench.py` misst Time-to-First-Byte und Gesamtdauer für den
gepufferten und den gestreamten Endpunkt, jeweils mit und ohne
Verbindungs-Wiederverwendung. Die Demo-Seite (`/`) zeigt dieselben
Metriken live im Browser.
