# Dashboard online: piano di lavoro

**Obiettivo:** la dashboard consultabile da un indirizzo https, in sola lettura.

**Progetto:** `docs/superpowers/specs/2026-12-26-dashboard-online-design.md`

**Architettura:** la stessa app FastAPI, con `PRICEDROP_ONLINE=1`, legge una
copia del database scaricata dalla release `dati-online`. Un filtro davanti a
tutte le rotte impone password e sola lettura.

**Esecuzione:** nella sessione corrente, un passo alla volta. La pubblicazione
su GitHub si chiede.

## Vincoli

- Senza `PRICEDROP_ONLINE` il comportamento resta quello di oggi.
- Password di almeno 16 caratteri, altrimenti l'app non parte.
- Nessuna dipendenza nuova; `httpx` c'è già.
- Il passo nuovo del workflow non può far fallire raccolta e backup.

## Casi da non dimenticare

1. Scaricamento a metà mentre qualcuno naviga: resta la copia di prima.
2. File `seguite.json` rovinato: resta l'ultima watchlist buona.
3. Credenziali malformate: 401, non errore 500.
4. Prima visita senza dati: pagina di attesa, non errore 500.
5. Carta posseduta ma non seguita: fuori dalla watchlist online.

## Passo 1: dati

File: `pricedrop/online.py`, `pricedrop/followed.py`, `pricedrop/config.py`,
`tests/test_online.py`, `tests/test_followed.py`.

- `Settings.online: bool`, `online_password: str | None`,
  `online_repository: str | None`, dalle variabili `PRICEDROP_ONLINE`,
  `PRICEDROP_PASSWORD`, `PRICEDROP_REPOSITORY`.
- `followed.parse_watchlist(text) -> dict[int, int | None]`: carta e soglia;
  salta `solo_posseduta`; `ValueError` se il file non è leggibile.
- `online.OnlineData(settings, *, transport=None)` con `path`, `state`,
  `stale`, `refresh() -> bool`, `refresh_in_background() -> bool`.
- Test: scaricamento, 304, archivio troncato, rete assente, file delle carte
  rovinato, copia precedente ancora leggibile, cancellazione delle vecchie.

## Passo 2: accesso e sola lettura

File: `pricedrop/web/app.py`, `pricedrop/sync.py`, `tests/test_online.py`.

- `create_app` rifiuta di partire senza password o repository.
- Ordine del filtro: `/health`, password, metodo (405), `/collection` (404),
  dati assenti (503 con pagina di attesa).
- Test: 401 su tutte le rotte GET; 405 su tutte le rotte che modificano,
  ricavate da `app.routes`; scheduler, `gh` e CardTrader mai chiamati.

## Passo 3: pagine

File: `base.html`, `card.html`, `watchlist.html`, `search.html`, `attesa.html`.

- Test: nessun `method="post"` nelle pagine online; ora dell'ultima
  rilevazione e avviso oltre un'ora; pagine locali invariate.

## Passo 4: pubblicazione

File: `.github/workflows/raccolta.yml`, `render.yaml`, `README.md`, `CLOUD.md`.

- Il passo nuovo sta dopo l'alleggerimento, con `continue-on-error`.
- Prova dello script con un finto `gh`.

## Passo 5: verifica

- Suite completa: devono fallire solo i 10 test con le date fisse di novembre.
- Prova nel browser con i dati veri, anche a larghezza telefono.
