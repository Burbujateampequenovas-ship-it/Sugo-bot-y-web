"""
Reglas de las altas que usa el panel: a qué "archivo" (mes) pertenece cada fila, cómo se lee una
fila, qué se puede corregir desde la ficha y los estados posibles.

El nombre del archivo viene de cuando las altas estaban en planillas de Google ("Altas SUGO
AAAA-MM"); hoy todo está en la base de datos y ese nombre quedó como el mes de cada fila.
"""
import os
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

ZONA = ZoneInfo("America/Argentina/Buenos_Aires")
PREFIJO = os.getenv("GOOGLE_SHEET_PREFIJO", "Altas SUGO").strip()
CAMPOS_VISITAS = ["visitas", "tiktok", "instagram", "otros", "celular", "compu", "clic_safe", "clic_adultos"]


@dataclass
class Fila:
    archivo: str
    numero: int
    datos: dict

    @property
    def fecha(self) -> datetime | None:
        try:
            return datetime.strptime(self.datos["Fecha y hora"], "%d/%m/%Y %H:%M:%S")
        except ValueError:
            return None

    @property
    def alta(self) -> bool:
        return self.datos["Alta dada"].strip().upper() == "TRUE"

    @property
    def enviado(self) -> str:
        return self.datos["Mensaje enviado"].strip()


def nombres_de_archivo() -> tuple[str, str]:
    """(archivo de este mes, archivo del mes anterior), ej. ("Altas SUGO 2026-11", "Altas SUGO 2026-10")."""
    ahora = datetime.now(ZONA)
    anio, mes = (ahora.year, ahora.month - 1) if ahora.month > 1 else (ahora.year - 1, 12)
    return f"{PREFIJO} {ahora:%Y-%m}", f"{PREFIJO} {anio}-{mes:02d}"


# Lo que se puede corregir desde el panel. Quién es (Telegram) y el alta no se tocan desde ahí.
EDITABLES = ["ID Sugo", "Nombre Sugo", "Fecha registro Sugo", "Agencia", "ID agencia", "ID jefe", "Estado solicitud",
             "Fecha solicitud", "Estado", "Obs. perfil", "Obs. agencia"]
ESTADOS = ["OK", "INCOMPLETO", "REVISAR", "AGENCIA INCORRECTA", "RECHAZADA", "SIN VERIFICAR", "YA ES MIEMBRO"]
LARGO_MAXIMO_CAMPO = 500


def _limpio(valor: str) -> str:
    return " ".join(str(valor or "").split())


def cambios_de_edicion(archivo: str, original: dict, nuevos: dict) -> dict:
    """Lo que cambió en la ficha (limpio y validado), con las claves de la planilla."""
    if archivo not in nombres_de_archivo():
        raise ValueError("Esa fila no es de este mes ni del anterior.")
    cambios = {c: _limpio(nuevos[c])[:LARGO_MAXIMO_CAMPO] for c in EDITABLES
               if c in nuevos and _limpio(nuevos[c])[:LARGO_MAXIMO_CAMPO] != _limpio(original.get(c, ""))}
    if "Estado" in cambios and cambios["Estado"] not in ESTADOS:
        raise ValueError("Ese estado no existe.")
    return cambios

