"""Test del confronto con Cardmarket, senza rete.

Le date sono relative a oggi: con date fisse questi test smetterebbero di
passare appena il listino finto supera l'eta' massima.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from pricedrop import cardmarket, db
from pricedrop.cardmarket import CardmarketError, Comparison, GuidePrice, PriceGuide
from pricedrop.collector import collect
from pricedrop.config import (
    CardmarketSettings,
    OutlierSettings,
    Settings,
    load_settings,
)
from pricedrop.notifiers.base import format_body
from pricedrop.rules import RULE_OUTLIER, RULE_TARGET, RULE_TREND, Alert
from pricedrop.sync import merge_cloud_into_local
from pricedrop.web.app import create_app

from test_collector import FakeProvider, listing

NOW = datetime.now(timezone.utc)
TODAY = NOW.date()


def day(ago: int = 0) -> str:
    return (TODAY - timedelta(days=ago)).isoformat()


def make_settings(tmp_path, **overrides) -> Settings:
    defaults = dict(
        cardtrader_token="token-finto",
        expansion_codes=("op09",),
        database_path=tmp_path / "test.db",
        schedule_enabled=False,
        cardmarket=CardmarketSettings(enabled=True),
    )
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


def add_card(settings: Settings, blueprint_id: int, ids: str | None) -> None:
    with db.session(settings.database_path) as conn:
        conn.execute(
            "INSERT INTO cards (blueprint_id, name, cardmarket_ids, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (blueprint_id, f"Carta {blueprint_id}", ids, db.utcnow()),
        )


def guide(ago: int = 0, **prices) -> PriceGuide:
    values = {"avg7_cents": 1891, "trend_cents": 1960, "low_cents": 1500, **prices}
    return PriceGuide(day=day(ago), prices={10: GuidePrice(**values)})


def store(settings: Settings, listino: PriceGuide) -> int:
    with db.session(settings.database_path) as conn:
        return cardmarket.store(conn, listino)


def read(settings: Settings) -> dict[int, Comparison]:
    with db.session(settings.database_path) as conn:
        return cardmarket.comparisons(conn, settings)


def raw(**entry) -> dict:
    return {
        "createdAt": "2026-12-26T02:44:45+0100",
        "priceGuides": [{"idProduct": 10, **entry}],
    }


# -- lettura del listino -----------------------------------------------------


def test_parse_converte_in_centesimi():
    listino = cardmarket.parse_guide(raw(avg7=18.91, trend=19.6, low=15))
    assert listino.day == "2026-12-26"
    assert listino.prices[10] == GuidePrice(1891, 1960, 1500)


@pytest.mark.parametrize("value", [None, 0, -3, "18.91", float("nan"), True])
def test_prezzi_non_validi_valgono_come_assenti(value):
    listino = cardmarket.parse_guide(raw(avg7=value, trend=5))
    assert listino.prices[10].avg7_cents is None


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"createdAt": "ieri", "priceGuides": [{"idProduct": 1}]},
        {"createdAt": "2026-12-26T02:44:45+0100", "priceGuides": []},
        {"createdAt": "2026-12-26T02:44:45+0100", "priceGuides": ["x"]},
    ],
)
def test_formato_inatteso_e_un_errore_riconoscibile(data):
    with pytest.raises(CardmarketError):
        cardmarket.parse_guide(data)


def test_il_tempo_massimo_vale_sul_totale(monkeypatch):
    """Una risposta a goccia non deve tenere ferma la raccolta."""

    class Lenta(httpx.SyncByteStream):
        def __iter__(self):
            while True:
                yield b" "

    orologio = iter(range(0, 1000, 5))
    monkeypatch.setattr(cardmarket, "_monotonic", lambda: next(orologio))
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Lenta()))
    with pytest.raises(CardmarketError):
        cardmarket.fetch_guide(transport=transport)


# -- scelta del prezzo -------------------------------------------------------


def test_usa_il_primo_codice(settings):
    add_card(settings, 1, "10,20")
    store(settings, guide())
    assert read(settings)[1] == Comparison(1891, day(), "media 7 giorni", False)


def test_non_ripiega_sul_secondo_codice(settings):
    add_card(settings, 1, "20,10")
    assert store(settings, guide()) == 0
    assert read(settings) == {}


def test_codice_unico_e_incerto(settings):
    add_card(settings, 1, "10")
    store(settings, guide())
    assert read(settings)[1].uncertain is True


def test_ripiega_sulla_tendenza(settings):
    add_card(settings, 1, "10,20")
    store(settings, guide(avg7_cents=None))
    found = read(settings)[1]
    assert (found.price_cents, found.label) == (1960, "tendenza")


def test_senza_media_ne_tendenza_non_c_e_confronto(settings):
    add_card(settings, 1, "10,20")
    store(settings, guide(avg7_cents=None, trend_cents=None))
    assert read(settings) == {}


def test_carta_senza_codici(settings):
    add_card(settings, 1, None)
    assert store(settings, guide()) == 0


@pytest.mark.parametrize("ago, atteso", [(3, True), (4, False)])
def test_eta_massima(settings, ago, atteso):
    add_card(settings, 1, "10,20")
    store(settings, guide(ago))
    assert (1 in read(settings)) is atteso


def test_vale_il_listino_piu_recente(settings):
    add_card(settings, 1, "10,20")
    store(settings, guide(1, avg7_cents=1000))
    store(settings, guide(0, avg7_cents=2000))
    assert read(settings)[1].price_cents == 2000


@pytest.mark.parametrize(
    "minimo, atteso",
    [
        (1652, "sconto reale 13%"),
        (2269, "su Cardmarket costa meno (CardTrader +20%)"),
        (1895, "stesso prezzo"),
    ],
)
def test_verdetto(minimo, atteso):
    assert Comparison(1891, day(), "media 7 giorni", False).verdict(minimo) == atteso


@pytest.mark.parametrize(
    "minimo, atteso",
    [(1652, "sconto reale 13%"), (2269, "CardTrader +20%"), (1895, "stesso prezzo")],
)
def test_verdetto_corto_per_le_tabelle(minimo, atteso):
    found = Comparison(1891, "2026-12-26", "media 7 giorni", False)
    assert found.short_verdict(minimo) == atteso
    assert found.day_label == "26/12/2026"


# -- quando si scarica -------------------------------------------------------


@pytest.fixture
def chiamate(monkeypatch) -> list[int]:
    fatte: list[int] = []

    def finta() -> PriceGuide:
        fatte.append(1)
        return guide()

    monkeypatch.setattr(cardmarket, "fetch_guide", finta)
    return fatte


def test_una_volta_al_giorno(settings, chiamate):
    add_card(settings, 1, "10,20")
    assert cardmarket.refresh(settings, now=NOW) == 1
    assert cardmarket.refresh(settings, now=NOW + timedelta(seconds=1)) == 0
    assert len(chiamate) == 1


def test_listino_di_ieri_si_ritenta_dopo_un_ora(settings, monkeypatch):
    add_card(settings, 1, "10,20")
    fatte: list[int] = []
    monkeypatch.setattr(
        cardmarket, "fetch_guide", lambda: fatte.append(1) or guide(1)
    )
    cardmarket.refresh(settings, now=NOW)
    cardmarket.refresh(settings, now=NOW + timedelta(minutes=59))
    assert len(fatte) == 1
    cardmarket.refresh(settings, now=NOW + timedelta(minutes=60))
    assert len(fatte) == 2


def test_orologio_spostato_indietro_non_blocca(settings, chiamate):
    cardmarket.refresh(settings, now=NOW + timedelta(days=30))
    cardmarket.refresh(settings, now=NOW)
    assert len(chiamate) == 2


def test_spento_non_scarica_e_non_mostra(tmp_path, chiamate):
    settings = make_settings(tmp_path, cardmarket=CardmarketSettings())
    add_card(settings, 1, "10,20")
    store(settings, guide())
    assert cardmarket.refresh(settings) == 0
    assert chiamate == []
    assert read(settings) == {}


def test_config_toml_accende_il_confronto(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[cardmarket]\nenabled = true\nmax_age_days = 5\n")
    loaded = load_settings(
        env_path=tmp_path / "manca", config_path=config, require_token=False
    )
    assert loaded.cardmarket == CardmarketSettings(enabled=True, max_age_days=5)


# -- raccolta e avvisi -------------------------------------------------------


class Canale:
    name = "finto"
    enabled = True

    def __init__(self) -> None:
        self.testi: list[str] = []

    def send(self, alert: Alert) -> bool:
        self.testi.append(format_body(alert))
        return True


def provider(currency: str = "EUR") -> FakeProvider:
    """Una carta con un'offerta evidente. Il codice Cardmarket finto e' 999."""
    prezzi = [1652, 2500, 2520, 2530, 2540, 2550]
    return FakeProvider(
        {
            3200: {
                1: [
                    listing(i, 1, prezzo, currency=currency)
                    for i, prezzo in enumerate(prezzi, start=1)
                ]
            }
        }
    )


def raccogli(settings: Settings, currency: str = "EUR") -> str:
    canale = Canale()
    result = collect(settings, provider(currency), [canale])
    assert result.alert_count == 1
    assert len(canale.testi) == 1
    return canale.testi[0]


@pytest.fixture
def facili(tmp_path) -> Settings:
    return make_settings(tmp_path, outlier=OutlierSettings(threshold=0.2))


def test_avviso_con_confronto_e_prezzo_salvato(facili, monkeypatch):
    listino = PriceGuide(day=day(), prices={999: GuidePrice(1891, 1960, 1500)})
    monkeypatch.setattr(cardmarket, "fetch_guide", lambda: listino)
    add_card(facili, 1, "999")

    testo = raccogli(facili)

    assert (
        "Cardmarket 18.91 EUR (media 7 giorni): sconto reale 13%, "
        "edizione da verificare"
    ) in testo.splitlines()
    with db.session(facili.database_path) as conn:
        row = conn.execute("SELECT cardmarket_cents FROM alerts").fetchone()
    assert row["cardmarket_cents"] == 1891


@pytest.mark.parametrize(
    "errore", [httpx.ConnectError("giu'"), CardmarketError("formato"), KeyError("x")]
)
def test_cardmarket_guasto_non_ferma_nulla(facili, monkeypatch, errore):
    def rotta():
        raise errore

    monkeypatch.setattr(cardmarket, "fetch_guide", rotta)
    assert "Cardmarket" not in raccogli(facili)


def test_valuta_diversa_nessun_confronto(facili, monkeypatch):
    listino = PriceGuide(day=day(), prices={999: GuidePrice(1891, 1960, 1500)})
    monkeypatch.setattr(cardmarket, "fetch_guide", lambda: listino)
    add_card(facili, 1, "999")
    assert "Cardmarket" not in raccogli(facili, currency="USD")


@pytest.mark.parametrize("rule", [RULE_OUTLIER, RULE_TREND, RULE_TARGET])
def test_riga_in_tutti_i_tipi_di_avviso(rule):
    base = dict(
        fingerprint="x",
        blueprint_id=1,
        rule=rule,
        card_name="Nico Robin",
        currency="EUR",
        price_cents=1652,
        reference_price_cents=2530,
    )
    senza = format_body(Alert(**base)).splitlines()
    con = format_body(
        Alert(**base, cardmarket=Comparison(1891, day(), "media 7 giorni", False))
    ).splitlines()
    riga = "Cardmarket 18.91 EUR (media 7 giorni): sconto reale 13%"
    assert riga in con
    assert [line for line in con if line != riga] == senza


# -- sincronizzazione --------------------------------------------------------


def test_travaso_dal_cloud(tmp_path):
    locale = make_settings(tmp_path, database_path=tmp_path / "locale.db")
    cloud = make_settings(tmp_path, database_path=tmp_path / "cloud.db")
    add_card(cloud, 1, "10,20")
    store(cloud, guide())
    for _ in range(2):
        merge_cloud_into_local(locale.database_path, cloud.database_path)
    assert read(locale)[1].price_cents == 1891


def test_travaso_da_un_cloud_senza_tabella(tmp_path):
    locale = make_settings(tmp_path, database_path=tmp_path / "locale.db")
    cloud = make_settings(tmp_path, database_path=tmp_path / "cloud.db")
    add_card(cloud, 1, "10,20")
    conn = sqlite3.connect(cloud.database_path)
    conn.execute("DROP TABLE cardmarket_prices")
    conn.commit()
    conn.close()
    assert merge_cloud_into_local(locale.database_path, cloud.database_path).cards == 1


# -- pagine ------------------------------------------------------------------

PAGINE = ["/", "/watchlist", "/card/1"]


def pagina(settings: Settings, path: str) -> str:
    with TestClient(create_app(settings)) as client:
        response = client.get(path)
    assert response.status_code == 200
    return response.text


def seed_page(settings: Settings) -> None:
    add_card(settings, 1, "10")
    with db.session(settings.database_path) as conn:
        conn.execute(
            "INSERT INTO snapshots (blueprint_id, taken_at, currency, "
            "min_price_cents, reference_price_cents, eligible_count) "
            "VALUES (1, ?, 'EUR', 1652, 2530, 8)",
            (db.utcnow(),),
        )
        conn.execute(
            "INSERT INTO watchlist (blueprint_id, added_at) VALUES (1, ?)",
            (db.utcnow(),),
        )


@pytest.mark.parametrize("path", PAGINE)
def test_pagina_con_confronto(settings, path):
    seed_page(settings)
    store(settings, guide())
    html = pagina(settings, path)
    assert "18.91" in html
    assert "sconto reale 13%" in html
    assert "edizione da verificare" in html


@pytest.mark.parametrize("path", PAGINE)
def test_pagina_senza_dato(settings, path):
    seed_page(settings)
    html = pagina(settings, path)
    assert "Cardmarket" in html
    assert "sconto reale" not in html


@pytest.mark.parametrize("path", PAGINE)
def test_pagina_a_funzione_spenta(tmp_path, path):
    settings = make_settings(tmp_path, cardmarket=CardmarketSettings())
    seed_page(settings)
    store(settings, guide())
    assert "Cardmarket" not in pagina(settings, path)
