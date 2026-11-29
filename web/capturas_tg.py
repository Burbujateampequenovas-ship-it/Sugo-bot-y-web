"""
Capturas de las chicas para verlas en el panel.

No se guarda ninguna imagen: Telegram ya las tiene. El bot anota solo el "file_id" de cada captura
(un texto corto, tabla "capturas") y cuando alguien del equipo la abre, la web se la pide a Telegram
y la pasa al navegador sin guardarla. El token del bot nunca llega al navegador.

Las capturas recibidas antes de que el bot empezara a anotar el file_id no se pueden ver.
"""
import json
import os
import urllib.parse
import urllib.request

MAXIMO = 10 * 1024 * 1024
SEGUNDOS = 15


class NoDisponible(Exception):
    """No se pudo traer la captura de Telegram."""


def hay_token() -> bool:
    return bool(os.getenv("TELEGRAM_TOKEN", "").strip())


def _tipo_de_imagen(datos: bytes) -> str | None:
    """Por el contenido real del archivo, no por lo que diga su nombre."""
    if datos[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    return None


def _leer(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=SEGUNDOS) as respuesta:
        datos = respuesta.read(MAXIMO + 1)
    if len(datos) > MAXIMO:
        raise NoDisponible("La imagen es demasiado grande.")
    return datos


def descargar(file_id: str) -> tuple[bytes, str]:
    """Devuelve (bytes de la imagen, tipo). Los errores nunca incluyen la dirección (lleva el token)."""
    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    if not token:
        raise NoDisponible("Falta el token del bot en la web.")
    try:
        consulta = urllib.parse.urlencode({"file_id": file_id})
        info = json.loads(_leer(f"https://api.telegram.org/bot{token}/getFile?{consulta}"))
        ruta = info["result"]["file_path"]
        datos = _leer(f"https://api.telegram.org/file/bot{token}/{urllib.parse.quote(ruta)}")
    except NoDisponible:
        raise
    except Exception as error:
        raise NoDisponible(f"Telegram no la devolvió ({type(error).__name__}).") from None
    tipo = _tipo_de_imagen(datos)
    if tipo is None:
        raise NoDisponible("El archivo no es una imagen.")
    return datos, tipo
