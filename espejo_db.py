"""
Anota en la base de datos del panel qué archivo de Telegram es cada captura (perfil y Mi Agencia),
para que el panel pueda mostrarla. Si la base falla, el bot sigue igual (solo no se ve la captura).

Solo se activa si existe la variable DATABASE_URL (en Railway apunta a la base Postgres).
"""
import asyncio
import importlib.util
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)
_db = None
_desactivado = False


def _modulo():
    """Carga web/db.py (la misma definición de tablas que usa el panel)."""
    global _db, _desactivado
    if _db is None and not _desactivado:
        if not os.getenv("DATABASE_URL", "").strip():
            _desactivado = True
            return None
        try:
            ruta = Path(__file__).resolve().parent / "web" / "db.py"
            spec = importlib.util.spec_from_file_location("db_panel", ruta)
            modulo = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(modulo)
            modulo.preparar()
            _db = modulo
            log.info("Base de datos del panel: conectada")
        except Exception as error:
            _desactivado = True
            log.error("No pude conectar con la base de datos del panel (%s: %s): el panel no va a mostrar las capturas",
                      type(error).__name__, error)
    return _db


def _guardar_captura(id_telegram: str, tipo: str, file_id: str) -> None:
    db = _modulo()
    if db is None:
        return
    try:
        db.guardar_captura(id_telegram, tipo, file_id)
    except Exception as error:
        log.warning("No pude anotar la captura de %s (%s: %s)", tipo, type(error).__name__, error)


async def guardar_captura(id_telegram: str, tipo: str, file_id: str) -> None:
    """Anota qué archivo de Telegram es la captura, para verla en el panel. Nunca lanza errores."""
    try:
        await asyncio.to_thread(_guardar_captura, id_telegram, tipo, file_id)
    except Exception:
        log.exception("Error inesperado anotando una captura")
