"""
Servidor de la web de Supernovas (agenciasupernovas.com).

  • /         la página pública (carpeta "publico").
  • /admin    el panel de administración. Solo entran los usuarios que creás vos
              con crear_usuario.py: no hay forma de registrarse desde la web.
  • /consultas  donde las líderes ("chicas" en el código) cargan sus consultas y ven las respuestas.
              Sus cuentas las crea el equipo desde el panel (pestaña "Líderes"); cada una ve solo
              la pestaña Consultas y solo sus propias consultas. Un solo ingreso para todos.

Railway lo arranca con: python servidor.py
Para probarlo en tu PC:  python web/servidor.py  y entrá a http://localhost:8080
"""
import os
import sys

# Con varios hilos, la memoria de Python crece de más (cada hilo se reserva su propio espacio).
# Limitarlo a 2 espacios baja bastante el consumo sin perder velocidad. Tiene que estar definido
# antes de que arranque el programa: si no está, el servidor se vuelve a lanzar a sí mismo con eso.
if __name__ == "__main__" and "MALLOC_ARENA_MAX" not in os.environ:
    os.environ["MALLOC_ARENA_MAX"] = "2"
    os.execv(sys.executable, [sys.executable] + sys.argv)

import gzip
import hashlib
import json
import threading
import re
import secrets
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import (Flask, abort, flash, g, get_flashed_messages, jsonify, redirect, render_template, request,
                   session, url_for)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

import avisos_push
import capturas_tg
import consultas_web
import db
import estadisticas
import inventario_tiktok
import objetivo
import planilla_web


def _ahora_utc() -> datetime:
    """La hora actual en UTC, sin zona (así la guarda la base). Reemplaza a datetime.utcnow(), obsoleto."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


CARPETA = Path(__file__).resolve().parent
PUERTO = int(os.getenv("PORT", "8080"))          # Railway define PORT solo
EN_RAILWAY = bool(os.getenv("RAILWAY_ENVIRONMENT"))

# Intentos fallidos en 15 minutos: con 5 para un mismo usuario (desde una IP), ese usuario
# queda bloqueado ahí; con 20 desde una IP (probando distintos usuarios), se bloquea esa IP.
MAX_INTENTOS = 5
MAX_INTENTOS_IP = 20
# Y con 30 para un mismo usuario desde cualquier IP (alguien probando contraseñas desde muchas
# conexiones distintas), ese usuario queda bloqueado 15 minutos.
MAX_INTENTOS_USUARIO = 30
VENTANA_INTENTOS = 15 * 60
# La sesión dura hasta que cierres el navegador (no vence por tiempo). Ojo: si la web se
# reinicia (cuando se publica un cambio), hay que volver a ingresar.
LARGO_MAXIMO_CLAVE = 200        # contraseñas más largas ni se prueban (evita gastar CPU a propósito)
SIGUIENTE_VALIDO = re.compile(r"/admin(/[A-Za-z0-9_\-]+)*/?")  # a dónde se puede volver después de ingresar
# Registro con link de invitación: los dueños (ADMIN_USUARIOS) generan links de un solo uso desde
# "Usuarios" y quien lo abre elige su usuario y contraseña. Apagado = como siempre (solo crear_usuario.py).
REGISTRO_INVITACIONES = os.getenv("REGISTRO_INVITACIONES", "").strip().lower() in ("1", "true", "si", "sí", "on")
HORAS_INVITACION = 48
# Marca: la misma web sirve para otras agencias. Sin estas variables, queda como Supernovas.
MARCA = os.getenv("MARCA", "").strip() or "Supernovas"
CON_LOGO = os.getenv("MARCA_LOGO", "").strip().lower() not in ("0", "false", "no", "off")
# Página pública (inicio, privacidad, términos): son de Supernovas. Apagada = esas direcciones dan 404.
SITIO_PUBLICO = os.getenv("SITIO_PUBLICO", "").strip().lower() not in ("0", "false", "no", "off")
LARGO_MINIMO_CLAVE_REGISTRO = 10


def _clave_secreta() -> str:
    """
    Firma las cookies de sesión. Si está la variable ADMIN_SECRETO, se usa esa. Si no, la clave
    queda guardada en la base la primera vez y se reusa siempre: no depende de ninguna otra variable
    (antes salía de las credenciales de Google; se conserva ese valor para no cerrar sesiones).
    """
    clave = os.getenv("ADMIN_SECRETO", "").strip()
    if clave:
        return clave
    def nueva() -> str:
        base = os.getenv("GOOGLE_CREDENTIALS_JSON", "")
        if EN_RAILWAY and base:
            return hashlib.sha256(("panel-supernovas|" + base).encode()).hexdigest()
        return secrets.token_hex(32)
    try:
        return db.valor_config("secreto_cookies", nueva)
    except Exception as error:
        print(f"No pude leer la clave de las cookies de la base ({type(error).__name__}): uso una temporal",
              flush=True)
    archivo = CARPETA / ".secreto.local"
    if not EN_RAILWAY:
        if not archivo.exists():
            archivo.write_text(secrets.token_hex(32), encoding="utf-8")
        return archivo.read_text(encoding="utf-8").strip()
    return nueva()


def cargar_usuarios() -> dict[str, str]:
    """
    Usuarios habilitados: {"usuario": "contraseña cifrada"}.
    En Railway: variable ADMIN_USUARIOS (JSON). En tu PC: usuarios.local.json.
    Se lee en cada ingreso, así sumar o sacar a alguien no necesita reiniciar en local.
    """
    texto = os.getenv("ADMIN_USUARIOS", "").strip()
    if not texto:
        archivo = CARPETA / "usuarios.local.json"
        texto = archivo.read_text(encoding="utf-8") if archivo.exists() else "{}"
    try:
        usuarios = json.loads(texto)
    except json.JSONDecodeError:
        print("ADMIN_USUARIOS no es un JSON válido: nadie puede entrar", flush=True)
        return {}
    return {str(u).strip().lower(): str(h) for u, h in usuarios.items()}


def usuarios_del_panel() -> dict[str, str]:
    """Todos los que pueden entrar al panel: los dueños (ADMIN_USUARIOS) y los que se registraron con invitación."""
    duenos = cargar_usuarios()
    if not REGISTRO_INVITACIONES:
        return duenos
    try:
        registrados = db.usuarios_registrados()
    except Exception as error:
        print(f"No pude leer los usuarios registrados: {type(error).__name__}: {error}", flush=True)
        registrados = {}
    return {**registrados, **duenos}   # si se repite un nombre, vale el del dueño


def es_dueno(usuario: str | None) -> bool:
    """Los únicos que ven "Usuarios", invitan y sacan gente: los de ADMIN_USUARIOS y los registrados que un dueño
    marcó como dueños."""
    if not usuario:
        return False
    if usuario in cargar_usuarios():
        return True
    if not REGISTRO_INVITACIONES:
        return False
    try:
        return usuario in db.duenos_registrados()
    except Exception as error:
        print(f"No pude leer los dueños: {type(error).__name__}: {error}", flush=True)
        return False


app = Flask(__name__, static_folder=str(CARPETA / "publico"), static_url_path="",
            template_folder=str(CARPETA / "plantillas"))
app.config.update(
    SECRET_KEY=_clave_secreta(),
    SESSION_COOKIE_NAME="sn_sesion",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=EN_RAILWAY,      # en internet la cookie solo viaja con https
    MAX_CONTENT_LENGTH=32 * 1024,          # ningún formulario del panel necesita más
)

_fallos: dict[str, deque] = defaultdict(deque)   # "usuario|ip" o "ip" -> momentos de intentos fallidos
# Las sesiones del panel se guardan en la base (db.sesiones_panel): "Salir" la borra y la cookie deja
# de valer aunque alguien la haya copiado. Publicar un cambio ya no cierra la sesión de nadie.
_HASH_FALSO = generate_password_hash(secrets.token_hex(16))  # para que un usuario inexistente tarde lo mismo


def _ip() -> str:
    # En Railway, waitress toma la IP real del visitante del encabezado que agrega el proxy de Railway
    # (ver serve() abajo); un X-Forwarded-For inventado por el visitante no se tiene en cuenta.
    return request.remote_addr or ""


def _registrar_fallo(claves: list[str]) -> None:
    if len(_fallos) > 10_000:
        # Alguien está probando miles de usuarios/IPs: se olvidan solo los intentos viejos (borrar
        # todo le permitiría "resetear" los bloqueos a propósito).
        ahora = time.monotonic()
        for c in [c for c, t in _fallos.items() if not t or ahora - t[-1] > VENTANA_INTENTOS]:
            del _fallos[c]
    for c in claves:
        _fallos[c].append(time.monotonic())


def _usuario_de_la_sesion() -> str | None:
    if "usuario_sesion" in g:   # ya se averiguó en este mismo pedido
        return g.usuario_sesion
    sid = session.get("sid", "")
    try:
        usuario = db.usuario_de_sesion(sid) if sid else None
    except Exception as error:
        print(f"No pude leer la sesión: {type(error).__name__}: {error}", flush=True)
        usuario = None
    if usuario and usuario not in usuarios_del_panel():   # sacaste a esa persona
        db.borrar_sesion(sid)
        usuario = None
    g.usuario_sesion = usuario
    return usuario


def _bloqueado(clave: str) -> bool:
    intentos = _fallos[clave]
    while intentos and time.monotonic() - intentos[0] > VENTANA_INTENTOS:
        intentos.popleft()
    limite = MAX_INTENTOS_USUARIO if clave.endswith("|*") else MAX_INTENTOS if "|" in clave else MAX_INTENTOS_IP
    return len(intentos) >= limite


def _token_csrf() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _csrf_valido() -> bool:
    enviado = request.form.get("csrf", "")
    return bool(enviado) and secrets.compare_digest(enviado, session.get("csrf", ""))


app.jinja_env.globals["csrf"] = _token_csrf
app.jinja_env.globals["marca"] = MARCA
app.jinja_env.globals["con_logo"] = CON_LOGO
# El nombre en la barra: Supernovas con su estilo de siempre; otra marca, tal cual.
app.jinja_env.globals["marca_barra"] = (Markup("SUPER<b>NOVAS</b>") if MARCA == "Supernovas" else MARCA)
app.jinja_env.globals["ver_usuarios"] = lambda: REGISTRO_INVITACIONES and es_dueno(_usuario_de_la_sesion())


def requiere_ingreso(vista):
    @wraps(vista)
    def envuelta(*args, **kwargs):
        if not _usuario_de_la_sesion():
            session.pop("sid", None)
            if _chica_de_la_sesion():   # una chica: solo tiene su página de consultas
                if _es_fetch() or request.method == "POST":
                    return jsonify(ok=False, mensaje="No tenés acceso a esto."), 403
                return redirect(url_for("mis_consultas"))
            return redirect(url_for("ingresar", siguiente=request.path))
        return vista(*args, **kwargs)
    return envuelta


@app.after_request
def cabeceras(respuesta):
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    respuesta.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    respuesta.headers["X-Frame-Options"] = "SAMEORIGIN"
    respuesta.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
        "frame-ancestors 'self'; base-uri 'none'; object-src 'none'")
    if EN_RAILWAY:
        respuesta.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.path.startswith(("/admin", "/consultas")):
        respuesta.headers["Cache-Control"] = "no-store"
        respuesta.headers["X-Robots-Tag"] = "noindex, nofollow"
    elif request.path.startswith("/img/"):
        respuesta.headers["Cache-Control"] = "public, max-age=86400"
    else:
        respuesta.headers["Cache-Control"] = "no-cache"
    return _comprimir(respuesta)


TIPOS_COMPRIMIBLES = ("text/html", "application/json", "text/css", "application/javascript", "text/javascript")


def _comprimir(respuesta):
    """HTML y JSON viajan comprimidos con gzip: pesan unas 5 a 10 veces menos."""
    if (respuesta.direct_passthrough or respuesta.status_code < 200 or respuesta.status_code >= 300
            or "gzip" not in request.headers.get("Accept-Encoding", "")
            or "Content-Encoding" in respuesta.headers
            or not respuesta.mimetype.startswith(TIPOS_COMPRIMIBLES)):
        return respuesta
    datos = respuesta.get_data()
    if len(datos) < 1000:
        return respuesta
    respuesta.set_data(gzip.compress(datos, compresslevel=6))
    respuesta.headers["Content-Encoding"] = "gzip"
    respuesta.headers["Vary"] = "Accept-Encoding"
    return respuesta


# ---------------------------------------------------------------------
# Página pública
# ---------------------------------------------------------------------

# ---------------------------------------------------------------------
# Consultas: viven en la base (ya no hay planilla ni grupo de Telegram)
# ---------------------------------------------------------------------
def _mantenimiento() -> None:
    """Cada hora borra las consultas de hace más de 15 días (los totales quedan) y las sesiones vencidas."""
    while True:
        try:
            db.borrar_consultas_viejas()
            db.borrar_sesiones_vencidas()
            if REGISTRO_INVITACIONES:
                db.borrar_invitaciones_viejas()
        except Exception as error:
            print(f"Mantenimiento: {type(error).__name__}: {error}", flush=True)
        time.sleep(3600)


# Visitas a la página pública: se cuentan en memoria (sin cookies ni datos personales) y cada
# 5 minutos se suman a la pestaña "Visitas" de la planilla del mes.
_visitas: dict[str, Counter] = defaultdict(Counter)   # "dd/mm/aaaa" -> contadores
_candado_visitas = threading.Lock()
ES_ROBOT = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|whatsapp|telegrambot|slurp|curl|python|wget|health|railway|monitor|uptime", re.I)


def _origen_visita(agente: str) -> str:
    if re.search(r"musical_ly|TikTok|Bytedance|trill_|ultralite", agente, re.I):
        return "tiktok"
    if re.search(r"Instagram|FBAN|FBAV|FB_IAB", agente):
        return "instagram"
    return "otros"


def _sumar(evento: str) -> None:
    dia = datetime.now(planilla_web.ZONA).strftime("%d/%m/%Y")
    with _candado_visitas:
        _visitas[dia][evento] += 1


def _guardar_visitas() -> None:
    while True:
        time.sleep(300)
        with _candado_visitas:
            pendientes = {dia: dict(c) for dia, c in _visitas.items() if c}
            _visitas.clear()
        if not pendientes:
            continue
        try:
            db.sumar_visitas(pendientes)
        except Exception as error:  # se devuelven para el próximo intento
            print(f"No pude guardar las visitas: {type(error).__name__}: {error}", flush=True)
            with _candado_visitas:
                for dia, contadores in pendientes.items():
                    _visitas[dia].update(contadores)


@app.get("/")
def inicio():
    if not SITIO_PUBLICO:
        abort(404)
    agente = request.headers.get("User-Agent", "")
    if not ES_ROBOT.search(agente) and request.method == "GET":
        _sumar("visitas")
        _sumar(_origen_visita(agente))
        _sumar("celular" if re.search(r"Mobi|Android|iPhone", agente) else "compu")
    return app.response_class(_PAGINA_PUBLICA, mimetype="text/html")  # así sale comprimida


_PAGINA_PUBLICA = (CARPETA / "publico" / "index.html").read_bytes()   # cambia solo al publicar
_PAGINA_PRIVACIDAD = (CARPETA / "publico" / "privacidad.html").read_bytes()
_PAGINA_TERMINOS = (CARPETA / "publico" / "terminos.html").read_bytes()


@app.get("/privacidad")
def privacidad():
    if not SITIO_PUBLICO:
        abort(404)
    return app.response_class(_PAGINA_PRIVACIDAD, mimetype="text/html")


@app.get("/terminos")
def terminos():
    if not SITIO_PUBLICO:
        abort(404)
    return app.response_class(_PAGINA_TERMINOS, mimetype="text/html")


MINUTOS_SIN_LATIDO = 10   # el bot revisa cada 2 minutos: 10 sin noticias es que está caído o trabado


@app.get("/salud")
def salud():
    """
    Para un monitor externo (ej. UptimeRobot): 200 si la web, la base y el bot andan; 503 si algo falla.
    No muestra datos de nadie.
    """
    estado = {"web": "ok"}
    try:
        estado["base"] = "ok" if db.base_responde() else "falla"
        segundos = db.segundos_desde_latido("bot")
        estado["bot"] = ("sin datos todavía" if segundos is None else
                         "ok" if segundos < MINUTOS_SIN_LATIDO * 60 else f"sin noticias hace {int(segundos // 60)} min")
    except Exception as error:
        print(f"/salud: la base no responde ({type(error).__name__}: {error})", flush=True)
        estado["base"] = "falla"
    sano = estado.get("base") == "ok" and estado.get("bot") in ("ok", "sin datos todavía")
    return jsonify(ok=sano, **estado), (200 if sano else 503)


@app.post("/v")
def clic():
    """La página avisa cuando alguien toca un botón de Telegram (sin datos personales)."""
    opcion = request.args.get("o", "")
    # "video" es el nombre nuevo de la opción de videollamadas ("adultos" queda por páginas viejas en caché).
    campo = {"safe": "clic_safe", "video": "clic_adultos", "adultos": "clic_adultos"}.get(opcion)
    if campo and not ES_ROBOT.search(request.headers.get("User-Agent", "")):
        _sumar(campo)
    return ("", 204)


# ---------------------------------------------------------------------
# Paginado: las tablas del panel se mandan de a una página (filtro, búsqueda y orden se hacen acá),
# y si la página no cambió desde la última vez, no se vuelve a mandar.
# ---------------------------------------------------------------------
POR_PAGINA = 50


def _vista_pedida() -> dict:
    """Filtro, búsqueda, orden y página que pide la tabla (en la dirección o en la actualización)."""
    try:
        pagina = max(1, int(request.args.get("pagina", "1")))
    except ValueError:
        pagina = 1
    return {"filtro": request.args.get("filtro", "")[:20], "q": request.args.get("q", "").strip()[:100],
            "orden": "viejas" if request.args.get("orden") == "viejas" else "nuevas", "pagina": pagina}


def _paginar(filas: list[dict], vista: dict, grupo, texto) -> tuple[list[dict], dict]:
    """Las filas vienen de la más nueva a la más vieja. Devuelve (filas de esta página, datos del paginado)."""
    filtro, buscado = vista["filtro"], vista["q"].lower()
    elegidas = [f for f in filas
                if (not filtro or (f["es_hoy"] if filtro == "hoy" else grupo(f) == filtro))
                and (not buscado or buscado in texto(f))]
    if vista["orden"] == "viejas":
        elegidas.reverse()
    total = len(elegidas)
    paginas = max(1, -(-total // POR_PAGINA))
    pagina = min(vista["pagina"], paginas)
    desde = (pagina - 1) * POR_PAGINA
    return elegidas[desde:desde + POR_PAGINA], {
        "pagina": pagina, "paginas": paginas, "total": total, "todas": len(filas),
        "desde": desde + 1 if total else 0, "hasta": min(desde + POR_PAGINA, total)}


def _firma_pagina(*partes) -> str:
    return hashlib.sha1(json.dumps(partes, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def _grupo_alta(f: dict) -> str:
    return ("descartada" if f.get("descartada") else "alta" if f["alta"] else "ok" if f["estado"] == "OK" else
            "incompleto" if f["estado"] == "INCOMPLETO" else "revisar")


def _grupo_consulta(f: dict) -> str:
    return {"RESUELTA": "resuelta", "ERROR": "error", "DESCARTADA": "descartada"}.get(
        f["estado"], "esperando" if f["esperando"] else "pendiente")


def _texto_consulta(f: dict) -> str:
    return f"{f['nombre_telegram']} {f['usuario_telegram']} {f['id_sugo']} {f['consulta']} {f.get('familia', '')}".lower()


def _filas_consultas() -> tuple[list[dict], str]:
    try:
        este_mes, mes_pasado = consultas_web.pestanas()
        filas = db.leer_consultas([este_mes, mes_pasado])
    except Exception as error:
        print(f"No pude leer las consultas: {type(error).__name__}: {error}", flush=True)
        return [], "No pude leer las consultas. Se vuelve a intentar sola en un rato."
    hoy = datetime.now(planilla_web.ZONA).strftime("%d/%m/%Y")
    for f in filas:
        f["es_hoy"] = f["fecha_hora"].startswith(hoy)
        f["hora"] = f["fecha_hora"][11:16]
        f["dia"] = f["fecha_hora"][:5]
        f["esperando"] = f["estado"] == "PENDIENTE" and bool(f["respuesta"])
    _marcar_repetidas(filas)
    return filas, ""


def _marcar_repetidas(filas: list[dict]) -> None:
    """A cada consulta le agrega las OTRAS consultas del mismo ID de Sugo que todavía están en la base
    (las de más de 15 días se borran), para ver en el panel que esa chica ya se revisó y qué se respondió."""
    por_id: dict[str, list[dict]] = {}
    for f in filas:   # vienen de la más nueva a la más vieja
        id_sugo = (f.get("id_sugo") or "").strip()
        if id_sugo:
            por_id.setdefault(id_sugo, []).append(f)
    for f in filas:
        id_sugo = (f.get("id_sugo") or "").strip()
        f["otras"] = [{"fecha": o["fecha_hora"][:16], "quien": o["nombre_telegram"] or "(sin nombre)",
                       "familia": o.get("familia", ""),
                       "consulta": o["consulta"], "estado": o["estado"], "respuesta": o["respuesta"],
                       "esperando": o["esperando"]}
                      for o in por_id.get(id_sugo, []) if o is not f] if id_sugo else []


def _atendidas() -> dict:
    """Consultas atendidas este mes y el anterior (de los totales por día, que no se borran)."""
    try:
        este_mes, mes_pasado = consultas_web.pestanas()
        dias = db.totales_consultas(mes_pasado + "-01")
    except Exception as error:
        print(f"No pude leer los totales de consultas: {type(error).__name__}: {error}", flush=True)
        return {"atendidas_mes": "—", "atendidas_mes_pasado": "—"}
    def suma(mes):
        return sum(d["resueltas"] for dia, d in dias.items() if dia.startswith(mes))
    return {"atendidas_mes": suma(este_mes), "atendidas_mes_pasado": suma(mes_pasado)}


def _resumen_consultas(filas: list[dict]) -> dict:
    return {**_atendidas(),
        "pendientes": sum(1 for f in filas if f["estado"] == "PENDIENTE" and not f["respuesta"]),
        "descartadas": sum(1 for f in filas if f["estado"] == "DESCARTADA"),
        "hoy": sum(1 for f in filas if f["es_hoy"]),
        "resueltas": sum(1 for f in filas if f["estado"] == "RESUELTA"),
        "error": sum(1 for f in filas if f["estado"] == "ERROR"),
    }


def _tabla_consultas() -> dict:
    """La página pedida de consultas, lista para la plantilla o para mandar como JSON."""
    filas, error = _filas_consultas()
    vista = _vista_pedida()
    pagina, paginado = _paginar(filas, vista, _grupo_consulta, _texto_consulta)
    for f in pagina:
        f["grupo"] = _grupo_consulta(f)
    html = render_template("_consultas_filas.html", filas=pagina)
    resumen = _resumen_consultas(filas)
    return {"html": html, "resumen": resumen, "paginado": paginado, "vista": vista, "error": error,
            "firma": _firma_pagina(html, resumen, paginado),
            "actualizado": datetime.now(planilla_web.ZONA).strftime("%H:%M:%S")}


@app.get("/admin/consultas")
@requiere_ingreso
def consultas_panel():
    t = _tabla_consultas()
    return render_template("consultas.html", usuario=_usuario_de_la_sesion(), seccion="consultas",
                           dias_consultas=db.DIAS_CONSULTAS, **t)


@app.get("/admin/consultas/tabla")
@requiere_ingreso
def consultas_tabla():
    t = _tabla_consultas()
    if t["error"] or request.args.get("firma") == t["firma"]:  # nada nuevo: no se manda la tabla
        return jsonify(sin_cambios=True, error=t["error"], actualizado=t["actualizado"])
    del t["vista"]
    return jsonify(**t)


@app.post("/admin/consultas/responder")
@requiere_ingreso
def consultas_responder():
    """Guarda la respuesta: la líder la ve en su página (y le llega un aviso al celular)."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: no se mandó nada. Probá de nuevo.")
    respuesta = request.form.get("respuesta", "").strip()
    if not respuesta:
        return jsonify(ok=False, mensaje="Escribí una respuesta.")
    try:
        pestana = request.form.get("pestana", "")
        numero = int(request.form.get("fila", ""))
        if pestana not in consultas_web.pestanas():
            raise ValueError("Esa consulta no es de este mes ni del anterior.")
        respondido = datetime.now(planilla_web.ZONA).strftime("%d/%m/%Y %H:%M:%S")
        de_quien = db.responder_consulta(pestana, numero, request.form.get("id_sugo", ""), respuesta[:3500],
                                         respondido)
    except ValueError as error:
        return jsonify(ok=False, mensaje=str(error) or "Dato inválido.")
    except Exception as error:
        print(f"No pude responder la consulta: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude guardar la respuesta. Probá de nuevo en un rato.")
    print(f"Panel: {usuario} respondió la consulta de la fila {numero} ({pestana})", flush=True)
    try:   # se le avisa al celular (agrupado, sin llenarla de avisos)
        if consultas_web.es_de_la_web(de_quien):
            avisos.encolar(de_quien[len(consultas_web.PREFIJO_WEB):])
    except Exception as error:
        print(f"Avisos: no pude anotar el aviso ({type(error).__name__}: {error})", flush=True)
    return jsonify(ok=True, mensaje="Respuesta guardada: ya le aparece en su página.")


@app.post("/admin/consultas/editar")
@requiere_ingreso
def consultas_editar():
    """Corrige una respuesta ya enviada: la líder ve el texto nuevo en su página (sin aviso nuevo al celular)."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: no se cambió nada. Probá de nuevo.")
    respuesta = request.form.get("respuesta", "").strip()
    if not respuesta:
        return jsonify(ok=False, mensaje="La respuesta no puede quedar vacía.")
    try:
        pestana = request.form.get("pestana", "")
        numero = int(request.form.get("fila", ""))
        if pestana not in consultas_web.pestanas():
            raise ValueError("Esa consulta no es de este mes ni del anterior.")
        db.editar_respuesta_consulta(pestana, numero, request.form.get("id_sugo", ""),
                                     request.form.get("original", ""), respuesta[:3500])
    except ValueError as error:
        return jsonify(ok=False, mensaje=str(error) or "Dato inválido.")
    except Exception as error:
        print(f"No pude editar la respuesta: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude guardar el cambio. Probá de nuevo en un rato.")
    print(f"Panel: {usuario} editó la respuesta de la fila {numero} ({pestana})", flush=True)
    return jsonify(ok=True, mensaje="Respuesta corregida: ya le aparece así en su página.")


@app.post("/admin/consultas/descartar")
@requiere_ingreso
def consultas_descartar():
    """Consulta repetida: queda DESCARTADA (no se borra la fila) y el bot no hace nada con ella."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: no se cambió nada. Probá de nuevo.")
    try:
        pestana = request.form.get("pestana", "")
        numero = int(request.form.get("fila", ""))
        if pestana not in consultas_web.pestanas():
            raise ValueError("Esa consulta no es de este mes ni del anterior.")
        db.cambiar_estado_consulta(pestana, numero, request.form.get("id_sugo", ""), "PENDIENTE", "DESCARTADA")
    except ValueError as error:
        return jsonify(ok=False, mensaje=str(error) or "Dato inválido.")
    except Exception as error:
        print(f"No pude descartar la consulta: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude guardar el cambio. Probá de nuevo en un rato.")
    print(f"Panel: {usuario} descartó la consulta de la fila {numero} ({pestana})", flush=True)
    return jsonify(ok=True, mensaje="Consulta descartada.")


@app.post("/admin/consultas/restaurar")
@requiere_ingreso
def consultas_restaurar():
    """Deshace "Descartar": la consulta vuelve a pendiente."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: no se cambió nada. Probá de nuevo.")
    try:
        pestana = request.form.get("pestana", "")
        numero = int(request.form.get("fila", ""))
        if pestana not in consultas_web.pestanas():
            raise ValueError("Esa consulta no es de este mes ni del anterior.")
        db.cambiar_estado_consulta(pestana, numero, request.form.get("id_sugo", ""), "DESCARTADA", "PENDIENTE")
    except ValueError as error:
        return jsonify(ok=False, mensaje=str(error) or "Dato inválido.")
    except Exception as error:
        print(f"No pude restaurar la consulta: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude guardar el cambio. Probá de nuevo en un rato.")
    print(f"Panel: {usuario} volvió a pendiente la consulta de la fila {numero} ({pestana})", flush=True)
    return jsonify(ok=True, mensaje="La consulta volvió a pendientes.")


@app.get("/admin/estadisticas")
@requiere_ingreso
def estadisticas_panel():
    error, datos = "", None
    try:
        datos = estadisticas.calcular()
    except Exception as e:
        print(f"No pude calcular las estadísticas: {type(e).__name__}: {e}", flush=True)
        error = "No pude calcular las estadísticas. Probá en un rato."
    return render_template("estadisticas.html", usuario=_usuario_de_la_sesion(), seccion="estadisticas",
                           e=datos or estadisticas.vacio(), error=error)


MAX_ARCHIVO_HISTORIAL = 20 * 1024 * 1024      # el .json.gz que arma armar_historial.py pesa ~1 MB
MAX_HISTORIAL_DESCOMPRIMIDO = 100 * 1024 * 1024


def _pagina_historial(error: str = "", aviso: str = ""):
    buscado = request.args.get("q", "").strip()[:60]
    resultados, resumen = [], {"chats": 0, "con_alta": 0, "ids": 0}
    try:
        resumen = db.resumen_historial()
        resultados = db.buscar_historial(buscado) if buscado else []
    except Exception as e:
        print(f"No pude leer el historial: {type(e).__name__}: {e}", flush=True)
        error = error or "No pude leer el historial. Probá en un rato."
    for r in resultados:
        for campo in ("primer_mensaje", "ultimo_mensaje", "fecha_alta"):
            v = r[campo]
            r[campo] = f"{v[8:10]}/{v[5:7]}/{v[0:4]}" if len(v) >= 10 else ""
    return render_template("historial.html", usuario=_usuario_de_la_sesion(), seccion="historial",
                           buscado=buscado, resultados=resultados, resumen=resumen, error=error, aviso=aviso)


@app.get("/admin/historial")
@requiere_ingreso
def historial_panel():
    return _pagina_historial()


def _leer_archivo_historial(archivo) -> tuple[list[dict], list[dict]]:
    """Lee el .json.gz de armar_historial.py. Lanza ValueError con un mensaje para mostrar si no sirve."""
    try:
        with gzip.GzipFile(fileobj=archivo.stream) as gz:
            crudo = gz.read(MAX_HISTORIAL_DESCOMPRIMIDO + 1)
        datos = json.loads(crudo)
    except Exception:
        raise ValueError("El archivo no es el historial (tiene que ser el historial.json.gz que armó la PC).")
    if len(crudo) > MAX_HISTORIAL_DESCOMPRIMIDO or not isinstance(datos, dict) or datos.get("version") != 1:
        raise ValueError("El archivo no es el historial (tiene que ser el historial.json.gz que armó la PC).")
    try:
        chats = [{"id_telegram": str(c[0])[:20], "nombre": str(c[1] or "")[:200], "primer_mensaje": str(c[2] or "")[:19],
                  "ultimo_mensaje": str(c[3] or "")[:19], "fecha_alta": str(c[4] or "")[:19]} for c in datos["chats"]]
        ids = [{"id_sugo": str(i[0])[:12], "id_telegram": str(i[1])[:20], "fecha": str(i[2] or "")[:19]}
               for i in datos["ids"]]
    except Exception:
        raise ValueError("El archivo del historial está incompleto o dañado.")
    if not chats:
        raise ValueError("El archivo del historial no tiene ningún chat.")
    return chats, ids


@app.post("/admin/historial/cargar")
@requiere_ingreso
def historial_cargar():
    request.max_content_length = MAX_ARCHIVO_HISTORIAL   # el resto del panel sigue con el límite chico
    if not _csrf_valido():
        return _pagina_historial(error="La página había vencido: no se cargó nada. Probá de nuevo.")
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename:
        return _pagina_historial(error="Elegí el archivo historial.json.gz.")
    try:
        chats, ids = _leer_archivo_historial(archivo)
        db.cargar_historial(chats, ids)
    except ValueError as e:
        return _pagina_historial(error=str(e))
    except Exception as e:
        print(f"No pude cargar el historial: {type(e).__name__}: {e}", flush=True)
        return _pagina_historial(error="No pude guardar el historial en la base. No se cambió nada.")
    print(f"Panel: {_usuario_de_la_sesion()} cargó el historial ({len(chats)} chats, {len(ids)} IDs)", flush=True)
    return _pagina_historial(aviso=f"Historial cargado: {len(chats)} chats y {len(ids)} IDs de Sugo.")


@app.get("/admin/trafico")
@requiere_ingreso
def trafico():
    dias, error = [], ""
    try:
        dias = db.leer_visitas()
    except Exception as e:
        print(f"No pude leer las visitas: {type(e).__name__}: {e}", flush=True)
        error = "No pude leer las visitas. Probá en un rato."
    # Se suma lo que todavía está en memoria (lo de los últimos 5 minutos).
    with _candado_visitas:
        en_memoria = {dia: dict(c) for dia, c in _visitas.items()}
    por_dia = {d["dia"]: d for d in dias}
    for dia, c in en_memoria.items():
        fila = por_dia.setdefault(dia, {"dia": dia, **{k: 0 for k in planilla_web.CAMPOS_VISITAS}})
        for k, v in c.items():
            if k in fila:
                fila[k] += v
    dias = sorted(por_dia.values(), key=lambda d: datetime.strptime(d["dia"], "%d/%m/%Y"))[-14:]
    hoy = datetime.now(planilla_web.ZONA).strftime("%d/%m/%Y")
    total = {k: sum(d[k] for d in dias) for k in planilla_web.CAMPOS_VISITAS}
    maximo = max([d["visitas"] for d in dias] + [1])
    return render_template("trafico.html", usuario=_usuario_de_la_sesion(), seccion="trafico", dias=dias,
                           hoy=next((d for d in dias if d["dia"] == hoy), None), total=total, maximo=maximo,
                           error=error)


# ---------------------------------------------------------------------
# Inventario de cuentas de TikTok (solo el equipo)
# ---------------------------------------------------------------------
def _hoy():
    return datetime.now(planilla_web.ZONA).date()


def _numero(campo: str) -> int | None:
    valor = request.form.get(campo, "").strip()
    return int(valor) if valor.isdigit() else None


@app.get("/admin/tiktok")
@requiere_ingreso
def tiktok_panel():
    error, cuentas, restricciones = "", [], []
    try:
        cuentas, restricciones = db.tiktok_cuentas_todas(), db.tiktok_restricciones_de()
    except Exception as e:
        print(f"No pude leer el inventario de TikTok: {type(e).__name__}: {e}", flush=True)
        error = "No pude leer el inventario. Probá en un rato."
    return render_template("tiktok.html", usuario=_usuario_de_la_sesion(), seccion="tiktok", error=error,
                           cuentas=cuentas, restricciones=restricciones,
                           t=inventario_tiktok.tablero(cuentas, restricciones, _hoy()), it=inventario_tiktok)


def _ficha_tiktok(cuenta: dict | None, error: str = "", form_cuenta: dict | None = None,
                  form_restriccion: dict | None = None, status: int = 200):
    restricciones = db.tiktok_restricciones_de(cuenta["id"]) if cuenta and cuenta.get("id") else []
    return render_template("tiktok_cuenta.html", usuario=_usuario_de_la_sesion(), seccion="tiktok", error=error,
                           cuenta=cuenta, f=form_cuenta or cuenta or {}, restricciones=restricciones,
                           fr=form_restriccion, hoy=_hoy().isoformat(), it=inventario_tiktok), status


@app.get("/admin/tiktok/nueva")
@requiere_ingreso
def tiktok_nueva():
    return _ficha_tiktok(None, form_cuenta={"estado": "activa"})


@app.get("/admin/tiktok/cuenta/<int:id_cuenta>")
@requiere_ingreso
def tiktok_ficha(id_cuenta):
    cuenta = db.tiktok_cuenta(id_cuenta)
    if not cuenta:
        flash("Esa cuenta ya no existe.", "error")
        return redirect(url_for("tiktok_panel"))
    return _ficha_tiktok(cuenta)


@app.post("/admin/tiktok/cuenta")
@requiere_ingreso
def tiktok_guardar_cuenta():
    id_cuenta = _numero("id")
    cuenta = db.tiktok_cuenta(id_cuenta) if id_cuenta else None
    if id_cuenta and not cuenta:
        flash("Esa cuenta ya no existe.", "error")
        return redirect(url_for("tiktok_panel"))
    if not _csrf_valido():
        return _ficha_tiktok(cuenta, "La página había vencido: no se guardó nada. Probá de nuevo.",
                             form_cuenta=request.form.to_dict(), status=400)
    try:
        datos = inventario_tiktok.leer_cuenta(request.form)
        id_cuenta = db.tiktok_guardar_cuenta(id_cuenta, datos, _usuario_de_la_sesion())
    except ValueError as e:
        return _ficha_tiktok(cuenta, str(e), form_cuenta=request.form.to_dict(), status=400)
    print(f"Panel: {_usuario_de_la_sesion()} {'cambió' if cuenta else 'agregó'} la cuenta de TikTok "
          f"@{datos['usuario']}", flush=True)
    flash(f"Cuenta @{datos['usuario']} guardada.", "ok")
    return redirect(url_for("tiktok_ficha", id_cuenta=id_cuenta))


@app.post("/admin/tiktok/cuenta/borrar")
@requiere_ingreso
def tiktok_borrar_cuenta():
    cuenta = db.tiktok_cuenta(_numero("id") or 0)
    if not _csrf_valido() or not cuenta:
        flash("No se borró nada (la página había vencido o la cuenta ya no existe).", "error")
        return redirect(url_for("tiktok_panel"))
    db.tiktok_borrar_cuenta(cuenta["id"])
    print(f"Panel: {_usuario_de_la_sesion()} borró la cuenta de TikTok @{cuenta['usuario']}", flush=True)
    flash(f"Cuenta @{cuenta['usuario']} borrada, con sus restricciones.", "ok")
    return redirect(url_for("tiktok_panel"))


@app.post("/admin/tiktok/restriccion")
@requiere_ingreso
def tiktok_guardar_restriccion():
    cuenta = db.tiktok_cuenta(_numero("cuenta") or 0)
    if not cuenta:
        flash("Esa cuenta ya no existe.", "error")
        return redirect(url_for("tiktok_panel"))
    form = request.form.to_dict()
    if not _csrf_valido():
        return _ficha_tiktok(cuenta, "La página había vencido: no se guardó nada. Probá de nuevo.",
                             form_restriccion=form, status=400)
    try:
        datos = inventario_tiktok.leer_restriccion(request.form, _hoy())
        db.tiktok_guardar_restriccion(_numero("id"), cuenta["id"], datos, _usuario_de_la_sesion())
    except ValueError as e:
        return _ficha_tiktok(cuenta, str(e), form_restriccion=form, status=400)
    flash("Restricción guardada.", "ok")
    return redirect(url_for("tiktok_ficha", id_cuenta=cuenta["id"]) + "#restricciones")


@app.post("/admin/tiktok/restriccion/borrar")
@requiere_ingreso
def tiktok_borrar_restriccion():
    cuenta = db.tiktok_cuenta(_numero("cuenta") or 0)
    if not cuenta:
        flash("Esa cuenta ya no existe.", "error")
        return redirect(url_for("tiktok_panel"))
    if not _csrf_valido():
        flash("La página había vencido: no se borró nada. Probá de nuevo.", "error")
    else:
        db.tiktok_borrar_restriccion(_numero("id") or 0, cuenta["id"])
        flash("Restricción borrada.", "ok")
    return redirect(url_for("tiktok_ficha", id_cuenta=cuenta["id"]) + "#restricciones")


@app.get("/admin/tiktok/exportar/<que>.csv")
@requiere_ingreso
def tiktok_exportar(que):
    cuentas, restricciones = db.tiktok_cuentas_todas(), db.tiktok_restricciones_de()
    if que == "cuentas":
        texto = inventario_tiktok.csv_cuentas(cuentas, inventario_tiktok.tablero(cuentas, restricciones, _hoy()))
    elif que == "restricciones":
        texto = inventario_tiktok.csv_restricciones(restricciones)
    else:
        abort(404)
    nombre = f"tiktok-{que}-{_hoy().isoformat()}.csv"
    return app.response_class(texto.encode("utf-8"), mimetype="text/csv",
                              headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ---------------------------------------------------------------------
# Administración
# ---------------------------------------------------------------------

@app.route("/admin/ingresar", methods=["GET", "POST"])
def ingresar():
    return _ingreso_comun(para_chicas=False)


def _ingreso_comun(para_chicas: bool):
    """
    Un solo ingreso para todos: si el usuario es del equipo entra al panel; si es una chica,
    entra a su página de consultas. Da igual por qué enlace llegó.
    """
    if request.method == "GET":
        if _usuario_de_la_sesion():
            return redirect(url_for("consultas_panel") if para_chicas else url_for("panel"))
        if _chica_de_la_sesion():
            return redirect(url_for("mis_consultas"))
    error = ""
    siguiente = request.values.get("siguiente", "")
    if not SIGUIENTE_VALIDO.fullmatch(siguiente):  # solo rutas del panel: nada de otros sitios ni caracteres raros
        siguiente = url_for("consultas_panel") if para_chicas else url_for("panel")
    if request.method == "POST" and not _csrf_valido():
        # Página vieja (por ejemplo, abierta antes de que se reiniciara la web): se muestra de nuevo.
        error = "La página había vencido. Ingresá de nuevo."
    elif request.method == "POST":
        usuario = request.form.get("usuario", "").strip().lower()[:40]
        clave = request.form.get("clave", "")
        ip = _ip()
        claves_bloqueo = [f"{usuario}|{ip}", ip, f"{usuario}|*"]
        if any(_bloqueado(c) for c in claves_bloqueo):
            error = "Demasiados intentos. Esperá 15 minutos y probá de nuevo."
        else:
            larga = len(clave) > LARGO_MAXIMO_CLAVE
            cifrada = usuarios_del_panel().get(usuario)
            if cifrada:  # del equipo
                if not larga and check_password_hash(cifrada, clave):
                    _fallos.pop(claves_bloqueo[0], None)
                    _cerrar_sesiones()
                    session.permanent = False  # cookie de sesión: se borra al cerrar el navegador
                    sid = secrets.token_urlsafe(32)
                    db.crear_sesion(sid, usuario)
                    session["sid"] = sid
                    g.pop("usuario_sesion", None)
                    print(f"Ingreso al panel: {usuario}", flush=True)
                    return redirect(siguiente)
            else:        # ¿una chica?
                usuario_chica = usuario.replace(" ", "")
                try:
                    cuenta = db.chica(usuario_chica)
                except Exception as e:
                    print(f"No pude leer la cuenta: {type(e).__name__}: {e}", flush=True)
                    cuenta = None
                cifrada_chica = cuenta["clave"] if cuenta and cuenta["activa"] else None
                correcta = not larga and check_password_hash(cifrada_chica or _HASH_FALSO, clave.strip())
                if cifrada_chica and correcta:
                    _fallos.pop(claves_bloqueo[0], None)
                    _cerrar_sesiones()
                    session.permanent = True     # queda adentro aunque cierre el navegador (hasta "Salir")
                    session["chica"] = usuario_chica
                    session["chica_v"] = _version_clave(cifrada_chica)
                    try:
                        db.cambiar_chica(usuario_chica, ultimo_ingreso=_ahora_utc())
                    except Exception:
                        pass
                    print(f"Ingreso de chica: {usuario_chica}", flush=True)
                    return redirect(url_for("mis_consultas"))
            _registrar_fallo(claves_bloqueo)
            print(f"Ingreso fallido (usuario '{usuario[:40]}')", flush=True)
            error = "Usuario o contraseña incorrectos."
    return (render_template("ingresar.html", error=error, siguiente=siguiente, para_chicas=para_chicas),
            401 if error else 200)


def _cerrar_sesiones() -> None:
    """Sale del todo (panel y página de consultas) en este navegador."""
    if session.get("sid"):
        try:
            db.borrar_sesion(session["sid"])
        except Exception as error:
            print(f"No pude borrar la sesión: {type(error).__name__}: {error}", flush=True)
    g.pop("usuario_sesion", None)
    for clave in ("sid", "chica", "chica_v"):
        session.pop(clave, None)


@app.post("/admin/salir")
def salir():
    _cerrar_sesiones()
    return redirect(url_for("ingresar"))


def _fila_panel(f: dict, hoy) -> dict:
    """Una fila de la base (claves de la planilla) como la muestra el panel."""
    fila = planilla_web.Fila(f["archivo"], f["fila"], f["datos"])
    d = fila.datos
    return {
        "archivo": fila.archivo, "fila": fila.numero, "fecha": fila.fecha,
        "es_hoy": bool(fila.fecha and fila.fecha.date() == hoy),
        "nombre": d["Nombre Telegram"] or "(sin nombre)", "usuario": d["Usuario Telegram"],
        "id_telegram": d["ID Telegram"], "id_sugo": d["ID Sugo"], "nombre_sugo": d["Nombre Sugo"],
        "estado": d["Estado"] or "—", "obs": " · ".join(x for x in (d["Obs. perfil"], d["Obs. agencia"]) if x),
        # Si "Mensaje enviado" tiene algo (ej. "manual (antes del bot)"), esa alta ya está resuelta
        # aunque la casilla haya quedado sin tildar: el bot tampoco le manda nada.
        "alta": fila.alta or bool(fila.enviado), "enviado": fila.enviado, "capacitacion": d["Capacitación asignada"],
        "descartada": bool(f.get("descartada")),
    }


def _tabla_altas() -> dict:
    """La página pedida de altas (la base filtra, ordena y pagina), lista para la plantilla o el JSON."""
    vista = _vista_pedida()
    actual, anterior = planilla_web.nombres_de_archivo()
    ahora = datetime.now(planilla_web.ZONA)
    prefijo_hoy = ahora.strftime("%d/%m/%Y")
    error = ""
    try:
        filas, total, todas = db.pagina_altas([anterior, actual], vista["filtro"], vista["q"],
                                              vista["orden"] == "viejas", vista["pagina"], POR_PAGINA, prefijo_hoy)
        resumen = db.resumen_altas([anterior, actual], prefijo_hoy, anterior)
    except Exception as e:
        print(f"No pude leer las altas: {type(e).__name__}: {e}", flush=True)
        filas, total, todas, error = [], 0, 0, "No pude leer las altas. Se vuelve a intentar sola en un rato."
        resumen = {k: 0 for k in ("hoy", "ok", "revisar", "incompletas", "altas", "pendientes_mes_anterior")}
    paginas = max(1, -(-total // POR_PAGINA))
    pagina_actual = min(vista["pagina"], paginas)
    desde = (pagina_actual - 1) * POR_PAGINA
    paginado = {"pagina": pagina_actual, "paginas": paginas, "total": total, "todas": todas,
                "desde": desde + 1 if total else 0, "hasta": min(desde + POR_PAGINA, total)}
    pagina = [_fila_panel(f, ahora.date()) for f in filas]
    for f in pagina:
        f["grupo"] = _grupo_alta(f)
    html = render_template("_filas.html", filas=pagina, origen="planilla")
    pendientes_mes_anterior = resumen.pop("pendientes_mes_anterior")
    return {"origen": "planilla", "html": html, "resumen": resumen, "paginado": paginado, "vista": vista,
            "error": error, "pendientes_mes_anterior": pendientes_mes_anterior, "archivo_anterior": anterior,
            "firma": _firma_pagina(html, resumen, paginado), "actualizado": ahora.strftime("%H:%M:%S")}


@app.get("/admin/tabla")
@requiere_ingreso
def tabla():
    """Lo que usa la página para actualizarse sola y para cambiar de página, filtro o búsqueda."""
    t = _tabla_altas()
    if t["error"] or request.args.get("firma") == t["firma"]:  # nada nuevo: no se manda la tabla
        return jsonify(sin_cambios=True, error=t["error"], actualizado=t["actualizado"])
    return jsonify(html=t["html"], resumen=t["resumen"], paginado=t["paginado"], firma=t["firma"],
                   actualizado=t["actualizado"])


@app.get("/admin")
@app.get("/admin/")
@requiere_ingreso
def panel():
    t = _tabla_altas()
    return render_template("panel.html", usuario=_usuario_de_la_sesion(), seccion="altas", campos_ficha=planilla_web.EDITABLES, estados=planilla_web.ESTADOS,
                           mensajes=get_flashed_messages(with_categories=True), **t)


def _archivo_valido(archivo: str) -> None:
    if archivo not in planilla_web.nombres_de_archivo():
        raise ValueError("Esa fila no es de este mes ni del anterior.")


def _es_fetch() -> bool:
    """La página manda las acciones sin recargarse (con fetch) y espera una respuesta corta."""
    return request.headers.get("X-Pedido") == "fetch"


def _aviso(texto: str, categoria: str) -> None:
    g.aviso = (categoria, texto)
    if not _es_fetch():
        flash(texto, categoria)


def _volver():
    if _es_fetch():
        categoria, texto = getattr(g, "aviso", ("ok", ""))
        return jsonify(ok=categoria == "ok", mensaje=texto)
    return redirect(url_for("panel"))


@app.post("/admin/ya-dada")
@requiere_ingreso
def ya_dada():
    """Alta que ya diste por fuera: queda marcada sin que el bot mande nada."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        _aviso("La página había vencido: no se cambió nada. Probá de nuevo.", "error")
        return _volver()
    nombre = request.form.get("nombre", "")[:80]
    try:
        if request.form.get("todas") == "mes-anterior":
            cantidad = db.panel_ya_dadas_del_archivo(planilla_web.nombres_de_archivo()[1], usuario)
            print(f"Panel: {usuario} marcó {cantidad} altas del mes anterior como ya dadas (sin mensaje)", flush=True)
            _aviso(f"Listo: {cantidad} filas del mes pasado quedaron como ya dadas. No se mandó ningún mensaje.", "ok")
        else:
            numero = int(request.form.get("fila", ""))
            archivo = request.form.get("archivo", "")
            _archivo_valido(archivo)
            db.panel_ya_dada(archivo, numero, request.form.get("id_telegram", ""), usuario)
            print(f"Panel: {usuario} marcó como ya dada (sin mensaje) la fila {numero} de «{archivo}»", flush=True)
            _aviso(f"{nombre} quedó como ya dada. No se le mandó ningún mensaje.", "ok")
    except ValueError as error:
        _aviso(str(error) or "Dato inválido.", "error")
    except Exception as error:
        print(f"No pude marcar como ya dada: {type(error).__name__}: {error}", flush=True)
        _aviso("No pude guardar el cambio. Probá de nuevo en un rato.", "error")
    return _volver()


@app.post("/admin/descartar")
@requiere_ingreso
def descartar_alta():
    """Saca de la lista una fila repetida o mal cargada (sin darle el alta ni mandarle nada), o la restaura."""
    if not _csrf_valido():
        _aviso("La página había vencido: no se cambió nada. Probá de nuevo.", "error")
        return _volver()
    usuario = _usuario_de_la_sesion()
    archivo = request.form.get("archivo", "")
    nombre = request.form.get("nombre", "")[:80]
    descartar = request.form.get("accion") != "restaurar"
    try:
        numero = int(request.form.get("fila", ""))
        _archivo_valido(archivo)
        db.panel_descartar(archivo, numero, request.form.get("id_telegram", ""), descartar)
    except ValueError as error:
        _aviso(str(error) or "Dato inválido.", "error")
        return _volver()
    except Exception as error:
        print(f"No pude descartar la fila: {type(error).__name__}: {error}", flush=True)
        _aviso("No pude guardar el cambio. Probá de nuevo en un rato.", "error")
        return _volver()
    print(f"Panel: {usuario} {'DESCARTÓ' if descartar else 'RESTAURÓ'} la fila {numero} de «{archivo}»", flush=True)
    _aviso(f"{nombre} quedó descartada. Si fue un error, la encontrás en «Descartadas»." if descartar
           else f"{nombre} volvió a la lista.", "ok")
    return _volver()


@app.post("/admin/alta")
@requiere_ingreso
def alta():
    """Tilda o destilda "Alta dada": el bot manda (o no) la capacitación en su próxima revisión."""
    if not _csrf_valido():
        _aviso("La página había vencido: no se cambió nada. Probá de nuevo.", "error")
        return _volver()
    usuario = _usuario_de_la_sesion()
    archivo = request.form.get("archivo", "")
    id_telegram = request.form.get("id_telegram", "")
    nombre = request.form.get("nombre", "")[:80]
    dar = request.form.get("accion") == "dar"
    try:
        numero = int(request.form.get("fila", ""))
        _archivo_valido(archivo)
        db.panel_cambiar_alta(archivo, numero, id_telegram, dar)
    except ValueError as error:
        _aviso(str(error) if str(error) else "Dato inválido.", "error")
        return _volver()
    except Exception as error:
        print(f"No pude cambiar el alta: {type(error).__name__}: {error}", flush=True)
        _aviso("No pude guardar el cambio. Probá de nuevo en un rato.", "error")
        return _volver()
    print(f"Panel: {usuario} {'DIO' if dar else 'QUITÓ'} el alta de la fila {numero} de «{archivo}»", flush=True)
    _aviso(f"Alta dada a {nombre}. El bot le manda la capacitación en los próximos 2 minutos." if dar
          else f"Se quitó el alta de {nombre}.", "ok")
    return _volver()


# ---------------------------------------------------------------------
# Chicas: cuentas (las crea el equipo) y su página de consultas
# ---------------------------------------------------------------------
USUARIO_CHICA_VALIDO = re.compile(r"[a-z0-9._\-]{2,40}")
ID_SUGO_VALIDO = re.compile(r"\d{8,10}")
LARGO_MAXIMO_CONSULTA = 1500
PALABRAS_CLAVE = ["luna", "nova", "astro", "cielo", "brillo", "cometa", "orbita", "estrella", "aurora", "lucero"]
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=60)   # las chicas quedan adentro hasta "Salir"


def _clave_nueva() -> str:
    """Fácil de dictar o copiar: una palabra y 5 números (ej. "cometa48213")."""
    return secrets.choice(PALABRAS_CLAVE) + f"{secrets.randbelow(100000):05d}"


def _version_clave(cifrada: str) -> str:
    """Si le hacés contraseña nueva, la sesión que tenía abierta deja de valer."""
    return hashlib.sha256(cifrada.encode()).hexdigest()[:16]


def _chica_de_la_sesion() -> dict | None:
    usuario = session.get("chica")
    if not usuario:
        return None
    try:
        cuenta = db.chica(usuario)
    except Exception as error:
        print(f"No pude leer la cuenta de {usuario}: {type(error).__name__}: {error}", flush=True)
        return None
    if not cuenta or not cuenta["activa"] or session.get("chica_v") != _version_clave(cuenta["clave"]):
        session.pop("chica", None)
        session.pop("chica_v", None)
        return None
    return cuenta


def requiere_chica(vista):
    @wraps(vista)
    def envuelta(*args, **kwargs):
        cuenta = _chica_de_la_sesion()
        if not cuenta and _usuario_de_la_sesion():   # alguien del equipo: ve todas en el panel
            return redirect(url_for("consultas_panel"))
        if not cuenta:
            if _es_fetch() or request.method == "POST":
                return jsonify(ok=False, salir=True, mensaje="Tu sesión se cerró. Volvé a ingresar."), 401
            return redirect(url_for("chicas_ingresar"))
        g.chica = cuenta
        return vista(*args, **kwargs)
    return envuelta


def _pagina_chicas(nueva: dict | None = None, error: str = "", aviso: str = ""):
    cuentas = []
    try:
        cuentas = db.listar_chicas()
    except Exception as e:
        print(f"No pude leer las cuentas: {type(e).__name__}: {e}", flush=True)
        error = error or "No pude leer las cuentas. Probá en un rato."
    for c in cuentas:
        c["ultimo"] = (c["ultimo_ingreso"].replace(tzinfo=timezone.utc).astimezone(planilla_web.ZONA)
                       .strftime("%d/%m %H:%M") if c["ultimo_ingreso"] else "nunca")
    return render_template("chicas.html", usuario=_usuario_de_la_sesion(), seccion="chicas", cuentas=cuentas,
                           nueva=nueva, error=error, aviso=aviso, enlace=request.host_url + "consultas")


@app.get("/admin/chicas")
@requiere_ingreso
def chicas_panel():
    return _pagina_chicas()


@app.post("/admin/chicas/crear")
@requiere_ingreso
def chicas_crear():
    if not _csrf_valido():
        return _pagina_chicas(error="La página había vencido: no se creó nada. Probá de nuevo.")
    usuario = request.form.get("usuario", "").strip().lower().replace(" ", "")
    nombre = " ".join(request.form.get("nombre", "").split())[:60]
    id_sugo = request.form.get("id_sugo", "").strip().replace(" ", "")
    if not USUARIO_CHICA_VALIDO.fullmatch(usuario):
        return _pagina_chicas(error="El usuario tiene que tener entre 2 y 40 letras o números, sin espacios ni tildes.")
    if id_sugo and not ID_SUGO_VALIDO.fullmatch(id_sugo):
        return _pagina_chicas(error="El ID de Sugo son 8 a 10 números (o dejalo vacío).")
    if usuario in usuarios_del_panel():
        return _pagina_chicas(error=f"«{usuario}» es un usuario del equipo. Elegí otro.")
    clave = _clave_nueva()
    try:
        db.crear_chica(usuario, nombre or usuario, id_sugo, generate_password_hash(clave), _usuario_de_la_sesion())
    except ValueError as e:
        return _pagina_chicas(error=str(e))
    print(f"Panel: {_usuario_de_la_sesion()} creó la cuenta de chica «{usuario}»", flush=True)
    return _pagina_chicas(nueva={"usuario": usuario, "nombre": nombre or usuario, "clave": clave})


@app.post("/admin/chicas/clave")
@requiere_ingreso
def chicas_clave():
    if not _csrf_valido():
        return _pagina_chicas(error="La página había vencido: no se cambió nada. Probá de nuevo.")
    usuario = request.form.get("usuario", "")
    cuenta = db.chica(usuario)
    if not cuenta:
        return _pagina_chicas(error="Esa cuenta no existe.")
    clave = request.form.get("clave", "").strip()[:LARGO_MAXIMO_CLAVE] or _clave_nueva()
    db.cambiar_chica(usuario, clave=generate_password_hash(clave), clave_temporal=True)
    print(f"Panel: {_usuario_de_la_sesion()} le restableció la contraseña a «{usuario}»", flush=True)
    return _pagina_chicas(nueva={"usuario": usuario, "nombre": cuenta["nombre"], "clave": clave, "cambio": True})


@app.post("/admin/chicas/activa")
@requiere_ingreso
def chicas_activa():
    if not _csrf_valido():
        return _pagina_chicas(error="La página había vencido: no se cambió nada. Probá de nuevo.")
    usuario = request.form.get("usuario", "")
    activa = request.form.get("activa") == "si"
    try:
        db.cambiar_chica(usuario, activa=activa)
    except ValueError as e:
        return _pagina_chicas(error=str(e))
    print(f"Panel: {_usuario_de_la_sesion()} {'activó' if activa else 'desactivó'} la cuenta «{usuario}»", flush=True)
    return _pagina_chicas(aviso=f"La cuenta «{usuario}» quedó "
                                f"{'activa otra vez' if activa else 'desactivada: ya no puede entrar'}.")


# ---------------------------------------------------------------------
# Usuarios del equipo con link de invitación (REGISTRO_INVITACIONES=true)
# ---------------------------------------------------------------------
def requiere_dueno(vista):
    """Solo los dueños, y solo si el registro está prendido. A los demás la página ni existe (404)."""
    @wraps(vista)
    def envuelta(*args, **kwargs):
        if not (REGISTRO_INVITACIONES and es_dueno(_usuario_de_la_sesion())):
            abort(404)
        return vista(*args, **kwargs)
    return requiere_ingreso(envuelta)


def _hora_local(momento: datetime) -> str:
    return momento.replace(tzinfo=timezone.utc).astimezone(planilla_web.ZONA).strftime("%d/%m %H:%M")


def _pagina_usuarios(enlace_nuevo: str = "", error: str = "", aviso: str = ""):
    duenos = sorted(cargar_usuarios())
    registrados, pendientes = [], []
    try:
        registrados = [u for u in db.listar_usuarios_registrados() if u["usuario"] not in duenos]
        pendientes = db.invitaciones_pendientes()
    except Exception as e:
        print(f"No pude leer los usuarios: {type(e).__name__}: {e}", flush=True)
        error = error or "No pude leer los usuarios. Probá en un rato."
    for u in registrados:
        u["cuando"] = _hora_local(u["creado"])
    for i in pendientes:
        i["cuando"], i["hasta"] = _hora_local(i["creada"]), _hora_local(i["vence"])
    return render_template("usuarios.html", usuario=_usuario_de_la_sesion(), seccion="usuarios", duenos=duenos,
                           registrados=registrados, pendientes=pendientes, enlace_nuevo=enlace_nuevo,
                           horas=HORAS_INVITACION, error=error, aviso=aviso)


@app.get("/admin/usuarios")
@requiere_dueno
def usuarios_panel():
    return _pagina_usuarios()


@app.post("/admin/usuarios/invitar")
@requiere_dueno
def usuarios_invitar():
    if not _csrf_valido():
        return _pagina_usuarios(error="La página había vencido: no se creó nada. Probá de nuevo.")
    codigo = secrets.token_urlsafe(24)
    db.crear_invitacion(codigo, _usuario_de_la_sesion(), HORAS_INVITACION)
    print(f"Panel: {_usuario_de_la_sesion()} creó un link de invitación", flush=True)
    return _pagina_usuarios(enlace_nuevo=request.host_url + "admin/registro?codigo=" + codigo)


@app.post("/admin/usuarios/anular")
@requiere_dueno
def usuarios_anular():
    if not _csrf_valido():
        return _pagina_usuarios(error="La página había vencido: no se cambió nada. Probá de nuevo.")
    db.anular_invitacion(request.form.get("huella", "")[:64])
    return _pagina_usuarios(aviso="Link anulado: ya no sirve para registrarse.")


@app.post("/admin/usuarios/sacar")
@requiere_dueno
def usuarios_sacar():
    if not _csrf_valido():
        return _pagina_usuarios(error="La página había vencido: no se cambió nada. Probá de nuevo.")
    quien = request.form.get("usuario", "")[:40]
    if quien in cargar_usuarios():
        return _pagina_usuarios(error="Ese usuario es dueño: se saca desde la variable ADMIN_USUARIOS.")
    try:
        db.borrar_usuario_registrado(quien)
    except ValueError as e:
        return _pagina_usuarios(error=str(e))
    print(f"Panel: {_usuario_de_la_sesion()} sacó del panel a «{quien}»", flush=True)
    return _pagina_usuarios(aviso=f"«{quien}» ya no puede entrar al panel.")


@app.post("/admin/usuarios/dueno")
@requiere_dueno
def usuarios_dueno():
    if not _csrf_valido():
        return _pagina_usuarios(error="La página había vencido: no se cambió nada. Probá de nuevo.")
    quien = request.form.get("usuario", "")[:40]
    dueno = request.form.get("dueno") == "si"
    if quien in cargar_usuarios():
        return _pagina_usuarios(error="Ese usuario es dueño desde la variable ADMIN_USUARIOS.")
    try:
        db.cambiar_dueno(quien, dueno)
    except ValueError as e:
        return _pagina_usuarios(error=str(e))
    print(f"Panel: {_usuario_de_la_sesion()} {'hizo dueño' if dueno else 'sacó de dueño'} a «{quien}»", flush=True)
    return _pagina_usuarios(aviso=f"«{quien}» {'ahora es dueño: puede invitar y sacar gente' if dueno else 'ya no es dueño'}.")


@app.route("/admin/registro", methods=["GET", "POST"])
def registro():
    """Se entra solo con el link de invitación. Sin link válido, la página no existe (404)."""
    if not REGISTRO_INVITACIONES:
        abort(404)
    ip = _ip()
    clave_bloqueo = f"registro|{ip}"
    if _bloqueado(clave_bloqueo):
        return "Demasiados intentos. Esperá 15 minutos y probá de nuevo.", 429
    codigo = request.values.get("codigo", "")[:64]
    try:
        valida = db.invitacion_valida(codigo)
    except Exception as e:
        print(f"No pude revisar la invitación: {type(e).__name__}: {e}", flush=True)
        return "No pude revisar el link. Probá en un rato.", 503
    if not valida:
        _registrar_fallo([clave_bloqueo])   # alguien probando códigos al azar se bloquea enseguida
        abort(404)
    error, usuario = "", ""
    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip().lower()[:40]
        clave = request.form.get("clave", "")
        if not _csrf_valido():
            error = "La página había vencido. Probá de nuevo."
        elif not USUARIO_CHICA_VALIDO.fullmatch(usuario):
            error = "El usuario tiene que tener entre 2 y 40 letras o números, sin espacios ni tildes."
        elif not LARGO_MINIMO_CLAVE_REGISTRO <= len(clave) <= LARGO_MAXIMO_CLAVE:
            error = f"La contraseña tiene que tener al menos {LARGO_MINIMO_CLAVE_REGISTRO} caracteres."
        elif clave != request.form.get("repetir", ""):
            error = "Las contraseñas no coinciden."
        else:
            try:
                db.usar_invitacion(codigo, usuario, generate_password_hash(clave), set(cargar_usuarios()))
            except ValueError as e:
                error = str(e)
            else:
                print(f"Registro con invitación: {usuario}", flush=True)
                _cerrar_sesiones()
                session.permanent = False
                sid = secrets.token_urlsafe(32)
                db.crear_sesion(sid, usuario)
                session["sid"] = sid
                return redirect(url_for("panel"))
    return (render_template("registro.html", codigo=codigo, usuario_elegido=usuario, error=error,
                            minimo=LARGO_MINIMO_CLAVE_REGISTRO), 400 if error else 200)


@app.route("/consultas/ingresar", methods=["GET", "POST"])
def chicas_ingresar():
    return _ingreso_comun(para_chicas=True)


@app.post("/consultas/salir")
def chicas_salir():
    _cerrar_sesiones()
    return redirect(url_for("chicas_ingresar"))


# Familias de la agencia: la líder elige una al consultar (opcional) y filtra sus consultas por familia.
# Con la variable FAMILIAS (separadas por coma) se cambian; vacía ("-") = no se pregunta familia.
_FAMILIAS_SN = "Sirius,Vega,Super Novas,Team Novas,Novaris,Astranova,Orion,Lunovas"
FAMILIAS = [f.strip() for f in os.getenv("FAMILIAS", _FAMILIAS_SN).split(",") if f.strip() and f.strip() != "-"]


def _cuando(fecha_hora: str) -> str:
    """"25/11/2026 14:03:10" -> "25/11 14:03"."""
    return fecha_hora[:5] + " " + fecha_hora[11:16] if fecha_hora else ""


# IDs de Sugo cuyas consultas NO se muestran a otras líderes en "Respuestas anteriores" (cada una ve solo las suyas).
# 322454752 es el ID del dueño: a veces lo usan para hacer un chiste y no quieren que lo vean las demás.
IDS_PRIVADOS = {"322454752"}


def _mis_filas(cuenta: dict) -> list[dict]:
    pestanas = list(consultas_web.pestanas())
    filas = db.consultas_de(cuenta["usuario"], pestanas)
    for f in filas:
        f["cuando"] = _cuando(f["fecha_hora"])
    # Respuestas anteriores: lo que ya se respondió sobre el mismo ID de Sugo (a ella o a otra líder).
    respondidas = db.respuestas_de_ids([f["id_sugo"] for f in filas], pestanas)
    for f in filas:
        f["anteriores"] = [{"quien": o["nombre_telegram"] or "(sin nombre)", "cuando": _cuando(o["fecha_hora"]),
                            "respondido": _cuando(o["respondido"]), "consulta": o["consulta"],
                            "respuesta": o["respuesta"], "mia": o["usuario_telegram"] == f["usuario_telegram"]}
                           for o in respondidas
                           if o["id_sugo"] == f["id_sugo"] and (o["pestana"], o["fila"]) != (f["pestana"], f["fila"])
                           and (f["id_sugo"] not in IDS_PRIVADOS or o["usuario_telegram"] == f["usuario_telegram"])]
    return filas


def _firma_mis(filas: list[dict]) -> str:
    texto = json.dumps([[f["pestana"], f["fila"], f["estado"], f["respuesta"], f.get("familia", ""),
                         bool(f.get("leida")), [o["respuesta"] for o in f.get("anteriores", [])]] for f in filas])
    return hashlib.sha1(texto.encode()).hexdigest()[:16]


@app.get("/consultas")
@requiere_chica
def mis_consultas():
    filas = _mis_filas(g.chica)
    return render_template("mis_consultas.html", cuenta=g.chica, filas=filas, firma=_firma_mis(filas),
                           max_largo=LARGO_MAXIMO_CONSULTA, familias=FAMILIAS,
                           clave_avisos=avisos.publica)


@app.post("/consultas/clave")
@requiere_chica
def mis_consultas_clave():
    """La líder cambia su contraseña (sin requisitos). Si se la olvida, el equipo la restablece."""
    cuenta = g.chica
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: recargala y probá de nuevo.")
    actual = request.form.get("actual", "").strip()
    nueva = request.form.get("nueva", "").strip()
    repetida = request.form.get("repetida", "").strip()
    clave_bloqueo = f"{cuenta['usuario']}|{_ip()}"
    if _bloqueado(clave_bloqueo):
        return jsonify(ok=False, mensaje="Demasiados intentos. Esperá 15 minutos y probá de nuevo.")
    # Con la temporal recién la usó para entrar: no se le vuelve a pedir.
    if not cuenta["clave_temporal"] and (len(actual) > LARGO_MAXIMO_CLAVE
                                         or not check_password_hash(cuenta["clave"], actual)):
        _registrar_fallo([clave_bloqueo])
        return jsonify(ok=False, mensaje="La contraseña actual no es correcta.")
    if not nueva:
        return jsonify(ok=False, mensaje="Escribí la contraseña nueva.")
    if len(nueva) > LARGO_MAXIMO_CLAVE:
        return jsonify(ok=False, mensaje="La contraseña nueva es demasiado larga.")
    if nueva != repetida:
        return jsonify(ok=False, mensaje="Las dos contraseñas nuevas no coinciden.")
    cifrada = generate_password_hash(nueva)
    db.cambiar_chica(cuenta["usuario"], clave=cifrada, clave_temporal=False)
    session["chica_v"] = _version_clave(cifrada)   # sigue adentro en este navegador
    print(f"La líder {cuenta['usuario']} cambió su contraseña", flush=True)
    return jsonify(ok=True, mensaje="Listo, tu contraseña quedó cambiada.")


@app.get("/consultas/lista")
@requiere_chica
def mis_consultas_lista():
    filas = _mis_filas(g.chica)
    firma = _firma_mis(filas)
    if request.args.get("firma") == firma:  # no cambió nada: no se vuelve a mandar la lista
        return jsonify(firma=firma)
    return jsonify(html=render_template("_mis_consultas_filas.html", filas=filas), firma=firma)


@app.post("/consultas/leida")
@requiere_chica
def mis_consultas_leida():
    """Marca como leída una respuesta (o todas las que tenga sin leer, con todas=si). leida=no la desmarca."""
    cuenta = g.chica
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: recargala y probá de nuevo.")
    leida = request.form.get("leida", "si") != "no"
    try:
        filas = _mis_filas(cuenta)
        if request.form.get("todas") == "si":
            cuales = [(f["pestana"], f["fila"]) for f in filas if f["estado"] == "RESUELTA" and not f["leida"]]
        else:
            cuales = [(request.form.get("pestana", ""), int(request.form.get("fila", "0")))]
        db.marcar_leidas(cuenta["usuario"], cuales, leida)
        filas = _mis_filas(cuenta)
    except ValueError:
        return jsonify(ok=False, mensaje="No encontré esa consulta. Recargá la página.")
    except Exception as e:
        print(f"No pude marcar leídas de {cuenta['usuario']}: {type(e).__name__}: {e}", flush=True)
        return jsonify(ok=False, mensaje="No se pudo guardar. Probá de nuevo en un rato.")
    return jsonify(ok=True, html=render_template("_mis_consultas_filas.html", filas=filas), firma=_firma_mis(filas))


@app.post("/consultas/nueva")
@requiere_chica
def mis_consultas_nueva():
    cuenta = g.chica
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: recargala y probá de nuevo.")
    if cuenta["clave_temporal"]:
        return jsonify(ok=False, mensaje="Antes de consultar, elegí tu contraseña.")
    id_sugo = request.form.get("id_sugo", "").strip().replace(" ", "")
    texto = " ".join(request.form.get("consulta", "").split())
    familia = " ".join(request.form.get("familia", "").split())
    if not ID_SUGO_VALIDO.fullmatch(id_sugo):
        return jsonify(ok=False, mensaje="Poné el ID Sugo (8 a 10 números).")
    if not texto:
        return jsonify(ok=False, mensaje="Escribí tu consulta.")
    if len(texto) > LARGO_MAXIMO_CONSULTA:
        return jsonify(ok=False, mensaje=f"La consulta es muy larga (máximo {LARGO_MAXIMO_CONSULTA} letras).")
    if familia and familia not in FAMILIAS:
        return jsonify(ok=False, mensaje="Elegí la familia de la lista.")
    ahora = datetime.now(planilla_web.ZONA)
    try:
        previas = db.consultas_de(cuenta["usuario"], list(consultas_web.pestanas()))
    except Exception as e:
        print(f"No pude leer las consultas de {cuenta['usuario']}: {type(e).__name__}: {e}", flush=True)
        return jsonify(ok=False, mensaje="No se pudo enviar. Probá de nuevo en un rato.")
    if any(f["estado"] == "PENDIENTE" and f["id_sugo"] == id_sugo and f["consulta"] == texto for f in previas):
        return jsonify(ok=False, mensaje="Esa consulta ya la mandaste: te respondemos ahí abajo.")
    datos = {"Fecha y hora": ahora.strftime("%d/%m/%Y %H:%M:%S"), "Nombre Telegram": cuenta["nombre"],
             "Usuario Telegram": consultas_web.PREFIJO_WEB + cuenta["usuario"], "ID Sugo": id_sugo,
             "Consulta": texto, "Estado": "PENDIENTE", "Familia": familia}
    try:
        pestana = consultas_web.pestanas()[0]
        numero = db.nueva_consulta(pestana, datos)
    except ValueError as e:
        return jsonify(ok=False, mensaje=str(e) or "No se pudo enviar.")
    except Exception as e:
        print(f"No pude guardar la consulta de {cuenta['usuario']}: {type(e).__name__}: {e}", flush=True)
        return jsonify(ok=False, mensaje="No se pudo enviar. Probá de nuevo en un rato.")
    print(f"Consulta web de {cuenta['usuario']} (fila {numero} de {pestana})", flush=True)
    filas = _mis_filas(cuenta)
    return jsonify(ok=True, mensaje="¡Enviada! Te respondemos acá mismo.",
                   html=render_template("_mis_consultas_filas.html", filas=filas), firma=_firma_mis(filas))


# ---------------------------------------------------------------------
# Objetivo del mes (reemplaza el Excel "_OBJETIVO <MES>"): solo el equipo
# ---------------------------------------------------------------------
def _miles(n) -> str:
    """192000000 -> "192.000.000" (como se escribe en Argentina)."""
    if n is None:
        return ""
    return f"{n:,.0f}".replace(",", ".")


def _con_signo(n) -> str:
    return ("+" if n > 0 else "−" if n < 0 else "") + _miles(abs(n))


def _corto(n) -> str:
    """5933612 -> "5,93M" (para que entre en el calendario)."""
    if n is None:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}".replace(".", ",") + "M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


app.jinja_env.filters["miles"] = _miles
app.jinja_env.filters["corto"] = _corto
app.jinja_env.filters["con_signo"] = _con_signo


def _mes_pedido() -> str:
    actual = datetime.now(planilla_web.ZONA).strftime("%Y-%m")
    mes = request.values.get("mes", "") or actual
    if not objetivo.MES_VALIDO.fullmatch(mes) or mes > objetivo.mes_vecino(actual, 1):
        mes = actual
    return mes


def _preparar_mes(mes: str) -> None:
    """La primera vez que se abre un mes se crea con la configuración y los gastos (sin montos) del anterior."""
    if db.objetivo_config(mes) is not None:
        return
    anterior = db.objetivo_ultimo_mes_antes(mes)
    config = (db.objetivo_config(anterior) if anterior else None) or objetivo.CONFIG_INICIAL
    conceptos = [g["concepto"] for g in db.objetivo_gastos_del_mes(anterior)] if anterior else []
    db.objetivo_crear_mes(mes, config, [c for c in conceptos if c] or objetivo.GASTOS_INICIALES)


def _datos_objetivo(mes: str) -> tuple[dict, str]:
    config = db.objetivo_config(mes)
    puntos = db.objetivo_puntos(mes)
    gastos = db.objetivo_gastos_del_mes(mes)
    calculo = objetivo.calcular(mes, config, puntos, gastos, datetime.now(planilla_web.ZONA).date())
    huella = json.dumps([config, sorted(puntos.items()), [[g["id"], g["concepto"], g["monto"], g["moneda"]]
                                                         for g in gastos]], ensure_ascii=False)
    return calculo, hashlib.sha1(huella.encode()).hexdigest()[:16]


def _vecinos(mes: str) -> dict:
    actual = datetime.now(planilla_web.ZONA).strftime("%Y-%m")
    siguiente = objetivo.mes_vecino(mes, 1)
    return {"anterior": objetivo.mes_vecino(mes, -1),
            "siguiente": siguiente if siguiente <= objetivo.mes_vecino(actual, 1) else None,
            "nombre_anterior": objetivo.nombre_mes(objetivo.mes_vecino(mes, -1)),
            "nombre_siguiente": objetivo.nombre_mes(siguiente), "es_actual": mes == actual}


def _respuesta_objetivo(mes: str, todo: bool = False, **extra):
    calculo, firma = _datos_objetivo(mes)
    plantilla = "_objetivo_contenido.html" if todo else "_objetivo_resumen.html"
    total_gastos = f"Total: <b>US$ {_miles(calculo['gastos_usd'])}</b> · $ {_miles(calculo['gastos_ars'])}"
    return jsonify(ok=True, html=render_template(plantilla, o=calculo, v=_vecinos(mes)), firma=firma, todo=todo,
                   gastos_total=total_gastos, calendario=render_template("_objetivo_calendario.html", o=calculo),
                   **extra)


@app.get("/admin/objetivo")
@requiere_ingreso
def objetivo_panel():
    mes = _mes_pedido()
    try:
        _preparar_mes(mes)
        calculo, firma = _datos_objetivo(mes)
    except Exception as e:
        print(f"No pude leer el objetivo: {type(e).__name__}: {e}", flush=True)
        return render_template("objetivo.html", usuario=_usuario_de_la_sesion(), seccion="objetivo", o=None,
                               error="No pude leer el objetivo. Probá en un rato.", mes=mes, firma="")
    return render_template("objetivo.html", usuario=_usuario_de_la_sesion(), seccion="objetivo", o=calculo,
                           v=_vecinos(mes), firma=firma, mes=mes, error="")


@app.get("/admin/objetivo/contenido")
@requiere_ingreso
def objetivo_contenido():
    """Para que la página se ponga al día sola si otra persona del equipo cargó algo."""
    mes = _mes_pedido()
    calculo, firma = _datos_objetivo(mes)
    if request.args.get("firma") == firma:
        return jsonify(ok=True, igual=True, firma=firma)
    return jsonify(ok=True, html=render_template("_objetivo_contenido.html", o=calculo, v=_vecinos(mes)), firma=firma)


def _accion_objetivo(funcion):
    """Envuelve las acciones: código de la página, errores claros y respuesta en JSON."""
    @wraps(funcion)
    def envuelta():
        if not _csrf_valido():
            return jsonify(ok=False, mensaje="La página había vencido: no se guardó. Recargala y probá de nuevo.")
        mes = _mes_pedido()
        try:
            return funcion(mes)
        except ValueError as e:
            return jsonify(ok=False, mensaje=str(e))
        except Exception as e:
            print(f"Objetivo: no pude guardar ({type(e).__name__}: {e})", flush=True)
            return jsonify(ok=False, mensaje="No pude guardar. Probá de nuevo en un rato.")
    return envuelta


@app.post("/admin/objetivo/dia")
@requiere_ingreso
@_accion_objetivo
def objetivo_dia(mes):
    dia = int(request.form.get("dia", "0"))
    if not 1 <= dia <= objetivo.dias_del_mes(mes):
        raise ValueError("Ese día no existe.")
    try:
        puntos = objetivo.leer_puntos(request.form.get("puntos", ""))
    except ValueError:
        raise ValueError(f"Los diamantes del día {dia} tienen que ser solo números.") from None
    db.objetivo_guardar_dia(mes, dia, puntos, _usuario_de_la_sesion())
    print(f"Objetivo: {_usuario_de_la_sesion()} cargó {puntos} diamantes el día {dia} ({mes})", flush=True)
    return _respuesta_objetivo(mes, mensaje=f"Guardado el día {dia}.")


@app.post("/admin/objetivo/gasto")
@requiere_ingreso
@_accion_objetivo
def objetivo_gasto(mes):
    moneda = request.form.get("moneda", "USD")
    if moneda not in ("USD", "ARS"):
        raise ValueError("Moneda inválida.")
    monto = request.form.get("monto", "").strip()[:200]
    try:
        objetivo.leer_monto(monto)
    except ValueError:
        raise ValueError("No entiendo ese monto. Escribí números, y si son varios, sumalos con + (ej. 80+240+150).") from None
    concepto = " ".join(request.form.get("concepto", "").split())[:60]
    db.objetivo_guardar_gasto(int(request.form.get("id", "0")), mes, concepto, monto, moneda)
    return _respuesta_objetivo(mes)


@app.post("/admin/objetivo/gasto/nuevo")
@requiere_ingreso
@_accion_objetivo
def objetivo_gasto_nuevo(mes):
    nuevo = db.objetivo_agregar_gasto(mes)
    return _respuesta_objetivo(mes, todo=True, nuevo=nuevo)


@app.post("/admin/objetivo/gasto/borrar")
@requiere_ingreso
@_accion_objetivo
def objetivo_gasto_borrar(mes):
    db.objetivo_borrar_gasto(int(request.form.get("id", "0")), mes)
    return _respuesta_objetivo(mes, todo=True)


@app.post("/admin/objetivo/config")
@requiere_ingreso
@_accion_objetivo
def objetivo_config(mes):
    niveles = [{"nombre": n, "meta": m, "bono": b} for n, m, b in
               zip(request.form.getlist("nivel_nombre"), request.form.getlist("nivel_meta"),
                   request.form.getlist("nivel_bono"))]
    config = objetivo.config_valida({"niveles": niveles, "comision": request.form.get("comision", ""),
                                     "puntos_por_usd": request.form.get("puntos_por_usd", ""),
                                     "dolar": request.form.get("dolar", "")})
    db.objetivo_guardar_config(mes, config)
    print(f"Objetivo: {_usuario_de_la_sesion()} cambió la configuración de {mes}", flush=True)
    return _respuesta_objetivo(mes, todo=True, mensaje="Configuración guardada.")


# ---------------------------------------------------------------------
# Avisos al celular de las líderes (notificaciones push)
# ---------------------------------------------------------------------
avisos = avisos_push.Avisos(app.config["SECRET_KEY"], db, planilla_web.ZONA, MARCA, CON_LOGO)


@app.get("/manifest.webmanifest")
def manifiesto():
    """Para que en el iPhone se pueda "Agregar a inicio" (ahí recién deja recibir avisos) y se vea como app."""
    datos = {"name": MARCA, "short_name": MARCA, "start_url": "/consultas", "scope": "/",
             "display": "standalone", "background_color": "#0b1222", "theme_color": "#0b1222",
             "icons": [{"src": "/img/logo-sn-192.png", "sizes": "192x192", "type": "image/png"},
                       {"src": "/img/logo-sn-512.png", "sizes": "512x512", "type": "image/png"}] if CON_LOGO else []}
    return app.response_class(json.dumps(datos), mimetype="application/manifest+json")


@app.post("/consultas/avisos")
@requiere_chica
def mis_avisos():
    """El celular de la líder se anota (o se borra) para recibir avisos cuando le respondemos."""
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: recargala y probá de nuevo.")
    try:
        sus = json.loads(request.form.get("suscripcion", "") or "{}")
        endpoint = str(sus.get("endpoint", ""))
        claves = sus.get("keys") or {}
    except (ValueError, AttributeError):
        return jsonify(ok=False, mensaje="Dato inválido.")
    if not endpoint.startswith("https://") or len(endpoint) > 1000:
        return jsonify(ok=False, mensaje="Dato inválido.")
    if request.form.get("accion") == "borrar":
        db.borrar_suscripcion(endpoint)
        return jsonify(ok=True)
    p256dh, auth = str(claves.get("p256dh", "")), str(claves.get("auth", ""))
    if not p256dh or not auth or len(p256dh) > 200 or len(auth) > 100:
        return jsonify(ok=False, mensaje="Dato inválido.")
    db.guardar_suscripcion(g.chica["usuario"], endpoint, p256dh, auth)
    return jsonify(ok=True)


# ---------------------------------------------------------------------
# Ficha de cada fila: capturas y corrección de datos (solo el equipo)
# ---------------------------------------------------------------------
@app.get("/admin/fila")
@requiere_ingreso
def fila_ver():
    archivo = request.args.get("archivo", "")
    if archivo not in planilla_web.nombres_de_archivo():
        return jsonify(ok=False, mensaje="Esa planilla no es la de este mes ni la del anterior."), 404
    try:
        datos = db.leer_fila(archivo, int(request.args.get("fila", "0")))
        if not datos:
            return jsonify(ok=False, mensaje="No encuentro esa fila. Actualizá y probá de nuevo."), 404
        guardadas = db.capturas_de(datos["ID Telegram"]) if datos["ID Telegram"] else {}
    except Exception as error:
        print(f"No pude leer la fila: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude leer esa fila. Probá en un rato."), 500
    return jsonify(ok=True, datos=datos, capturas={t: True for t in guardadas})


@app.get("/admin/captura/<tipo>")
@requiere_ingreso
def fila_captura(tipo):
    """La imagen se pide a Telegram en el momento y no se guarda en ningún lado."""
    id_telegram = request.args.get("id", "")
    if tipo not in ("perfil", "agencia") or not id_telegram.isdigit():
        abort(404)
    guardada = db.capturas_de(id_telegram).get(tipo)
    if not guardada:
        abort(404)
    try:
        datos, formato = capturas_tg.descargar(guardada["file_id"])
    except capturas_tg.NoDisponible as error:
        print(f"Captura no disponible: {error}", flush=True)
        abort(502)
    return app.response_class(datos, mimetype=formato)


@app.post("/admin/fila")
@requiere_ingreso
def fila_editar():
    """Corrige datos y observaciones: en la planilla y en la base."""
    usuario = _usuario_de_la_sesion()
    if not _csrf_valido():
        return jsonify(ok=False, mensaje="La página había vencido: no se guardó nada. Probá de nuevo.")
    archivo = request.form.get("archivo", "")
    try:
        numero = int(request.form.get("fila", ""))
        original = json.loads(request.form.get("original", "") or "{}")
        nuevos = {c: request.form[c] for c in planilla_web.EDITABLES if c in request.form}
        cambios = planilla_web.cambios_de_edicion(archivo, original, nuevos)
        if cambios:
            db.panel_editar_fila(archivo, numero, request.form.get("id_telegram", ""), original, cambios)
    except (ValueError, AttributeError) as error:
        return jsonify(ok=False, mensaje=str(error) or "Dato inválido.")
    except Exception as error:
        print(f"No pude editar la fila: {type(error).__name__}: {error}", flush=True)
        return jsonify(ok=False, mensaje="No pude guardar los cambios. Probá de nuevo en un rato.")
    if not cambios:
        return jsonify(ok=True, mensaje="No había nada para cambiar.")
    print(f"Panel: {usuario} corrigió {', '.join(cambios)} en la fila {numero} de «{archivo}»", flush=True)
    return jsonify(ok=True, mensaje="Cambios guardados.")



if __name__ == "__main__":
    try:
        db.preparar()  # las tablas tienen que existir antes de la primera visita al panel
    except Exception as error:
        print(f"No pude preparar la base de datos: {type(error).__name__}: {error}", flush=True)
    threading.Thread(target=_guardar_visitas, daemon=True).start()
    threading.Thread(target=_mantenimiento, daemon=True).start()
    threading.Thread(target=avisos.bucle, daemon=True).start()
    from waitress import serve
    print(f"Web de {MARCA} escuchando en el puerto {PUERTO}", flush=True)
    opciones = {"host": "0.0.0.0", "port": PUERTO, "threads": 4, "ident": ""}
    if EN_RAILWAY:
        # Detrás del proxy de Railway: la IP real es la que agrega Railway (el último salto),
        # no la que pueda inventar el visitante.
        opciones.update(trusted_proxy="*", trusted_proxy_count=1,
                        trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto"},
                        clear_untrusted_proxy_headers=True)
    serve(app, **opciones)
