"""Test dell'alleggerimento dello storico nel cloud.

Cancella dati che non si possono ricreare: conta soprattutto cio' che deve
restare uguale prima e dopo.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import pytest

from pricedrop import analysis, db, queries
from pricedrop.cli import cmd_prune
from pricedrop.sync import merge_cloud_into_local
from tests.test_collector import make_settings

TODAY = datetime.now(timezone.utc).date()
KEEP = 14


def at(ago: int, hour: int) -> str:
    moment = datetime.combine(TODAY - timedelta(days=ago), time(hour), timezone.utc)
    return moment.isoformat(timespec="seconds")


def day(ago: int) -> str:
    return at(ago, 0)[:10]


def fill(path, *, days=range(20, 0, -1), cards=(1, 2)) -> None:
    """Quattro rilevazioni al giorno per carta. La 3 si ferma 18 giorni fa."""
    with db.session(path) as conn:
        conn.execute(
            "INSERT INTO expansions (id, game_id, code, name, monitored, "
            "updated_at) VALUES (9, 15, 'op17', 'OP-17', 1, 'x')"
        )
        for card in (1, 2, 3):
            conn.execute(
                "INSERT INTO cards (blueprint_id, name, expansion_id, rarity, "
                "updated_at) VALUES (?, ?, 9, 'Super Rare', 'x')",
                (card, f"Carta {card}"),
            )
        for ago in days:
            for card in (*cards, *((3,) if ago >= 18 else ())):
                for hour in (1, 7, 13, 19):
                    price = 1000 * card + 10 * ago + hour
                    conn.execute(
                        "INSERT INTO snapshots (blueprint_id, taken_at, currency, "
                        "min_price_cents, reference_price_cents, eligible_count) "
                        "VALUES (?, ?, 'EUR', ?, ?, 8)",
                        (card, at(ago, hour), price, price + 300),
                    )
        for card in (1, 3):
            conn.execute(
                "INSERT INTO collection (blueprint_id, quantity) VALUES (?, 2)",
                (card,),
            )


@pytest.fixture
def settings(tmp_path):
    config = make_settings(tmp_path)
    fill(config.database_path)
    return config


def count(conn, where: str = "1=1") -> int:
    return conn.execute(f"SELECT COUNT(*) FROM snapshots WHERE {where}").fetchone()[0]


def test_toglie_solo_i_giorni_vecchi(settings):
    with db.session(settings.database_path) as conn:
        removed = db.prune_snapshots(conn, KEEP)
        assert removed == 6 * 4 * 2 + 3 * 4 - 1
        assert count(conn, f"taken_at >= '{day(KEEP)}'") == KEEP * 4 * 2
        # Dei giorni vecchi resta solo l'ultimo prezzo della carta ferma.
        assert count(conn, f"taken_at < '{day(KEEP)}'") == 1
        assert db.prune_snapshots(conn, KEEP) == 0


def test_le_pagine_vedono_gli_stessi_dati(settings):
    def leggi(conn):
        daily = [tuple(r) for r in conn.execute("SELECT * FROM daily_prices ORDER BY 1, 2")]
        return {
            "daily": daily,
            "collezione": queries.portfolio_history(conn, days=90),
            "andamenti": queries.collection_trends(conn),
            "valori": queries.holdings(conn),
            "ultimi": [tuple(r) for r in queries.most_valuable(conn)],
            "offerta": analysis.supply_series(conn, days=30),
            "soglie": db.trend_baselines(conn, window_days=7),
            "riassunto": queries.summary(conn),
        }

    with db.session(settings.database_path) as conn:
        db.refresh_daily(conn)
        prima = leggi(conn)
        db.prune_snapshots(conn, KEEP)
        assert leggi(conn) == prima


def test_il_grafico_ha_un_punto_per_ogni_giorno_vecchio(settings):
    with db.session(settings.database_path) as conn:
        db.prune_snapshots(conn, KEEP)
        rows = queries.history(conn, 1, days=90)
        ferma = queries.history(conn, 3, days=90)
    assert len(rows) == 6 + KEEP * 4
    assert [r["taken_at"] for r in rows] == sorted(r["taken_at"] for r in rows)
    assert (rows[0]["taken_at"], rows[0]["min_price_cents"]) == (at(20, 19), 1219)
    assert [r["taken_at"] for r in ferma] == [at(20, 19), at(19, 19), at(18, 19)]


def test_senza_riassunto_non_cancella_nulla(settings, monkeypatch):
    monkeypatch.setattr(db, "refresh_daily", lambda conn: 0)
    with db.session(settings.database_path) as conn:
        before = count(conn)
        with pytest.raises(db.PruneError):
            db.prune_snapshots(conn, KEEP)
        assert count(conn) == before


def test_una_riga_tardiva_non_rovina_il_riassunto(settings):
    with db.session(settings.database_path) as conn:
        db.prune_snapshots(conn, KEEP)
        conn.execute(
            "INSERT INTO snapshots (blueprint_id, taken_at, currency, "
            "min_price_cents, reference_price_cents, eligible_count) "
            "VALUES (1, ?, 'EUR', 1, 2, 3)",
            (at(20, 5),),
        )
        db.refresh_daily(conn)
        row = conn.execute(
            "SELECT points FROM daily_prices WHERE blueprint_id = 1 AND day = ?",
            (day(20),),
        ).fetchone()
    assert row["points"] == 4


def test_un_pc_rimasto_spento_riceve_i_riassunti(tmp_path):
    """Il PC ha solo il giorno -20, e a meta': il resto arriva dal cloud."""
    cloud = make_settings(tmp_path, database_path=tmp_path / "cloud.db")
    pc = make_settings(tmp_path, database_path=tmp_path / "pc.db")
    fill(cloud.database_path)
    fill(pc.database_path, days=[20])
    with db.session(pc.database_path) as conn:
        conn.execute("DELETE FROM snapshots WHERE taken_at > ?", (at(20, 7),))
        db.refresh_daily(conn)
    with db.session(cloud.database_path) as conn:
        db.prune_snapshots(conn, KEEP)
        attesi = [tuple(r) for r in conn.execute("SELECT * FROM daily_prices ORDER BY 1, 2")]

    for _ in range(2):
        merge_cloud_into_local(pc.database_path, cloud.database_path)
        with db.session(pc.database_path) as conn:
            db.refresh_daily(conn)
            assert [
                tuple(r) for r in conn.execute("SELECT * FROM daily_prices ORDER BY 1, 2")
            ] == attesi


def test_il_pc_conserva_il_suo_dettaglio(tmp_path):
    cloud = make_settings(tmp_path, database_path=tmp_path / "cloud.db")
    pc = make_settings(tmp_path, database_path=tmp_path / "pc.db")
    fill(cloud.database_path)
    fill(pc.database_path)
    with db.session(cloud.database_path) as conn:
        db.prune_snapshots(conn, KEEP)
    with db.session(pc.database_path) as conn:
        before = count(conn)
    merge_cloud_into_local(pc.database_path, cloud.database_path)
    with db.session(pc.database_path) as conn:
        assert count(conn) == before


@pytest.mark.parametrize("value", [None, "", "7", "0", "-3", "molti"])
def test_il_comando_rifiuta_valori_mancanti_o_pericolosi(settings, monkeypatch, value):
    monkeypatch.delenv("PRICEDROP_PRUNE_DAYS", raising=False)
    if value is not None:
        monkeypatch.setenv("PRICEDROP_PRUNE_DAYS", value)
    with db.session(settings.database_path) as conn:
        before = count(conn)
    assert cmd_prune(settings) == 2
    with db.session(settings.database_path) as conn:
        assert count(conn) == before


def test_il_comando_alleggerisce(settings, monkeypatch):
    monkeypatch.setenv("PRICEDROP_PRUNE_DAYS", "14")
    assert cmd_prune(settings) == 0
    assert cmd_prune(settings) == 0
    with db.session(settings.database_path) as conn:
        assert count(conn) == KEEP * 4 * 2 + 1
