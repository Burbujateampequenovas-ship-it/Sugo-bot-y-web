"""
Configuración del bot.

Lee todas las claves y opciones del archivo .env (en tu PC) o de las
"variables de entorno" (en Railway u otro hosting). Ningún otro archivo
del proyecto tiene claves escritas adentro.
"""
import os
import re
from pathlib import Path

from dotenv import load_dotenv

# Carpeta donde está este archivo (la carpeta del proyecto).
CARPETA = Path(__file__).resolve().parent
CARPETA_IMAGENES = CARPETA / "imagenes"  # imagen del recordatorio al grupo: DD-MM-AAAA_HH-MM.jpg

# Carga el .env si existe. En Railway no hay .env: las variables ya vienen cargadas.
load_dotenv(CARPETA / ".env")


def _texto(nombre: str, por_defecto: str = "") -> str:
    return os.getenv(nombre, por_defecto).strip()


def _si_no(nombre: str, por_defecto: bool) -> bool:
    """Convierte 'true' / 'si' / '1' / 'on' en True; 'false' / 'no' / '0' / 'off' en False."""
    valor = _texto(nombre).lower()
    if not valor:
        return por_defecto
    return valor in ("1", "true", "si", "sí", "on", "yes")


def _entero(nombre: str, por_defecto: int) -> int:
    valor = _texto(nombre)
    if not valor:
        return por_defecto
    try:
        return int(valor)
    except ValueError:
        raise SystemExit(f"La variable {nombre} tiene que ser un número (ahora vale '{valor}').")


# --- Telegram ---
TELEGRAM_TOKEN = _texto("TELEGRAM_TOKEN")
OWNER_ID = _entero("MI_TELEGRAM_ID", 0)  # tu ID numérico de Telegram

# --- Anthropic (Claude) ---
ANTHROPIC_API_KEY = _texto("ANTHROPIC_API_KEY")
MODELO_IMAGENES = _texto("MODELO_IMAGENES", "claude-haiku-5-5")  # barato, para leer capturas

# --- Google Sheets ---
GOOGLE_CREDENTIALS_FILE = CARPETA / _texto("GOOGLE_CREDENTIALS_FILE", "credenciales-google.json")
GOOGLE_CREDENTIALS_JSON = _texto("GOOGLE_CREDENTIALS_JSON")  # alternativa para hosting: el JSON entero
# Un archivo por mes: "<prefijo> AAAA-MM" (ej. "Altas SUGO 2026-10").
GOOGLE_SHEET_PREFIJO = _texto("GOOGLE_SHEET_PREFIJO", "Altas SUGO")
GOOGLE_SHEET_PESTANA = _texto("GOOGLE_SHEET_PESTANA", "Altas")

# --- Comportamiento ---
ENVIAR_INSTRUCTIVO = _si_no("ENVIAR_INSTRUCTIVO", False)
# Si a los X minutos llegó solo una de las dos capturas, te avisa. 0 = no avisar.
MINUTOS_AVISO_INCOMPLETO = _entero("MINUTOS_AVISO_INCOMPLETO", 30)
# Además, le pide a la persona la captura que falta (falta_perfil.md / falta_agencia.md).
# En modo prueba se manda siempre (te llega a vos), aunque esto esté en false.
PEDIR_FALTANTE = _si_no("PEDIR_FALTANTE", False)
# Si manda otra pantalla de Sugo (no el perfil ni Mi Agencia) y le falta alguna captura,
# se la pide a los X minutos en vez de esperar MINUTOS_AVISO_INCOMPLETO. 0 = no adelantar.
MINUTOS_PEDIDO_RAPIDO = _entero("MINUTOS_PEDIDO_RAPIDO", 1)

# --- Tu agencia (para verificar la captura de "Mi Agencia") ---
AGENCIA_ID = _texto("AGENCIA_ID")
AGENCIA_JEFE_ID = _texto("AGENCIA_JEFE_ID")  # opcional: control extra
AGENCIA_NOMBRE = _texto("AGENCIA_NOMBRE")    # solo para mostrar en los avisos
# IDs que NUNCA son de una persona (ej. el perfil del jefe de agencia). Separados por coma.
# El ID del jefe se incluye siempre.
IDS_EXCLUIDOS = {i.strip() for i in _texto("IDS_EXCLUIDOS").split(",") if i.strip()} | (
    {AGENCIA_JEFE_ID} if AGENCIA_JEFE_ID else set())

# --- Capacitación (se manda al tildar "Alta dada" en la planilla) ---
ENVIAR_CAPACITACION = _si_no("ENVIAR_CAPACITACION", False)
GOOGLE_CALENDAR_ID = _texto("GOOGLE_CALENDAR_ID")    # ID del calendario "Capacitaciones"
VIDEO_CAPACITACION = _texto("VIDEO_CAPACITACION")    # file_id del video (te lo da el bot)
MINUTOS_REVISION_ALTAS = _entero("MINUTOS_REVISION_ALTAS", 2)  # cada cuánto mira las casillas
# Recordatorio antes de cada capacitación (a las personas invitadas y al grupo). 0 = desactivado.
MINUTOS_RECORDATORIO = _entero("MINUTOS_RECORDATORIO", 10)
# Capacitaciones de AFOMYS: calendario aparte, solo se avisan en el grupo. Vacío = apagado.
GOOGLE_CALENDAR_ID_AFOMYS = _texto("GOOGLE_CALENDAR_ID_AFOMYS")
HORA_AVISO_AFOMYS = _entero("HORA_AVISO_AFOMYS", 10)        # aviso del día (hora argentina). -1 = no mandarlo
MINUTOS_AVISO_AFOMYS = _entero("MINUTOS_AVISO_AFOMYS", 60)  # aviso antes de empezar. 0 = no mandarlo
# Grupo donde se publica el recordatorio (te lo dice el bot con /grupo). Vacío = no se publica.
GRUPO_ID = _entero("GRUPO_ID", 0)
GRUPO_TEMA_ID = _entero("GRUPO_TEMA_ID", 0)  # 0 = tema "General"
# --- Consultas del grupo de soporte ---
CONSULTAS_GRUPO_ID = _entero("CONSULTAS_GRUPO_ID", 0)    # grupo de consultas (te lo da /grupo). 0 = apagado
CONSULTAS_TEMA_ID = _entero("CONSULTAS_TEMA_ID", 0)      # si el grupo tiene temas: solo ese tema (0 = todos)
CONSULTAS_ARCHIVO = _texto("CONSULTAS_ARCHIVO", "Consultas SUGO")  # planilla donde se anotan

# Clave de la sala de capacitación ({clave} en capacitacion.md y recordatorio.md)
CLAVE_SALA = _texto("CLAVE_SALA", "020799")

# Saludo a los chats nuevos (reemplaza el mensaje de bienvenida de Telegram Business).
# Se manda una sola vez por persona, y nunca a quien ya está en la planilla o ya mandó capturas.
SALUDAR = _si_no("SALUDAR", False)
VIDEO_SALUDO = _texto("VIDEO_SALUDO")  # file_id del video del paso a paso (te lo da el bot)
# A las X horas del saludo, si todavía no mandó capturas, se le pregunta si pudo seguir los pasos
# (seguimiento.md). Tiene que ser menos de 24: después Telegram no deja escribirle. 0 = no se manda.
HORAS_SEGUIMIENTO = _entero("HORAS_SEGUIMIENTO", 12)

# Primer mensaje, antes de la capacitación. Vacío = no se manda.
MENSAJE_ALTA_DADA = _texto("MENSAJE_ALTA_DADA", "Listo, ya le dimos de alta a tu perfil!")

ZONA_HORARIA = "America/Buenos_Aires"
ARCHIVO_INSTRUCTIVO = CARPETA / "instructivo.md"
ARCHIVO_FALTA_PERFIL = CARPETA / "falta_perfil.md"
ARCHIVO_FALTA_AGENCIA = CARPETA / "falta_agencia.md"
ARCHIVO_FALTA_AMBAS = CARPETA / "falta_ambas.md"
ARCHIVO_MI_PERFIL = CARPETA / "mi_perfil.md"
ARCHIVO_FALTA_VERIFICAR = CARPETA / "falta_verificar.md"
ARCHIVO_CAPACITACION = CARPETA / "capacitacion.md"
ARCHIVO_RECORDATORIO = CARPETA / "recordatorio.md"
ARCHIVO_AFOMYS = CARPETA / "afomys.md"
ARCHIVO_SALUDO = CARPETA / "saludo.md"
ARCHIVO_SEGUIMIENTO = CARPETA / "seguimiento.md"


def faltantes() -> list[str]:
    """Devuelve la lista de configuraciones obligatorias que todavía no completaste."""
    faltan = []
    if not ANTHROPIC_API_KEY:
        faltan.append("ANTHROPIC_API_KEY")
    if not AGENCIA_ID:
        faltan.append("AGENCIA_ID")
    if ENVIAR_CAPACITACION and not GOOGLE_CALENDAR_ID:
        faltan.append("GOOGLE_CALENDAR_ID (hace falta porque ENVIAR_CAPACITACION=true)")
    if not GOOGLE_CREDENTIALS_JSON and not GOOGLE_CREDENTIALS_FILE.exists():
        faltan.append(f"credenciales de Google (no encuentro {GOOGLE_CREDENTIALS_FILE.name})")
    return faltan


def leer_archivo(ruta: Path) -> str:
    """
    Lee instructivo.md, sacando los comentarios <!-- ... -->
    (que son ayudas para vos y no tienen que llegarle a nadie).
    Se lee cada vez que se usa, así podés editarlos sin reiniciar el bot.
    """
    try:
        texto = ruta.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    return re.sub(r"<!--.*?-->", "", texto, flags=re.DOTALL).strip()
