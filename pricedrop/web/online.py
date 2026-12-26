"""Il filtro davanti alla dashboard online: password e sola lettura.

Sta qui e non sulle singole rotte perche' deve valere anche per quelle che si
aggiungeranno: una rotta nuova dimenticata non puo' restare aperta.
"""

from __future__ import annotations

import base64
import binascii
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response
from fastapi.templating import Jinja2Templates

from ..config import ConfigError, Settings
from ..online import OnlineData

USERNAME = "pricedrop"
MIN_PASSWORD_LENGTH = 16


def check_settings(settings: Settings) -> None:
    """Meglio non partire che ritrovarsi il sito aperto a tutti."""
    if len(settings.online_password or "") < MIN_PASSWORD_LENGTH:
        raise ConfigError(
            "PRICEDROP_PASSWORD manca o e' troppo corta: servono almeno "
            f"{MIN_PASSWORD_LENGTH} caratteri."
        )
    if not settings.online_repository:
        raise ConfigError("PRICEDROP_REPOSITORY non impostato: proprietario/nome.")


def _authorized(header: str | None, password: str) -> bool:
    scheme, _, encoded = (header or "").partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    # Byte e non testo: compare_digest rifiuta le stringhe non ASCII.
    return secrets.compare_digest(decoded, f"{USERNAME}:{password}".encode())


def install(
    app: FastAPI, settings: Settings, data: OnlineData, templates: Jinja2Templates
) -> None:
    password = settings.online_password or ""

    def answer(request: Request) -> Response | None:
        """La risposta del filtro, o None se la pagina puo' procedere."""
        path = request.url.path
        reading = request.method in ("GET", "HEAD")
        if path == "/health" and reading:
            # Senza password: la chiama l'hosting per sapere se il sito e' vivo.
            return PlainTextResponse("ok")
        if not _authorized(request.headers.get("authorization"), password):
            return PlainTextResponse(
                "Servono utente e password.",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="PriceDrop", charset="UTF-8"'
                },
            )
        if not reading:
            return PlainTextResponse(
                "La dashboard online e' in sola lettura.",
                status_code=405,
                headers={"Allow": "GET, HEAD"},
            )
        if path.split("/")[1] == "collection":
            return PlainTextResponse(
                "La collezione si vede solo dal PC.", status_code=404
            )
        data.refresh_in_background()
        if data.path is None:
            return templates.TemplateResponse(
                request=request,
                name="attesa.html",
                context={"online": data},
                status_code=503,
                headers={"Retry-After": "5"},
            )
        return None

    @app.middleware("http")
    async def filtro_online(request: Request, call_next):
        response = answer(request) or await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
