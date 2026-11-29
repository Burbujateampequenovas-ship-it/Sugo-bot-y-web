"""
Capacitaciones: lee la próxima en Google Calendar y arma el mensaje.

Agendás cada capacitación en un calendario compartido con la cuenta del bot
(solo con la hora de Argentina). El bot toma la próxima que todavía no empezó,
más las otras de ese mismo día, y completa la plantilla capacitacion.md con la
fecha y las horas de cada país.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

import config

log = logging.getLogger(__name__)

ALCANCE = ["https://www.googleapis.com/auth/calendar.readonly"]  # solo lectura

# Marcadores de la plantilla -> zona horaria de cada país
HORARIOS = {
    "{hora_argentina}": "America/Argentina/Buenos_Aires",
    "{hora_venezuela}": "America/Caracas",
    "{hora_colombia}": "America/Bogota",
}

VENTANA_AVISO_AFOMYS = 15  # minutos en los que puede salir cada aviso al grupo

_sesion: AuthorizedSession | None = None


class ErrorCalendario(Exception):
    """No se pudo leer el calendario. El mensaje ya viene explicado en castellano."""

    def __init__(self, mensaje: str, reintentable: bool = False) -> None:
        super().__init__(mensaje)
        self.reintentable = reintentable  # True = corte de conexión o falla pasajera de Google


def _sesion_google() -> AuthorizedSession:
    global _sesion
    if _sesion is None:
        if config.GOOGLE_CREDENTIALS_JSON:
            credenciales = service_account.Credentials.from_service_account_info(
                json.loads(config.GOOGLE_CREDENTIALS_JSON), scopes=ALCANCE)
        else:
            credenciales = service_account.Credentials.from_service_account_file(
                str(config.GOOGLE_CREDENTIALS_FILE), scopes=ALCANCE)
        _sesion = AuthorizedSession(credenciales)
    return _sesion


def _leer_eventos(id_calendario: str, ahora: datetime) -> list[dict]:
    url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(id_calendario)}/events"
    try:
        respuesta = _sesion_google().get(url, timeout=30, params={
            "timeMin": ahora.isoformat(),
            "singleEvents": "true",   # los eventos que se repiten vienen uno por uno
            "orderBy": "startTime",
            "maxResults": 10,
        })
    except Exception as error:
        raise ErrorCalendario(f"no hay conexión con Google Calendar ({type(error).__name__})",
                              reintentable=True) from error
    if respuesta.status_code == 404:
        raise ErrorCalendario("no encuentro el calendario: revisá GOOGLE_CALENDAR_ID y que esté "
                              "compartido con la cuenta del bot")
    if respuesta.status_code == 403:
        raise ErrorCalendario("sin permiso: ¿activaste la API de Google Calendar en Google Cloud?")
    if not respuesta.ok:
        raise ErrorCalendario(f"Google Calendar respondió con error {respuesta.status_code}",
                              reintentable=respuesta.status_code in (429, 500, 502, 503, 504))

    return respuesta.json().get("items", [])


def _proximas_capacitaciones() -> list[datetime]:
    ahora = datetime.now(ZoneInfo(config.ZONA_HORARIA))
    return _del_mismo_dia(_leer_eventos(config.GOOGLE_CALENDAR_ID, ahora), ahora)


def _del_mismo_dia(eventos: list[dict], ahora: datetime) -> list[datetime]:
    """Los horarios que todavía no empezaron del día de la próxima capacitación, en orden."""
    horarios = set()
    for evento in eventos:
        inicio = evento.get("start", {}).get("dateTime")
        if not inicio:
            continue  # los eventos "todo el día" no cuentan (no tienen hora)
        cuando = datetime.fromisoformat(inicio).astimezone(ZoneInfo(config.ZONA_HORARIA))
        if cuando > ahora:  # la que ya empezó no sirve
            horarios.add(cuando)
    if not horarios:
        return []
    primer_dia = min(horarios).date()
    return sorted(h for h in horarios if h.date() == primer_dia)


async def _con_reintentos(funcion):
    for espera in (2, 5, 10, None):  # si Google corta la conexión, se reintenta
        try:
            return await asyncio.to_thread(funcion)
        except ErrorCalendario as error:
            if espera is None or not error.reintentable:
                raise
            log.warning("Google Calendar cortó la conexión: reintento en %d s", espera)
            await asyncio.sleep(espera)


async def proximas_capacitaciones() -> list[datetime]:
    """Horarios (de Argentina) del día de la próxima capacitación. Vacío si no hay ninguna agendada."""
    return await _con_reintentos(_proximas_capacitaciones)


async def proxima_capacitacion() -> datetime | None:
    """Fecha y hora (de Argentina) de la próxima capacitación, o None si no hay ninguna agendada."""
    horarios = await proximas_capacitaciones()
    return horarios[0] if horarios else None


def _afomys_del_dia(eventos: list[dict], ahora: datetime) -> list[tuple[datetime, str]]:
    """(horario, título) de los eventos de hoy que todavía no empezaron."""
    de_hoy = []
    for evento in eventos:
        inicio = evento.get("start", {}).get("dateTime")
        if not inicio:
            continue
        cuando = datetime.fromisoformat(inicio).astimezone(ZoneInfo(config.ZONA_HORARIA))
        if cuando > ahora and cuando.date() == ahora.date():
            de_hoy.append((cuando, evento.get("summary", "").strip()))
    return de_hoy


async def afomys_de_hoy() -> list[tuple[datetime, str]]:
    """Las capacitaciones de AFOMYS de hoy (calendario aparte: nunca se mandan a las chicas nuevas)."""
    def leer() -> list[tuple[datetime, str]]:
        ahora = datetime.now(ZoneInfo(config.ZONA_HORARIA))
        return _afomys_del_dia(_leer_eventos(config.GOOGLE_CALENDAR_ID_AFOMYS, ahora), ahora)
    return await _con_reintentos(leer)


def momento_aviso_afomys(ahora: datetime, cuando: datetime) -> str | None:
    """
    "manana" o "antes" si toca publicar ahora, o None.
    Las ventanas son cortas para que, si el bot se reinicia, no repita un aviso ya publicado.
    """
    if config.HORA_AVISO_AFOMYS >= 0:
        desde = cuando.replace(hour=config.HORA_AVISO_AFOMYS, minute=0, second=0, microsecond=0)
        if desde <= ahora < desde + timedelta(minutes=VENTANA_AVISO_AFOMYS) and desde < cuando:
            return "manana"
    if config.MINUTOS_AVISO_AFOMYS > 0:
        faltan = (cuando - ahora).total_seconds() / 60
        if config.MINUTOS_AVISO_AFOMYS - VENTANA_AVISO_AFOMYS < faltan <= config.MINUTOS_AVISO_AFOMYS:
            return "antes"
    return None


def armar_aviso_afomys(cuando: datetime, titulo: str) -> str:
    """Completa afomys.md. El "Mensajería:" del título es solo para el calendario: no se muestra."""
    prefijo, separador, resto = titulo.partition(":")
    es_mensajeria = bool(separador) and prefijo.strip().lower() in ("mensajería", "mensajeria")
    texto = config.leer_archivo(config.ARCHIVO_AFOMYS)
    texto = texto.replace("{tema}", resto.strip() if es_mensajeria else titulo)
    texto = texto.replace("{fecha}", cuando.strftime("%d/%m"))
    return texto.replace("{horarios}", _bloque_horarios([cuando]))


def _hora(cuando: datetime) -> str:
    """Formato del mensaje: 22 PM, 21:30 PM, 10 AM."""
    minutos = f":{cuando.minute:02d}" if cuando.minute else ""
    return f"{cuando.hour}{minutos} {'PM' if cuando.hour >= 12 else 'AM'}"


def _bloque_horarios(horarios: list[datetime]) -> str:
    """Las horas de cada país para cada horario. Si hay más de uno, los separa como OPCIÓN 1, OPCIÓN 2..."""
    bloques = []
    for numero, cuando in enumerate(horarios, start=1):
        lineas = [f"{_hora(cuando.astimezone(ZoneInfo(zona)))} {marcador[6:-1].upper()}"
                  for marcador, zona in HORARIOS.items()]
        if len(horarios) > 1:
            lineas.insert(0, f"OPCIÓN {numero}")
        bloques.append("\n".join(lineas))
    return "\n\n".join(bloques)


def armar_mensaje(horarios: list[datetime], archivo=None) -> str:
    """Completa la plantilla (capacitacion.md o recordatorio.md) con la fecha y las horas de cada país."""
    cuando = horarios[0]
    texto = config.leer_archivo(archivo or config.ARCHIVO_CAPACITACION)
    texto = texto.replace("{fecha}", cuando.strftime("%d/%m"))
    texto = texto.replace("{minutos}", str(config.MINUTOS_RECORDATORIO))
    texto = texto.replace("{clave}", config.CLAVE_SALA)
    texto = texto.replace("{horarios}", _bloque_horarios(horarios))
    for marcador, zona in HORARIOS.items():
        texto = texto.replace(marcador, _hora(cuando.astimezone(ZoneInfo(zona))))
    return texto
