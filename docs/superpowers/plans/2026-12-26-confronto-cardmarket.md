# Confronto prezzi con Cardmarket: piano di lavoro

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans.

**Goal:** mostrare il prezzo Cardmarket e lo sconto reale in pagine e avvisi.

**Architecture:** un modulo nuovo scarica il listino una volta al giorno e lo
salva in SQLite. Raccolta, avvisi e pagine leggono da lì lo stesso oggetto
`Comparison`, quindi mostrano sempre lo stesso calcolo.

**Tech Stack:** Python 3.11+, httpx, SQLite, FastAPI, Jinja2, pytest.

**Spec:** [progetto approvato](../specs/2026-12-26-confronto-cardmarket-design.md)

## Vincoli generali

- Primo codice di `cards.cardmarket_ids`, mai il secondo; codice unico =
  "edizione da verificare".
- `avg7`, poi `trend`; dato oltre 3 giorni = assente.
- Scaricamento: 20 secondi al massimo, un tentativo all'ora finché manca il
  listino di oggi.
- Nessun errore Cardmarket interrompe raccolta o avvisi.
- Nessun avviso aggiunto, tolto o riordinato.
- `Settings` creato a mano (i test) ha il confronto spento; `config.toml` lo
  accende. Così nessun test esistente tocca la rete.

## Casi da non dimenticare

- Risposta che arriva a goccia: il limite di 20 secondi vale sul totale.
- Prezzi negativi, testuali o non finiti: valgono come assenti.
- Valuta diversa da EUR: nessun confronto.
- Orologio spostato indietro: un tentativo "nel futuro" non blocca i successivi.
- Differenza che si arrotonda a zero: "stesso prezzo", non "più caro dello 0%".

## Task 1: listino, calcolo e salvataggio

**File:** `pricedrop/cardmarket.py`, `pricedrop/db.py`, `pricedrop/config.py`,
`config.toml`, `tests/test_cardmarket.py`

**Produce:**

- `CardmarketSettings(enabled=False, max_age_days=3)` in `Settings.cardmarket`
- `GuidePrice(avg7_cents, trend_cents, low_cents)`
- `PriceGuide(day: str, prices: dict[int, GuidePrice])`
- `Comparison(price_cents, day, label, uncertain)` con `discount(min_cents)` e
  `verdict(min_cents)`
- `parse_guide(data) -> PriceGuide`, `fetch_guide() -> PriceGuide`
- `refresh(settings, *, now=None) -> int`: righe salvate, non solleva mai
- `comparisons(conn, settings, *, today=None) -> dict[int, Comparison]`
- tabella `cardmarket_prices`, colonna `alerts.cardmarket_cents`

- [ ] Test: lettura, prezzi non validi, codice scelto, ripiego, età, verdetto,
  frequenza dei tentativi, errori.
- [ ] Vederli fallire, implementare, vederli passare.

## Task 2: raccolta, avvisi e sincronizzazione

**File:** `pricedrop/collector.py`, `pricedrop/rules.py`, `pricedrop/db.py`,
`pricedrop/notifiers/base.py`, `pricedrop/sync.py`, `tests/test_cardmarket.py`

**Usa:** `refresh`, `comparisons`, `Comparison`.
**Produce:** `Alert.cardmarket: Comparison | None = None`.

- [ ] Test: riga nei tre tipi di avviso, avviso invariato senza dato, prezzo
  salvato, raccolta riuscita con Cardmarket guasto, valuta non EUR, travaso dal
  cloud con e senza tabella.
- [ ] Vederli fallire, implementare, vederli passare.

## Task 3: pagine

**File:** `pricedrop/web/app.py`, `pricedrop/web/templates/_macros.html`,
`card.html`, `watchlist.html`, `index.html`, `tests/test_cardmarket.py`

- [ ] Test: tre pagine con dato, senza dato e a funzione spenta.
- [ ] Vederli fallire, implementare, vederli passare.

## Task 4: verifica e documentazione

**File:** `README.md`, `SPEC.md`

- [ ] Suite completa in gruppi paralleli: gli unici fallimenti ammessi sono i 10
  già presenti, che dipendono da date fisse di novembre.
- [ ] Prova con il listino vero su una copia del database e controllo delle
  pagine nel browser.
- [ ] Documentazione e commit.
