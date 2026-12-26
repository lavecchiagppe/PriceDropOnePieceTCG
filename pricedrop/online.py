"""I dati della dashboard online.

Sull'hosting gratuito il disco si svuota a ogni riavvio e non c'e' la CLI gh.
La dashboard online quindi non tiene un database suo: scarica la copia che il
workflow pubblica come file di una release, senza credenziali, e la sostituisce
quando ne esce una nuova.

La watchlist arriva a parte, da `seguite.json`: nel database del cloud e'
vuota, perche' nasce sul PC (vedi followed.py).
"""

from __future__ import annotations

import gzip
import logging
import shutil
import sqlite3
import threading
import time
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import db
from .config import Settings
from .followed import FOLLOWED_FILENAME, parse_watchlist

logger = logging.getLogger(__name__)

RELEASE_TAG = "dati-online"
ASSET_NAME = "pricedrop.db.gz"

# Un ciclo di raccolta dura una dozzina di minuti: cercare piu' spesso
# scaricherebbe sempre la stessa copia.
REFRESH_SECONDS = 600.0
# Dopo un errore si ritenta prima: di solito e' la rete, o la release nel
# momento in cui il workflow sostituisce il file.
RETRY_SECONDS = 30.0
STALE_AFTER = timedelta(hours=1)


@dataclass(slots=True)
class OnlineState:
    """Stato da mostrare in pagina."""

    last_reading_at: str | None = None
    error: str | None = None
    watchlist_error: str | None = None


class OnlineData:
    """La copia del database servita dalla dashboard online."""

    def __init__(
        self, settings: Settings, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        slug = settings.online_repository
        self._database_url = (
            f"https://github.com/{slug}/releases/download/{RELEASE_TAG}/{ASSET_NAME}"
        )
        self._watchlist_url = (
            f"https://raw.githubusercontent.com/{slug}/main/{FOLLOWED_FILENAME}"
        )
        self._folder = settings.database_path.parent / "online"
        self._transport = transport
        self._lock = threading.Lock()
        self._next_attempt = 0.0
        self._etag: str | None = None
        self._previous: Path | None = None
        self._watchlist: dict[int, int | None] = {}
        # Il file da leggere. Chi apre una connessione lo legge una volta sola,
        # quindi una sostituzione a meta' pagina non lo tocca.
        self.path: Path | None = None
        self.state = OnlineState()

    @property
    def stale(self) -> bool:
        """Vero se l'ultima rilevazione e' troppo vecchia per fidarsene."""
        if self.state.last_reading_at is None:
            return True
        try:
            moment = datetime.fromisoformat(self.state.last_reading_at)
        except ValueError:
            return True
        return datetime.now(timezone.utc) - moment > STALE_AFTER

    def refresh_in_background(self) -> bool:
        """Cerca una copia nuova in un thread, se e' ora. Dice se e' partito."""
        if time.monotonic() < self._next_attempt or self._lock.locked():
            return False
        threading.Thread(
            target=self.refresh, name="pricedrop-online", daemon=True
        ).start()
        return True

    def refresh(self) -> bool:
        """Aggiorna copia e watchlist. Non solleva: l'errore va nello stato."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            with httpx.Client(
                transport=self._transport, timeout=30.0, follow_redirects=True
            ) as client:
                self._refresh_watchlist(client)
                self._refresh_database(client)
            self.state.error = None
            self._next_attempt = time.monotonic() + REFRESH_SECONDS
            return True
        except Exception as exc:
            # Qualunque cosa vada storta si resta sulla copia di prima.
            logger.warning("Copia dei dati non aggiornata: %r", exc)
            self.state.error = _reason(exc)
            self._next_attempt = time.monotonic() + RETRY_SECONDS
            return False
        finally:
            self._lock.release()

    def _refresh_watchlist(self, client: httpx.Client) -> None:
        """Un file mancante o rovinato non toglie i prezzi: resta l'elenco noto."""
        try:
            response = client.get(self._watchlist_url)
            response.raise_for_status()
            self._watchlist = parse_watchlist(response.text)
            self.state.watchlist_error = None
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Carte seguite non aggiornate: %r", exc)
            self.state.watchlist_error = _reason(exc)

    def _refresh_database(self, client: httpx.Client) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        archive = self._folder / "scaricamento.gz"
        # Il file e' gia' compresso: nessuna compressione in piu' nel trasporto.
        headers = {"Accept-Encoding": "identity"}
        if self._etag and self.path:
            headers["If-None-Match"] = self._etag
        with client.stream("GET", self._database_url, headers=headers) as response:
            if response.status_code == httpx.codes.NOT_MODIFIED and self.path:
                self._write_watchlist(self.path)
                return
            response.raise_for_status()
            with archive.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
            etag = response.headers.get("etag")

        fresh = self._folder / f"copia-{time.time_ns()}.db"
        try:
            # gzip controlla lunghezza e somma: un archivio tronco si ferma qui.
            with gzip.open(archive, "rb") as source, fresh.open("wb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
            last_reading = self._check(fresh)
            self._write_watchlist(fresh)
        except Exception:
            _remove(fresh)
            raise
        finally:
            archive.unlink(missing_ok=True)

        # Quella appena sostituita resta: una pagina potrebbe starla leggendo.
        self._previous, self.path = self.path, fresh
        self._etag = etag
        self.state.last_reading_at = last_reading
        for old in self._folder.glob("copia-*.db"):
            if old not in (self.path, self._previous):
                _remove(old)

    @staticmethod
    def _check(path: Path) -> str:
        """Apre la copia, la porta allo schema di questo codice e la legge."""
        # Prima una lettura nuda: se il file non e' un database, db.connect
        # fallirebbe lasciandolo aperto, e su Windows non si cancellerebbe.
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA schema_version").fetchone()
        with closing(db.connect(path)) as conn:
            db.refresh_daily(conn)
            conn.commit()
            last = conn.execute("SELECT MAX(last_at) FROM daily_prices").fetchone()[0]
        if last is None:
            raise ValueError("la copia non contiene rilevazioni")
        return str(last)

    def _write_watchlist(self, path: Path) -> None:
        with closing(db.connect(path)) as conn, conn:
            conn.execute("DELETE FROM watchlist")
            # Una carta appena seguita puo' non essere ancora in anagrafica.
            conn.executemany(
                """
                INSERT INTO watchlist (blueprint_id, target_price_cents, added_at)
                SELECT blueprint_id, ?, ? FROM cards WHERE blueprint_id = ?
                """,
                [
                    (target, db.utcnow(), blueprint_id)
                    for blueprint_id, target in self._watchlist.items()
                ],
            )


def _reason(exc: Exception) -> str:
    """Il motivo in parole semplici: finisce in pagina."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"GitHub ha risposto {exc.response.status_code}."
    if isinstance(exc, httpx.HTTPError):
        return "GitHub non risponde."
    if isinstance(
        exc, (EOFError, gzip.BadGzipFile, zlib.error, sqlite3.DatabaseError, ValueError)
    ):
        return "Il file scaricato non e' utilizzabile."
    return "Errore inatteso durante l'aggiornamento."


def _remove(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        except OSError:
            # Ancora aperto da una pagina: se ne riparla al prossimo giro.
            pass
