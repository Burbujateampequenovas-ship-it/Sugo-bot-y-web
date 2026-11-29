"""
Consultas de las líderes (se cargan en la web y se responden desde el panel; todo está en la base).
Cada consulta pertenece a una "pestaña" = su mes ("2026-11"), como cuando estaban en una planilla.
"""
from datetime import datetime

import planilla_web as pw

DESCARTADA = "DESCARTADA"
PREFIJO_WEB = "web:"   # "Usuario Telegram" de las consultas cargadas por las chicas en la web


def pestanas() -> tuple[str, str]:
    """(pestaña de este mes, pestaña del mes anterior), ej. ("2026-11", "2026-10")."""
    ahora = datetime.now(pw.ZONA)
    anio, mes = (ahora.year, ahora.month - 1) if ahora.month > 1 else (ahora.year - 1, 12)
    return f"{ahora:%Y-%m}", f"{anio}-{mes:02d}"


def es_de_la_web(usuario_telegram: str) -> bool:
    return usuario_telegram.strip().startswith(PREFIJO_WEB)
