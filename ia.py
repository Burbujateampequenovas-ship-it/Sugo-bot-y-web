"""
Todo lo que habla con la API de Claude (Anthropic).

leer_captura() reconoce qué pantalla de Sugo es y extrae sus datos:
  - "perfil":  ID de Sugo, nombre y fecha de registro.
  - "agencia": pantalla "Mi Agencia" (nombre e ID de la agencia, ID del jefe,
               estado y fecha de la solicitud). También la pestaña "Yo" sin el botón
               Mi Agencia: vuelve como "agencia" sin datos y con OBS_SIN_BOTON_AGENCIA.
  - "otro":    cualquier otra imagen (es_sugo dice si igual es una pantalla de Sugo).

Le pedimos a Claude la respuesta en JSON con un formato fijo
("structured outputs"), así el código no tiene que adivinar qué contestó.
"""
import base64
import json
import logging
import re
from dataclasses import dataclass

import anthropic

import config

log = logging.getLogger(__name__)

FORMATOS_IMAGEN = {"image/jpeg", "image/png", "image/gif", "image/webp"}
MAX_BYTES_IMAGEN = 5 * 1024 * 1024  # límite de la API para cada imagen

_cliente: anthropic.AsyncAnthropic | None = None


def _ia() -> anthropic.AsyncAnthropic:
    """Crea el cliente de Anthropic la primera vez que se necesita."""
    global _cliente
    if _cliente is None:
        # max_retries: la librería reintenta sola si hay cortes o saturación.
        _cliente = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY, timeout=90.0, max_retries=3)
    return _cliente


class ErrorIA(Exception):
    """Falló la API de Claude. El mensaje ya viene explicado en castellano."""


async def _llamar(**parametros) -> anthropic.types.Message:
    """Llama a la API y traduce cada tipo de error a algo entendible."""
    try:
        return await _ia().messages.create(**parametros)
    except anthropic.AuthenticationError as error:
        raise ErrorIA("la API key de Anthropic no es válida") from error
    except anthropic.PermissionDeniedError as error:
        raise ErrorIA("la API key no tiene permiso para usar ese modelo") from error
    except anthropic.NotFoundError as error:
        raise ErrorIA(f"no existe el modelo configurado ({parametros.get('model')})") from error
    except anthropic.RateLimitError as error:
        raise ErrorIA("se superó el límite de uso de la API; probá en un rato") from error
    except anthropic.BadRequestError as error:
        # Acá cae, por ejemplo, "credit balance is too low" (sin saldo).
        raise ErrorIA(f"la API rechazó el pedido: {error.message}") from error
    except anthropic.APIStatusError as error:
        raise ErrorIA(f"error del servidor de Anthropic (código {error.status_code})") from error
    except anthropic.APIConnectionError as error:
        raise ErrorIA("no hay conexión con Anthropic (o tardó demasiado)") from error


PROMPT_CAPTURA = """Mirá esta imagen. Debería ser una captura de pantalla de la app Sugo, en español. Hay dos pantallas posibles:

1) PERFIL (tipo "perfil"): el perfil del usuario.
- id_sugo: el número de la sección "Información personal", en la línea que dice "ID" seguida del número (por ejemplo "ID 322454752"), que tiene un ícono de persona al lado.
- nombre: el nombre del perfil, el texto grande que está arriba de las insignias.
- fecha_registro: el valor de "Tiempo de registro", en formato AAAA/MM/DD.
- genero: mirá la primera insignia debajo del nombre, la que tiene el símbolo de género y la edad. Si es rosa con el símbolo ♀, "femenino". Si es azul (celeste) con el símbolo ♂, "masculino". Si no se ve, "no se ve".
- Ignorá cualquier otro número: la edad (al lado del símbolo de género, por ejemplo "♂ 27"), la cantidad de miembros de la familia, los niveles (VIP3, Lv, etc.), el cumpleaños y otras fechas.

2) MI AGENCIA (tipo "agencia"): la pantalla titulada "Mi Agencia".
- agencia_nombre: el nombre de la agencia, el texto grande al lado de la foto (por ejemplo "US-TEAMNOVAS").
- agencia_id: el número que sigue a "ID de agencia:" (sin el punto final). La app siempre muestra un punto después de ese número y el ícono de copiar al lado (por ejemplo "ID de agencia: 9250."): es normal, no significa que esté cortado, y los IDs de agencia suelen tener pocos dígitos (4 es normal). Eso solo no es motivo para bajar la confianza.
- jefe_id: el número que está debajo de "ID de jefe de agencia".
- estado_solicitud: el título del estado que se ve en el centro, por ejemplo "Esperando aprobación", "Revisión fallida" o "Aprobado". Si en vez de eso dice que es miembro temporal y tiene que verificar el rostro (por ejemplo "Eres miembro temporal. Verifica tu rostro para ser host oficial."), copiá ese texto tal cual. Si la pantalla NO muestra ninguna solicitud (no aparece "Envíe su solicitud" ni un estado como "Esperando aprobación") y en cambio muestra el nombre o la foto de la persona como miembro, con botones como "Invitar a amigos a unirse" o "Contactar con el jefe de agencia", es porque YA ES MIEMBRO de la agencia: poné exactamente "Ya es miembro de la agencia".
- motivo_rechazo: si la solicitud fue rechazada (por ejemplo "Revisión fallida"), el texto en rojo que explica el motivo, tal cual aparece (por ejemplo "El Streamer ya tiene otras cuentas en la agencia"). Si no hay, vacío.
- fecha_solicitud: la fecha y hora debajo de "Envíe su solicitud", tal cual aparece.

3) SIN BOTÓN MI AGENCIA (tipo "sin_boton_agencia"): la pestaña "Yo" de Sugo (abajo está la barra con Inicio, Historia, Sala, Mensajes y Yo), con la lista del menú a la vista (Evento, Tienda, Mochila, Mi nivel, Invitar a amigos, Servicio en línea, Configuración). En esa lista, "Mi Agencia" siempre está justo debajo de "Evento". Si se ve "Evento" y justo debajo viene directamente otra opción (normalmente "Tienda"), sin "Mi Agencia" en el medio, es este tipo: a la persona no le aparece el botón. Si "Mi Agencia" aparece en la lista, o si no se ve "Evento" y lo que viene debajo, NO es este tipo (es "otro"). No completes ningún campo de texto.

Si es cualquier otra cosa, tipo "otro".
- es_sugo: solo para el tipo "otro". true si igual es una pantalla de la app Sugo (por ejemplo el inicio, la pestaña "Yo", el perfil sin la parte del ID, ajustes, una transmisión, el chat, una pantalla previa a "Mi Agencia"). false si no es de Sugo. Para "perfil", "agencia" y "sin_boton_agencia", true.

Reglas:
- Ignorá siempre la hora y la batería del celular (la barra de arriba).
- Copiá los números exactos, dígito por dígito, sin espacios.
- Completá solo los campos del tipo que corresponde. Los demás, y cualquier dato que no se vea o del que no estés seguro, dejalos vacíos (""). No adivines.
- confianza: "alta" solo si los números importantes (el ID en el perfil, el ID de agencia en Mi Agencia) se ven nítidos y completos y estás seguro de cada dígito. Si están borrosos, cortados o tapados, poné "media" o "baja".
- observacion: si algo no está bien, explicalo en una frase corta. Si está todo bien, dejala vacía."""

_CAMPOS_TEXTO = [
    "id_sugo", "nombre", "fecha_registro",
    "agencia_nombre", "agencia_id", "jefe_id", "estado_solicitud", "motivo_rechazo", "fecha_solicitud",
    "observacion",
]
ESQUEMA_CAPTURA = {
    "type": "object",
    "properties": {
        "tipo": {"type": "string", "enum": ["perfil", "agencia", "sin_boton_agencia", "otro"]},
        "confianza": {"type": "string", "enum": ["alta", "media", "baja"]},
        "genero": {"type": "string", "enum": ["femenino", "masculino", "no se ve"]},
        "es_sugo": {"type": "boolean"},
        **{campo: {"type": "string"} for campo in _CAMPOS_TEXTO},
    },
    "required": ["tipo", "confianza", "genero", "es_sugo", *_CAMPOS_TEXTO],
    "additionalProperties": False,
}


@dataclass
class Lectura:
    """
    Lo que se sacó de una captura.
    tipo: "perfil", "agencia", "otro" o "error" (no se pudo leer: falla de descarga o de la API).
    observacion: vacía si se leyó bien; si no, explica el problema (-> estado REVISAR).
    """
    tipo: str
    id_sugo: str = ""
    nombre: str = ""
    fecha_registro: str = ""
    agencia_nombre: str = ""
    agencia_id: str = ""
    jefe_id: str = ""
    estado_solicitud: str = ""
    motivo_rechazo: str = ""
    fecha_solicitud: str = ""
    observacion: str = ""
    es_sugo: bool = False  # solo para "otro": es otra pantalla de Sugo (no la que buscamos)
    es_mi_perfil: bool = False  # perfil con TU ID (el de la agencia), no el de ella

    @classmethod
    def error(cls, motivo: str) -> "Lectura":
        return cls(tipo="error", observacion=motivo)


async def leer_captura(imagen: bytes, tipo_archivo: str) -> Lectura:
    """Manda la imagen a Claude (solo en memoria, nunca se guarda en disco) y valida lo que devuelve."""
    # Las instrucciones van en "system" marcadas para la caché de Anthropic: son iguales en cada
    # captura, así que desde la segunda (dentro de unos minutos) se cobran a una décima parte.
    # La imagen, que cambia siempre, va después.
    respuesta = await _llamar(
        model=config.MODELO_IMAGENES,
        max_tokens=4000,
        system=[{"type": "text", "text": PROMPT_CAPTURA, "cache_control": {"type": "ephemeral"}}],
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {
                    "type": "base64",
                    "media_type": tipo_archivo,
                    "data": base64.standard_b64encode(imagen).decode("ascii"),
                }},
                {"type": "text", "text": "Analizá esta imagen siguiendo las instrucciones."},
            ],
        }],
        output_config={"format": {"type": "json_schema", "schema": ESQUEMA_CAPTURA}},
    )
    _anotar_uso(respuesta)
    if respuesta.stop_reason in ("refusal", "max_tokens"):
        log.warning("Claude no terminó la respuesta (stop_reason=%s)", respuesta.stop_reason)
        return Lectura.error("Claude no pudo leer la imagen")
    texto = next((bloque.text for bloque in respuesta.content if bloque.type == "text"), "")
    try:
        datos = json.loads(texto)
    except ValueError:
        return Lectura.error("Claude devolvió una respuesta inválida")

    if datos.get("tipo") == "perfil":
        return _validar_perfil(datos)
    if datos.get("tipo") == "agencia":
        return _validar_agencia(datos)
    if datos.get("tipo") == "sin_boton_agencia":
        # Pestaña "Yo" sin el botón Mi Agencia: cuenta como su captura de agencia, para revisar
        # (el botón se lo habilitan los admins de Sugo). Así el bot no se la sigue pidiendo.
        return Lectura(tipo="agencia", observacion=OBS_SIN_BOTON_AGENCIA, es_sugo=True)
    return Lectura(tipo="otro", observacion=datos.get("observacion", "").strip(),
                   es_sugo=datos.get("es_sugo") is True)


# Precio de Claude Haiku 5.5 en US$ por millón de tokens (para estimar el gasto en los logs).
PRECIO_ENTRADA, PRECIO_SALIDA = 0.10, 0.50
PRECIO_CACHE_LECTURA, PRECIO_CACHE_ESCRITURA = PRECIO_ENTRADA * 0.1, PRECIO_ENTRADA * 1.25


def _anotar_uso(respuesta) -> None:
    """Deja en los logs cuántos tokens usó la lectura y cuánto costó (para medir antes de optimizar)."""
    try:
        u = respuesta.usage
        leidos = getattr(u, "cache_read_input_tokens", 0) or 0
        escritos = getattr(u, "cache_creation_input_tokens", 0) or 0
        costo = (u.input_tokens * PRECIO_ENTRADA + leidos * PRECIO_CACHE_LECTURA
                 + escritos * PRECIO_CACHE_ESCRITURA + u.output_tokens * PRECIO_SALIDA) / 1_000_000
        log.info("IA: entrada %d, caché leída %d, caché escrita %d, salida %d -> US$ %.5f",
                 u.input_tokens, leidos, escritos, u.output_tokens, costo)
    except Exception:
        pass  # el registro nunca frena la lectura


def _solo_digitos(valor: str) -> str:
    return re.sub(r"[\s.\-]", "", valor or "")


def _problemas_comunes(datos: dict) -> list[str]:
    problemas = []
    if datos.get("confianza") != "alta":
        problemas.append(f"Confianza {datos.get('confianza', 'baja')}")
    if datos.get("observacion", "").strip():
        problemas.append(datos["observacion"].strip())
    return problemas


# Observación de la "captura de agencia" cuando mandó la pestaña "Yo" y no tiene el botón Mi Agencia.
OBS_SIN_BOTON_AGENCIA = "No le aparece el botón Mi Agencia (mandó la pestaña Yo): pedir a los admins de Sugo que se lo habiliten"


# Observación de un perfil donde no se ve el número de ID: el bot le pide la captura de nuevo.
OBS_SIN_ID = "No se encontró el ID"


def perfil_sin_id(obs_perfil: str) -> bool:
    """True si la observación del perfil es que no se ve el ID (y no, ej., un perfil masculino)."""
    return obs_perfil.startswith(OBS_SIN_ID)


def _validar_perfil(datos: dict) -> Lectura:
    problemas = []

    id_sugo = _solo_digitos(datos.get("id_sugo", ""))
    id_valido = re.fullmatch(r"\d{8,10}", id_sugo) is not None
    if not id_sugo:
        problemas.append(OBS_SIN_ID)
    elif not id_valido:
        problemas.append(f"El ID leído ({id_sugo}) no tiene 8 a 10 dígitos")
        id_sugo = ""
    elif id_sugo in config.IDS_EXCLUIDOS:
        # Mandó TU perfil, no el suyo: no se carga, el bot le pide el de ella.
        return Lectura(tipo="perfil", es_sugo=True, es_mi_perfil=True,
                       observacion=f"Mandó la captura del perfil de la agencia ({id_sugo}), no la suya")

    fecha = datos.get("fecha_registro", "").strip()
    if fecha and not re.fullmatch(r"\d{4}/\d{2}/\d{2}", fecha):
        problemas.append(f"Fecha de registro con formato raro ({fecha})")
        fecha = ""

    # Se registró como hombre: el ID sirve, pero hay que pedirle a Sugo el cambio de género.
    masculino = datos.get("genero") == "masculino"
    ok = id_valido and datos.get("confianza") == "alta" and not masculino
    if not ok:
        if masculino:
            problemas.insert(0, "PERFIL MASCULINO (♂ azul): hay que pedirle a Sugo el cambio de género")
        problemas += _problemas_comunes(datos)
    return Lectura(
        tipo="perfil",
        id_sugo=id_sugo,
        nombre=datos.get("nombre", "").strip()[:100],
        fecha_registro=fecha,
        observacion="" if ok else ". ".join(problemas),
    )


def _validar_agencia(datos: dict) -> Lectura:
    problemas = []

    agencia_id = _solo_digitos(datos.get("agencia_id", ""))
    if not re.fullmatch(r"\d{1,12}", agencia_id):
        problemas.append("No se ve bien el ID de agencia")
        agencia_id = ""

    jefe_id = _solo_digitos(datos.get("jefe_id", ""))
    if jefe_id and not jefe_id.isdigit():
        jefe_id = ""
    # Si el ID de agencia es el tuyo pero el jefe no coincide, algo raro hay: a revisar.
    if (agencia_id == config.AGENCIA_ID and config.AGENCIA_JEFE_ID
            and jefe_id and jefe_id != config.AGENCIA_JEFE_ID):
        problemas.append(f"El ID de agencia coincide pero el del jefe no ({jefe_id})")

    # Si el ID de agencia y el del jefe coinciden con los tuyos, la lectura es confiable
    # aunque Claude haya dudado (por ejemplo por el punto que la app pone después del ID).
    doble_coincidencia = (agencia_id == config.AGENCIA_ID and bool(config.AGENCIA_JEFE_ID)
                          and jefe_id == config.AGENCIA_JEFE_ID
                          and bool(datos.get("estado_solicitud", "").strip()))
    confiable = datos.get("confianza") == "alta" or doble_coincidencia
    ok = bool(agencia_id) and confiable and not problemas
    if not ok:
        problemas += _problemas_comunes(datos)
    return Lectura(
        tipo="agencia",
        agencia_nombre=datos.get("agencia_nombre", "").strip()[:100],
        agencia_id=agencia_id,
        jefe_id=jefe_id,
        estado_solicitud=datos.get("estado_solicitud", "").strip()[:100],
        motivo_rechazo=datos.get("motivo_rechazo", "").strip()[:200],
        fecha_solicitud=datos.get("fecha_solicitud", "").strip()[:30],
        observacion="" if ok else ". ".join(problemas),
    )
