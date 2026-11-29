"""
Bot de altas Sugo: archivo principal.

Cómo funciona:
  • Telegram Business (Secretary Mode): el bot "escucha" tus chats privados.
    Cada mensaje que un usuario te manda llega acá como un update "business_message".
  • Modo prueba: lo que vos le mandás directo al bot se procesa igual que si
    viniera de un usuario, así probás todo antes de activar Telegram Premium.
  • Cada usuario manda 2 capturas: su PERFIL (ID de Sugo) y "MI AGENCIA"
    (a qué agencia mandó la solicitud). Claude las lee y se juntan en una
    misma fila de Google Sheets.
  • Los mensajes de texto no se procesan: esos los contestás vos. Solo, si
    SALUDAR=true, a un chat nuevo se le manda una vez el saludo (saludo.md + video).

Para ejecutarlo:  python bot.py
"""
import os
import sys

# Con varios hilos, la memoria de Python crece de más (cada hilo se reserva su propio espacio).
# Limitarlo a 2 espacios baja el consumo sin perder velocidad. Tiene que estar definido antes de
# que arranque el programa: si no está, el bot se vuelve a lanzar a sí mismo con eso.
if __name__ == "__main__" and "MALLOC_ARENA_MAX" not in os.environ:
    os.environ["MALLOC_ARENA_MAX"] = "2"
    os.execv(sys.executable, [sys.executable] + sys.argv)

import asyncio
import html
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import requests
from telegram import Bot, LinkPreviewOptions, Message, Update, User
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, NetworkError, TelegramError
from telegram.ext import (
    Application,
    BusinessConnectionHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import calendario
import config
from base_altas import BaseAltas
import espejo_db
import ia
from reglas import (
    AGENCIA_INCORRECTA, FORMATO_CAPACITACION, INCOMPLETO, OK, RECHAZADA, REVISAR, SEPARADOR_CAPACITACIONES,
    SIN_VERIFICAR, YA_MIEMBRO,
    Resultado,
    nombres_de_archivo,
)

# ---------------------------------------------------------------------
# Logs (lo que el bot escribe en la consola)
# ---------------------------------------------------------------------
# INFO y WARNING van a stdout; solo ERROR (y peores) a stderr. Así Railway no
# marca como error cada línea normal del bot.
_formato_log = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_log_normal = logging.StreamHandler(sys.stdout)
_log_normal.addFilter(lambda registro: registro.levelno < logging.ERROR)
_log_errores = logging.StreamHandler(sys.stderr)
_log_errores.setLevel(logging.ERROR)
for _manejador in (_log_normal, _log_errores):
    _manejador.setFormatter(_formato_log)
logging.basicConfig(level=logging.INFO, handlers=[_log_normal, _log_errores])
# httpx anota cada pedido a Telegram con la URL completa, que incluye el token
# del bot. Lo silenciamos para que el token no quede en los logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
# La librería de Claude (httpx2) anota cada pedido a la API: es ruido (el gasto ya lo anota ia.py).
logging.getLogger("httpx2").setLevel(logging.WARNING)
log = logging.getLogger("sugo-bot")

SIN_PREVIEW = LinkPreviewOptions(is_disabled=True)
# Altas y saludos: en la base de datos (ya no se usan las planillas de Google).
planilla = BaseAltas()

# Estado en memoria (no se guarda en disco; si el bot se reinicia, se pierde):
duenos_conexion: dict[str, int] = {}          # conexión Business -> ID del dueño de esa cuenta
controles: dict[int, asyncio.Task] = {}       # usuario -> control de "¿llegó la otra captura?"
conexion_business: str | None = None          # tu conexión Business (para escribir desde tu cuenta)
_ultimo_aviso_de_error = 0.0
_aviso_calendario_dado = False                # para no repetir el aviso "no hay capacitación agendada"
_recordatorios_al_grupo: set[str] = set()     # capacitaciones cuyo recordatorio ya se publicó en el grupo
_avisos_afomys: set[str] = set()              # avisos de AFOMYS ya publicados en el grupo
_aviso_afomys_dado = False                    # ya te avisé que no pude leer ese calendario
en_proceso: set[int] = set()                  # personas con una captura leyéndose en este momento
instructivo_mandado: set[int] = set()          # a quién ya le llegó "te vamos a dar el alta" (desde que arrancó)
estados_vistos: dict[tuple[str, int], str] | None = None  # cómo estaba cada fila en la última vuelta
ultimo_mensaje_recibido: dict[int, int] = {}  # chat -> ID del último mensaje que te mandó esa persona
ultimo_mensaje_tuyo: dict[int, float] = {}    # chat -> cuándo escribiste vos ahí (time.monotonic)
pantalla_sugo_vista: dict[int, list[float]] = {}  # usuario -> cuándo mandó otras pantallas de Sugo (monotonic)
mando_mi_perfil: dict[int, float] = {}         # usuario -> cuándo mandó TU perfil (con tu ID) en vez del suyo
verificar_pedido: set[int] = set()             # a quién ya se le pidió que verifique el rostro (SIN VERIFICAR)
# Saludo a chats nuevos: IDs que ya están en la planilla, ya saludados o donde ya escribiste vos.
_conocidos: set[str] | None = None            # se carga de la planilla la primera vez (y al cambiar de mes)
_vistos: set[str] = set()                     # los que el bot vio en esta sesión (saludados, con captura, etc.)
_conocidos_mes = ""                           # de qué planilla del mes se cargó
_saludando: set[int] = set()                  # saludos en curso (para no mandar dos si escribe dos veces seguidas)
_atendidos: set[int] = set()                  # chats donde ya se anotó en la planilla que escribiste vos
_aviso_saludo_vacio = False                   # ya te avisé que saludo.md está vacío

# Errores de red pasajeros con Telegram: solo te aviso si se juntan muchos seguidos.
ERRORES_RED_PARA_AVISAR = 5                   # más de 5...
VENTANA_ERRORES_RED = 10 * 60                 # ...en 10 minutos
_errores_red: deque[float] = deque()          # momentos de los últimos errores de red
_ultimo_aviso_red = 0.0
_conflictos: deque[float] = deque()           # momentos de los últimos "Conflict" (dos copias del bot)
_ultimo_aviso_conflicto = 0.0

ESPERAS_REINTENTO = (2, 5, 10)                # segundos entre reintentos (descargas y avisos)


def es_error_de_red(error: BaseException) -> bool:
    """
    True si es una falla de red pasajera (timeout, corte, "Bad Gateway"...).
    BadRequest hereda de NetworkError en la librería, pero es un pedido inválido: no se reintenta.
    """
    if isinstance(error, BadRequest):
        return False
    # requests: lo usa la conexión con Google Calendar
    return isinstance(error, (NetworkError, httpx.HTTPError, requests.exceptions.ConnectionError,
                              requests.exceptions.Timeout))


# Si una revisión automática falla FALLAS_PARA_AVISAR veces seguidas (dentro de MINUTOS_FALLAS),
# te llega un aviso por Telegram (como mucho uno por hora por cada revisión).
FALLAS_PARA_AVISAR = 3
MINUTOS_FALLAS = 15
_fallas_seguidas: dict[str, list[float]] = defaultdict(list)
_ultimo_aviso_de_falla: dict[str, float] = {}
_bot_para_avisos: Bot | None = None   # se completa al arrancar


def registrar_falla_de_tarea(que: str, error: Exception) -> None:
    """
    Para las revisiones automáticas (que se repiten solas cada 1-2 minutos):
    un corte de conexión con Google o Telegram es una línea de WARNING; un error real, ERROR completo.
    Si se repite varias veces seguidas, te avisa por Telegram.
    """
    if es_error_de_red(error):
        log.warning("%s no pudo completarse por un corte de conexión (%s); se reintenta en la próxima vuelta",
                    que, type(error).__name__)
    else:
        log.error("%s falló", que, exc_info=error)
    ahora = time.monotonic()
    fallas = [t for t in _fallas_seguidas[que] if ahora - t < MINUTOS_FALLAS * 60] + [ahora]
    _fallas_seguidas[que] = fallas
    if (len(fallas) >= FALLAS_PARA_AVISAR and _bot_para_avisos is not None
            and ahora - _ultimo_aviso_de_falla.get(que, -1e9) > 3600):
        _ultimo_aviso_de_falla[que] = ahora
        asyncio.get_running_loop().create_task(avisar_bot(
            _bot_para_avisos, f"⚠️ <b>{esc(que)}</b> falló {len(fallas)} veces seguidas "
                              f"(último error: <code>{esc(type(error).__name__)}: {esc(recortar(str(error)))}</code>). "
                              "Sigo reintentando solo; si no se arregla, mirá los logs."))


def tarea_ok(que: str) -> None:
    """La revisión salió bien: se reinicia la cuenta de fallas seguidas."""
    _fallas_seguidas.pop(que, None)


async def con_reintentos(funcion, descripcion: str):
    """
    Ejecuta funcion() (async). Si falla por la red, reintenta 3 veces esperando 2, 5 y 10 s.
    Si falla por otra cosa, o se acaban los reintentos, lanza el error.
    """
    for intento, espera in enumerate((*ESPERAS_REINTENTO, None), start=1):
        try:
            return await funcion()
        except Exception as error:
            if espera is None or not es_error_de_red(error):
                raise
            log.warning("%s falló (intento %d, %s: %s). Reintento en %d s",
                        descripcion, intento, type(error).__name__, error, espera)
            await asyncio.sleep(espera)


@dataclass
class Origen:
    """De dónde vino un mensaje y cómo contestarle."""
    chat_id: int
    usuario: User
    business_connection_id: str | None  # None = modo prueba (chat directo con el bot)

    @property
    def es_prueba(self) -> bool:
        return self.business_connection_id is None


@dataclass
class Imagen:
    file_id: str
    tipo: str      # ej. "image/jpeg"
    tamano: int    # en bytes
    es_foto: bool  # True = foto común; False = imagen mandada como archivo


# =====================================================================
# Ayudas varias
# =====================================================================

def ahora() -> str:
    return datetime.now(ZoneInfo(config.ZONA_HORARIA)).strftime("%d/%m/%Y %H:%M:%S")


def enmascarar(numero: str) -> str:
    """Para los logs, así no quedan IDs completos: 322454752 -> 32*****52."""
    if len(numero) <= 4:
        return "****"
    return numero[:2] + "*" * (len(numero) - 4) + numero[-2:]


def esc(texto) -> str:
    """Escapa un texto para mandarlo con formato HTML de Telegram."""
    return html.escape(str(texto or ""))


def recortar(texto: str, largo: int = 300) -> str:
    return texto if len(texto) <= largo else texto[:largo] + "…"


def partir(texto: str, largo: int = 4000) -> list[str]:
    """Telegram acepta hasta 4096 caracteres por mensaje."""
    return [texto[i:i + largo] for i in range(0, len(texto), largo)] or [""]


def ficha_usuario(u: User) -> str:
    """Nombre, @usuario, ID de Telegram y link al chat, para tus avisos."""
    lineas = [f"👤 <b>{esc(u.full_name)}</b>"]
    if u.username:
        lineas.append(f'@{esc(u.username)} · <a href="https://t.me/{esc(u.username)}">abrir chat</a>')
    else:
        lineas.append(f'<a href="tg://user?id={u.id}">abrir chat</a> (no tiene @usuario)')
    lineas.append(f"ID Telegram: <code>{u.id}</code>")
    return "\n".join(lineas)


def resumen_fila(f: dict) -> str:
    """Cómo quedó la fila de la planilla, para tus avisos."""
    def v(columna: str) -> str:
        return esc(f.get(columna)) or "—"

    lineas = [
        f"🆔 ID Sugo: <code>{v('ID Sugo')}</code>",
        f"📛 Nombre: {v('Nombre Sugo')}",
        f"📅 Registro: {v('Fecha registro Sugo')}",
        f"🏢 Agencia: {v('Agencia')} (ID {v('ID agencia')})",
        f"⏳ Solicitud: {v('Estado solicitud')} {esc(f.get('Fecha solicitud'))}",
        f"📌 Estado: <b>{v('Estado')}</b>",
    ]
    for columna in ("Obs. perfil", "Obs. agencia"):
        if f.get(columna):
            lineas.append(f"📝 {esc(f[columna])}")
    return "\n".join(lineas)


def texto_estado() -> str:
    return (
        f"• Tu agencia: <b>{esc(config.AGENCIA_NOMBRE) or '—'}</b> (ID {esc(config.AGENCIA_ID)})\n"
        f"• Aviso si falta una captura: <b>{config.MINUTOS_AVISO_INCOMPLETO} min</b>"
        f"{' (y se la pide)' if config.PEDIR_FALTANTE else ''}\n"
        f"• Saludo a chats nuevos: <b>{'sí' if config.SALUDAR else 'no'}</b>"
        f"{' (con video)' if config.SALUDAR and config.VIDEO_SALUDO else ''}"
        f"{f', seguimiento a las {config.HORAS_SEGUIMIENTO} h' if config.SALUDAR and config.HORAS_SEGUIMIENTO else ''}\n"
        f"• Enviar instructivo: <b>{'sí' if config.ENVIAR_INSTRUCTIVO else 'no'}</b>\n"
        f"• Capacitación al tildar \"Alta dada\": <b>{'sí' if config.ENVIAR_CAPACITACION else 'no'}</b>"
        f"{' (con video)' if config.ENVIAR_CAPACITACION and config.VIDEO_CAPACITACION else ''}\n"
        f"• Recordatorio: <b>{f'{config.MINUTOS_RECORDATORIO} min antes' if config.MINUTOS_RECORDATORIO else 'no'}</b>"
        f"{' (personas + grupo)' if config.GRUPO_ID else ' (solo personas)'}\n"
        f"• Modelo imágenes: <code>{esc(config.MODELO_IMAGENES)}</code>"
    )


async def avisar(context: ContextTypes.DEFAULT_TYPE, texto: str) -> None:
    """Te manda un mensaje a vos, al chat privado con el bot."""
    await avisar_bot(context.bot, texto)


async def avisar_bot(bot: Bot, texto: str) -> None:
    """Igual que avisar(), para cuando no hay un mensaje de por medio (tareas automáticas)."""
    try:
        await con_reintentos(lambda: bot.send_message(
            chat_id=config.OWNER_ID, text=texto, parse_mode=ParseMode.HTML,
            link_preview_options=SIN_PREVIEW,
        ), "Mandarte un aviso")
    except Exception as error:
        log.error("No pude mandarte un aviso por Telegram (%s: %s)", type(error).__name__, error)


async def enviar_al_usuario(context: ContextTypes.DEFAULT_TYPE, origen: Origen, texto: str) -> None:
    """
    Le escribe al usuario DESDE TU CUENTA (vía Telegram Business).
    En modo prueba no hay usuario real: te lo manda a vos marcado como prueba.
    Si falla, lanza TelegramError (quien la llama decide cómo avisarte).
    """
    for parte in partir(texto):
        if origen.es_prueba:
            await context.bot.send_message(chat_id=origen.chat_id, text="🧪 [Esto le llegaría al usuario]\n\n" + parte)
        else:
            await context.bot.send_message(
                chat_id=origen.chat_id, text=parte,
                business_connection_id=origen.business_connection_id,
            )


def obtener_imagen(msg: Message) -> Imagen | None:
    if msg.photo:
        foto = msg.photo[-1]  # Telegram manda varios tamaños: el último es el más grande
        return Imagen(foto.file_id, "image/jpeg", foto.file_size or 0, es_foto=True)
    doc = msg.document
    if doc and (doc.mime_type or "").startswith("image/"):
        return Imagen(doc.file_id, doc.mime_type, doc.file_size or 0, es_foto=False)
    return None


async def reenviar_imagen(context: ContextTypes.DEFAULT_TYPE, origen: Origen, imagen: Imagen) -> None:
    """Te manda la captura para que la mires (usa el file_id de Telegram, no se descarga)."""
    if origen.es_prueba:
        return  # ya la tenés en el chat
    titulo = f"Captura de {origen.usuario.full_name}"
    if imagen.es_foto:
        enviar = lambda: context.bot.send_photo(config.OWNER_ID, photo=imagen.file_id, caption=titulo)  # noqa: E731
    else:
        enviar = lambda: context.bot.send_document(config.OWNER_ID, document=imagen.file_id, caption=titulo)  # noqa: E731
    try:
        await con_reintentos(enviar, "Reenviarte una captura")
    except Exception as error:
        log.error("No pude reenviarte la captura (%s: %s)", type(error).__name__, error)


# =====================================================================
# Telegram Business: conexión y mensajes de tus chats
# =====================================================================

def puede_responder(conexion) -> bool:
    # Las versiones nuevas de Telegram usan conexion.rights.can_reply; las viejas, conexion.can_reply.
    permisos = getattr(conexion, "rights", None)
    if permisos is not None:
        return bool(getattr(permisos, "can_reply", False))
    return bool(getattr(conexion, "can_reply", False))


async def on_business_connection(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Se ejecuta cuando conectás o desconectás el bot desde los ajustes de Telegram."""
    conexion = update.business_connection
    if conexion.user.id != config.OWNER_ID:
        # Cualquiera con Premium podría conectar tu bot a SU cuenta: lo ignoramos.
        log.warning("Otra cuenta (no la tuya) conectó el bot a su Telegram Business: se ignora.")
        return
    global conexion_business
    duenos_conexion[conexion.id] = conexion.user.id
    conexion_business = conexion.id if conexion.is_enabled else None
    if conexion.is_enabled:
        aviso = "✅ <b>Bot conectado a tu cuenta</b>. Desde ahora proceso las capturas que te manden."
        if (config.ENVIAR_INSTRUCTIVO or config.SALUDAR) and not puede_responder(conexion):
            aviso += ("\n⚠️ No tengo permiso para responder mensajes, así que no voy a poder "
                      "mandar el saludo ni el instructivo. Activalo en los ajustes del chatbot.")
        await avisar(context, aviso)
    else:
        await avisar(context, "🔌 El bot se desconectó de tu cuenta.")


async def dueno_de_conexion(context: ContextTypes.DEFAULT_TYPE, conexion_id: str) -> int | None:
    """A qué cuenta pertenece una conexión Business (se consulta una vez y se recuerda)."""
    if conexion_id not in duenos_conexion:
        try:
            conexion = await context.bot.get_business_connection(conexion_id)
        except TelegramError:
            log.exception("No pude consultar la conexión Business")
            return None
        duenos_conexion[conexion_id] = conexion.user.id
    return duenos_conexion[conexion_id]


async def on_business_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Mensaje nuevo en uno de tus chats privados (llega vía Telegram Business)."""
    msg = update.business_message
    if msg is None or msg.from_user is None:
        return
    if await dueno_de_conexion(context, msg.business_connection_id) != config.OWNER_ID:
        log.warning("Mensaje de una cuenta Business que no es la tuya: ignorado.")
        return
    global conexion_business
    conexion_business = msg.business_connection_id  # se recuerda para mandar la capacitación
    if msg.from_user.id == config.OWNER_ID:
        # Lo mandaste vos (o el bot en tu nombre): no se procesa, pero se recuerda
        # para que el bot no le pida la captura faltante si ya le estás escribiendo.
        ultimo_mensaje_tuyo[msg.chat.id] = time.monotonic()
        marcar_conocido(msg.chat.id)  # un chat donde ya escribiste vos no se saluda
        if msg.sender_business_bot is None:  # lo escribiste vos, no el bot en tu nombre
            await anotar_chat_atendido(msg)
        return
    # Se recuerda para poder marcar el chat como leído después de mandar la capacitación.
    ultimo_mensaje_recibido[msg.chat.id] = max(msg.message_id, ultimo_mensaje_recibido.get(msg.chat.id, 0))

    origen = Origen(chat_id=msg.chat.id, usuario=msg.from_user, business_connection_id=msg.business_connection_id)
    imagen = obtener_imagen(msg)
    if imagen is None:
        # Textos, audios, stickers, etc.: los manejás vos. Si es un chat nuevo, el bot lo saluda.
        if config.SALUDAR:
            await saludar_si_es_nuevo(context, origen, msg)
        return
    tipo = await procesar_imagen_seguro(context, origen, imagen)
    if tipo in ("perfil", "agencia", "error"):
        # Mandó (o parece haber mandado) una captura de Sugo: ya conoce los pasos, no se la saluda.
        # Pasa con las que recibieron la bienvenida antes de que el bot saludara.
        marcar_conocido(msg.from_user.id)
    elif config.SALUDAR:
        # Otra imagen (ej. una captura del stream) de un chat nuevo: se la saluda.
        await saludar_si_es_nuevo(context, origen, msg)


# =====================================================================
# Saludo a chats nuevos (reemplaza el mensaje de bienvenida de Telegram Business)
# =====================================================================

def marcar_conocido(id_telegram: int) -> None:
    _vistos.add(str(id_telegram))


async def anotar_chat_atendido(msg: Message) -> None:
    """Anota en la planilla (una vez por chat) que le escribiste vos: así no se la saluda ni se le recuerda nada."""
    if not (config.SALUDAR or config.PEDIR_FALTANTE) or msg.chat.id in _atendidos:
        return
    _atendidos.add(msg.chat.id)
    base = {
        "Fecha y hora": ahora(),
        "Nombre Telegram": msg.chat.full_name or "",
        "Usuario Telegram": f"@{msg.chat.username}" if msg.chat.username else "",
        "ID Telegram": str(msg.chat.id),
    }
    try:
        await planilla.marcar_atendido(base)
    except Exception as error:
        _atendidos.discard(msg.chat.id)  # se reintenta con tu próximo mensaje en ese chat
        log.warning("No pude anotar el chat atendido (%s: %s)", type(error).__name__, error)


async def es_chat_nuevo(id_telegram: int) -> bool | None:
    """True si esa persona no está en la planilla ni se la saludó. None si no se pudo consultar."""
    global _conocidos, _conocidos_mes
    if str(id_telegram) in _vistos:
        return False
    mes = nombres_de_archivo()[0]
    if _conocidos is None or _conocidos_mes != mes:
        try:
            cargados = await planilla.ids_conocidos()
        except Exception as error:
            log.error("No pude leer a quién ya saludé (%s: %s): no saludo por ahora", type(error).__name__, error)
            return None
        _conocidos = cargados
        _conocidos_mes = mes
    if str(id_telegram) in _conocidos:
        return False
    # ¿Ya había escrito antes del bot? (historial de Telegram): no se la saluda como nueva.
    try:
        if await planilla.en_historial(str(id_telegram)):
            _conocidos.add(str(id_telegram))
            log.info("Chat %s ya estaba en el historial de antes del bot: no lo saludo", id_telegram)
            return False
    except Exception as error:
        log.error("No pude revisar el historial (%s: %s): no saludo por ahora", type(error).__name__, error)
        return None
    return True


async def enviar_saludo(bot: Bot, origen: Origen, texto: str) -> None:
    """Manda el saludo (con el video, si hay). Lanza TelegramError si falla."""
    if origen.es_prueba:
        texto = "🧪 [Esto le llegaría al usuario]\n\n" + texto
        extra = {}
    else:
        extra = {"business_connection_id": origen.business_connection_id}
    if config.VIDEO_SALUDO and len(texto) <= 1024:
        await con_reintentos(lambda: bot.send_video(origen.chat_id, video=config.VIDEO_SALUDO, caption=texto, **extra),
                             "Mandar el saludo")
        return
    if config.VIDEO_SALUDO:
        await con_reintentos(lambda: bot.send_video(origen.chat_id, video=config.VIDEO_SALUDO, **extra),
                             "Mandar el video del saludo")
    for parte in partir(texto):
        await con_reintentos(lambda: bot.send_message(origen.chat_id, parte, **extra), "Mandar el saludo")


LIMITE_SEGUIMIENTO = 23.5  # horas: después de 24 h desde su último mensaje, Telegram no deja escribirle


async def mandar_seguimientos(bot: Bot) -> None:
    """
    A quien se saludó hace HORAS_SEGUIMIENTO horas y todavía no mandó capturas, le pregunta
    si pudo seguir los pasos del video (seguimiento.md). Queda anotado en la pestaña "Saludos".
    """
    if config.HORAS_SEGUIMIENTO <= 0:
        return
    pendientes = await planilla.seguimientos_pendientes()
    if not pendientes:
        return
    zona = ZoneInfo(config.ZONA_HORARIA)
    momento = datetime.now(zona)
    for p in pendientes:
        if p.mando_capturas:
            await planilla.marcar_seguimiento(p, "No hizo falta: mandó capturas")
            continue
        try:
            saludo = datetime.strptime(p.fecha, "%d/%m/%Y %H:%M:%S").replace(tzinfo=zona)
            id_telegram = int(p.id_telegram)
        except ValueError:
            await planilla.marcar_seguimiento(p, "NO ENVIADO: fecha o ID inválidos")
            continue
        horas = (momento - saludo).total_seconds() / 3600
        if horas < config.HORAS_SEGUIMIENTO:
            continue
        if horas > LIMITE_SEGUIMIENTO:
            await planilla.marcar_seguimiento(p, "NO ENVIADO: ya pasaron 24 h")
            continue
        texto = config.leer_archivo(config.ARCHIVO_SEGUIMIENTO)
        if not texto:
            return
        if conexion_business is None:
            log.info("Todavía no sé tu conexión Business: el seguimiento sale en la próxima vuelta")
            return
        try:
            for parte in partir(texto):
                await bot.send_message(chat_id=id_telegram, text=parte, link_preview_options=SIN_PREVIEW,
                                       business_connection_id=conexion_business)
        except (BadRequest, Forbidden) as error:
            await planilla.marcar_seguimiento(p, f"NO ENVIADO: {str(error)[:150]}")
            log.warning("No pude mandar el seguimiento (fila %s de Saludos): %s", p.numero, error)
            continue
        except TelegramError:
            log.exception("Falla de red mandando el seguimiento: reintento en la próxima vuelta")
            return
        await planilla.marcar_seguimiento(p, f"Enviado {ahora()}")
        log.info("Seguimiento enviado (fila %s de Saludos)", p.numero)


async def saludar_si_es_nuevo(context: ContextTypes.DEFAULT_TYPE, origen: Origen, msg: Message) -> None:
    global _aviso_saludo_vacio
    id_usuario = origen.usuario.id
    if id_usuario in _saludando:
        return
    _saludando.add(id_usuario)
    try:
        if not await es_chat_nuevo(id_usuario):
            return
        texto = config.leer_archivo(config.ARCHIVO_SALUDO)
        if not texto:
            if not _aviso_saludo_vacio:
                _aviso_saludo_vacio = True
                await avisar(context, "⚠️ SALUDAR está activado pero saludo.md está vacío: no saludo a nadie.")
            return
        try:
            await enviar_saludo(context.bot, origen, texto)
        except TelegramError as error:
            log.error("No pude mandar el saludo (%s: %s)", type(error).__name__, error)
            await avisar(context, f"❌ No pude mandarle el saludo a:\n{ficha_usuario(origen.usuario)}\n"
                                  f"<i>{esc(recortar(str(error)))}</i>")
            return
        marcar_conocido(id_usuario)
        log.info("Saludo enviado a un chat nuevo (%s)", id_usuario)
        u = origen.usuario
        base = {
            "Fecha y hora": ahora(),
            "Nombre Telegram": u.full_name,
            "Usuario Telegram": f"@{u.username}" if u.username else "",
            "ID Telegram": str(u.id),
        }
        primer_mensaje = recortar(msg.text or msg.caption or ("(imagen)" if obtener_imagen(msg) else "(sin texto)"), 200)
        try:
            await planilla.registrar_saludo(base, primer_mensaje)
        except Exception as error:
            # El saludo ya salió y queda en memoria: solo se pierde el registro si el bot se reinicia.
            log.error("No pude anotar el saludo en la planilla (%s: %s)", type(error).__name__, error)
    finally:
        _saludando.discard(id_usuario)


async def on_mensaje_directo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Modo prueba: lo que vos le mandás directo al bot."""
    msg = update.message

    # Un video: te devuelve su código para ponerlo en VIDEO_CAPACITACION.
    video = msg.video or (msg.document if (msg.document and (msg.document.mime_type or "").startswith("video/"))
                          else None)
    if video:
        await msg.reply_html(
            "🎬 Código de este video:\n\n"
            f"<code>{esc(video.file_id)}</code>\n\n"
            "Copialo (tocándolo) en la variable de Railway que corresponda: "
            "<b>VIDEO_CAPACITACION</b> (va con el mensaje de capacitación) o "
            "<b>VIDEO_SALUDO</b> (va con el saludo a los chats nuevos)."
        )
        return

    imagen = obtener_imagen(msg)
    if imagen is None:
        await msg.reply_text("🧪 Mandame una captura de perfil o de \"Mi Agencia\" para probar.")
        return
    origen = Origen(chat_id=msg.chat.id, usuario=msg.from_user, business_connection_id=None)
    await procesar_imagen_seguro(context, origen, imagen)


# =====================================================================
# Capturas de pantalla -> planilla
# =====================================================================

async def procesar_imagen_seguro(context: ContextTypes.DEFAULT_TYPE, origen: Origen, imagen: Imagen) -> str:
    """
    Procesa la imagen; si algo inesperado falla, te avisa en vez de perder el alta.
    Devuelve qué era: "perfil", "agencia", "otro" o "error".
    """
    en_proceso.add(origen.usuario.id)
    try:
        return await procesar_imagen(context, origen, imagen)
    except Exception:
        log.exception("Error inesperado procesando una captura")
        await avisar(context, "❌ Error inesperado procesando una captura de:\n"
                     f"{ficha_usuario(origen.usuario)}\nRevisala a mano.")
        await reenviar_imagen(context, origen, imagen)
        return "error"
    finally:
        en_proceso.discard(origen.usuario.id)


async def leer_imagen(context: ContextTypes.DEFAULT_TYPE, imagen: Imagen) -> ia.Lectura:
    """Descarga la imagen EN MEMORIA (nunca a disco) y se la pasa a Claude."""
    if imagen.tipo not in ia.FORMATOS_IMAGEN:
        return ia.Lectura.error(f"Formato de imagen no soportado ({imagen.tipo})")
    if imagen.tamano > ia.MAX_BYTES_IMAGEN:
        return ia.Lectura.error("La imagen pesa más de 5 MB")
    async def descargar() -> bytes:
        archivo = await context.bot.get_file(imagen.file_id)
        return bytes(await archivo.download_as_bytearray())

    try:
        datos = await con_reintentos(descargar, "Descargar una imagen de Telegram")
    except Exception as error:
        log.error("No pude descargar una imagen ni reintentando (%s: %s)", type(error).__name__, error)
        return ia.Lectura.error("No se pudo descargar la imagen de Telegram, ni reintentando")
    try:
        return await ia.leer_captura(datos, imagen.tipo)
    except ia.ErrorIA as error:
        log.warning("Falló Claude leyendo una captura: %s", error)
        return ia.Lectura.error(f"Falló la API de Claude: {error}")


async def procesar_imagen(context: ContextTypes.DEFAULT_TYPE, origen: Origen, imagen: Imagen) -> str:
    u = origen.usuario
    lectura = await leer_imagen(context, imagen)

    # Imagen que no es ninguna de las dos capturas: no se guarda.
    # Solo te aviso si esa persona tiene un alta a medias (podría ser una captura
    # que no reconocí); si no, se ignora en silencio.
    if lectura.tipo == "otro":
        log.info("Imagen ignorada: no es perfil ni Mi Agencia (%s)", lectura.observacion or "sin detalle")
        try:
            fila = await planilla.fila_de(str(u.id))
            consulto = True
        except Exception:
            log.exception("No pude consultar la planilla")
            fila, consulto = None, False
        # Es otra pantalla de Sugo y le falta alguna captura: se la pide enseguida (en 1 min),
        # sin esperar la media hora. Si en ese minuto manda la que falta, no se pide nada.
        # Sin ninguna captura buena, recién con 2 o más pantallas de Sugo se le piden las dos
        # (con una sola, ej. una captura de un stream, queda el seguimiento de las 12 hs).
        if lectura.es_sugo and consulto and (fila is None or fila["Estado"] == INCOMPLETO):
            momento = time.monotonic()
            vistas = [t for t in pantalla_sugo_vista.get(u.id, []) if momento - t < 30 * 60] + [momento]
            pantalla_sugo_vista[u.id] = vistas
            if fila is not None or len(vistas) >= 2:
                programar_control(context, origen)
        if fila and fila["Estado"] == INCOMPLETO:
            await avisar(context, "🤔 <b>Imagen no reconocida</b> de alguien con un alta a medias "
                         f"(fila INCOMPLETO). Mirala por si es la captura que falta.\n"
                         f"Lo que vi: {esc(lectura.observacion) or '—'}\n\n{ficha_usuario(u)}")
            await reenviar_imagen(context, origen, imagen)
        elif origen.es_prueba:
            await avisar(context, "🧪 Imagen ignorada: no es la captura de perfil ni la de Mi Agencia "
                         f"({esc(lectura.observacion) or 'sin detalle'}). Con usuarios reales no te aviso nada.")
        return "otro"

    base = {
        "Fecha y hora": ahora(),
        "Nombre Telegram": u.full_name,
        "Usuario Telegram": f"@{u.username}" if u.username else "",
        "ID Telegram": str(u.id),
    }

    # No se pudo leer (falló la descarga o la API de Claude): podría ser un alta.
    # Se anota como REVISAR en la planilla y te aviso, así no se pierde en silencio.
    if lectura.tipo == "error":
        log.warning("No se pudo leer una imagen: %s", lectura.observacion)
        nota = (f"{lectura.observacion} (chat {u.id}, {base['Fecha y hora']}). "
                "Pedile que la reenvíe o cargala a mano.")
        try:
            r = await planilla.registrar_falla(base, nota)
            donde = f"Quedó anotada como REVISAR ({esc(r.donde)})."
        except Exception as error:
            log.error("Tampoco pude anotar la falla en la planilla (%s: %s)", type(error).__name__, error)
            donde = "Tampoco pude anotarla en la planilla: cargala a mano."
        await avisar(context, f"❌ <b>No pude leer una imagen</b>: {esc(lectura.observacion)}.\n"
                     f"{donde}\n\n{ficha_usuario(u)}")
        await reenviar_imagen(context, origen, imagen)
        return "error"

    # Mandó TU perfil (con tu ID): no se carga. Si todavía le falta su perfil (esté la fila
    # INCOMPLETA, SIN VERIFICAR o para REVISAR), al minuto le mando mi_perfil.md (y
    # falta_agencia.md si tampoco mandó la agencia). Si no se le pide nada, te aviso a vos.
    if lectura.es_mi_perfil:
        log.info("Mandó el perfil de la agencia en vez del suyo")
        try:
            fila = await planilla.fila_de(str(u.id))
        except Exception:
            log.exception("No pude consultar la planilla")
            await avisar(context, f"⚠️ Mandó <b>tu perfil</b> (con tu ID) en vez del suyo y no pude "
                         f"consultar la planilla: pedíselo a mano.\n\n{ficha_usuario(u)}")
            return "perfil"
        if fila is None or (not fila["ID Sugo"] and fila["Estado"] not in (AGENCIA_INCORRECTA, RECHAZADA)):
            mando_mi_perfil[u.id] = time.monotonic()
            programar_control(context, origen)
        else:
            motivo = ("ya tiene su perfil cargado" if fila["ID Sugo"]
                      else f"la fila está en {esc(fila['Estado'])}")
            await avisar(context, f"👤 Mandó <b>tu perfil</b> (con tu ID) en vez del suyo. No le pedí nada "
                         f"porque {motivo}: fijate si hace falta escribirle.\n\n{ficha_usuario(u)}")
            await reenviar_imagen(context, origen, imagen)
        return "perfil"

    await espejo_db.guardar_captura(str(u.id), lectura.tipo, imagen.file_id)   # para verla desde el panel

    if lectura.tipo == "perfil":
        campos = {
            "ID Sugo": lectura.id_sugo,
            "Nombre Sugo": lectura.nombre,
            "Fecha registro Sugo": lectura.fecha_registro,
            "Obs. perfil": lectura.observacion,
        }
    else:
        campos = {
            "Agencia": lectura.agencia_nombre,
            "ID agencia": lectura.agencia_id,
            "ID jefe": lectura.jefe_id,
            "Estado solicitud": (f"{lectura.estado_solicitud}: {lectura.motivo_rechazo}"
                                 if lectura.motivo_rechazo else lectura.estado_solicitud),
            "Fecha solicitud": lectura.fecha_solicitud,
            "Obs. agencia": lectura.observacion,
        }

    try:
        resultado = await planilla.guardar(base, lectura.tipo, campos)
    except Exception as error:
        log.exception("Falló la planilla")
        datos = "\n".join(f"{esc(columna)}: {esc(valor)}" for columna, valor in campos.items() if valor)
        await avisar(context, f"❌ <b>No pude escribir en la planilla</b>: {esc(recortar(str(error)))}\n"
                     f"Cargalo a mano:\n\n{ficha_usuario(u)}\n{datos}")
        await reenviar_imagen(context, origen, imagen)
        return lectura.tipo

    await informar_resultado(context, origen, imagen, lectura, resultado)

    # ¿Empezó un mes nuevo y todavía no creaste su planilla? (avisa una vez por mes)
    try:
        faltante = await planilla.archivo_del_mes_faltante()
    except Exception:
        log.exception("No pude revisar la planilla del mes")
        faltante = None
    if faltante:
        await avisar(context, f"📅 <b>Falta crear la planilla del mes</b>: «{esc(faltante)}».\n"
                     "Creala vacía en la carpeta compartida con el bot. Mientras tanto sigo cargando "
                     f"en la del mes anterior ({esc(resultado.archivo)}).")
    return lectura.tipo


async def informar_resultado(context: ContextTypes.DEFAULT_TYPE, origen: Origen, imagen: Imagen,
                             lectura: ia.Lectura, r: Resultado) -> None:
    """Decide qué avisarte según cómo quedó la fila."""
    u = origen.usuario
    fila = r.fila

    if r.accion == "repetida":
        log.info("Captura repetida de la misma persona: sin cambios")
        if origen.es_prueba:
            await avisar(context, f"🧪 Esa captura ya estaba cargada ({esc(r.donde)}). No cambié nada.")
        return

    if r.accion == "con_alta":
        log.info("Mi Agencia de alguien que ya tiene el alta dada: sin cambios")
        if origen.es_prueba:
            await avisar(context, f"🧪 Ya tiene \"Alta dada\" tildada ({esc(r.donde)}). Ignoré la captura.")
        cancelar_control(u.id)
        return

    if r.accion == "duplicada":
        log.info("ID de Sugo ya cargado para otra persona (%s)", enmascarar(fila["ID Sugo"]))
        await avisar(context, f"♻️ <b>ID de Sugo repetido</b>: <code>{esc(fila['ID Sugo'])}</code> ya está "
                     f"cargado para <b>otra persona</b> ({esc(r.donde)}: {esc(fila['Nombre Telegram'])}). "
                     f"No lo cargué de nuevo.\n\nLo mandó:\n{ficha_usuario(u)}")
        await reenviar_imagen(context, origen, imagen)
        return

    if r.accion == "ignorada":
        ya_tenia = "un ID de Sugo" if lectura.tipo == "perfil" else "su agencia cargada y estaba OK"
        await avisar(context, f"⚠️ Llegó otra captura de {'perfil' if lectura.tipo == 'perfil' else 'Mi Agencia'} "
                     f"que no pude leer bien, pero la {esc(r.donde)} ya tenía {ya_tenia}. "
                     f"No cambié nada.\n\n{ficha_usuario(u)}")
        await reenviar_imagen(context, origen, imagen)
        return

    estado = fila["Estado"]
    if estado == AGENCIA_INCORRECTA:
        if lectura.tipo == "agencia":  # si ya te avisé por la agencia, no repito con el perfil
            tuya = f"{esc(config.AGENCIA_NOMBRE)} (ID {esc(config.AGENCIA_ID)})".strip()
            await avisar(context, f"🚫 <b>AGENCIA INCORRECTA</b>: mandó la solicitud a "
                         f"<b>{esc(fila['Agencia']) or '?'}</b> (ID {esc(fila['ID agencia'])}). "
                         f"La tuya es {tuya}.\n\n{ficha_usuario(u)}\n{resumen_fila(fila)}")
            await reenviar_imagen(context, origen, imagen)
        cancelar_control(u.id)

    elif estado == RECHAZADA:
        if lectura.tipo == "agencia":  # si ya te avisé por la agencia, no repito con el perfil
            motivo = lectura.motivo_rechazo or "no se ve el motivo"
            await avisar(context, f"⛔ <b>SOLICITUD RECHAZADA</b> por Sugo ({esc(r.donde)})\n"
                         f"Motivo: <b>{esc(motivo)}</b>\n\n{ficha_usuario(u)}\n{resumen_fila(fila)}")
            await reenviar_imagen(context, origen, imagen)
        cancelar_control(u.id)

    elif estado == SIN_VERIFICAR:
        if lectura.tipo == "agencia":  # si ya te avisé por la agencia, no repito con el perfil
            await avisar(context, f"🕒 <b>SIN VERIFICAR</b> ({esc(r.donde)}): es <b>miembro temporal</b>, "
                         "todavía tiene que verificar su rostro en la app. No está para dar el alta.\n\n"
                         f"{ficha_usuario(u)}\n{resumen_fila(fila)}")
        # Al minuto le pide que verifique el rostro (una vez) y, si falta, su perfil.
        programar_control(context, origen, rapido=True)

    elif estado == YA_MIEMBRO:
        # En Mi Agencia no hay solicitud: ya estaba en tu agencia. No es alta nueva (no va el instructivo).
        if lectura.tipo == "agencia":
            log.info("Mi Agencia de alguien que ya es miembro de la agencia")
            await avisar(context, f"👥 <b>YA ES MIEMBRO</b> de tu agencia ({esc(r.donde)}): en Mi Agencia no "
                         "hay ninguna solicitud, así que no la tomé como alta nueva y no le mandé el "
                         "instructivo. Si igual es un alta, pasala a OK.\n\n"
                         f"{ficha_usuario(u)}\n{resumen_fila(fila)}")
            await reenviar_imagen(context, origen, imagen)
        elif fila["ID Sugo"]:
            await avisar(context, f"👥 Llegó el <b>perfil</b> de alguien que <b>ya es miembro</b> de tu agencia "
                         f"({esc(r.donde)}), para que lo revises:\n\n{ficha_usuario(u)}\n{resumen_fila(fila)}")
            await reenviar_imagen(context, origen, imagen)
        if fila["ID Sugo"]:
            cancelar_control(u.id)
        else:
            programar_control(context, origen)  # igual le pide el perfil, para que lo revises

    elif estado == REVISAR:
        if lectura.observacion:  # el problema es de ESTA captura
            if "PERFIL MASCULINO" in lectura.observacion:
                titulo = "🚹 <b>PERFIL MASCULINO</b>: hay que reclamar a Sugo el cambio de género"
            elif lectura.observacion == ia.OBS_SIN_BOTON_AGENCIA:
                titulo = ("🔘 <b>NO LE APARECE EL BOTÓN MI AGENCIA</b>: pedile a los admins de Sugo que se lo "
                          "habiliten. No le pedí nada más")
            else:
                titulo = "⚠️ <b>Captura para REVISAR</b>"
            await avisar(context, f"{titulo} ({esc(r.donde)})\n\n"
                         f"{ficha_usuario(u)}\n{resumen_fila(fila)}")
            await reenviar_imagen(context, origen, imagen)
        if not fila["ID Sugo"] and ia.perfil_sin_id(fila["Obs. perfil"]):
            # En su perfil no se ve el ID: al minuto le pide de nuevo la captura (falta_perfil.md).
            programar_control(context, origen, rapido=True)
        else:
            cancelar_control(u.id)

    elif estado == OK:
        cancelar_control(u.id)
        if r.estado_anterior != OK:
            log.info("Alta completa OK (ID %s)", enmascarar(fila["ID Sugo"]))
            if origen.es_prueba:
                await avisar(context, f"✅ <b>Alta completa</b> ({esc(r.donde)})\n" + resumen_fila(fila))
            instructivo_mandado.add(u.id)
            if config.ENVIAR_INSTRUCTIVO:
                await mandar_instructivo(context, origen)

    elif estado == INCOMPLETO:
        if origen.es_prueba:
            recibida, falta = ("perfil", "Mi Agencia") if lectura.tipo == "perfil" else ("Mi Agencia", "perfil")
            await avisar(context, f"📥 Recibí la captura de <b>{recibida}</b> ({esc(r.donde)}). "
                         f"Falta la de <b>{falta}</b>.")
        programar_control(context, origen)


# =====================================================================
# Aviso si después de un rato falta una de las dos capturas
# =====================================================================

def cancelar_control(id_usuario: int) -> None:
    tarea = controles.pop(id_usuario, None)
    if tarea:
        tarea.cancel()


def programar_control(context: ContextTypes.DEFAULT_TYPE, origen: Origen, rapido: bool = False) -> None:
    id_usuario = origen.usuario.id
    # Si hace poco mandó otra pantalla de Sugo (no la que sirve) o tu perfil, el pedido sale rápido.
    rapido = (config.MINUTOS_PEDIDO_RAPIDO > 0
              and (rapido or any(time.monotonic() - t < 30 * 60 for t in pantalla_sugo_vista.get(id_usuario, []))
                   or time.monotonic() - mando_mi_perfil.get(id_usuario, -1e9) < 30 * 60))
    if origen.es_prueba:
        minutos = 1  # así no tenés que esperar media hora para probarlo
    elif rapido:
        minutos = config.MINUTOS_PEDIDO_RAPIDO
    else:
        minutos = config.MINUTOS_AVISO_INCOMPLETO
    if minutos <= 0:
        return
    cancelar_control(id_usuario)
    controles[id_usuario] = asyncio.create_task(controlar_incompleto(context, origen, minutos))


async def controlar_incompleto(context: ContextTypes.DEFAULT_TYPE, origen: Origen, minutos: int) -> None:
    """Espera X minutos y, si le sigue faltando alguna captura, se la pide y te avisa."""
    id_usuario = origen.usuario.id
    inicio = time.monotonic()
    try:
        await asyncio.sleep(minutos * 60)
        fila = await planilla.fila_de(str(id_usuario))
        mi_perfil = time.monotonic() - mando_mi_perfil.get(id_usuario, -1e9) < 60 * 60
        sin_verificar = bool(fila) and fila["Estado"] == SIN_VERIFICAR
        falta = ""
        if fila is None:
            if mi_perfil or len(pantalla_sugo_vista.get(id_usuario, [])) >= 2:
                falta = "perfil y Mi Agencia"  # mandó pantallas de Sugo pero ninguna de las dos que sirven
        elif fila["Estado"] in (INCOMPLETO, SIN_VERIFICAR, YA_MIEMBRO) or (
                fila["Estado"] == REVISAR and (mi_perfil or ia.perfil_sin_id(fila["Obs. perfil"]))):
            partes = []
            sin_id = ia.perfil_sin_id(fila["Obs. perfil"])  # mandó su perfil, pero no se ve el ID
            if not fila["ID Sugo"] and (mi_perfil or sin_id or not fila["Obs. perfil"]):
                partes.append("perfil")
            if not (fila["ID agencia"] or fila["Obs. agencia"]):
                partes.append("Mi Agencia")
            falta = " y ".join(partes)
        verificar = sin_verificar and id_usuario not in verificar_pedido
        if falta or verificar:
            pedido = await pedir_faltante(context, origen, falta, inicio,
                                          mi_perfil and "perfil" in falta, verificar)
            if pedido.startswith("✉️"):
                if verificar:
                    verificar_pedido.add(id_usuario)
                if falta == "perfil y Mi Agencia":
                    await descartar_seguimiento(id_usuario)  # así no le llega lo mismo a las 12 hs
            if mi_perfil and "perfil" in falta:
                pedido = "Había mandado <b>tu perfil</b> (con tu ID) en vez del suyo.\n" + pedido
            lo_que_falta = [f"la captura de <b>{falta}</b>"] if falta else []
            if verificar:
                lo_que_falta.append("<b>verificar el rostro</b> (es miembro temporal)")
            await avisar(context, f"⏰ Pasaron {minutos} min y le falta {' y '.join(lo_que_falta)}:\n\n"
                         f"{ficha_usuario(origen.usuario)}\n\n{pedido}")
    except asyncio.CancelledError:
        pass  # llegó la otra captura: no hace falta avisar
    except Exception:
        log.exception("Falló el control de capturas incompletas")
    finally:
        if controles.get(id_usuario) is asyncio.current_task():
            controles.pop(id_usuario, None)
            pantalla_sugo_vista.pop(id_usuario, None)
            mando_mi_perfil.pop(id_usuario, None)


async def descartar_seguimiento(id_usuario: int) -> None:
    """Ya se le pidieron las 2 capturas: el seguimiento de las 12 hs no hace falta."""
    try:
        for p in await planilla.seguimientos_pendientes():
            if p.id_telegram == str(id_usuario):
                await planilla.marcar_seguimiento(p, f"No hizo falta: se le pidieron las 2 capturas ({ahora()})")
    except Exception:
        log.exception("No pude descartar el seguimiento de las 12 hs")


async def pedir_faltante(context: ContextTypes.DEFAULT_TYPE, origen: Origen, falta: str, desde: float,
                         mi_perfil: bool = False, verificar: bool = False) -> str:
    """Le pide a la persona la captura que falta. Devuelve una línea para tu aviso."""
    if not (config.PEDIR_FALTANTE or origen.es_prueba):
        return "No se la pedí (PEDIR_FALTANTE está apagado)."
    if ultimo_mensaje_tuyo.get(origen.chat_id, 0) > desde:
        return "No se la pedí: ya le escribiste vos en ese chat."
    if not origen.es_prueba:
        try:
            motivo = await planilla.motivo_para_no_pedir(str(origen.usuario.id))
        except Exception as error:
            log.warning("No pude revisar si pedir la captura (%s: %s)", type(error).__name__, error)
            return "No se la pedí: no pude consultar la planilla."
        if motivo:
            return f"No se la pedí: {motivo}."
    archivos = []
    if mi_perfil:
        # Mandó TU perfil: tu mensaje ya le pide el suyo; si falta también la agencia, va aparte.
        archivos.append(config.ARCHIVO_MI_PERFIL)
        if "Mi Agencia" in falta:
            archivos.append(config.ARCHIVO_FALTA_AGENCIA)
    elif falta:
        archivos.append({"perfil": config.ARCHIVO_FALTA_PERFIL,
                         "Mi Agencia": config.ARCHIVO_FALTA_AGENCIA}.get(falta, config.ARCHIVO_FALTA_AMBAS))
    if verificar:
        archivos.append(config.ARCHIVO_FALTA_VERIFICAR)  # miembro temporal: tiene que verificar el rostro
    textos = [config.leer_archivo(a) for a in archivos]
    vacio = next((a for a, t in zip(archivos, textos) if not t), None)
    if vacio:
        return f"⚠️ No se la pedí: {vacio.name} está vacío."
    try:
        for texto in textos:
            await enviar_al_usuario(context, origen, texto)
    except TelegramError as error:
        return f"❌ No pude pedírsela: {esc(error)}"
    return "✉️ Ya se la pedí."


async def mandar_instructivo(context: ContextTypes.DEFAULT_TYPE, origen: Origen) -> None:
    texto = config.leer_archivo(config.ARCHIVO_INSTRUCTIVO)
    if not texto:
        await avisar(context, "⚠️ ENVIAR_INSTRUCTIVO está activado pero instructivo.md está vacío.")
        return
    try:
        await enviar_al_usuario(context, origen, texto)
    except TelegramError as error:
        await avisar(context, f"❌ No pude mandarle el instructivo a:\n{ficha_usuario(origen.usuario)}\n"
                     f"Motivo: {esc(error)}")


# =====================================================================
# Capacitación: cuando tildás "Alta dada" en la planilla
# =====================================================================

async def enviar_capacitacion(bot: Bot, id_telegram: int, texto: str) -> None:
    """Manda el mensaje (y el video) desde tu cuenta. Si el destino sos vos (prueba), por el chat del bot."""
    es_prueba = id_telegram == config.OWNER_ID
    extra = {} if es_prueba else {"business_connection_id": conexion_business}
    if config.MENSAJE_ALTA_DADA:  # primero: "Listo, ya le dimos de alta a tu perfil!"
        await bot.send_message(chat_id=id_telegram,
                               text=("🧪 " if es_prueba else "") + config.MENSAJE_ALTA_DADA, **extra)
    for parte in partir(texto):
        await bot.send_message(chat_id=id_telegram, text=("🧪 " + parte) if es_prueba else parte,
                               link_preview_options=SIN_PREVIEW, **extra)
    if config.VIDEO_CAPACITACION:
        await bot.send_video(chat_id=id_telegram, video=config.VIDEO_CAPACITACION, **extra)
    if not es_prueba:
        await marcar_chat_leido(bot, id_telegram)


async def marcar_chat_leido(bot: Bot, id_telegram: int) -> None:
    """
    Marca como leído el chat con esa persona (en tu cuenta), así no te queda como pendiente.
    Necesita el permiso "Marcar mensajes como leídos" del chatbot en Telegram Business.
    Si no se puede, no pasa nada grave: solo queda sin leer.
    """
    ultimo = ultimo_mensaje_recibido.get(id_telegram)
    if not ultimo:
        log.info("No sé cuál fue el último mensaje de ese chat (¿se reinició el bot?): queda sin marcar")
        return
    try:
        await bot.read_business_message(business_connection_id=conexion_business,
                                        chat_id=id_telegram, message_id=ultimo)
    except TelegramError as error:
        log.warning("No pude marcar el chat como leído (%s: %s)", type(error).__name__, error)


async def mandar_instructivos_a_mano(bot: Bot) -> None:
    """
    Si pasaste a mano una fila a OK (en la planilla o en el panel), le manda el instructivo
    ("te vamos a dar el alta"), igual que cuando el bot la deja OK solo.
    Se fija en qué cambió desde la vuelta anterior: al arrancar solo toma nota, así no le
    vuelve a escribir a las que ya estaban OK.
    """
    global estados_vistos
    if not config.ENVIAR_INSTRUCTIVO:
        return
    filas = await planilla.estados_de_filas()
    actuales = {(f.archivo, f.numero): f.estado for f in filas}
    if estados_vistos is None:
        estados_vistos = actuales
        return
    previos, estados_vistos = estados_vistos, actuales
    texto = config.leer_archivo(config.ARCHIVO_INSTRUCTIVO)
    for f in filas:
        clave = (f.archivo, f.numero)
        antes = previos.get(clave)
        if f.estado != OK or antes in (None, OK) or f.alta_dada:
            continue
        try:
            id_telegram = int(f.id_telegram)
        except ValueError:
            continue
        if id_telegram in instructivo_mandado:
            continue
        es_prueba = id_telegram == config.OWNER_ID
        if id_telegram in en_proceso or (not es_prueba and conexion_business is None):
            estados_vistos[clave] = antes  # se reintenta en la próxima vuelta
            continue
        if not texto:
            await avisar_bot(bot, "⚠️ ENVIAR_INSTRUCTIVO está activado pero instructivo.md está vacío.")
            return
        extra = {} if es_prueba else {"business_connection_id": conexion_business}
        try:
            for parte in partir(texto):
                await bot.send_message(chat_id=id_telegram, text=("🧪 " + parte) if es_prueba else parte,
                                       link_preview_options=SIN_PREVIEW, **extra)
        except (BadRequest, Forbidden) as error:
            instructivo_mandado.add(id_telegram)
            await avisar_bot(bot, f"❌ <b>Pasaste a OK a {esc(f.nombre)}</b> ({esc(f.archivo)}, fila {f.numero}) "
                             f"pero no le pude mandar el aviso del alta.\nMotivo: {esc(error)}\n"
                             "Probablemente pasaron más de 24 h desde su último mensaje: escribile vos.")
            continue
        except TelegramError:
            log.exception("Falla de red mandando el aviso del alta: reintento en la próxima vuelta")
            estados_vistos[clave] = antes
            return
        instructivo_mandado.add(id_telegram)
        log.info("Aviso del alta enviado tras pasar a OK a mano (fila %s)", f.numero)


async def mandar_capacitaciones_pendientes(bot: Bot) -> None:
    """Busca filas con "Alta dada" tildada y sin mensaje enviado, y les manda la capacitación."""
    global _aviso_calendario_dado
    pendientes = await planilla.altas_por_avisar()
    if not pendientes:
        return

    try:
        horarios = await calendario.proximas_capacitaciones()
    except calendario.ErrorCalendario as error:
        if not _aviso_calendario_dado:
            _aviso_calendario_dado = True
            await avisar_bot(bot, f"❌ <b>No pude leer el calendario de capacitaciones</b>: {esc(error)}.\n"
                             f"Hay {len(pendientes)} persona(s) esperando el mensaje.")
        return
    if not horarios:
        if not _aviso_calendario_dado:
            _aviso_calendario_dado = True
            nombres = ", ".join(esc(p.nombre) for p in pendientes[:10])
            await avisar_bot(bot, "📅 <b>No hay ninguna capacitación agendada</b>, así que no mandé el mensaje a: "
                             f"{nombres}.\nAgendá la próxima en el calendario y lo mando solo.")
        return
    _aviso_calendario_dado = False
    texto = calendario.armar_mensaje(horarios)
    asignadas = SEPARADOR_CAPACITACIONES.join(h.strftime(FORMATO_CAPACITACION) for h in horarios)

    for alta in pendientes:
        try:
            id_telegram = int(alta.id_telegram)
        except ValueError:
            await planilla.marcar_enviado(alta, "NO ENVIADO: ID de Telegram inválido")
            continue
        if id_telegram != config.OWNER_ID and conexion_business is None:
            log.info("Todavía no sé tu conexión Business: reintento en la próxima vuelta")
            return
        try:
            await enviar_capacitacion(bot, id_telegram, texto)
        except (BadRequest, Forbidden) as error:
            # Lo típico: pasaron más de 24 h desde el último mensaje de la persona.
            await planilla.marcar_enviado(alta, f"NO ENVIADO: {str(error)[:150]}")
            await avisar_bot(bot, f"❌ <b>No pude mandarle la capacitación a {esc(alta.nombre)}</b> "
                             f"(fila {alta.numero}).\nMotivo: {esc(error)}\n"
                             "Probablemente pasaron más de 24 h desde su último mensaje: mandáselo vos.")
            continue
        except TelegramError:
            log.exception("Falla de red mandando la capacitación: reintento en la próxima vuelta")
            return
        await planilla.marcar_enviado(alta, f"Enviado {ahora()}", asignadas)
        log.info("Capacitación enviada (fila %s)", alta.numero)


async def mandar_recordatorios(bot: Bot) -> None:
    """
    Si falta poco para la próxima capacitación (MINUTOS_RECORDATORIO), manda el recordatorio:
      - al grupo (una vez por capacitación), y
      - a cada persona invitada a esa capacitación que todavía no lo recibió.
    Si a alguien no se le puede mandar (regla de las 24 h), solo se anota en la planilla.
    """
    if config.MINUTOS_RECORDATORIO <= 0:
        return
    try:
        cuando = await calendario.proxima_capacitacion()
    except calendario.ErrorCalendario:
        return  # el problema del calendario ya se avisa al mandar las capacitaciones
    if cuando is None:
        return
    faltan = (cuando - datetime.now(ZoneInfo(config.ZONA_HORARIA))).total_seconds() / 60
    if faltan > config.MINUTOS_RECORDATORIO:
        return
    clave = cuando.strftime(FORMATO_CAPACITACION)
    texto = calendario.armar_mensaje([cuando], config.ARCHIVO_RECORDATORIO)
    if not texto:
        return

    # 1) Al grupo (tema General, salvo que se configure otro)
    if config.GRUPO_ID and clave not in _recordatorios_al_grupo:
        _recordatorios_al_grupo.add(clave)
        tema = {"message_thread_id": config.GRUPO_TEMA_ID} if config.GRUPO_TEMA_ID else {}
        # Si hay una imagen para esta capacitación (imagenes/06-11-2026_14-00.jpg), va con el texto.
        imagen = config.CARPETA_IMAGENES / f"{cuando:%d-%m-%Y_%H-%M}.jpg"
        try:
            if imagen.is_file() and len(texto) <= 1024:  # 1024 = límite de Telegram para el texto de una foto
                foto = imagen.read_bytes()
                await con_reintentos(lambda: bot.send_photo(config.GRUPO_ID, foto, caption=texto, **tema),
                                     "Mandar el recordatorio al grupo")
            else:
                await con_reintentos(lambda: bot.send_message(config.GRUPO_ID, texto, link_preview_options=SIN_PREVIEW,
                                                              **tema), "Mandar el recordatorio al grupo")
            log.info("Recordatorio publicado en el grupo (capacitación %s%s)", clave,
                     ", con imagen" if imagen.is_file() else "")
        except Exception as error:
            log.error("No pude publicar el recordatorio en el grupo (%s: %s)", type(error).__name__, error)
            await avisar_bot(bot, f"❌ <b>No pude publicar el recordatorio en el grupo</b>: {esc(error)}\n"
                             "¿El bot sigue en el grupo y puede escribir?")

    # 2) A cada persona invitada a esta capacitación
    for alta in await planilla.por_recordar(clave):
        try:
            id_telegram = int(alta.id_telegram)
        except ValueError:
            continue
        es_prueba = id_telegram == config.OWNER_ID
        if not es_prueba and conexion_business is None:
            return  # todavía no sé tu conexión Business: reintento en la próxima vuelta
        extra = {} if es_prueba else {"business_connection_id": conexion_business}
        try:
            await bot.send_message(id_telegram, ("🧪 " if es_prueba else "") + texto,
                                   link_preview_options=SIN_PREVIEW, **extra)
        except (BadRequest, Forbidden) as error:
            # Lo típico: pasaron más de 24 h desde su último mensaje. Solo se anota.
            await planilla.marcar_recordatorio(alta, f"NO ENVIADO: {str(error)[:150]}", clave)
            continue
        except TelegramError:
            log.warning("Falla de red mandando un recordatorio: reintento en la próxima vuelta")
            return
        await planilla.marcar_recordatorio(alta, f"Enviado {ahora()}", clave)
        log.info("Recordatorio enviado (fila %s)", alta.numero)


async def mandar_avisos_afomys(bot: Bot) -> None:
    """Publica en el grupo las capacitaciones de AFOMYS de hoy: a la mañana y un rato antes de empezar."""
    global _aviso_afomys_dado
    if not (config.GOOGLE_CALENDAR_ID_AFOMYS and config.GRUPO_ID):
        return
    try:
        de_hoy = await calendario.afomys_de_hoy()
    except calendario.ErrorCalendario as error:
        if not _aviso_afomys_dado:
            _aviso_afomys_dado = True
            await avisar_bot(bot, f"❌ <b>No pude leer el calendario de AFOMYS</b>: {esc(error)}")
        return
    _aviso_afomys_dado = False
    ahora_ar = datetime.now(ZoneInfo(config.ZONA_HORARIA))
    tema = {"message_thread_id": config.GRUPO_TEMA_ID} if config.GRUPO_TEMA_ID else {}
    for cuando, titulo in de_hoy:
        momento = calendario.momento_aviso_afomys(ahora_ar, cuando)
        clave = f"{cuando.strftime(FORMATO_CAPACITACION)} {momento}"
        if momento is None or clave in _avisos_afomys:
            continue
        _avisos_afomys.add(clave)
        texto = calendario.armar_aviso_afomys(cuando, titulo)
        try:
            await con_reintentos(lambda: bot.send_message(config.GRUPO_ID, texto, link_preview_options=SIN_PREVIEW,
                                                          **tema), "Mandar el aviso de AFOMYS al grupo")
            log.info("Aviso de AFOMYS publicado en el grupo (%s)", clave)
        except Exception as error:
            log.error("No pude publicar el aviso de AFOMYS (%s: %s)", type(error).__name__, error)
            await avisar_bot(bot, f"❌ <b>No pude publicar el aviso de AFOMYS en el grupo</b>: {esc(error)}")


async def revisar_altas_dadas(bot: Bot) -> None:
    """Corre siempre en segundo plano: cada X minutos revisa las casillas "Alta dada"."""
    tareas = [
        ("La revisión de altas dadas", mandar_capacitaciones_pendientes),
        ("El aviso de alta al pasar a OK a mano", mandar_instructivos_a_mano),
        ("El envío de recordatorios", mandar_recordatorios),
        ("El aviso de AFOMYS", mandar_avisos_afomys),
        ("El seguimiento de los saludos", mandar_seguimientos),
    ]
    while True:
        await asyncio.sleep(max(config.MINUTOS_REVISION_ALTAS, 1) * 60)
        for que, tarea in tareas:
            try:
                await tarea(bot)
            except Exception as error:
                registrar_falla_de_tarea(que, error)
            else:
                tarea_ok(que)
        try:
            await planilla.latido()
        except Exception as error:
            log.warning("No pude anotar el latido del bot (%s: %s)", type(error).__name__, error)


# =====================================================================
# Comandos (solo para vos, en el chat con el bot)
# =====================================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_html(
        "👋 ¡Hola! Estoy andando.\n\n"
        "🧪 <b>Modo prueba</b>: mandame las capturas de perfil y de \"Mi Agencia\" "
        "como si fueras un usuario.\n\n"
        + texto_estado() + "\n\nComandos: /estado, /saludo (ver el saludo a chats nuevos)"
    )


async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_html(texto_estado())


async def cmd_saludo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/saludo: te muestra cómo le llega el saludo a un chat nuevo (aunque SALUDAR esté apagado)."""
    texto = config.leer_archivo(config.ARCHIVO_SALUDO)
    if not texto:
        await update.message.reply_text("saludo.md está vacío.")
        return
    origen = Origen(chat_id=update.message.chat.id, usuario=update.message.from_user, business_connection_id=None)
    try:
        await enviar_saludo(context.bot, origen, texto)
        seguimiento = config.leer_archivo(config.ARCHIVO_SEGUIMIENTO)
        if seguimiento and config.HORAS_SEGUIMIENTO > 0:
            await update.message.reply_text(
                f"🧪 [Y a las {config.HORAS_SEGUIMIENTO} h, si no mandó capturas, le llegaría esto]\n\n{seguimiento}")
    except TelegramError as error:
        await update.message.reply_text(f"No pude mandar el saludo: {error}")


def leer_numeros_de_fila(texto: str) -> list[int]:
    """"85, 300, 397-400" -> [85, 300, 397, 398, 399, 400]."""
    numeros = []
    for parte in texto.replace(" ", "").split(","):
        if "-" in parte:
            desde, _, hasta = parte.partition("-")
            if desde.isdigit() and hasta.isdigit() and int(desde) <= int(hasta) <= int(desde) + 500:
                numeros.extend(range(int(desde), int(hasta) + 1))
        elif parte.isdigit():
            numeros.append(int(parte))
    return list(dict.fromkeys(numeros))  # sin repetidos, en orden


async def cmd_avisar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /avisar 85, 300, 397-414
    Texto del mensaje (en la línea de abajo)

    Les manda ese texto, DESDE TU CUENTA, a las personas de esas filas de la planilla del mes.
    """
    msg = update.message
    partes = (msg.text or "").split(None, 1)          # ["/avisar", "85, 300\nTexto..."]
    cuerpo = partes[1] if len(partes) > 1 else ""
    primera, _, mensaje = cuerpo.partition("\n")      # 1ª línea: filas; el resto: el mensaje
    numeros, mensaje = leer_numeros_de_fila(primera), mensaje.strip()
    if not numeros or not mensaje:
        await msg.reply_html("Uso:\n<code>/avisar 85, 300, 397-414</code>\n<i>Texto del mensaje en la línea de abajo</i>\n\n"
                             "Les manda ese texto desde tu cuenta a las personas de esas filas de la planilla del mes.")
        return
    if conexion_business is None:
        await msg.reply_text("Todavía no tengo tu conexión de Telegram Business (se reinició el bot). "
                             "Apenas te escriba cualquier persona la recupero: probá de nuevo en unos minutos.")
        return
    destinatarios = await planilla.datos_de_filas(numeros)
    enviados, fallidos = [], []
    for numero, nombre, id_telegram in destinatarios:
        try:
            await con_reintentos(lambda: context.bot.send_message(
                int(id_telegram), mensaje, business_connection_id=conexion_business,
                link_preview_options=SIN_PREVIEW), "Mandar un aviso")
            enviados.append(f"{numero} {nombre}")
        except Exception as error:
            fallidos.append(f"{numero} {nombre} ({'más de 24 h sin escribirte' if isinstance(error, BadRequest) else type(error).__name__})")
    log.info("Aviso /avisar: %d enviados, %d sin enviar", len(enviados), len(fallidos))
    sin_datos = len(numeros) - len(destinatarios)
    texto = f"📣 Aviso enviado a <b>{len(enviados)}</b> de {len(numeros)} filas."
    if fallidos:
        texto += "\n\n❌ No se pudo (mandáselo vos):\n" + "\n".join(f"• {esc(f)}" for f in fallidos)
    if sin_datos:
        texto += f"\n\n⚠️ {sin_datos} fila(s) vacías o sin ID de Telegram."
    await avisar(context, texto)


async def cmd_grupo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/grupo escrito por vos en un grupo: te manda por privado el ID del grupo y del tema."""
    msg = update.message
    tema = msg.message_thread_id if msg.is_topic_message else 0
    await avisar(context, f"👥 Datos del grupo <b>{esc(msg.chat.title)}</b>:\n\n"
                 f"GRUPO_ID = <code>{msg.chat.id}</code>\n"
                 f"GRUPO_TEMA_ID = <code>{tema}</code> (0 = tema General)\n\n"
                 "Pasáselos a Claude o cargalos en las Variables de Railway.")


async def cmd_start_sin_dueno(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Solo se usa la primera vez, cuando todavía no cargaste MI_TELEGRAM_ID."""
    await update.message.reply_html(
        f"Tu ID de Telegram es <code>{update.effective_user.id}</code>.\n\n"
        "Copialo en <b>MI_TELEGRAM_ID</b> dentro del archivo .env y reiniciá el bot."
    )


# =====================================================================
# Errores y arranque
# =====================================================================

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Atrapa cualquier error no previsto: el bot no se cae.
    - Falla de red pasajera con Telegram: una línea de WARNING, sin aviso. Solo te aviso
      si se juntan más de 5 en 10 minutos (y como mucho una vez cada 10 minutos).
    - Cualquier otro error: ERROR con el detalle completo y te aviso (como mucho 1 por minuto).
    """
    global _ultimo_aviso_de_error, _ultimo_aviso_red, _ultimo_aviso_conflicto
    error = context.error

    # "Conflict": dos copias del bot pidiendo mensajes a la vez. Es normal durante los segundos
    # en que Railway cambia de versión. Solo avisa si sigue pasando (quedó otra copia prendida).
    if isinstance(error, Conflict):
        momento = time.monotonic()
        _conflictos.append(momento)
        while _conflictos and momento - _conflictos[0] > VENTANA_ERRORES_RED:
            _conflictos.popleft()
        log.warning("Conflict con otra copia del bot (normal durante una actualización)")
        if len(_conflictos) > ERRORES_RED_PARA_AVISAR and momento - _ultimo_aviso_conflicto > VENTANA_ERRORES_RED:
            _ultimo_aviso_conflicto = momento
            await avisar(context, "⚠️ <b>Parece que hay dos copias del bot corriendo</b> (muchos \"Conflict\" "
                         "en 10 minutos). ¿Quedó prendido en tu PC además de Railway? Dejá una sola.")
        return

    if es_error_de_red(error):
        momento = time.monotonic()
        _errores_red.append(momento)
        while _errores_red and momento - _errores_red[0] > VENTANA_ERRORES_RED:
            _errores_red.popleft()
        log.warning("Error de red pasajero con Telegram (%s: %s)", type(error).__name__, error)
        if len(_errores_red) > ERRORES_RED_PARA_AVISAR and momento - _ultimo_aviso_red > VENTANA_ERRORES_RED:
            _ultimo_aviso_red = momento
            await avisar(context, f"📶 <b>Problemas de conexión con Telegram</b>: {len(_errores_red)} errores "
                         "de red en los últimos 10 minutos. Sigo reintentando solo; si dura mucho, "
                         "mirá los logs de Railway.")
        return

    log.error("Error no manejado", exc_info=error)
    if time.monotonic() - _ultimo_aviso_de_error > 60:
        _ultimo_aviso_de_error = time.monotonic()
        await avisar(context, f"⚠️ Error inesperado: <code>{esc(type(context.error).__name__)}</code>. "
                     "Sigo funcionando; si se repite, mirá los logs.")


async def al_iniciar(app: Application) -> None:
    global _bot_para_avisos
    _bot_para_avisos = app.bot
    try:
        estado_planilla = esc(await planilla.iniciar())
    except Exception as error:
        log.exception("No pude conectar con la planilla")
        estado_planilla = f"❌ No pude conectar con la planilla: {esc(recortar(str(error)))}"

    estado_capacitacion = ""
    if config.ENVIAR_CAPACITACION:
        # Tarea en segundo plano que mira las casillas "Alta dada" (se guarda para que no se pierda).
        app.bot_data["tarea_altas"] = asyncio.create_task(revisar_altas_dadas(app.bot))
        try:
            cuando = await calendario.proxima_capacitacion()
            estado_capacitacion = ("\n📅 Próxima capacitación: " + esc(f"{cuando:%d/%m} {calendario._hora(cuando)}")
                                   if cuando else "\n📅 ⚠️ No hay ninguna capacitación agendada.")
        except calendario.ErrorCalendario as error:
            estado_capacitacion = f"\n📅 ❌ No pude leer el calendario: {esc(error)}"
        if config.GOOGLE_CALENDAR_ID_AFOMYS:
            try:
                await calendario.afomys_de_hoy()
                log.info("Calendario de AFOMYS: se puede leer")
                estado_capacitacion += "\n📚 Calendario de AFOMYS: OK"
            except calendario.ErrorCalendario as error:
                log.error("No pude leer el calendario de AFOMYS: %s", error)
                estado_capacitacion += f"\n📚 ❌ No pude leer el calendario de AFOMYS: {esc(error)}"
    try:
        await app.bot.send_message(
            config.OWNER_ID,
            f"🤖 <b>Bot iniciado</b>\n{estado_planilla}{estado_capacitacion}\n\n{texto_estado()}",
            parse_mode=ParseMode.HTML,
        )
    except TelegramError:
        log.warning("No pude mandarte el aviso de inicio. ¿Le mandaste /start al bot alguna vez?")


def main() -> None:
    if not config.TELEGRAM_TOKEN:
        sys.exit("Falta TELEGRAM_TOKEN en el archivo .env (mirá el paso 3 del README).")

    # Primera vez: todavía no sabemos tu ID -> el bot solo responde /start con tu ID.
    if not config.OWNER_ID:
        app = Application.builder().token(config.TELEGRAM_TOKEN).build()
        app.add_handler(CommandHandler("start", cmd_start_sin_dueno, filters=filters.UpdateType.MESSAGE))
        log.warning("Falta MI_TELEGRAM_ID: mandale /start a tu bot en Telegram para ver tu ID.")
        app.run_polling()
        return

    faltan = config.faltantes()
    if faltan:
        sys.exit("Falta configurar: " + ", ".join(faltan) + ". Completalo en el .env (mirá el README).")

    # Telegram a veces tarda más de 5 s (el límite por defecto) en entregar una imagen.
    app = (
        Application.builder().token(config.TELEGRAM_TOKEN).post_init(al_iniciar)
        .connect_timeout(15).read_timeout(30).write_timeout(30)
        .build()
    )

    solo_yo = filters.User(user_id=config.OWNER_ID) & filters.UpdateType.MESSAGE
    app.add_handler(CommandHandler("start", cmd_start, filters=solo_yo))
    app.add_handler(CommandHandler("estado", cmd_estado, filters=solo_yo))
    app.add_handler(CommandHandler("saludo", cmd_saludo, filters=solo_yo & filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("grupo", cmd_grupo, filters=solo_yo & filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("avisar", cmd_avisar, filters=solo_yo & filters.ChatType.PRIVATE))

    # Las consultas ya no pasan por el grupo de Telegram: las líderes las hacen en la web
    # (agenciasupernovas.com/consultas) y el equipo las responde desde el panel.

    # Telegram Business (tus chats privados)
    app.add_handler(BusinessConnectionHandler(on_business_connection))
    app.add_handler(MessageHandler(filters.UpdateType.BUSINESS_MESSAGE, on_business_message))

    # Modo prueba: lo que VOS le mandás directo al bot (a cualquier otra persona la ignora)
    app.add_handler(MessageHandler(solo_yo & filters.ChatType.PRIVATE & ~filters.COMMAND, on_mensaje_directo))

    app.add_error_handler(on_error)

    log.info("Bot en marcha. Para cortarlo: Ctrl+C")
    # ALL_TYPES: pide a Telegram todos los tipos de update, incluidos los de Business.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
