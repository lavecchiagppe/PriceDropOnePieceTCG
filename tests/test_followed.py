"""Test del file delle carte seguite e della sua pubblicazione su GitHub."""

from __future__ import annotations

import base64
import json

import pytest

from pricedrop import db, followed
from pricedrop.config import Settings
from pricedrop.sync import SyncError


def make_settings(tmp_path) -> Settings:
    return Settings(cardtrader_token="finto", database_path=tmp_path / "f.db")


def seed_watchlist(settings: Settings) -> None:
    with db.session(settings.database_path) as conn:
        conn.execute(
            "INSERT INTO expansions (id, game_id, code, name, updated_at) "
            "VALUES (3001, 15, 'op02', 'Paramount War', '2026-11-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO cards (blueprint_id, name, expansion_id, updated_at) "
            "VALUES (700001, 'Portgas.D.Ace', 3001, '2026-11-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO watchlist (blueprint_id, added_at) "
            "VALUES (700001, '2026-11-01T00:00:00+00:00')"
        )


def test_payload_lists_the_watchlist_with_its_expansion(tmp_path):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    with db.session(settings.database_path) as conn:
        payload = followed.build_payload(conn)
    assert payload["carte"] == [
        {"blueprint_id": 700001, "expansion_id": 3001, "nome": "Portgas.D.Ace", "set": "op02"}
    ]


def test_payload_round_trips_through_the_parser(tmp_path):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    with db.session(settings.database_path) as conn:
        text = followed.serialize(followed.build_payload(conn))
    assert followed.parse_followed(text) == {700001: 3001}


def test_parser_skips_malformed_entries():
    text = json.dumps(
        {"carte": [{"blueprint_id": "x"}, "boh", {"blueprint_id": 5, "expansion_id": None}]}
    )
    assert followed.parse_followed(text) == {5: None}


def test_parser_survives_invalid_json():
    assert followed.parse_followed("{rotto") == {}


def test_followed_cards_merge_file_and_database(tmp_path):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    path = tmp_path / "seguite.json"
    path.write_text(json.dumps({"carte": [{"blueprint_id": 1, "expansion_id": 2}]}))
    with db.session(settings.database_path) as conn:
        result = followed.followed_cards(conn, path)
    assert result == {1: 2, 700001: 3001}


class FakeGh:
    """Finto gh: risponde come l'API dei contenuti di GitHub."""

    def __init__(self, remote: str | None = None):
        self.remote = remote
        self.puts: list[dict] = []

    def __call__(self, args):
        if args[:2] == ["api", "-X"]:
            body_path = args[args.index("--input") + 1]
            with open(body_path, encoding="utf-8") as handle:
                body = json.load(handle)
            self.puts.append(body)
            self.remote = base64.b64decode(body["content"]).decode("utf-8")
            return "{}"
        if self.remote is None:
            raise SyncError("gh ha risposto con un errore: gh: Not Found (HTTP 404)")
        return json.dumps(
            {
                "sha": "abc",
                "content": base64.b64encode(self.remote.encode("utf-8")).decode(),
            }
        )


@pytest.fixture
def fake_gh(monkeypatch):
    gh = FakeGh()
    monkeypatch.setattr(followed, "_run_gh", gh)
    monkeypatch.setattr(followed, "repository_slug", lambda: "utente/repo")
    return gh


def test_publish_creates_the_file_when_missing(tmp_path, fake_gh):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    publisher = followed.FollowedPublisher(settings, enabled=True)

    assert publisher.publish_now() is True
    assert "sha" not in fake_gh.puts[0]
    assert followed.parse_followed(fake_gh.remote) == {700001: 3001}
    assert publisher.state.cards == 1
    assert publisher.state.error is None


def test_publish_skips_an_identical_file(tmp_path, fake_gh):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    publisher = followed.FollowedPublisher(settings, enabled=True)

    publisher.publish_now()
    assert publisher.publish_now() is False
    assert len(fake_gh.puts) == 1


def test_publish_updates_with_the_current_sha(tmp_path, fake_gh):
    settings = make_settings(tmp_path)
    fake_gh.remote = "vecchio"
    seed_watchlist(settings)

    followed.FollowedPublisher(settings, enabled=True).publish_now()

    assert fake_gh.puts[0]["sha"] == "abc"


def test_publish_failure_is_kept_in_the_state(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)

    def broken(args):
        raise SyncError("gh non e' autenticato: esegui gh auth login.")

    monkeypatch.setattr(followed, "_run_gh", broken)
    monkeypatch.setattr(followed, "repository_slug", lambda: "utente/repo")
    publisher = followed.FollowedPublisher(settings, enabled=True)

    with pytest.raises(SyncError):
        publisher.publish_now()
    assert "gh auth login" in publisher.state.error


def test_disabled_publisher_does_nothing(tmp_path):
    publisher = followed.FollowedPublisher(make_settings(tmp_path), enabled=False)
    assert publisher.publish_in_background() is False


def test_payload_carries_the_threshold_only_when_set(tmp_path):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    with db.session(settings.database_path) as conn:
        assert "soglia_cents" not in followed.build_payload(conn)["carte"][0]
        conn.execute("UPDATE watchlist SET target_price_cents = 25000")
        text = followed.serialize(followed.build_payload(conn))
    assert followed.parse_targets(text) == {700001: 25000}


def test_targets_merge_file_and_database(tmp_path):
    settings = make_settings(tmp_path)
    seed_watchlist(settings)
    path = tmp_path / "seguite.json"
    path.write_text(
        json.dumps(
            {
                "carte": [
                    {"blueprint_id": 1, "soglia_cents": 500},
                    {"blueprint_id": 700001, "soglia_cents": 900},
                    {"blueprint_id": 2, "soglia_cents": "boh"},
                ]
            }
        )
    )
    with db.session(settings.database_path) as conn:
        # In locale la watchlist decide: la carta e' seguita senza soglia.
        assert followed.followed_targets(conn, path) == {1: 500}
        conn.execute("UPDATE watchlist SET target_price_cents = 25000")
        assert followed.followed_targets(conn, path) == {1: 500, 700001: 25000}
