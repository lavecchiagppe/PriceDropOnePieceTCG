"""Prezzi Cardmarket dal listino pubblico giornaliero.

Lo sconto calcolato sulle sole inserzioni CardTrader non dice se la carta
costa meno altrove. Cardmarket pubblica ogni notte un listino scaricabile
senza account: da li' si prende il prezzo con cui confrontare il minimo.

Il confronto e' un di piu': nessun guasto qui deve fermare la raccolta o un
avviso. Per questo `refresh` non solleva mai.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from time import monotonic as _monotonic

import httpx

from . import db
from .config import Settings

logger = logging.getLogger(__name__)

# 18 e' l'identificativo di One Piece su Cardmarket.
PRICE_GUIDE_URL = (
    "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/"
    "price_guide_18.json"
)
TIMEOUT_SECONDS = 20.0

# Il listino esce verso le 3 di notte: i cicli precedenti trovano ancora
# quello di ieri e devono riprovare, ma non a ogni giro da cinque minuti.
RETRY_AFTER = timedelta(hours=1)
ATTEMPT_KEY = "cardmarket_ultimo_tentativo"

CURRENCY = "EUR"


class CardmarketError(RuntimeError):
    """Listino non scaricabile o in un formato inatteso."""


@dataclass(frozen=True, slots=True)
class GuidePrice:
    avg7_cents: int | None
    trend_cents: int | None
    low_cents: int | None


@dataclass(frozen=True, slots=True)
class PriceGuide:
    day: str
    prices: dict[int, GuidePrice]


@dataclass(frozen=True, slots=True)
class Comparison:
    """Il prezzo Cardmarket di una carta, pronto da mostrare."""

    price_cents: int
    day: str
    label: str
    # Con un solo codice non si sa se il prezzo e' dell'edizione inglese.
    uncertain: bool

    def discount(self, min_cents: float) -> float:
        return 1.0 - min_cents / self.price_cents

    def verdict(self, min_cents: float) -> str:
        percent = round(self.discount(min_cents) * 100)
        if percent > 0:
            return f"sconto reale {percent}%"
        if percent < 0:
            return f"su Cardmarket costa meno (CardTrader +{-percent}%)"
        return "stesso prezzo"

    def short_verdict(self, min_cents: float) -> str:
        """Come `verdict`, per le celle strette sotto il titolo Cardmarket."""
        percent = round(self.discount(min_cents) * 100)
        if percent < 0:
            return f"CardTrader +{-percent}%"
        return self.verdict(min_cents)

    @property
    def day_label(self) -> str:
        return date.fromisoformat(self.day).strftime("%d/%m/%Y")


def _cents(value: object) -> int | None:
    """Prezzo in centesimi, o None se manca o non e' un prezzo sensato."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return round(value * 100) or None


def parse_guide(data: object) -> PriceGuide:
    try:
        day = datetime.fromisoformat(data["createdAt"]).date().isoformat()
        prices = {
            int(item["idProduct"]): GuidePrice(
                avg7_cents=_cents(item.get("avg7")),
                trend_cents=_cents(item.get("trend")),
                low_cents=_cents(item.get("low")),
            )
            for item in data["priceGuides"]
        }
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise CardmarketError(f"Formato del listino inatteso: {exc!r}") from exc
    if not prices:
        raise CardmarketError("Il listino e' vuoto.")
    return PriceGuide(day=day, prices=prices)


def fetch_guide(*, transport: httpx.BaseTransport | None = None) -> PriceGuide:
    """Scarica il listino di oggi.

    Il timeout di httpx vale per ogni singola lettura: una risposta a goccia
    lo aggirerebbe, quindi il limite si controlla anche sul totale.
    """
    deadline = _monotonic() + TIMEOUT_SECONDS
    body = bytearray()
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport) as client:
            with client.stream("GET", PRICE_GUIDE_URL) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    body += chunk
                    if _monotonic() > deadline:
                        raise CardmarketError("Listino troppo lento da scaricare.")
        data = json.loads(body)
    except httpx.HTTPError as exc:
        raise CardmarketError(f"Listino non scaricabile: {exc!r}") from exc
    except ValueError as exc:
        raise CardmarketError("Il listino non e' JSON valido.") from exc
    return parse_guide(data)


def product_ids(raw: str | None) -> list[int]:
    return [int(part) for part in (raw or "").split(",") if part.strip().isdigit()]


def store(conn: sqlite3.Connection, guide: PriceGuide) -> int:
    """Salva i prezzi delle carte note. Restituisce quante ne ha trovate.

    Conta solo il primo codice: il secondo e' un'altra edizione, e il suo
    prezzo sarebbe quello di una carta diversa.
    """
    rows = []
    for card in conn.execute(
        "SELECT blueprint_id, cardmarket_ids FROM cards "
        "WHERE cardmarket_ids IS NOT NULL"
    ):
        ids = product_ids(card["cardmarket_ids"])
        price = guide.prices.get(ids[0]) if ids else None
        if price is not None:
            rows.append(
                (
                    card["blueprint_id"],
                    guide.day,
                    ids[0],
                    price.avg7_cents,
                    price.trend_cents,
                    price.low_cents,
                )
            )
    conn.executemany(
        """
        INSERT OR REPLACE INTO cardmarket_prices (
            blueprint_id, day, product_id, avg7_cents, trend_cents, low_cents
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    return len(rows)


def _claim_attempt(conn: sqlite3.Connection, now: datetime) -> bool:
    """Dice se e' ora di scaricare e, in quel caso, segna il tentativo."""
    newest = conn.execute("SELECT MAX(day) FROM cardmarket_prices").fetchone()[0]
    if newest and newest >= now.date().isoformat():
        return False

    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (ATTEMPT_KEY,)
    ).fetchone()
    if row is not None:
        elapsed = now - datetime.fromisoformat(row["value"])
        # Negativo se l'orologio e' tornato indietro: allora si riprova.
        if timedelta(0) <= elapsed < RETRY_AFTER:
            return False

    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        (ATTEMPT_KEY, now.isoformat()),
    )
    return True


def refresh(settings: Settings, *, now: datetime | None = None) -> int:
    """Aggiorna i prezzi se serve. Restituisce le righe salvate, 0 se nessuna.

    Il tentativo si registra prima di scaricare e in una transazione a parte:
    cosi' un listino irraggiungibile non viene richiesto a ogni ciclo, e il
    database non resta bloccato mentre si aspetta la rete.
    """
    if not settings.cardmarket.enabled:
        return 0
    now = now or datetime.now(timezone.utc)
    try:
        with db.session(settings.database_path) as conn:
            if not _claim_attempt(conn, now):
                return 0
        guide = fetch_guide()
        with db.session(settings.database_path) as conn:
            saved = store(conn, guide)
        logger.info("Cardmarket: listino del %s, %s carte", guide.day, saved)
        return saved
    except Exception as exc:
        logger.warning("Prezzi Cardmarket non aggiornati: %s", exc)
        return 0


def comparisons(
    conn: sqlite3.Connection, settings: Settings, *, today: date | None = None
) -> dict[int, Comparison]:
    """Il confronto piu' recente di ogni carta, se non e' troppo vecchio."""
    if not settings.cardmarket.enabled:
        return {}
    today = today or datetime.now(timezone.utc).date()
    oldest = today - timedelta(days=settings.cardmarket.max_age_days)

    found: dict[int, Comparison] = {}
    # In ordine di giorno: l'ultima riga di ogni carta vince.
    for row in conn.execute(
        """
        SELECT p.blueprint_id, p.day, p.avg7_cents, p.trend_cents,
               c.cardmarket_ids
          FROM cardmarket_prices p
          JOIN cards c ON c.blueprint_id = p.blueprint_id
         WHERE p.day >= ?
         ORDER BY p.day
        """,
        (oldest.isoformat(),),
    ):
        blueprint_id = int(row["blueprint_id"])
        price = row["avg7_cents"] or row["trend_cents"]
        if not price:
            found.pop(blueprint_id, None)
            continue
        found[blueprint_id] = Comparison(
            price_cents=int(price),
            day=row["day"],
            label="media 7 giorni" if row["avg7_cents"] else "tendenza",
            uncertain=len(product_ids(row["cardmarket_ids"])) < 2,
        )
    return found
