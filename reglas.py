"""
Reglas de las altas (sin Google ni base de datos): columnas, estados posibles, cómo se decide el
estado de una fila y los resultados que devuelve guardar una captura.

Los nombres de columna vienen de cuando todo estaba en planillas de Google; hoy son las claves
de cada fila en la base (ver web/db.py, COLUMNAS_ALTAS).
"""
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import config
COLUMNAS = [
    "Fecha y hora",
    "Nombre Telegram",
    "Usuario Telegram",
    "ID Telegram",
    "ID Sugo",
    "Nombre Sugo",
    "Fecha registro Sugo",
    "Agencia",
    "ID agencia",
    "ID jefe",
    "Estado solicitud",
    "Fecha solicitud",
    "Estado",
    "Obs. perfil",
    "Obs. agencia",
]
COLUMNA_ALTA_DADA = "Alta dada"              # casilla que tildás VOS (el bot nunca la toca)
COLUMNA_MENSAJE_ENVIADO = "Mensaje enviado"  # el bot anota cuándo mandó la capacitación
COLUMNA_CAPACITACION = "Capacitación asignada"  # a qué capacitación se la invitó (dd/mm/aaaa hh:mm)
COLUMNA_RECORDATORIO = "Recordatorio"           # el bot anota cuándo le mandó el recordatorio
ENCABEZADOS = COLUMNAS + [COLUMNA_ALTA_DADA, COLUMNA_MENSAJE_ENVIADO, COLUMNA_CAPACITACION, COLUMNA_RECORDATORIO]
I_CAPACITACION = ENCABEZADOS.index(COLUMNA_CAPACITACION)
I_RECORDATORIO = ENCABEZADOS.index(COLUMNA_RECORDATORIO)
FORMATO_CAPACITACION = "%d/%m/%Y %H:%M"
SEPARADOR_CAPACITACIONES = ", "  # si se la invitó a varios horarios del mismo día
I_ALTA_DADA = ENCABEZADOS.index(COLUMNA_ALTA_DADA)
I_MENSAJE_ENVIADO = ENCABEZADOS.index(COLUMNA_MENSAJE_ENVIADO)
ENCABEZADOS_SALUDOS = ["Fecha y hora", "Nombre Telegram", "Usuario Telegram", "ID Telegram", "Primer mensaje",
                       "Seguimiento"]  # el bot anota si le mandó el mensaje de seguimiento
I_SEGUIMIENTO = ENCABEZADOS_SALUDOS.index("Seguimiento")
NOTA_ATENDIDO = "No hizo falta: le escribiste vos"
I_ID_TELEGRAM = COLUMNAS.index("ID Telegram")

# Estados posibles de una fila
OK = "OK"
INCOMPLETO = "INCOMPLETO"
REVISAR = "REVISAR"
AGENCIA_INCORRECTA = "AGENCIA INCORRECTA"
RECHAZADA = "RECHAZADA"
SIN_VERIFICAR = "SIN VERIFICAR"  # miembro temporal: todavía tiene que verificar su rostro
YA_MIEMBRO = "YA ES MIEMBRO"     # en Mi Agencia no hay solicitud: ya estaba en la agencia (no es alta nueva)

# Lo que se anota en "Estado solicitud" cuando Mi Agencia no muestra solicitud (ver ia.py)
SOLICITUD_YA_MIEMBRO = "Ya es miembro de la agencia"
SOLICITUD_VERIFICO = "Verificó el rostro: ya es host de la agencia"


def solicitud_rechazada(estado_solicitud: str) -> bool:
    """True si Sugo rechazó la solicitud (ej. "Revisión fallida")."""
    texto = estado_solicitud.lower()
    return "fallida" in texto or "rechaz" in texto

def falta_verificar_rostro(estado_solicitud: str) -> bool:
    """True si la pantalla dice que es miembro temporal y tiene que verificar su rostro."""
    texto = estado_solicitud.lower()
    return "temporal" in texto or "verifica tu rostro" in texto

def ya_es_miembro(estado_solicitud: str) -> bool:
    """True si la captura de Mi Agencia no tenía solicitud: ya estaba en la agencia."""
    return estado_solicitud.strip().lower() == SOLICITUD_YA_MIEMBRO.lower()

def calcular_estado(fila: dict) -> str:
    """Decide el estado de una fila mirando lo que ya tiene cargado."""
    tiene_perfil = bool(fila["ID Sugo"] or fila["Obs. perfil"])
    tiene_agencia = bool(fila["ID agencia"] or fila["Obs. agencia"])
    if fila["ID agencia"] and fila["ID agencia"] != config.AGENCIA_ID:
        # Si además el jefe es otro, es otra agencia aunque la lectura haya tenido dudas.
        otro_jefe = bool(config.AGENCIA_JEFE_ID and fila["ID jefe"]
                         and fila["ID jefe"] != config.AGENCIA_JEFE_ID)
        if otro_jefe or not fila["Obs. agencia"]:
            return AGENCIA_INCORRECTA
    if solicitud_rechazada(fila["Estado solicitud"]):
        return RECHAZADA
    if falta_verificar_rostro(fila["Estado solicitud"]):
        return SIN_VERIFICAR
    if ya_es_miembro(fila["Estado solicitud"]):
        return YA_MIEMBRO
    if fila["Obs. perfil"] or fila["Obs. agencia"]:
        return REVISAR
    if tiene_perfil and tiene_agencia:
        return OK
    return INCOMPLETO

def nombres_de_archivo(ahora: datetime | None = None) -> tuple[str, str]:
    """Nombres de la planilla de este mes y la del mes anterior."""
    ahora = ahora or datetime.now(ZoneInfo(config.ZONA_HORARIA))
    anio, mes = (ahora.year, ahora.month - 1) if ahora.month > 1 else (ahora.year - 1, 12)
    return (f"{config.GOOGLE_SHEET_PREFIJO} {ahora:%Y-%m}",
            f"{config.GOOGLE_SHEET_PREFIJO} {anio}-{mes:02d}")

@dataclass
class EstadoDeFila:
    """Cómo está una fila ahora (para notar cuando la pasás a OK a mano)."""
    archivo: str
    numero: int
    id_telegram: str
    nombre: str
    estado: str
    alta_dada: bool

@dataclass
class SaludoPendiente:
    """Alguien a quien se saludó y todavía no se le mandó (ni descartó) el seguimiento."""
    archivo: str
    numero: int
    id_telegram: str
    nombre: str
    fecha: str               # cuándo se la saludó (dd/mm/aaaa hh:mm:ss)
    mando_capturas: bool     # ya figura en la pestaña de altas

@dataclass
class Resultado:
    """
    accion:
      "nueva"       -> se creó una fila
      "actualizada" -> se completó la fila que ya tenía esa persona
      "repetida"    -> esa misma persona ya tenía cargado eso (no se tocó nada)
      "duplicada"   -> ese ID de Sugo ya está cargado para OTRA persona (no se tocó nada)
      "ignorada"    -> llegó una captura dudosa y la fila ya tenía ese dato bien (no se tocó nada)
      "con_alta"    -> llegó "Mi Agencia" de alguien con "Alta dada" tildada (no se tocó nada)
    """
    accion: str
    numero: int          # número de fila
    archivo: str         # en qué planilla (ej. "Altas SUGO 2026-10")
    fila: dict           # cómo quedó la fila (columna -> valor)
    estado_anterior: str = ""

    @property
    def donde(self) -> str:
        return f"fila {self.numero} de «{self.archivo}»"
