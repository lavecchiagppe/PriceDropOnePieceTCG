"""Test della dashboard online: dati scaricati, password, sola lettura."""

from __future__ import annotations

import base64
import gzip
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from pricedrop import db, followed
from pricedrop.config import ConfigError, load_settings
from pricedrop.online import OnlineData
from pricedrop.sync import CloudSync
from pricedrop.web.app import create_app
from tests.test_web import make_settings, seed

PASSWORD = "una-password-di-prova"
PAGES = ["/", "/watchlist", "/market", "/search?q=Newgate", "/card/406121"]


def now(minutes_ago: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


class FakeGitHub:
    """La release e il file delle carte, senza rete."""

    def __init__(self, folder) -> None:
        self.folder = folder
        self.settings = make_settings(folder)
        seed(self.settings)
        self.add_reading(125000.0)
        self.watchlist: str = self.payload({"blueprint_id": 406121, "soglia_cents": 90000})
        self.archive: bytes | None = None
        self.offline = False
        self.requests: list[httpx.Request] = []

    @staticmethod
    def payload(*cards: dict) -> str:
        return json.dumps({"carte": list(cards)})

    def add_reading(self, price: float, minutes_ago: int = 0) -> None:
        with db.session(self.settings.database_path) as conn:
            conn.execute(
                "INSERT INTO snapshots (blueprint_id, taken_at, currency, "
                "min_price_cents, reference_price_cents, eligible_count) "
                "VALUES (406121, ?, 'EUR', ?, 125064.0, 7)",
                (now(minutes_ago), price),
            )

    def body(self) -> bytes:
        if self.archive is not None:
            return self.archive
        return gzip.compress(self.settings.database_path.read_bytes(), 1)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("rete assente")
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(200, text=self.watchlist)
        body = self.body()
        etag = f'"{hash(body)}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, content=body, headers={"etag": etag})


@pytest.fixture
def github(tmp_path) -> FakeGitHub:
    folder = tmp_path / "github"
    folder.mkdir()
    return FakeGitHub(folder)


@pytest.fixture
def settings(tmp_path):
    return make_settings(
        tmp_path / "sito",
        online=True,
        online_password=PASSWORD,
        online_repository="qualcuno/progetto",
        schedule_enabled=True,
    )


@pytest.fixture
def data(settings, github) -> OnlineData:
    return OnlineData(settings, transport=httpx.MockTransport(github))


@pytest.fixture
def client(settings, data):
    assert data.refresh()
    with TestClient(create_app(settings, online_data=data)) as test_client:
        test_client.auth = ("pricedrop", PASSWORD)
        yield test_client


def followed_in(path) -> dict[int, int | None]:
    with sqlite3.connect(path) as conn:
        return dict(conn.execute("SELECT blueprint_id, target_price_cents FROM watchlist"))


# -- dati --------------------------------------------------------------------


def test_refresh_downloads_prices_and_watchlist(data):
    assert data.path is None and data.stale
    assert data.refresh()
    assert followed_in(data.path) == {406121: 90000}
    assert not data.stale
    assert data.state.error is None
    assert not list(data.path.parent.glob("*.gz"))


def test_unchanged_copy_is_not_replaced_but_the_watchlist_is(data, github):
    data.refresh()
    first = data.path
    github.watchlist = github.payload({"blueprint_id": 393047})
    assert data.refresh()
    assert data.path == first
    assert followed_in(first) == {393047: None}


def test_only_the_last_two_copies_stay_on_disk(data, github):
    paths = []
    for price in (100.0, 200.0, 300.0):
        github.add_reading(price)
        assert data.refresh()
        paths.append(data.path)
    assert sorted(data.path.parent.glob("copia-*.db")) == sorted(paths[1:])


def test_a_page_being_read_survives_the_replacement(data, github):
    data.refresh()
    conn = db.connect(data.path)
    github.add_reading(100.0)
    data.refresh()
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 5
    conn.close()


@pytest.mark.parametrize("guasto", ["tronco", "non-gzip", "non-sqlite", "vuoto", "rete"])
def test_a_bad_download_keeps_the_previous_copy(data, github, tmp_path, guasto):
    data.refresh()
    before = data.path
    good = github.body()
    if guasto == "tronco":
        github.archive = good[: len(good) // 2]
    elif guasto == "non-gzip":
        github.archive = b"<html>errore</html>"
    elif guasto == "non-sqlite":
        github.archive = gzip.compress(b"non sono un database" * 100)
    elif guasto == "vuoto":
        db.connect(tmp_path / "vuoto.db").close()
        github.archive = gzip.compress((tmp_path / "vuoto.db").read_bytes())
    else:
        github.offline = True

    assert data.refresh() is False
    assert data.path == before
    assert data.state.error
    assert list(before.parent.glob("copia-*.db")) == [before]
    assert followed_in(before) == {406121: 90000}

    github.archive, github.offline = None, False
    assert data.refresh()
    assert data.state.error is None


@pytest.mark.parametrize("testo", ["{rotto", "[]", '{"carte": null}'])
def test_a_broken_watchlist_keeps_the_last_good_one(data, github, testo):
    data.refresh()
    github.watchlist = testo
    github.add_reading(100.0)
    assert data.refresh()
    assert followed_in(data.path) == {406121: 90000}
    assert data.state.watchlist_error


def test_owned_only_and_unknown_cards_stay_out(data, github):
    github.watchlist = github.payload(
        {"blueprint_id": 406121, "posseduta": True},
        {"blueprint_id": 393047, "posseduta": True, "solo_posseduta": True},
        {"blueprint_id": 999999},
    )
    assert data.refresh()
    assert followed_in(data.path) == {406121: None}


def test_refresh_waits_between_attempts(data, monkeypatch):
    partiti = []
    monkeypatch.setattr(
        "pricedrop.online.threading.Thread",
        lambda **k: type("T", (), {"start": lambda self: partiti.append(k["target"]())})(),
    )
    assert data.refresh_in_background()
    assert not data.refresh_in_background()
    assert partiti == [True]


def test_payload_marks_cards_owned_but_not_followed(tmp_path):
    local = make_settings(tmp_path)
    seed(local)
    with db.session(local.database_path) as conn:
        db.add_holding(conn, 393047, quantity=1)
        db.add_holding(conn, 406121, quantity=1)
        conn.execute(
            "INSERT INTO watchlist (blueprint_id, added_at) VALUES (406121, ?)", (now(),)
        )
        text = followed.serialize(followed.build_payload(conn))
    assert followed.parse_watchlist(text) == {406121: None}
    # La raccolta continua a seguirle entrambe.
    assert set(followed.parse_followed(text)) == {393047, 406121}


# -- accesso -----------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [{"online_password": None}, {"online_password": "corta"}, {"online_repository": None}],
)
def test_app_refuses_to_start_when_misconfigured(settings, change):
    from dataclasses import replace

    with pytest.raises(ConfigError):
        create_app(replace(settings, **change))


def test_settings_come_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("PRICEDROP_ONLINE", "1")
    monkeypatch.setenv("PRICEDROP_PASSWORD", PASSWORD)
    monkeypatch.setenv("PRICEDROP_REPOSITORY", "qualcuno/progetto")
    loaded = load_settings(env_path=tmp_path / "nessuno", require_token=False)
    assert (loaded.online, loaded.online_password) == (True, PASSWORD)
    assert loaded.online_repository == "qualcuno/progetto"


def routes(client, method: str) -> list[str]:
    return [
        route.path.replace("{blueprint_id}", "406121").replace("{holding_id}", "1")
        for route in client.app.routes
        if isinstance(route, APIRoute) and method in route.methods
    ]


def test_every_page_asks_for_the_password(client):
    client.auth = None
    paths = routes(client, "GET") + ["/docs", "/openapi.json", "/inventata"]
    assert len(paths) >= 9
    for path in paths:
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.headers["www-authenticate"].startswith("Basic")
    assert client.get("/health").text == "ok"


@pytest.mark.parametrize(
    "header",
    [
        "Basic",
        "Basic ???",
        "Bearer " + PASSWORD,
        "Basic " + base64.b64encode(b"pricedrop:sbagliata").decode(),
        "Basic " + base64.b64encode(f"altro:{PASSWORD}".encode()).decode(),
        "Basic " + base64.b64encode(b"\xff\xfe").decode(),
    ],
)
def test_wrong_credentials_are_rejected(client, header):
    client.auth = None
    assert client.get("/", headers={"Authorization": header}).status_code == 401


def test_every_change_is_rejected_and_nothing_is_written(client, data):
    before = followed_in(data.path)
    paths = routes(client, "POST")
    assert len(paths) >= 8
    for path in paths + ["/health"]:
        assert client.post(path, data={"blueprint_id": 393047}).status_code == 405, path
    assert client.delete("/watchlist").status_code == 405
    assert followed_in(data.path) == before


def test_collection_is_not_online(client):
    assert client.get("/collection").status_code == 404
    assert client.get("/collection/").status_code == 404


def test_nothing_runs_on_its_own(client, settings, monkeypatch):
    monkeypatch.delenv("PRICEDROP_DISABLE_SYNC")
    assert CloudSync(settings).enabled is False
    monkeypatch.setattr(
        "subprocess.run", lambda *a, **k: pytest.fail("la dashboard online non usa gh")
    )
    for page in PAGES:
        assert client.get(page).status_code == 200


def test_search_never_calls_cardtrader(settings, data, github):
    with db.session(github.settings.database_path) as conn:
        conn.execute(
            "INSERT INTO expansions (id, game_id, code, name, monitored, updated_at) "
            "VALUES (5000, 15, 'op99', 'Mai vista', 0, ?)",
            (now(),),
        )
    data.refresh()
    app = create_app(
        settings,
        online_data=data,
        provider_factory=lambda: pytest.fail("chiamata a CardTrader"),
    )
    with TestClient(app) as client:
        client.auth = ("pricedrop", PASSWORD)
        assert "non sono disponibili online" in client.get("/search?expansion=5000").text


# -- pagine ------------------------------------------------------------------


@pytest.mark.parametrize("page", PAGES)
def test_pages_have_nothing_to_press(client, page):
    response = client.get(page)
    assert response.status_code == 200
    assert 'method="post"' not in response.text
    assert 'href="/collection"' not in response.text
    assert "Prezzi rilevati il" in response.text
    assert "Prezzi non aggiornati" not in response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert "noindex" in response.headers["x-robots-tag"]


def test_watchlist_shows_the_threshold(client):
    text = client.get("/watchlist").text
    assert "Edward.Newgate" in text
    assert "900.00" in text


def test_old_prices_are_flagged(client, data):
    data.state.last_reading_at = now(minutes_ago=90)
    assert "Prezzi non aggiornati" in client.get("/").text


def test_waiting_page_until_the_first_copy(settings, data, github):
    github.offline = True
    data.refresh()
    with TestClient(create_app(settings, online_data=data)) as client:
        client.auth = ("pricedrop", PASSWORD)
        response = client.get("/")
        assert response.status_code == 503
        assert "Sto caricando i prezzi" in response.text
        assert "GitHub non risponde" in response.text
        github.offline = False
        data.refresh()
        assert client.get("/").status_code == 200


def test_local_dashboard_is_unchanged(tmp_path):
    local = make_settings(tmp_path)
    seed(local)
    with TestClient(create_app(local)) as client:
        text = client.get("/").text
        assert "Raccogli ora" in text and 'href="/collection"' in text
        assert "Sola lettura" not in text
        assert client.get("/health").status_code == 404
        assert client.post("/watchlist/406121", follow_redirects=False).status_code == 303
        assert "Salva" in client.get("/watchlist").text
