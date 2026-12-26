"""Le carte seguite, e come le viene a sapere la raccolta nel cloud.

La watchlist nasce nella dashboard locale, ma la raccolta gira su GitHub
Actions, che il database locale non lo vede mai (vedi sync.py: il travaso va
solo dal cloud al PC). Senza un ponte, una carta seguita di un'espansione non
monitorata non riceverebbe mai un prezzo.

Il ponte e' un file versionato, `seguite.json`, sul branch main:

- la dashboard lo riscrive a ogni "Segui" o "Togli", con l'API di GitHub
  tramite la CLI gh, gia' autenticata sul PC;
- il workflow fa checkout di main a ogni anello della catena e lo trova li',
  quindi la raccolta lo legge senza bisogno di credenziali in piu'.

Il file viene scritto solo sul repository remoto, mai nella cartella locale:
cosi' un `git pull` lo porta giu' senza conflitti.

Il file contiene tutta la watchlist, non solo le carte fuori dai set
monitorati: anche quelle dentro i set beneficiano della riverifica per singola
carta che il collector riserva alle carte seguite.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import db
from .config import Settings
from .sync import SyncError, _run_gh, repository_slug

logger = logging.getLogger(__name__)

FOLLOWED_FILENAME = "seguite.json"


# Le carte seguite del database locale: la watchlist e la collezione. Una
# carta posseduta va raccolta anche se non la si segue esplicitamente,
# altrimenti il suo valore resterebbe fermo all'ultima rilevazione, o non
# arriverebbe mai se il suo set non e' monitorato.
LOCAL_FOLLOWED_SQL = (
    "SELECT blueprint_id FROM watchlist UNION SELECT blueprint_id FROM collection"
)


# -- lettura -----------------------------------------------------------------


def parse_followed(text: str) -> dict[int, int | None]:
    """Da contenuto del file a {blueprint_id: expansion_id}.

    Tollera voci incomplete o malformate saltandole: un file ritoccato a mano
    non deve fermare la raccolta di tutte le altre carte.
    """
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError:
        logger.warning("%s non e' JSON valido: lo ignoro", FOLLOWED_FILENAME)
        return {}

    entries = data.get("carte") if isinstance(data, dict) else None
    result: dict[int, int | None] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        try:
            blueprint_id = int(entry["blueprint_id"])
        except (KeyError, TypeError, ValueError):
            continue
        expansion = entry.get("expansion_id")
        try:
            result[blueprint_id] = int(expansion) if expansion is not None else None
        except (TypeError, ValueError):
            result[blueprint_id] = None
    return result


def parse_targets(text: str) -> dict[int, int]:
    """Da contenuto del file a {blueprint_id: soglia in centesimi}.

    Solo le carte con una soglia positiva: le altre si seguono e basta.
    """
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {}

    entries = data.get("carte") if isinstance(data, dict) else None
    result: dict[int, int] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        try:
            blueprint_id = int(entry["blueprint_id"])
            target = int(entry["soglia_cents"])
        except (KeyError, TypeError, ValueError):
            continue
        if target > 0:
            result[blueprint_id] = target
    return result


def parse_watchlist(text: str) -> dict[int, int | None]:
    """Da contenuto del file a {blueprint_id: soglia o None}, solo la watchlist.

    Serve alla dashboard online. A differenza della raccolta non le interessano
    le carte solo possedute. Solleva ValueError su un file illeggibile, cosi'
    chi chiama puo' tenere l'elenco precedente invece di svuotarlo.
    """
    data = json.loads(text)
    entries = data.get("carte") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{FOLLOWED_FILENAME} non contiene l'elenco delle carte")
    owned_only = {
        entry.get("blueprint_id")
        for entry in entries
        if isinstance(entry, dict) and entry.get("solo_posseduta")
    }
    targets = parse_targets(text)
    return {
        blueprint_id: targets.get(blueprint_id)
        for blueprint_id in parse_followed(text)
        if blueprint_id not in owned_only
    }


def followed_targets(conn: sqlite3.Connection, path: Path | None) -> dict[int, int]:
    """Le soglie di prezzo delle carte seguite, dal file e dal database.

    Come per le carte, nel cloud conta il file e in locale il database: una
    carta nella watchlist locale decide da se', anche quando la soglia le e'
    stata tolta e il file non e' ancora stato riscritto.
    """
    result: dict[int, int] = {}
    if path is not None and path.exists():
        result = parse_targets(path.read_text(encoding="utf-8"))
    for row in conn.execute("SELECT blueprint_id, target_price_cents FROM watchlist"):
        blueprint_id = int(row["blueprint_id"])
        target = row["target_price_cents"]
        if target is not None and int(target) > 0:
            result[blueprint_id] = int(target)
        else:
            result.pop(blueprint_id, None)
    return result


def load_followed_file(path: Path | None) -> dict[int, int | None]:
    if path is None or not path.exists():
        return {}
    return parse_followed(path.read_text(encoding="utf-8"))


def followed_cards(
    conn: sqlite3.Connection, path: Path | None
) -> dict[int, int | None]:
    """Tutte le carte da seguire: la watchlist del database piu' il file.

    In locale conta il database, nel cloud il file (la watchlist del database
    remoto e' vuota). L'unione serve entrambi senza sapere dove si gira.
    """
    result = load_followed_file(path)
    for row in conn.execute(
        f"""
        SELECT ids.blueprint_id, c.expansion_id
          FROM ({LOCAL_FOLLOWED_SQL}) ids
          LEFT JOIN cards c ON c.blueprint_id = ids.blueprint_id
        """
    ):
        blueprint_id = int(row["blueprint_id"])
        expansion = row["expansion_id"]
        if expansion is not None or blueprint_id not in result:
            result[blueprint_id] = int(expansion) if expansion is not None else None
    return result


# -- scrittura ---------------------------------------------------------------


def build_payload(conn: sqlite3.Connection) -> dict:
    """Il contenuto del file, ricavato dalla watchlist locale.

    Nome e codice del set non servono alla raccolta: ci sono perche' chi apre
    il file su GitHub capisca cosa sta guardando.
    """
    rows = conn.execute(
        f"""
        SELECT ids.blueprint_id, w.target_price_cents, c.expansion_id,
               c.name, e.code, w.blueprint_id IS NOT NULL AS watched,
               EXISTS (
                   SELECT 1 FROM collection h WHERE h.blueprint_id = ids.blueprint_id
               ) AS owned
          FROM ({LOCAL_FOLLOWED_SQL}) ids
          LEFT JOIN watchlist w ON w.blueprint_id = ids.blueprint_id
          LEFT JOIN cards c ON c.blueprint_id = ids.blueprint_id
          LEFT JOIN expansions e ON e.id = c.expansion_id
         ORDER BY ids.blueprint_id
        """
    ).fetchall()
    return {
        "_nota": (
            "Scritto dalla dashboard a ogni Segui/Togli, soglia e acquisto: "
            "non modificarlo a mano. La raccolta nel cloud segue queste carte, "
            "anche fuori dalle espansioni di config.toml, e manda un avviso "
            "quando il prezzo minimo scende sotto soglia_cents."
        ),
        "carte": [_entry(row) for row in rows],
    }


def _entry(row: sqlite3.Row) -> dict:
    entry = {
        "blueprint_id": int(row["blueprint_id"]),
        "expansion_id": row["expansion_id"],
        "nome": row["name"],
        "set": row["code"],
    }
    # La chiave c'e' solo con una soglia: il file delle carte senza resta
    # identico a prima, e un "Segui" non riscrive righe che non cambiano.
    if row["target_price_cents"]:
        entry["soglia_cents"] = int(row["target_price_cents"])
    if row["owned"]:
        entry["posseduta"] = True
        # La dashboard online legge da qui la watchlist: deve distinguere una
        # carta seguita e posseduta da una posseduta e basta.
        if not row["watched"]:
            entry["solo_posseduta"] = True
    return entry


def serialize(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _remote_file(slug: str) -> tuple[str | None, str | None]:
    """Sha e contenuto attuale del file su GitHub, (None, None) se non c'e'."""
    try:
        raw = _run_gh(["api", f"repos/{slug}/contents/{FOLLOWED_FILENAME}"])
    except SyncError as exc:
        if "404" in str(exc) or "not found" in str(exc).lower():
            return None, None
        raise
    try:
        data = json.loads(raw)
        content = base64.b64decode(data.get("content") or "").decode("utf-8")
        return str(data["sha"]), content
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        raise SyncError("Risposta di GitHub sul file delle carte non leggibile.") from exc


def push_followed(text: str, message: str) -> bool:
    """Scrive il file su main. Restituisce False se era gia' identico."""
    slug = repository_slug()
    sha, current = _remote_file(slug)
    if current == text:
        return False

    body = {
        "message": message,
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
    }
    if sha:
        body["sha"] = sha

    with tempfile.TemporaryDirectory(prefix="pricedrop-seguite-") as tmp:
        request = Path(tmp) / "body.json"
        request.write_text(json.dumps(body), encoding="utf-8")
        _run_gh(
            [
                "api",
                "-X",
                "PUT",
                f"repos/{slug}/contents/{FOLLOWED_FILENAME}",
                "--input",
                str(request),
            ]
        )
    return True


@dataclass(slots=True)
class PublishState:
    running: bool = False
    last_success_at: str | None = None
    error: str | None = None
    cards: int = 0


class FollowedPublisher:
    """Pubblica la watchlist su GitHub senza far aspettare la pagina.

    Ogni pubblicazione rilegge la watchlist al momento in cui parte, quindi
    tre clic ravvicinati producono al piu' due scritture, e l'ultima contiene
    lo stato finale: le richieste arrivate durante un invio vengono riassunte
    in un solo giro successivo.
    """

    def __init__(self, settings: Settings, *, enabled: bool) -> None:
        self._settings = settings
        self.enabled = enabled
        self._lock = threading.Lock()
        self._again = False
        self.state = PublishState()

    def publish_now(self) -> bool:
        """Pubblica subito. Solleva SyncError se non ci riesce."""
        with db.session(self._settings.database_path) as conn:
            payload = build_payload(conn)
        text = serialize(payload)
        count = len(payload["carte"])
        self.state.running = True
        try:
            changed = push_followed(
                text, f"Carte seguite: {count} dalla dashboard"
            )
            self.state.error = None
            self.state.last_success_at = db.utcnow()
            self.state.cards = count
            if changed:
                logger.info("Carte seguite pubblicate su GitHub: %d", count)
            return changed
        except SyncError as exc:
            self.state.error = str(exc)
            logger.warning("Pubblicazione delle carte seguite fallita: %s", exc)
            raise
        except Exception as exc:
            self.state.error = f"Errore inatteso: {exc}"
            logger.exception("Pubblicazione delle carte seguite fallita")
            raise SyncError(self.state.error) from exc
        finally:
            self.state.running = False

    def publish_in_background(self) -> bool:
        if not self.enabled:
            return False
        if not self._lock.acquire(blocking=False):
            # Un invio e' in corso: ripartira' da se' con lo stato aggiornato.
            self._again = True
            return True

        def lavora() -> None:
            try:
                while True:
                    self._again = False
                    try:
                        self.publish_now()
                    except SyncError:
                        pass
                    if not self._again:
                        break
            finally:
                self._lock.release()

        threading.Thread(target=lavora, name="pricedrop-seguite", daemon=True).start()
        return True
