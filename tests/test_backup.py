"""Test dell'avviso quando la copia durevole del database non si salva."""

from __future__ import annotations

import pytest

from pricedrop import db
from pricedrop.cli import cmd_backup_failed
from pricedrop.notifiers import EmailNotifier
from tests.test_collector import make_settings


@pytest.fixture
def settings(tmp_path):
    return make_settings(
        tmp_path,
        smtp_host="smtp.esempio.it",
        smtp_user="io@esempio.it",
        smtp_password="segreta",
        email_to="io@esempio.it",
    )


@pytest.fixture
def posta(monkeypatch) -> list:
    inviati: list = []
    monkeypatch.setattr(
        EmailNotifier, "_deliver", lambda self, message: inviati.append(message) or True
    )
    return inviati


def test_un_solo_avviso_al_giorno(settings, posta):
    assert cmd_backup_failed(settings) == 0
    assert cmd_backup_failed(settings) == 0
    assert len(posta) == 1
    assert "backup" in posta[0]["Subject"]
    assert posta[0]["To"] == "io@esempio.it"


def test_il_giorno_dopo_riparte(settings, posta, monkeypatch):
    cmd_backup_failed(settings)
    monkeypatch.setattr(db, "utcnow", lambda: "2099-01-01T00:00:00+00:00")
    cmd_backup_failed(settings)
    assert len(posta) == 2


def test_email_rifiutata_si_ritenta(settings, posta, monkeypatch):
    with monkeypatch.context() as rifiuto:
        rifiuto.setattr(EmailNotifier, "_deliver", lambda self, message: False)
        assert cmd_backup_failed(settings) == 1
    assert cmd_backup_failed(settings) == 0
    assert len(posta) == 1


def test_senza_email_configurata_non_esplode(tmp_path, posta):
    assert cmd_backup_failed(make_settings(tmp_path)) == 1
    assert posta == []
