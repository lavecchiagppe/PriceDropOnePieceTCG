"""Dashboard web locale."""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import analysis, cardmarket, db, queries
from ..config import Settings, load_settings
from ..followed import FollowedPublisher
from ..online import OnlineData
from ..providers.base import PriceProvider
from ..providers.cardtrader import CardTraderProvider
from ..scheduler import CollectionScheduler
from ..sync import CloudSync, SyncError
from . import online as online_gate
from .charts import (
    lines_chart_svg,
    parse_points,
    portfolio_chart_svg,
    price_chart_svg,
    sparkline_svg,
)

TEMPLATES_DIR = Path(__file__).parent / "templates"


def filter_url(
    base: str,
    expansion: str | None = None,
    rarity: str | None = None,
    extra: dict | None = None,
) -> str:
    """Indirizzo di una pagina con i filtri scelti.

    Le pastiglie di espansione e rarita si compongono fra loro e non devono
    perdere gli altri parametri della pagina, come il periodo del Mercato.
    """
    params: list[tuple[str, str]] = []
    if expansion:
        params.append(("expansion", expansion))
    if rarity:
        params.append(("rarity", rarity))
    for key, value in (extra or {}).items():
        if value not in (None, ""):
            params.append((key, str(value)))
    return f"{base}?{urlencode(params)}" if params else base


def _euro(cents: float | None) -> str:
    if cents is None:
        return "-"
    return f"{cents / 100:,.2f}".replace(",", " ")


def _percent(ratio: float | None) -> str:
    if ratio is None:
        return "-"
    return f"{ratio * 100:.0f}%"


def parse_money(raw: str | None) -> int | None:
    """Converte un prezzo scritto a mano in centesimi.

    Accetta sia la virgola sia il punto come separatore decimale, e tollera
    il simbolo di valuta e gli spazi: chi compila il form scrive "12,50" o
    "12.50 EUR" senza pensarci.
    """
    if raw is None:
        return None
    cleaned = raw.strip().replace("EUR", "").replace("€", "").replace(" ", "")
    if not cleaned:
        return None
    cleaned = cleaned.replace(",", ".")
    try:
        return round(float(cleaned) * 100)
    except ValueError:
        return None


def _when(value: str | None) -> str:
    """Data e ora in forma leggibile, nel fuso locale di chi guarda."""
    if not value:
        return "-"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return moment.astimezone().strftime("%d/%m/%Y %H:%M")


def create_app(
    settings: Settings | None = None,
    *,
    provider_factory: Callable[[], PriceProvider] | None = None,
    online_data: OnlineData | None = None,
) -> FastAPI:
    settings = settings or load_settings(require_token=False)
    online: OnlineData | None = None
    if settings.online:
        online_gate.check_settings(settings)
        # Online si guarda soltanto: niente raccolta e niente CardTrader,
        # qualunque cosa dicano config.toml e le variabili d'ambiente.
        settings = replace(settings, schedule_enabled=False, cardtrader_token="")
        online = online_data or OnlineData(settings)
    scheduler = CollectionScheduler(settings)
    # La raccolta vera gira nel cloud: questo porta qui i dati che produce.
    cloud = CloudSync(settings)
    # E questo porta al cloud la watchlist, che senza non la vedrebbe mai.
    # Funziona alle stesse condizioni del sync: gh e un repository git.
    publisher = FollowedPublisher(settings, enabled=cloud.enabled)

    def make_provider() -> PriceProvider:
        if provider_factory is not None:
            return provider_factory()
        return CardTraderProvider(settings.cardtrader_token)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Lo schema viene creato all'avvio: aprire la dashboard su un progetto
        # appena installato non deve dare errore.
        if online is not None:
            online.refresh_in_background()
        else:
            db.connect(settings.database_path).close()
        scheduler.start()
        try:
            yield
        finally:
            scheduler.stop()

    app = FastAPI(
        title="PriceDrop One Piece TCG",
        lifespan=lifespan,
        # La descrizione delle rotte online non serve a nessuno.
        openapi_url=None if online else "/openapi.json",
    )

    @app.middleware("http")
    async def allinea_dal_cloud(request: Request, call_next):
        """Chiede un sync a ogni visita, senza far aspettare la pagina.

        Il lavoro parte in un thread e la risposta esce subito: scaricare
        l'artifact prima di rispondere aggiungerebbe qualche secondo a ogni
        clic. Chi vuole i dati adesso ha il pulsante, che invece aspetta.
        Un intervallo minimo interno evita un download per ogni clic di
        navigazione: prima del ciclo successivo non c'e' nulla di nuovo.
        """
        if request.method == "GET":
            cloud.sync_in_background()
        return await call_next(request)

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["euro"] = _euro
    templates.env.filters["percent"] = _percent
    templates.env.filters["when"] = _when
    templates.env.globals["filter_url"] = filter_url

    if online is not None:
        online_gate.install(app, settings, online, templates)

    def get_conn() -> Iterator[sqlite3.Connection]:
        path = online.path if online is not None else settings.database_path
        conn = db.connect(path)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def filters(
        conn: sqlite3.Connection, expansion: str, rarity: str
    ) -> dict:
        """Valida i filtri e prepara il contesto delle pastiglie.

        Accetta solo valori presenti nei dati: un parametro inventato
        nell'indirizzo mostra tutto, invece di una pagina vuota che
        sembrerebbe un guasto.
        """
        available = queries.expansions(conn)
        selected = expansion.strip().lower()
        if selected not in {row["code"] for row in available}:
            selected = ""

        available_rarities = queries.rarities(conn)
        selected_rarity = rarity.strip()
        if selected_rarity not in {row["rarity"] for row in available_rarities}:
            selected_rarity = ""

        return {
            "expansions": available,
            "selected": selected,
            "rarities": available_rarities,
            "selected_rarity": selected_rarity,
        }

    def page(request: Request, name: str, **context) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name=name,
            context={
                "settings": settings,
                "scheduler": scheduler,
                "cloud": cloud,
                "online": online,
                **context,
            },
        )

    @app.get("/", response_class=HTMLResponse)
    def dashboard(
        request: Request,
        expansion: str = "",
        rarity: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        chosen = filters(conn, expansion, rarity)
        selected = chosen["selected"]
        selected_rarity = chosen["selected_rarity"]

        return page(
            request,
            "index.html",
            summary=queries.summary(conn),
            opportunities=queries.best_opportunities(
                conn,
                limit=15,
                min_saving_cents=settings.outlier.min_saving_cents,
                expansion_code=selected or None,
                rarity=selected_rarity or None,
            ),
            alerts=db.recent_alerts(
                conn,
                limit=12,
                expansion_code=selected or None,
                rarity=selected_rarity or None,
            ),
            valuable=queries.most_valuable(
                conn,
                limit=10,
                expansion_code=selected or None,
                rarity=selected_rarity or None,
            ),
            runs=queries.runs(conn, limit=6),
            cardmarket=cardmarket.comparisons(conn, settings),
            **chosen,
        )

    @app.get("/watchlist", response_class=HTMLResponse)
    def watchlist_page(
        request: Request,
        expansion: str = "",
        rarity: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        chosen = filters(conn, expansion, rarity)
        rows = queries.watchlist(
            conn,
            expansion_code=chosen["selected"] or None,
            rarity=chosen["selected_rarity"] or None,
        )
        sparklines = {}
        for row in rows:
            values = [
                float(point["min_price_cents"])
                for point in queries.history(conn, row["blueprint_id"], days=30)
            ]
            sparklines[row["blueprint_id"]] = sparkline_svg(values)

        return page(
            request,
            "watchlist.html",
            rows=rows,
            sparklines=sparklines,
            pending=queries.watchlist_pending(conn),
            publisher=publisher,
            cardmarket=cardmarket.comparisons(conn, settings),
            **chosen,
        )

    @app.get("/card/{blueprint_id}", response_class=HTMLResponse)
    def card_page(
        request: Request,
        blueprint_id: int,
        days: int = 90,
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        info = queries.card_info(conn, blueprint_id)
        rows = queries.history(conn, blueprint_id, days=days)
        points = parse_points(rows)

        return page(
            request,
            "card.html",
            info=info,
            blueprint_id=blueprint_id,
            latest=queries.card(conn, blueprint_id),
            history=rows,
            chart=price_chart_svg(
                points,
                label=f"Andamento del prezzo di {info['name'] if info else blueprint_id}",
            ),
            alerts=queries.card_alerts(conn, blueprint_id),
            cardmarket=cardmarket.comparisons(conn, settings),
            days=days,
        )

    @app.get("/search", response_class=HTMLResponse)
    def search_page(
        request: Request,
        q: str = "",
        expansion: str = "",
        rarity: str = "",
        prezzo_min: str = "",
        prezzo_max: str = "",
        ordine: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        catalog = queries.catalog_expansions(conn)
        chosen = None
        if expansion.strip().isdigit():
            wanted = int(expansion)
            chosen = next((row for row in catalog if row["id"] == wanted), None)

        error = None
        if chosen is not None and not chosen["cards"] and online is not None:
            error = (
                "Le carte di questa espansione non sono disponibili online: "
                "sfogliala dalla dashboard sul PC."
            )
        elif chosen is not None and not chosen["cards"]:
            # Prima volta che si sfoglia questo set: l'anagrafica arriva da
            # CardTrader e resta nel database, le visite successive non
            # chiamano piu' l'API.
            try:
                provider = make_provider()
                try:
                    db.upsert_cards(conn, provider.blueprints(int(chosen["id"])))
                finally:
                    close = getattr(provider, "close", None)
                    if callable(close):
                        close()
                conn.commit()
            except Exception as exc:
                error = (
                    "Non riesco a scaricare le carte di questa espansione da "
                    f"CardTrader: {exc}. Controlla il token in .env."
                )

        expansion_id = int(chosen["id"]) if chosen is not None else None
        rarities = queries.search_rarities(conn, expansion_id)
        # Solo valori esistenti: una rarita' inventata nell'indirizzo non
        # deve svuotare la pagina.
        selected_rarity = rarity.strip() if rarity.strip() in rarities else ""
        min_cents = parse_money(prezzo_min)
        max_cents = parse_money(prezzo_max)
        if min_cents is not None and max_cents is not None and min_cents > max_cents:
            min_cents, max_cents = max_cents, min_cents
        sort = ordine if ordine in queries.SEARCH_SORTS else ""

        # Basta un filtro qualsiasi per cercare: "tutte le Special Rare sotto
        # i 50 euro" non ha bisogno di un nome.
        narrowed = bool(
            selected_rarity or min_cents is not None or max_cents is not None
        )
        if chosen is not None or q.strip() or narrowed:
            results = queries.search_cards(
                conn,
                q,
                expansion_id=expansion_id,
                rarity=selected_rarity or None,
                min_cents=min_cents,
                max_cents=max_cents,
                sort=sort or None,
                limit=500 if chosen is not None or narrowed else 40,
            )
        else:
            results = []

        return page(
            request,
            "search.html",
            term=q,
            results=results,
            catalog=catalog,
            chosen=chosen,
            error=error,
            rarities=rarities,
            selected_rarity=selected_rarity,
            prezzo_min=_euro(min_cents) if min_cents is not None else "",
            prezzo_max=_euro(max_cents) if max_cents is not None else "",
            sort=sort,
            narrowed=narrowed,
        )

    @app.get("/market", response_class=HTMLResponse)
    def market_page(
        request: Request,
        days: int = 30,
        expansion: str = "",
        rarity: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        chosen = filters(conn, expansion, rarity)
        selected = chosen["selected"] or None
        selected_rarity = chosen["selected_rarity"] or None

        risers, fallers = analysis.movers(
            conn,
            days=days,
            min_reference_cents=settings.outlier.min_reference_cents,
            min_change_cents=settings.outlier.min_saving_cents,
            expansion_code=selected,
            rarity=selected_rarity,
        )
        # L'indice e gia per espansione, quindi il filtro per set lo
        # restringerebbe a una sola linea: qui vale solo quello per rarita.
        indexes = analysis.market_index(conn, days=days)
        if selected:
            indexes = {
                code: series for code, series in indexes.items() if code == selected
            }
        supply = analysis.supply_series(
            conn, days=days, expansion_code=selected, rarity=selected_rarity
        )

        return page(
            request,
            "market.html",
            coverage=analysis.coverage(conn),
            days=days,
            risers=risers,
            fallers=fallers,
            index_names=sorted(indexes),
            index_chart=lines_chart_svg(
                indexes,
                baseline=100.0,
                unit="",
                label="Indice di prezzo per espansione, base 100",
            ),
            supply_chart=lines_chart_svg(
                {"offerta": supply} if supply else {},
                label="Inserzioni per carta, mediana giornaliera",
            ),
            volatile=analysis.volatility(
                conn,
                days=days,
                expansion_code=selected,
                rarity=selected_rarity,
            ),
            **chosen,
        )

    @app.get("/collection", response_class=HTMLResponse)
    def collection_page(
        request: Request,
        days: int = 90,
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> HTMLResponse:
        totals = queries.portfolio(conn)
        series = queries.portfolio_history(conn, days=days)
        recent = (
            series if days >= 30 else queries.portfolio_history(conn, days=30)
        )

        # Salita e discesa di ogni carta, sul prezzo di riferimento: lo
        # stesso che da' il valore, cosi' le frecce tornano col totale.
        trends = queries.collection_trends(conn, days=30)
        card_trends = {
            blueprint_id: {
                "week": queries.change_over(points, 7),
                "month": queries.change_over(points, 30),
                "spark": sparkline_svg([value for _, value in points]),
            }
            for blueprint_id, points in trends.items()
        }

        return page(
            request,
            "collection.html",
            holdings=queries.holdings(conn),
            totals=totals,
            value_week=queries.change_over(recent, 7),
            value_month=queries.change_over(recent, 30),
            card_trends=card_trends,
            days=days,
            chart=portfolio_chart_svg(
                series,
                cost_cents=totals.cost_total if totals.cost_total else None,
            ),
            points=len(series),
        )

    @app.post("/collection/add")
    def collection_add(
        blueprint_id: int = Form(),
        quantity: int = Form(default=1),
        purchase_price: str = Form(default=""),
        condition: str = Form(default=""),
        acquired_at: str = Form(default=""),
        note: str = Form(default=""),
        back: str = Form(default="/collection"),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> RedirectResponse:
        db.add_holding(
            conn,
            blueprint_id,
            quantity=max(quantity, 1),
            purchase_price_cents=parse_money(purchase_price),
            condition=condition.strip() or None,
            acquired_at=acquired_at.strip() or None,
            note=note.strip() or None,
        )
        # La carta posseduta entra in seguite.json: la raccolta nel cloud
        # ne segue il prezzo anche se il suo set non e' monitorato.
        conn.commit()
        publisher.publish_in_background()
        return RedirectResponse(_safe_redirect(back), status_code=303)

    @app.post("/collection/{holding_id}/update")
    def collection_update(
        holding_id: int,
        quantity: int = Form(default=1),
        purchase_price: str = Form(default=""),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> RedirectResponse:
        db.update_holding(
            conn,
            holding_id,
            quantity=max(quantity, 1),
            purchase_price_cents=parse_money(purchase_price),
        )
        return RedirectResponse("/collection", status_code=303)

    @app.post("/collection/{holding_id}/delete")
    def collection_delete(
        holding_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> RedirectResponse:
        db.delete_holding(conn, holding_id)
        conn.commit()
        publisher.publish_in_background()
        return RedirectResponse("/collection", status_code=303)

    @app.post("/watchlist/{blueprint_id}")
    def toggle_watchlist(
        blueprint_id: int,
        back: str = Form(default="/"),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> RedirectResponse:
        queries.toggle_watchlist(conn, blueprint_id)
        # Il commit prima della pubblicazione: il thread rilegge la watchlist
        # con una connessione sua, e deve gia' trovarci la modifica.
        conn.commit()
        publisher.publish_in_background()
        return RedirectResponse(_safe_redirect(back), status_code=303)

    @app.post("/watchlist/{blueprint_id}/soglia")
    def set_target(
        blueprint_id: int,
        soglia: str = Form(default=""),
        back: str = Form(default="/watchlist"),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> RedirectResponse:
        # Vuoto toglie la soglia; un testo che non e' un prezzo non tocca
        # nulla, invece di cancellare la soglia per un errore di battitura.
        target = parse_money(soglia)
        if target is None and soglia.strip():
            return RedirectResponse(_safe_redirect(back), status_code=303)
        if queries.set_target(conn, blueprint_id, target):
            conn.commit()
            publisher.publish_in_background()
        return RedirectResponse(_safe_redirect(back), status_code=303)

    @app.post("/watchlist-publish")
    def publish_watchlist() -> RedirectResponse:
        # Bloccante, come "Aggiorna dal cloud": chi preme vuole vedere
        # l'esito al ricaricamento della pagina.
        try:
            publisher.publish_now()
        except SyncError:
            pass
        return RedirectResponse("/watchlist", status_code=303)

    @app.post("/collect")
    def collect_now(back: str = Form(default="/")) -> RedirectResponse:
        # Il ciclo e sincrono: su quattro set impiega pochi secondi, e vedere
        # subito il risultato vale piu di una risposta immediata e vuota.
        try:
            scheduler.run_once()
        except Exception:
            # L'errore e gia registrato nello stato dello scheduler e nel
            # database: la pagina lo mostrera.
            pass
        return RedirectResponse(_safe_redirect(back), status_code=303)

    @app.post("/sync")
    def sync_now(back: str = Form(default="/")) -> RedirectResponse:
        # Questo e' bloccante, al contrario del sync automatico: chi preme il
        # pulsante vuole vedere i dati nuovi nella pagina che si ricarica,
        # non al clic successivo.
        try:
            cloud.sync_now()
        except SyncError:
            # Il motivo e' nello stato, il footer lo mostra.
            pass
        return RedirectResponse(_safe_redirect(back), status_code=303)

    return app


def _safe_redirect(target: str) -> str:
    """Accetta solo percorsi interni.

    Senza questo controllo il campo nascosto del form potrebbe rimandare
    l'utente su un sito esterno.
    """
    if target.startswith("/") and not target.startswith("//"):
        return target
    return "/"
