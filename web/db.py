"""
OJO: este archivo lo usan la web Y el bot (base_altas.py y espejo_db.py lo cargan). En Railway, el
bot se reinicia cuando cambia (está en sus "watch patterns"), así que un cambio acá llega a los dos.

Base de datos propia del panel (Postgres en Railway; en tu PC, un archivo SQLite para probar).

Etapa actual (noviembre): la planilla de Google sigue siendo la fuente principal, porque el bot
escribe ahí. La web copia la planilla a la base cada minuto ("espejo") y el panel lee de la base:
más rápido y sin el límite de lecturas de Google. Cuando el panel cambia algo (dar un alta,
"Ya la di"), lo escribe en la planilla Y en la base.

Desde diciembre la idea es que el bot escriba directo acá y la planilla quede de respaldo.
"""
import os
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import json

from sqlalchemy import (BigInteger, Boolean, Column, DateTime, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, create_engine, func, or_, select)


def _ahora_utc() -> datetime:
    """La hora actual en UTC, sin zona (así la guarda la base). Reemplaza a datetime.utcnow(), obsoleto."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


CARPETA = Path(__file__).resolve().parent

# Columnas de la planilla de altas -> columnas de la tabla
COLUMNAS_ALTAS = {
    "Fecha y hora": "fecha_hora", "Nombre Telegram": "nombre_telegram", "Usuario Telegram": "usuario_telegram",
    "ID Telegram": "id_telegram", "ID Sugo": "id_sugo", "Nombre Sugo": "nombre_sugo",
    "Fecha registro Sugo": "fecha_registro_sugo", "Agencia": "agencia", "ID agencia": "id_agencia",
    "ID jefe": "id_jefe", "Estado solicitud": "estado_solicitud", "Fecha solicitud": "fecha_solicitud",
    "Estado": "estado", "Obs. perfil": "obs_perfil", "Obs. agencia": "obs_agencia",
    "Alta dada": "alta_dada", "Mensaje enviado": "mensaje_enviado",
    "Capacitación asignada": "capacitacion_asignada", "Recordatorio": "recordatorio",
}
CAMPOS_VISITAS = ["visitas", "tiktok", "instagram", "otros", "celular", "compu", "clic_safe", "clic_adultos"]

meta = MetaData()
altas = Table(
    "altas", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("archivo", String(80), nullable=False),        # de qué planilla viene ("Altas SUGO 2026-11")
    Column("fila", Integer, nullable=False),              # número de fila en esa planilla
    *[Column(nombre, Boolean if nombre == "alta_dada" else Text, nullable=False,
             default=False if nombre == "alta_dada" else "") for nombre in COLUMNAS_ALTAS.values()],
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
    # Descartada desde el panel (ej. un registro repetido o mal cargado): no aparece en la lista ni en
    # los números, y el bot no la tiene en cuenta. El bot nunca escribe esta columna.
    Column("descartada", Boolean, nullable=False, default=False, server_default="0"),
    UniqueConstraint("archivo", "fila", name="altas_archivo_fila"),
)
consultas = Table(
    "consultas", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("pestana", String(10), nullable=False),        # "2026-11"
    Column("fila", Integer, nullable=False),
    *[Column(c, Text, nullable=False, default="") for c in
      ("fecha_hora", "nombre_telegram", "usuario_telegram", "id_telegram", "id_sugo", "consulta",
       "estado", "respuesta", "respondido")],
    # La familia (grupo de Sugo) que elige la líder al consultar, para filtrar sus consultas. Opcional.
    Column("familia", Text, nullable=False, default="", server_default=""),
    # La líder ya leyó la respuesta (lo marca ella con un botón; si se edita la respuesta vuelve a "sin leer").
    Column("leida", Boolean, nullable=False, default=False, server_default="0"),
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
    UniqueConstraint("pestana", "fila", name="consultas_pestana_fila"),
)
COLUMNAS_CONSULTAS = {"Fecha y hora": "fecha_hora", "Nombre Telegram": "nombre_telegram",
                      "Usuario Telegram": "usuario_telegram", "ID Telegram": "id_telegram", "ID Sugo": "id_sugo",
                      "Consulta": "consulta", "Estado": "estado", "Respuesta": "respuesta",
                      "Respondido": "respondido", "Familia": "familia"}
# Las consultas se guardan solo DIAS_CONSULTAS días (después no sirven para nada); lo que queda
# para siempre es cuántas llegaron y cuántas se atendieron cada día.
DIAS_CONSULTAS = 15
consultas_dia = Table(
    "consultas_dia", meta,
    Column("dia", String(10), primary_key=True),          # "aaaa-mm-dd"
    Column("recibidas", Integer, nullable=False, default=0),
    Column("resueltas", Integer, nullable=False, default=0),
    Column("descartadas", Integer, nullable=False, default=0),
)
visitas = Table(
    "visitas", meta,
    Column("dia", String(10), primary_key=True),          # "dd/mm/aaaa"
    *[Column(c, Integer, nullable=False, default=0) for c in CAMPOS_VISITAS],
)
estado_sync = Table(
    "estado_sync", meta,
    Column("archivo", String(80), primary_key=True),
    Column("ultima", DateTime, nullable=False),
    Column("filas", Integer, nullable=False, default=0),
)


def _url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{CARPETA / 'datos.local.sqlite'}"
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


motor = create_engine(_url(), pool_pre_ping=True, future=True)
_candado = threading.Lock()


def preparar() -> None:
    """Crea las tablas si no existen (y agrega columnas nuevas a las que ya estaban)."""
    meta.create_all(motor)
    from sqlalchemy import inspect, text
    columnas = {c["name"] for c in inspect(motor).get_columns("chicas")}
    if "clave_temporal" not in columnas:
        with motor.begin() as con:
            con.execute(text("ALTER TABLE chicas ADD COLUMN clave_temporal BOOLEAN NOT NULL DEFAULT TRUE"))
    if "descartada" not in {c["name"] for c in inspect(motor).get_columns("altas")}:
        with motor.begin() as con:
            con.execute(text("ALTER TABLE altas ADD COLUMN descartada BOOLEAN NOT NULL DEFAULT "
                             + ("FALSE" if motor.dialect.name == "postgresql" else "0")))
    if "familia" not in {c["name"] for c in inspect(motor).get_columns("consultas")}:
        try:
            with motor.begin() as con:
                con.execute(text("ALTER TABLE consultas ADD COLUMN familia TEXT NOT NULL DEFAULT ''"))
        except Exception:
            # El bot y la web arrancan a la vez: si el otro ya la agregó, está bien.
            if "familia" not in {c["name"] for c in inspect(motor).get_columns("consultas")}:
                raise
    if "leida" not in {c["name"] for c in inspect(motor).get_columns("consultas")}:
        falso, verdadero = ("FALSE", "TRUE") if motor.dialect.name == "postgresql" else ("0", "1")
        try:
            with motor.begin() as con:
                con.execute(text(f"ALTER TABLE consultas ADD COLUMN leida BOOLEAN NOT NULL DEFAULT {falso}"))
                # Las que ya estaban respondidas se dan por leídas (si no, les saltan todas juntas como nuevas).
                con.execute(text(f"UPDATE consultas SET leida = {verdadero} WHERE estado = 'RESUELTA'"))
        except Exception:
            if "leida" not in {c["name"] for c in inspect(motor).get_columns("consultas")}:
                raise
    if "dueno" not in {c["name"] for c in inspect(motor).get_columns("usuarios_panel")}:
        falso = "FALSE" if motor.dialect.name == "postgresql" else "0"
        try:
            with motor.begin() as con:
                con.execute(text(f"ALTER TABLE usuarios_panel ADD COLUMN dueno BOOLEAN NOT NULL DEFAULT {falso}"))
        except Exception:
            if "dueno" not in {c["name"] for c in inspect(motor).get_columns("usuarios_panel")}:
                raise
    # Índices para lo que más se busca (si ya existen, no hace nada).
    with motor.begin() as con:
        for nombre, tabla, columnas_indice in INDICES:
            con.execute(text(f"CREATE INDEX IF NOT EXISTS {nombre} ON {tabla} ({columnas_indice})"))


INDICES = [
    ("altas_por_archivo", "altas", "archivo, fila"),
    ("altas_por_id_telegram", "altas", "id_telegram"),
    ("altas_por_id_sugo", "altas", "id_sugo"),
    ("altas_por_alta", "altas", "alta_dada, mensaje_enviado"),
    ("saludos_por_id_telegram", "saludos", "id_telegram"),
    ("saludos_por_archivo", "saludos", "archivo, fila"),
    ("historial_ids_por_telegram", "historial_ids", "id_telegram"),
    ("consultas_por_pestana", "consultas", "pestana, fila"),
    ("consultas_por_usuario", "consultas", "usuario_telegram"),
]


def _insertar_o_actualizar(tabla, filas: list[dict], claves: list[str]) -> None:
    if not filas:
        return
    if motor.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    sentencia = insert(tabla)
    sentencia = sentencia.on_conflict_do_update(
        index_elements=claves,
        set_={c.name: sentencia.excluded[c.name] for c in tabla.columns if c.name not in claves + ["id"]},
    )
    with motor.begin() as con:
        for i in range(0, len(filas), 500):
            con.execute(sentencia, filas[i:i + 500])


# ---------------------------------------------------------------------
# Altas
# ---------------------------------------------------------------------

def leer_altas(archivos: list[str]) -> list[dict]:
    """Filas de esas planillas, de la más nueva a la más vieja, con las claves de la planilla."""
    with motor.connect() as con:
        resultado = con.execute(select(altas).where(altas.c.archivo.in_(archivos))).mappings().all()
    orden = {a: i for i, a in enumerate(archivos)}
    filas = sorted(resultado, key=lambda r: (orden.get(r["archivo"], 0), r["fila"]), reverse=True)
    salida = []
    for r in filas:
        datos = {planilla: ("TRUE" if r[col] else "FALSE") if col == "alta_dada" else r[col]
                 for planilla, col in COLUMNAS_ALTAS.items()}
        salida.append({"archivo": r["archivo"], "fila": r["fila"], "datos": datos})
    return salida


def guardar_parcial(archivo: str, fila: int, cambios: dict) -> None:
    """
    Escribe solo esas columnas (claves de la planilla) de esa fila: si la fila no existe en la base,
    la crea; si existe, cambia solo esas columnas. Lo usa el bot cada vez que escribe en la planilla.
    """
    valores = {COLUMNAS_ALTAS[k]: v for k, v in cambios.items() if k in COLUMNAS_ALTAS}
    if "alta_dada" in valores and not isinstance(valores["alta_dada"], bool):
        valores["alta_dada"] = str(valores["alta_dada"]).strip().upper() == "TRUE"
    valores["actualizado"] = _ahora_utc()
    if motor.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    sentencia = insert(altas).values(archivo=archivo, fila=fila, **valores)
    sentencia = sentencia.on_conflict_do_update(index_elements=["archivo", "fila"], set_=valores)
    with _candado, motor.begin() as con:
        con.execute(sentencia)


# ---------------------------------------------------------------------
# Consultas del grupo de soporte
# ---------------------------------------------------------------------

def _dia_consulta(fecha_hora: str) -> str:
    """"dd/mm/aaaa hh:mm:ss" -> "aaaa-mm-dd" ("" si no se entiende)."""
    try:
        return datetime.strptime(fecha_hora.strip()[:10], "%d/%m/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _limite_consultas() -> str:
    return (datetime.now() - timedelta(days=DIAS_CONSULTAS)).strftime("%Y-%m-%d")


def borrar_consultas_viejas() -> int:
    """Borra de la base las consultas de hace más de DIAS_CONSULTAS días (la planilla no se toca)."""
    limite = _limite_consultas()
    with motor.connect() as con:
        viejas = [r.id for r in con.execute(select(consultas.c.id, consultas.c.fecha_hora))
                  if (_dia_consulta(r.fecha_hora) or "9999") < limite]
    if viejas:
        with _candado, motor.begin() as con:
            for i in range(0, len(viejas), 500):
                con.execute(consultas.delete().where(consultas.c.id.in_(viejas[i:i + 500])))
    return len(viejas)


def totales_consultas(desde: str = "") -> dict[str, dict]:
    """Totales por día ("aaaa-mm-dd" -> recibidas/resueltas/descartadas), desde ese día."""
    with motor.connect() as con:
        filas = con.execute(select(consultas_dia).where(consultas_dia.c.dia >= desde)).mappings().all()
    return {f["dia"]: dict(f) for f in filas}


def leer_consultas(pestanas: list[str]) -> list[dict]:
    """De la más nueva a la más vieja."""
    with motor.connect() as con:
        filas = con.execute(select(consultas).where(consultas.c.pestana.in_(pestanas))).mappings().all()
    return [dict(f) for f in sorted(filas, key=lambda r: (r["pestana"], r["fila"]), reverse=True)]


def marcar_leidas(usuario: str, cuales: list[tuple[str, int]], leida: bool = True) -> int:
    """La líder marca respuestas como leídas (o de nuevo sin leer). Solo toca SUS consultas ya respondidas."""
    if not cuales:
        return 0
    condicion = or_(*[(consultas.c.pestana == p) & (consultas.c.fila == f) for p, f in cuales])
    with _candado, motor.begin() as con:
        return con.execute(consultas.update().where(
            condicion & (consultas.c.usuario_telegram == PREFIJO_WEB + usuario) & (consultas.c.estado == "RESUELTA")
        ).values(leida=leida)).rowcount


# ---------------------------------------------------------------------
# Visitas
# ---------------------------------------------------------------------

def sumar_visitas(por_dia: dict[str, dict]) -> None:
    with _candado, motor.begin() as con:
        for dia, contadores in por_dia.items():
            actual = con.execute(select(visitas).where(visitas.c.dia == dia)).mappings().first()
            nuevos = {c: (actual[c] if actual else 0) + int(contadores.get(c, 0)) for c in CAMPOS_VISITAS}
            if actual:
                con.execute(visitas.update().where(visitas.c.dia == dia).values(**nuevos))
            else:
                con.execute(visitas.insert().values(dia=dia, **nuevos))


def leer_visitas() -> list[dict]:
    with motor.connect() as con:
        return [dict(r) for r in con.execute(select(visitas)).mappings().all()]


def cantidad_visitas() -> int:
    with motor.connect() as con:
        return con.execute(select(func.count()).select_from(visitas)).scalar() or 0


# ---------------------------------------------------------------------
# Cuentas de las chicas (para cargar consultas desde la web)
# ---------------------------------------------------------------------
# Las crea el equipo desde el panel (pestaña "Chicas"): no hay forma de registrarse sola.
# Sus consultas van a la misma planilla de consultas, con "Usuario Telegram" = "web:<usuario>".
chicas = Table(
    "chicas", meta,
    Column("usuario", String(40), primary_key=True),
    Column("nombre", Text, nullable=False, default=""),
    Column("id_sugo", String(12), nullable=False, default=""),
    Column("clave", Text, nullable=False),               # cifrada (nunca la contraseña en sí)
    Column("activa", Boolean, nullable=False, default=True),
    # La que le da el equipo es temporal: al entrar, la página le pide elegir la suya.
    Column("clave_temporal", Boolean, nullable=False, default=True),
    Column("creada", DateTime, nullable=False, default=_ahora_utc),
    Column("creada_por", String(40), nullable=False, default=""),
    Column("ultimo_ingreso", DateTime, nullable=True),
)
PREFIJO_WEB = "web:"


def crear_chica(usuario: str, nombre: str, id_sugo: str, clave_cifrada: str, creada_por: str) -> None:
    with _candado, motor.begin() as con:
        if con.execute(select(chicas.c.usuario).where(chicas.c.usuario == usuario)).first():
            raise ValueError(f"Ya existe una cuenta «{usuario}».")
        con.execute(chicas.insert().values(usuario=usuario, nombre=nombre, id_sugo=id_sugo, clave=clave_cifrada,
                                           activa=True, clave_temporal=True, creada=_ahora_utc(),
                                           creada_por=creada_por))


def chica(usuario: str) -> dict | None:
    with motor.connect() as con:
        fila = con.execute(select(chicas).where(chicas.c.usuario == usuario)).mappings().first()
    return dict(fila) if fila else None


def listar_chicas() -> list[dict]:
    with motor.connect() as con:
        filas = con.execute(select(chicas).order_by(chicas.c.creada.desc())).mappings().all()
    return [dict(f) for f in filas]


def cambiar_chica(usuario: str, **valores) -> None:
    with _candado, motor.begin() as con:
        resultado = con.execute(chicas.update().where(chicas.c.usuario == usuario).values(**valores))
        if not resultado.rowcount:
            raise ValueError("Esa cuenta no existe.")


def consultas_de(usuario: str, pestanas: list[str]) -> list[dict]:
    """Solo las consultas de esa chica (las de las demás nunca salen de acá)."""
    with motor.connect() as con:
        filas = con.execute(select(consultas).where(consultas.c.pestana.in_(pestanas) &
                                                    (consultas.c.usuario_telegram == PREFIJO_WEB + usuario))
                            ).mappings().all()
    return [dict(f) for f in sorted(filas, key=lambda r: (r["pestana"], r["fila"]), reverse=True)]


def respuestas_de_ids(ids: list[str], pestanas: list[str]) -> list[dict]:
    """Las consultas ya respondidas de esos IDs de Sugo, de CUALQUIER líder (para que vean qué se respondió antes)."""
    ids = sorted({i for i in ids if i})
    if not ids:
        return []
    with motor.connect() as con:
        filas = con.execute(select(consultas).where(consultas.c.pestana.in_(pestanas) &
                                                    consultas.c.id_sugo.in_(ids) &
                                                    (consultas.c.estado == "RESUELTA"))).mappings().all()
    return [dict(f) for f in sorted(filas, key=lambda r: (r["pestana"], r["fila"]), reverse=True)]


# ---------------------------------------------------------------------
# Objetivo del mes (reemplaza el Excel "_OBJETIVO <MES>")
# ---------------------------------------------------------------------
objetivo_meses = Table(
    "objetivo_meses", meta,
    Column("mes", String(7), primary_key=True),          # "2026-11"
    Column("config", Text, nullable=False),               # JSON: niveles, comisión, puntos por dólar, dólar
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
)
objetivo_dias = Table(
    "objetivo_dias", meta,
    Column("mes", String(7), primary_key=True),
    Column("dia", Integer, primary_key=True),
    Column("puntos", BigInteger, nullable=False),
    Column("por", String(40), nullable=False, default=""),
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
)
objetivo_gastos = Table(
    "objetivo_gastos", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("mes", String(7), nullable=False, index=True),
    Column("orden", Integer, nullable=False, default=0),
    Column("concepto", Text, nullable=False, default=""),
    Column("monto", Text, nullable=False, default=""),   # tal cual se escribió ("80+240+150")
    Column("moneda", String(3), nullable=False, default="USD"),
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
)


def objetivo_config(mes: str) -> dict | None:
    with motor.connect() as con:
        texto = con.execute(select(objetivo_meses.c.config).where(objetivo_meses.c.mes == mes)).scalar()
    return json.loads(texto) if texto else None


def objetivo_ultimo_mes_antes(mes: str) -> str | None:
    with motor.connect() as con:
        return con.execute(select(objetivo_meses.c.mes).where(objetivo_meses.c.mes < mes)
                           .order_by(objetivo_meses.c.mes.desc()).limit(1)).scalar()


def objetivo_crear_mes(mes: str, config: dict, conceptos: list[str]) -> None:
    """Mes nuevo: la configuración del anterior y los mismos conceptos de gastos, sin montos."""
    with _candado, motor.begin() as con:
        if con.execute(select(objetivo_meses.c.mes).where(objetivo_meses.c.mes == mes)).first():
            return
        con.execute(objetivo_meses.insert().values(mes=mes, config=json.dumps(config), actualizado=_ahora_utc()))
        for i, c in enumerate(conceptos):
            con.execute(objetivo_gastos.insert().values(mes=mes, orden=i, concepto=c, monto="", moneda="USD",
                                                       actualizado=_ahora_utc()))


def objetivo_guardar_config(mes: str, config: dict) -> None:
    with _candado, motor.begin() as con:
        con.execute(objetivo_meses.update().where(objetivo_meses.c.mes == mes)
                    .values(config=json.dumps(config), actualizado=_ahora_utc()))


def objetivo_puntos(mes: str) -> dict[int, int]:
    with motor.connect() as con:
        filas = con.execute(select(objetivo_dias.c.dia, objetivo_dias.c.puntos)
                            .where(objetivo_dias.c.mes == mes)).all()
    return {d: p for d, p in filas}


def objetivo_guardar_dia(mes: str, dia: int, puntos: int | None, por: str) -> None:
    with _candado, motor.begin() as con:
        con.execute(objetivo_dias.delete().where((objetivo_dias.c.mes == mes) & (objetivo_dias.c.dia == dia)))
        if puntos is not None:
            con.execute(objetivo_dias.insert().values(mes=mes, dia=dia, puntos=puntos, por=por,
                                                     actualizado=_ahora_utc()))


def objetivo_gastos_del_mes(mes: str) -> list[dict]:
    with motor.connect() as con:
        filas = con.execute(select(objetivo_gastos).where(objetivo_gastos.c.mes == mes)
                            .order_by(objetivo_gastos.c.orden, objetivo_gastos.c.id)).mappings().all()
    return [dict(f) for f in filas]


def objetivo_agregar_gasto(mes: str) -> int:
    with _candado, motor.begin() as con:
        orden = con.execute(select(func.max(objetivo_gastos.c.orden)).where(objetivo_gastos.c.mes == mes)).scalar()
        resultado = con.execute(objetivo_gastos.insert().values(mes=mes, orden=(orden or 0) + 1, concepto="",
                                                               monto="", moneda="USD", actualizado=_ahora_utc()))
        return resultado.inserted_primary_key[0]


def objetivo_guardar_gasto(id_gasto: int, mes: str, concepto: str, monto: str, moneda: str) -> None:
    with _candado, motor.begin() as con:
        resultado = con.execute(objetivo_gastos.update()
                                .where((objetivo_gastos.c.id == id_gasto) & (objetivo_gastos.c.mes == mes))
                                .values(concepto=concepto, monto=monto, moneda=moneda, actualizado=_ahora_utc()))
        if not resultado.rowcount:
            raise ValueError("Ese gasto ya no existe. Actualizá la página.")


def objetivo_borrar_gasto(id_gasto: int, mes: str) -> None:
    with _candado, motor.begin() as con:
        con.execute(objetivo_gastos.delete().where((objetivo_gastos.c.id == id_gasto) & (objetivo_gastos.c.mes == mes)))


# ---------------------------------------------------------------------
# Avisos al celular de las líderes (notificaciones push)
# ---------------------------------------------------------------------
suscripciones_push = Table(
    "suscripciones_push", meta,
    Column("endpoint", Text, primary_key=True),          # dirección única de ese celular/navegador
    Column("usuario", String(40), nullable=False, index=True),
    Column("p256dh", Text, nullable=False),
    Column("auth", Text, nullable=False),
    Column("creada", DateTime, nullable=False, default=_ahora_utc),
)
avisos_enviados = Table(
    "avisos_enviados", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("usuario", String(40), nullable=False, index=True),
    Column("momento", DateTime, nullable=False),          # UTC
)


def guardar_suscripcion(usuario: str, endpoint: str, p256dh: str, auth: str) -> None:
    """Si ese celular ya estaba (por ejemplo con otra cuenta), queda para esta."""
    with _candado, motor.begin() as con:
        con.execute(suscripciones_push.delete().where(suscripciones_push.c.endpoint == endpoint))
        con.execute(suscripciones_push.insert().values(endpoint=endpoint, usuario=usuario, p256dh=p256dh, auth=auth,
                                                       creada=_ahora_utc()))


def borrar_suscripcion(endpoint: str) -> None:
    with _candado, motor.begin() as con:
        con.execute(suscripciones_push.delete().where(suscripciones_push.c.endpoint == endpoint))


def suscripciones_de(usuario: str) -> list[dict]:
    with motor.connect() as con:
        return [dict(f) for f in con.execute(select(suscripciones_push)
                                             .where(suscripciones_push.c.usuario == usuario)).mappings().all()]


def avisos_desde(usuario: str, desde: datetime) -> int:
    """Cuántos avisos se le mandaron a esa líder desde ese momento (UTC)."""
    with motor.connect() as con:
        return con.execute(select(func.count()).select_from(avisos_enviados).where(
            (avisos_enviados.c.usuario == usuario) & (avisos_enviados.c.momento >= desde))).scalar() or 0


def registrar_aviso(usuario: str, momento: datetime) -> None:
    with _candado, motor.begin() as con:
        con.execute(avisos_enviados.insert().values(usuario=usuario, momento=momento))


# ---------------------------------------------------------------------
# Capturas: solo la referencia de Telegram (la imagen no se guarda acá)
# ---------------------------------------------------------------------
capturas = Table(
    "capturas", meta,
    Column("id_telegram", String(20), primary_key=True),
    Column("tipo", String(10), primary_key=True),         # "perfil" o "agencia" (queda la última de cada una)
    Column("file_id", Text, nullable=False),
    Column("fecha", DateTime, nullable=False),
)


# ---------------------------------------------------------------------
# Historial: los chats de Telegram de ANTES del bot (exportación de Telegram, oct 2022 a nov 2026).
# Se carga desde el panel (pestaña Historial) con el archivo que arma armar_historial.py en la PC.
# Las IDs de Sugo salen de leer las capturas con OCR: pueden tener algún dígito mal ("sin verificar").
# El bot lo usa para no saludar como nueva a alguien que ya había escrito antes.
# ---------------------------------------------------------------------
historial = Table(
    "historial", meta,
    Column("id_telegram", String(20), primary_key=True),
    Column("nombre", Text, nullable=False, default=""),
    Column("primer_mensaje", String(19), nullable=False, default=""),   # "2026-05-09T01:25:39"
    Column("ultimo_mensaje", String(19), nullable=False, default=""),
    Column("fecha_alta", String(19), nullable=False, default=""),       # "" = no se le dio el alta por chat
)
historial_ids = Table(
    "historial_ids", meta,
    Column("id_sugo", String(12), primary_key=True),
    Column("id_telegram", String(20), primary_key=True),
    Column("fecha", String(19), nullable=False, default=""),            # cuándo mandó la captura
)


def cargar_historial(chats: list[dict], ids: list[dict]) -> None:
    """Reemplaza todo el historial por estos datos (en una sola transacción: si falla, queda el anterior)."""
    with _candado, motor.begin() as con:
        con.execute(historial_ids.delete())
        con.execute(historial.delete())
        for i in range(0, len(chats), 2000):
            con.execute(historial.insert(), chats[i:i + 2000])
        for i in range(0, len(ids), 2000):
            con.execute(historial_ids.insert(), ids[i:i + 2000])


def en_historial(id_telegram: str) -> bool:
    with motor.connect() as con:
        return con.execute(select(historial.c.id_telegram)
                           .where(historial.c.id_telegram == str(id_telegram))).first() is not None


def resumen_historial() -> dict:
    with motor.connect() as con:
        return {
            "chats": con.execute(select(func.count()).select_from(historial)).scalar() or 0,
            "con_alta": con.execute(select(func.count()).select_from(historial)
                                    .where(historial.c.fecha_alta != "")).scalar() or 0,
            "ids": con.execute(select(func.count()).select_from(historial_ids)).scalar() or 0,
        }


def buscar_historial(buscado: str, limite: int = 50) -> list[dict]:
    """
    Chats del historial que coinciden con lo buscado: ID de Sugo (exacta o parte), ID de Telegram
    (exacta) o nombre (parte). Cada uno con sus IDs de Sugo y si esa persona está en las altas del bot.
    """
    from sqlalchemy import or_
    buscado = buscado.strip()
    if not buscado:
        return []
    h, i = historial.c, historial_ids.c
    with motor.connect() as con:
        if buscado.isdigit():
            por_sugo = select(i.id_telegram).where(i.id_sugo.like(f"%{buscado}%"))
            donde = or_(h.id_telegram == buscado, h.id_telegram.in_(por_sugo))
        else:
            donde = func.lower(h.nombre).like(f"%{buscado.lower()}%")
        chats = con.execute(select(historial).where(donde).order_by(h.ultimo_mensaje.desc())
                            .limit(limite)).mappings().all()
        ids_tg = [c["id_telegram"] for c in chats]
        sugo = defaultdict(list)
        for r in con.execute(select(i.id_telegram, i.id_sugo).where(i.id_telegram.in_(ids_tg))
                             .order_by(i.fecha)):
            sugo[r[0]].append(r[1])
        en_altas = {r[0] for r in con.execute(select(altas.c.id_telegram).where(altas.c.id_telegram.in_(ids_tg)))}
    return [{**dict(c), "ids_sugo": sugo[c["id_telegram"]], "en_altas": c["id_telegram"] in en_altas}
            for c in chats]


def guardar_captura(id_telegram: str, tipo: str, file_id: str) -> None:
    with _candado:
        _insertar_o_actualizar(capturas, [{"id_telegram": id_telegram, "tipo": tipo, "file_id": file_id,
                                           "fecha": _ahora_utc()}], ["id_telegram", "tipo"])


def capturas_de(id_telegram: str) -> dict[str, dict]:
    with motor.connect() as con:
        filas = con.execute(select(capturas).where(capturas.c.id_telegram == id_telegram)).mappings().all()
    return {f["tipo"]: dict(f) for f in filas}


def leer_fila(archivo: str, fila: int) -> dict | None:
    """Una fila de altas con las claves de la planilla."""
    with motor.connect() as con:
        r = con.execute(select(altas).where((altas.c.archivo == archivo) & (altas.c.fila == fila))).mappings().first()
    if not r:
        return None
    return {planilla: ("TRUE" if r[col] else "FALSE") if col == "alta_dada" else r[col]
            for planilla, col in COLUMNAS_ALTAS.items()}


# ---------------------------------------------------------------------
# Saludos (antes, pestaña "Saludos" de la planilla del mes): a quién saludó el bot y si le
# mandó el seguimiento. Mismo "archivo" que las altas (ej. "Altas SUGO 2026-11").
# ---------------------------------------------------------------------
COLUMNAS_SALUDOS = {"Fecha y hora": "fecha_hora", "Nombre Telegram": "nombre_telegram",
                    "Usuario Telegram": "usuario_telegram", "ID Telegram": "id_telegram",
                    "Primer mensaje": "primer_mensaje", "Seguimiento": "seguimiento"}
saludos = Table(
    "saludos", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("archivo", String(80), nullable=False),
    Column("fila", Integer, nullable=False),
    *[Column(c, Text, nullable=False, default="") for c in COLUMNAS_SALUDOS.values()],
    UniqueConstraint("archivo", "fila", name="saludos_archivo_fila"),
)
# Pasos de migración que se hacen una sola vez (ej. traer los datos de las planillas).
migraciones = Table(
    "migraciones", meta,
    Column("nombre", String(60), primary_key=True),
    Column("cuando", DateTime, nullable=False),
)


def migracion_hecha(nombre: str) -> bool:
    with motor.connect() as con:
        return con.execute(select(migraciones.c.nombre).where(migraciones.c.nombre == nombre)).first() is not None


def marcar_migracion(nombre: str) -> None:
    _insertar_o_actualizar(migraciones, [{"nombre": nombre, "cuando": _ahora_utc()}], ["nombre"])


def siguiente_fila(tabla_nombre: str, archivo: str) -> int:
    """El número para una fila nueva de ese archivo (la fila 1 era el encabezado de la planilla)."""
    tabla = altas if tabla_nombre == "altas" else saludos
    with motor.connect() as con:
        maximo = con.execute(select(func.max(tabla.c.fila)).where(tabla.c.archivo == archivo)).scalar()
    return max(maximo or 1, 1) + 1


def guardar_saludo(archivo: str, fila: int, datos: dict) -> None:
    """Crea o cambia esa fila de saludos (solo las columnas que vienen, con las claves de la planilla)."""
    valores = {COLUMNAS_SALUDOS[k]: str(v) for k, v in datos.items() if k in COLUMNAS_SALUDOS}
    if motor.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    sentencia = insert(saludos).values(archivo=archivo, fila=fila, **valores)
    sentencia = sentencia.on_conflict_do_update(index_elements=["archivo", "fila"], set_=valores) if valores else \
        sentencia.on_conflict_do_nothing(index_elements=["archivo", "fila"])
    with _candado, motor.begin() as con:
        con.execute(sentencia)


# ---------------------------------------------------------------------
# Cambios que hace el panel en las altas (antes se escribían en la planilla)
# ---------------------------------------------------------------------
def _texto_sin_mensaje(usuario: str) -> str:
    return f"Ya dada, sin mensaje (marcada en el panel por {usuario})"


def _fila_para_cambiar(con, archivo: str, numero: int, id_telegram: str):
    r = con.execute(select(altas).where((altas.c.archivo == archivo) & (altas.c.fila == numero))
                    .with_for_update() if motor.dialect.name == "postgresql" else
                    select(altas).where((altas.c.archivo == archivo) & (altas.c.fila == numero))).mappings().first()
    if not r or r["id_telegram"].strip() != id_telegram:
        raise ValueError("La fila cambió mientras mirabas el panel. Actualizá y probá de nuevo.")
    return r


def panel_cambiar_alta(archivo: str, numero: int, id_telegram: str, dar: bool) -> None:
    """Tilda o destilda "Alta dada". Para quitarla, el bot todavía no tiene que haber mandado el mensaje."""
    with _candado, motor.begin() as con:
        r = _fila_para_cambiar(con, archivo, numero, id_telegram)
        if not dar and r["mensaje_enviado"].strip():
            raise ValueError("El bot ya le mandó el mensaje: el alta no se puede quitar desde acá.")
        con.execute(altas.update().where(altas.c.id == r["id"]).values(alta_dada=dar, actualizado=_ahora_utc()))


def panel_ya_dada(archivo: str, numero: int, id_telegram: str, usuario: str) -> None:
    """Alta dada por fuera del bot: se tilda y a la vez se llena "Mensaje enviado" (el bot no manda nada)."""
    with _candado, motor.begin() as con:
        r = _fila_para_cambiar(con, archivo, numero, id_telegram)
        if r["mensaje_enviado"].strip():
            raise ValueError("Esa fila ya tiene el mensaje anotado: no hace falta marcarla.")
        con.execute(altas.update().where(altas.c.id == r["id"]).values(
            alta_dada=True, mensaje_enviado=_texto_sin_mensaje(usuario), actualizado=_ahora_utc()))


def panel_descartar(archivo: str, numero: int, id_telegram: str, descartar: bool) -> None:
    """Descarta una fila (o la restaura). Una fila con el alta dada o con mensaje enviado no se descarta."""
    with _candado, motor.begin() as con:
        r = _fila_para_cambiar(con, archivo, numero, id_telegram)
        if descartar and (r["alta_dada"] or r["mensaje_enviado"].strip()):
            raise ValueError("Esa fila ya tiene el alta dada: no se puede descartar.")
        con.execute(altas.update().where(altas.c.id == r["id"]).values(descartada=descartar,
                                                                        actualizado=_ahora_utc()))


def panel_ya_dadas_del_archivo(archivo: str, usuario: str) -> int:
    """Todas las filas OK sin alta (ni mensaje) de ese archivo quedan como ya dadas, sin mensaje."""
    with _candado, motor.begin() as con:
        resultado = con.execute(altas.update().where(
            (altas.c.archivo == archivo) & (altas.c.estado == "OK") & (altas.c.alta_dada.is_(False))
            & (altas.c.mensaje_enviado == "") & altas.c.descartada.is_(False)
        ).values(alta_dada=True, mensaje_enviado=_texto_sin_mensaje(usuario), actualizado=_ahora_utc()))
        return resultado.rowcount or 0


def panel_editar_fila(archivo: str, numero: int, id_telegram: str, original: dict, cambios: dict) -> None:
    """
    Escribe esos datos (claves de la planilla). Si el bot (o alguien) cambió alguno mientras lo
    tenías abierto, no lo pisa.
    """
    with _candado, motor.begin() as con:
        r = _fila_para_cambiar(con, archivo, numero, id_telegram)
        for c in cambios:
            if " ".join(str(r[COLUMNAS_ALTAS[c]]).split()) != " ".join(str(original.get(c, "")).split()):
                raise ValueError(f"«{c}» cambió mientras lo tenías abierto. Cerrá, abrí de nuevo y corregilo.")
        con.execute(altas.update().where(altas.c.id == r["id"]).values(
            **{COLUMNAS_ALTAS[c]: v for c, v in cambios.items()}, actualizado=_ahora_utc()))


# ---------------------------------------------------------------------
# Consultas en la base (antes se escribían en la planilla "Consultas SUGO"). Todas vienen de la
# web (las líderes con cuenta); el grupo de Telegram ya no se usa. Cada una se identifica por
# (pestana = "aaaa-mm", fila), como cuando estaban en la planilla.
# ---------------------------------------------------------------------
def nueva_consulta(pestana: str, datos: dict) -> int:
    """Guarda una consulta nueva y devuelve su número de fila."""
    valores = {COLUMNAS_CONSULTAS[k]: str(v) for k, v in datos.items() if k in COLUMNAS_CONSULTAS}
    with _candado, motor.begin() as con:
        maximo = con.execute(select(func.max(consultas.c.fila)).where(consultas.c.pestana == pestana)).scalar()
        numero = max(maximo or 1, 1) + 1
        con.execute(consultas.insert().values(pestana=pestana, fila=numero, actualizado=_ahora_utc(), **valores))
    recalcular_totales([_dia_consulta(valores.get("fecha_hora", ""))])
    return numero


def _consulta_para_cambiar(con, pestana: str, numero: int, id_sugo: str):
    consulta = select(consultas).where((consultas.c.pestana == pestana) & (consultas.c.fila == numero))
    if motor.dialect.name == "postgresql":
        consulta = consulta.with_for_update()
    r = con.execute(consulta).mappings().first()
    if not r or r["id_sugo"].strip() != id_sugo:
        raise ValueError("La consulta cambió mientras mirabas el panel. Actualizá y probá de nuevo.")
    return r


def responder_consulta(pestana: str, numero: int, id_sugo: str, respuesta: str, respondido: str) -> str:
    """Guarda la respuesta y la deja RESUELTA (la líder la ve en su página). Devuelve de quién es."""
    with _candado, motor.begin() as con:
        r = _consulta_para_cambiar(con, pestana, numero, id_sugo)
        if r["estado"] != "PENDIENTE" or r["respuesta"].strip():
            raise ValueError("Esa consulta ya no está pendiente.")
        con.execute(consultas.update().where(consultas.c.id == r["id"]).values(
            estado="RESUELTA", respuesta=respuesta, respondido=respondido, leida=False, actualizado=_ahora_utc()))
    recalcular_totales([_dia_consulta(r["fecha_hora"])])
    return r["usuario_telegram"]


def editar_respuesta_consulta(pestana: str, numero: int, id_sugo: str, original: str, respuesta: str) -> None:
    """Corrige la respuesta de una consulta ya RESUELTA. Si otra persona la cambió mientras tanto, no la pisa."""
    with _candado, motor.begin() as con:
        r = _consulta_para_cambiar(con, pestana, numero, id_sugo)
        if r["estado"] != "RESUELTA":
            raise ValueError("Solo se pueden editar consultas ya respondidas.")
        if " ".join(r["respuesta"].split()) != " ".join(original.split()):
            raise ValueError("La respuesta cambió mientras la editabas. Actualizá y probá de nuevo.")
        con.execute(consultas.update().where(consultas.c.id == r["id"]).values(
            respuesta=respuesta, leida=False, actualizado=_ahora_utc()))   # cambió: que la vuelva a leer


def cambiar_estado_consulta(pestana: str, numero: int, id_sugo: str, desde: str, hacia: str) -> None:
    """Descartar (PENDIENTE -> DESCARTADA) o volver a pendiente (DESCARTADA -> PENDIENTE)."""
    with _candado, motor.begin() as con:
        r = _consulta_para_cambiar(con, pestana, numero, id_sugo)
        if r["estado"] != desde or (desde == "PENDIENTE" and r["respuesta"].strip()):
            raise ValueError("Solo se pueden descartar consultas pendientes sin respuesta." if desde == "PENDIENTE"
                             else "Esa consulta no está descartada.")
        con.execute(consultas.update().where(consultas.c.id == r["id"]).values(estado=hacia,
                                                                               actualizado=_ahora_utc()))
    recalcular_totales([_dia_consulta(r["fecha_hora"])])


def recalcular_totales(dias: list[str]) -> None:
    """Vuelve a contar recibidas/atendidas/descartadas de esos días ("aaaa-mm-dd") con lo que hay en la base."""
    dias = {d for d in dias if d}
    if not dias:
        return
    with motor.connect() as con:
        filas = con.execute(select(consultas.c.fecha_hora, consultas.c.estado)).all()
    totales = {d: Counter() for d in dias}
    for fecha_hora, estado in filas:
        dia = _dia_consulta(fecha_hora)
        if dia in totales:
            totales[dia]["recibidas"] += 1
            if estado == "RESUELTA":
                totales[dia]["resueltas"] += 1
            elif estado == "DESCARTADA":
                totales[dia]["descartadas"] += 1
    with _candado:
        _insertar_o_actualizar(consultas_dia, [{"dia": d, "recibidas": t["recibidas"], "resueltas": t["resueltas"],
                                                "descartadas": t["descartadas"]} for d, t in totales.items()], ["dia"])


def cerrar_consultas_del_grupo() -> int:
    """Las consultas del grupo de Telegram que quedaron pendientes pasan a DESCARTADA (el grupo ya no se usa)."""
    with _candado, motor.begin() as con:
        pendientes = con.execute(select(consultas.c.id, consultas.c.fecha_hora).where(
            (consultas.c.estado == "PENDIENTE") & ~consultas.c.usuario_telegram.like(PREFIJO_WEB + "%"))).all()
        if pendientes:
            con.execute(consultas.update().where(consultas.c.id.in_([p.id for p in pendientes]))
                        .values(estado="DESCARTADA", actualizado=_ahora_utc()))
    recalcular_totales([_dia_consulta(p.fecha_hora) for p in pendientes])
    return len(pendientes)



# ---------------------------------------------------------------------
# Búsquedas puntuales para el bot (cada una trae solo las filas que necesita, con índices)
# ---------------------------------------------------------------------
def _datos_alta(r) -> dict:
    return {planilla: ("TRUE" if r[col] else "FALSE") if col == "alta_dada" else r[col]
            for planilla, col in COLUMNAS_ALTAS.items()}


def altas_donde(archivos: list[str] | None = None, id_telegram: str | None = None, id_sugo: str | None = None,
                por_avisar: bool = False, capacitacion: str | None = None) -> list[tuple[str, int, dict]]:
    """
    Altas que cumplen esos filtros, de la más vieja a la más nueva: (archivo, fila, datos con las
    claves de la planilla). archivos=None busca en toda la historia.
    """
    consulta = select(altas).where(altas.c.descartada.is_(False))
    if archivos is not None:
        consulta = consulta.where(altas.c.archivo.in_(archivos))
    if id_telegram is not None:
        consulta = consulta.where(altas.c.id_telegram == id_telegram)
    if id_sugo is not None:
        consulta = consulta.where(altas.c.id_sugo == id_sugo)
    if por_avisar:
        consulta = consulta.where(altas.c.alta_dada.is_(True) & altas.c.mensaje_enviado.in_(["", "FALSE", "false"])
                                  & (altas.c.id_telegram != ""))
    if capacitacion is not None:
        consulta = consulta.where(altas.c.capacitacion_asignada.contains(capacitacion))
    with motor.connect() as con:
        filas = con.execute(consulta.order_by(altas.c.archivo, altas.c.fila)).mappings().all()
    return [(r["archivo"], r["fila"], _datos_alta(r)) for r in filas]


def estados_altas(archivos: list[str]) -> list[tuple[str, int, str, str, str, bool]]:
    """(archivo, fila, id_telegram, nombre, estado, alta_dada) de las filas con ID de Telegram."""
    c = altas.c
    with motor.connect() as con:
        return [tuple(r) for r in con.execute(
            select(c.archivo, c.fila, c.id_telegram, c.nombre_telegram, c.estado, c.alta_dada)
            .where(c.archivo.in_(archivos) & (c.id_telegram != "") & c.descartada.is_(False))
            .order_by(c.archivo, c.fila))]


def ids_de_altas_y_saludos(archivos: list[str]) -> set[str]:
    with motor.connect() as con:
        ids = {r[0] for r in con.execute(select(altas.c.id_telegram).where(altas.c.archivo.in_(archivos)))}
        ids |= {r[0] for r in con.execute(select(saludos.c.id_telegram).where(saludos.c.archivo.in_(archivos)))}
    ids.discard("")
    return {i.strip() for i in ids}


def ids_con_alta(ids: list[str], archivos: list[str]) -> set[str]:
    """Cuáles de esos IDs de Telegram tienen alguna fila en altas (en esos archivos)."""
    if not ids:
        return set()
    with motor.connect() as con:
        return {r[0] for r in con.execute(select(altas.c.id_telegram).where(
            altas.c.archivo.in_(archivos) & altas.c.id_telegram.in_(ids)))}


def saludos_donde(archivos: list[str], id_telegram: str | None = None,
                  sin_seguimiento: bool = False) -> list[tuple[str, int, dict]]:
    consulta = select(saludos).where(saludos.c.archivo.in_(archivos))
    if id_telegram is not None:
        consulta = consulta.where(saludos.c.id_telegram == id_telegram)
    if sin_seguimiento:
        consulta = consulta.where((saludos.c.seguimiento == "") & (saludos.c.id_telegram != ""))
    with motor.connect() as con:
        filas = con.execute(consulta.order_by(saludos.c.archivo, saludos.c.fila)).mappings().all()
    return [(r["archivo"], r["fila"], {k: r[c] for k, c in COLUMNAS_SALUDOS.items()}) for r in filas]


# ---------------------------------------------------------------------
# Panel de altas: la página pedida y los contadores, resueltos por la base (no se traen todas)
# ---------------------------------------------------------------------
ESTADOS_PARA_REVISAR = ("REVISAR", "AGENCIA INCORRECTA", "SIN VERIFICAR", "RECHAZADA", "YA ES MIEMBRO")


def _con_alta():
    """Una fila cuenta como "con alta" si está tildada o si "Mensaje enviado" ya tiene algo."""
    from sqlalchemy import or_
    return or_(altas.c.alta_dada.is_(True), altas.c.mensaje_enviado != "")


def pagina_altas(archivos: list[str], filtro: str, buscado: str, viejas_primero: bool, pagina: int,
                 por_pagina: int, prefijo_hoy: str) -> tuple[list[dict], int, int]:
    """
    (filas de esa página con las claves de la planilla + archivo/fila, total con el filtro, total sin filtro).
    filtro: "", "hoy", "alta", "ok", "incompleto", "revisar" (los mismos grupos que el panel) o
    "descartada" (solo las descartadas; con cualquier otro filtro, las descartadas no aparecen).
    """
    from sqlalchemy import and_, not_, or_
    c = altas.c
    donde = [c.archivo.in_(archivos), c.descartada.is_(filtro == "descartada")]
    con_alta = _con_alta()
    if filtro == "hoy":
        donde.append(c.fecha_hora.like(prefijo_hoy + "%"))
    elif filtro == "alta":
        donde.append(con_alta)
    elif filtro == "ok":
        donde += [not_(con_alta), c.estado == "OK"]
    elif filtro == "incompleto":
        donde += [not_(con_alta), c.estado == "INCOMPLETO"]
    elif filtro == "revisar":
        donde += [not_(con_alta), c.estado.notin_(["OK", "INCOMPLETO"])]
    if buscado:
        patron = f"%{buscado.lower()}%"
        donde.append(or_(func.lower(c.nombre_telegram).like(patron), func.lower(c.usuario_telegram).like(patron),
                         func.lower(c.id_sugo).like(patron)))
    orden = [c.archivo, c.fila] if viejas_primero else [c.archivo.desc(), c.fila.desc()]
    with motor.connect() as con:
        todas = con.execute(select(func.count()).select_from(altas).where(
            c.archivo.in_(archivos) & c.descartada.is_(filtro == "descartada"))).scalar() or 0
        total = con.execute(select(func.count()).select_from(altas).where(and_(*donde))).scalar() or 0
        paginas = max(1, -(-total // por_pagina))
        pagina = min(max(1, pagina), paginas)
        filas = con.execute(select(altas).where(and_(*donde)).order_by(*orden)
                            .offset((pagina - 1) * por_pagina).limit(por_pagina)).mappings().all()
    return [{"archivo": r["archivo"], "fila": r["fila"], "datos": _datos_alta(r), "descartada": r["descartada"]}
            for r in filas], total, todas


def resumen_altas(archivos: list[str], prefijo_hoy: str, archivo_anterior: str) -> dict:
    """Los números de las tarjetas del panel (sobre todas las filas, no solo la página)."""
    from sqlalchemy import and_, case, not_
    c = altas.c
    con_alta = _con_alta()
    def contar(condicion):
        return func.coalesce(func.sum(case((condicion, 1), else_=0)), 0)
    with motor.connect() as con:
        r = con.execute(select(
            contar(c.fecha_hora.like(prefijo_hoy + "%")).label("hoy"),
            contar(and_(c.estado == "OK", not_(con_alta))).label("ok"),
            contar(c.estado.in_(ESTADOS_PARA_REVISAR)).label("revisar"),
            contar(c.estado == "INCOMPLETO").label("incompletas"),
            contar(con_alta).label("altas"),
            contar(and_(c.archivo == archivo_anterior, c.estado == "OK", c.alta_dada.is_(False),
                        c.mensaje_enviado == "")).label("pendientes_mes_anterior"),
        ).where(c.archivo.in_(archivos) & c.descartada.is_(False))).mappings().first()
        descartadas = con.execute(select(func.count()).select_from(altas).where(
            c.archivo.in_(archivos) & c.descartada.is_(True))).scalar() or 0
    return {**{k: int(v or 0) for k, v in r.items()}, "descartadas": int(descartadas)}


# ---------------------------------------------------------------------
# Usuarios del equipo que se registraron con un link de invitación (solo si REGISTRO_INVITACIONES=true).
# Los "dueños" siguen en la variable ADMIN_USUARIOS: son los únicos que invitan y sacan gente.
# De cada invitación se guarda solo la huella (sha256) del código, nunca el código.
# ---------------------------------------------------------------------
usuarios_panel = Table(
    "usuarios_panel", meta,
    Column("usuario", String(40), primary_key=True),
    Column("clave", Text, nullable=False),               # cifrada (nunca la contraseña en sí)
    Column("creado", DateTime, nullable=False),
    Column("invitado_por", String(40), nullable=False, default=""),
    Column("dueno", Boolean, nullable=False, default=False),   # puede invitar y sacar gente, como los de la variable
)
invitaciones = Table(
    "invitaciones", meta,
    Column("huella", String(64), primary_key=True),
    Column("creada", DateTime, nullable=False),
    Column("creada_por", String(40), nullable=False),
    Column("vence", DateTime, nullable=False),
    Column("usada_por", String(40), nullable=True),
    Column("usada_en", DateTime, nullable=True),
)


def _huella_codigo(codigo: str) -> str:
    import hashlib
    return hashlib.sha256(codigo.encode()).hexdigest()


def usuarios_registrados() -> dict[str, str]:
    """{"usuario": "contraseña cifrada"} de los que entraron con invitación."""
    with motor.connect() as con:
        return {r.usuario: r.clave for r in con.execute(select(usuarios_panel.c.usuario, usuarios_panel.c.clave))}


def listar_usuarios_registrados() -> list[dict]:
    with motor.connect() as con:
        filas = con.execute(select(usuarios_panel.c.usuario, usuarios_panel.c.creado, usuarios_panel.c.invitado_por,
                                   usuarios_panel.c.dueno)
                            .order_by(usuarios_panel.c.creado.desc())).mappings().all()
    return [dict(f) for f in filas]


def duenos_registrados() -> set[str]:
    with motor.connect() as con:
        return set(con.execute(select(usuarios_panel.c.usuario).where(usuarios_panel.c.dueno.is_(True))).scalars())


def cambiar_dueno(usuario: str, dueno: bool) -> None:
    with _candado, motor.begin() as con:
        if not con.execute(usuarios_panel.update().where(usuarios_panel.c.usuario == usuario)
                           .values(dueno=dueno)).rowcount:
            raise ValueError("Ese usuario no existe.")


def borrar_usuario_registrado(usuario: str) -> None:
    """Lo saca del panel: sus sesiones abiertas dejan de valer en el próximo pedido."""
    with _candado, motor.begin() as con:
        if not con.execute(usuarios_panel.delete().where(usuarios_panel.c.usuario == usuario)).rowcount:
            raise ValueError("Ese usuario no existe.")
        con.execute(sesiones_panel.delete().where(sesiones_panel.c.usuario == usuario))


def crear_invitacion(codigo: str, creada_por: str, horas: int) -> None:
    ahora = _ahora_utc()
    with motor.begin() as con:
        con.execute(invitaciones.insert().values(huella=_huella_codigo(codigo), creada=ahora, creada_por=creada_por,
                                                 vence=ahora + timedelta(hours=horas)))


def invitacion_valida(codigo: str) -> bool:
    """Existe, no se usó y no venció."""
    if not codigo:
        return False
    with motor.connect() as con:
        r = con.execute(select(invitaciones).where(invitaciones.c.huella == _huella_codigo(codigo))).mappings().first()
    return bool(r) and r["usada_por"] is None and r["vence"] > _ahora_utc()


def usar_invitacion(codigo: str, usuario: str, clave_cifrada: str, ocupados: set[str]) -> None:
    """
    Crea el usuario y marca la invitación como usada, todo junto (si dos personas usan el mismo link a la
    vez, entra solo una). `ocupados`: nombres que no se pueden usar (dueños, cuentas de líderes).
    """
    huella = _huella_codigo(codigo)
    ahora = _ahora_utc()
    with _candado, motor.begin() as con:
        r = con.execute(select(invitaciones).where(invitaciones.c.huella == huella)).mappings().first()
        if not r or r["usada_por"] is not None or r["vence"] <= ahora:
            raise ValueError("El link de invitación no vale (ya se usó o venció). Pedí uno nuevo.")
        if (usuario in ocupados
                or con.execute(select(usuarios_panel.c.usuario).where(usuarios_panel.c.usuario == usuario)).first()
                or con.execute(select(chicas.c.usuario).where(chicas.c.usuario == usuario)).first()):
            raise ValueError(f"El usuario «{usuario}» ya existe. Elegí otro.")
        marcada = con.execute(invitaciones.update()
                              .where((invitaciones.c.huella == huella) & invitaciones.c.usada_por.is_(None))
                              .values(usada_por=usuario, usada_en=ahora))
        if not marcada.rowcount:
            raise ValueError("El link de invitación no vale (ya se usó o venció). Pedí uno nuevo.")
        con.execute(usuarios_panel.insert().values(usuario=usuario, clave=clave_cifrada, creado=ahora,
                                                   invitado_por=r["creada_por"], dueno=False))


def invitaciones_pendientes() -> list[dict]:
    """Las que todavía se pueden usar (para mostrarlas y poder anularlas)."""
    with motor.connect() as con:
        filas = con.execute(select(invitaciones.c.huella, invitaciones.c.creada, invitaciones.c.creada_por,
                                   invitaciones.c.vence)
                            .where(invitaciones.c.usada_por.is_(None) & (invitaciones.c.vence > _ahora_utc()))
                            .order_by(invitaciones.c.creada.desc())).mappings().all()
    return [dict(f) for f in filas]


def anular_invitacion(huella: str) -> None:
    with motor.begin() as con:
        con.execute(invitaciones.delete().where((invitaciones.c.huella == huella) & invitaciones.c.usada_por.is_(None)))


def borrar_invitaciones_viejas() -> None:
    """Las vencidas o usadas hace más de 30 días ya no sirven para nada."""
    limite = _ahora_utc() - timedelta(days=30)
    with motor.begin() as con:
        con.execute(invitaciones.delete().where(invitaciones.c.vence < limite))


# ---------------------------------------------------------------------
# Sesiones del panel (antes en la memoria del servidor: cada publicación cerraba todas).
# Se guarda solo la huella (sha256) del identificador de la cookie, nunca el identificador.
# ---------------------------------------------------------------------
DIAS_SESION = 30   # si nadie la usa en este tiempo, se borra
sesiones_panel = Table(
    "sesiones_panel", meta,
    Column("huella", String(64), primary_key=True),
    Column("usuario", String(40), nullable=False),
    Column("ultimo_uso", DateTime, nullable=False),
)


def _huella_sesion(sid: str) -> str:
    import hashlib
    return hashlib.sha256(sid.encode()).hexdigest()


def crear_sesion(sid: str, usuario: str) -> None:
    _insertar_o_actualizar(sesiones_panel, [{"huella": _huella_sesion(sid), "usuario": usuario,
                                             "ultimo_uso": _ahora_utc()}], ["huella"])


def usuario_de_sesion(sid: str) -> str | None:
    """De quién es esa sesión (None si no existe o venció). Anota el uso como mucho una vez por hora."""
    if not sid:
        return None
    huella = _huella_sesion(sid)
    ahora = _ahora_utc()
    with motor.connect() as con:
        r = con.execute(select(sesiones_panel).where(sesiones_panel.c.huella == huella)).mappings().first()
    if not r:
        return None
    if ahora - r["ultimo_uso"] > timedelta(days=DIAS_SESION):
        borrar_sesion(sid)
        return None
    if ahora - r["ultimo_uso"] > timedelta(hours=1):
        with motor.begin() as con:
            con.execute(sesiones_panel.update().where(sesiones_panel.c.huella == huella).values(ultimo_uso=ahora))
    return r["usuario"]


def borrar_sesion(sid: str) -> None:
    with motor.begin() as con:
        con.execute(sesiones_panel.delete().where(sesiones_panel.c.huella == _huella_sesion(sid)))


def borrar_sesiones_vencidas() -> None:
    with motor.begin() as con:
        con.execute(sesiones_panel.delete().where(
            sesiones_panel.c.ultimo_uso < _ahora_utc() - timedelta(days=DIAS_SESION)))


# ---------------------------------------------------------------------
# Latidos: el bot anota acá cada vuelta de revisión; /salud avisa si dejó de latir.
# ---------------------------------------------------------------------
latidos = Table(
    "latidos", meta,
    Column("nombre", String(40), primary_key=True),
    Column("cuando", DateTime, nullable=False),
)


def latido(nombre: str) -> None:
    _insertar_o_actualizar(latidos, [{"nombre": nombre, "cuando": _ahora_utc()}], ["nombre"])


def segundos_desde_latido(nombre: str) -> float | None:
    with motor.connect() as con:
        cuando = con.execute(select(latidos.c.cuando).where(latidos.c.nombre == nombre)).scalar()
    return (_ahora_utc() - cuando).total_seconds() if cuando else None


def base_responde() -> bool:
    from sqlalchemy import text
    with motor.connect() as con:
        return con.execute(text("SELECT 1")).scalar() == 1


# ---------------------------------------------------------------------
# Configuración guardada (ej. la clave que firma las cookies): sobrevive a reinicios y no
# depende de ninguna otra variable.
# ---------------------------------------------------------------------
configuracion = Table(
    "configuracion", meta,
    Column("clave", String(60), primary_key=True),
    Column("valor", Text, nullable=False),
)


def valor_config(clave: str, crear) -> str:
    """El valor guardado de esa clave; si no existe, se guarda crear() y se devuelve."""
    meta.create_all(motor, tables=[configuracion])
    with motor.connect() as con:
        valor = con.execute(select(configuracion.c.valor).where(configuracion.c.clave == clave)).scalar()
    if valor:
        return valor
    valor = crear()
    with motor.begin() as con:
        if motor.dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        con.execute(insert(configuracion).values(clave=clave, valor=valor).on_conflict_do_nothing())
    with motor.connect() as con:   # si otro proceso la guardó al mismo tiempo, vale la suya
        return con.execute(select(configuracion.c.valor).where(configuracion.c.clave == clave)).scalar()


# ---------------------------------------------------------------------
# Inventario de cuentas de TikTok (pestaña "TikTok" del panel; ver inventario_tiktok.py)
# ---------------------------------------------------------------------
tiktok_cuentas = Table(
    "tiktok_cuentas", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("usuario", String(60), nullable=False),
    Column("estado", String(20), nullable=False),
    Column("live_bloqueado", Boolean, nullable=False, default=False),
    Column("mensajes_bloqueados", Boolean, nullable=False, default=False),
    Column("titular", Text, nullable=False, default=""),
    Column("dispositivos", Text, nullable=False, default=""),
    Column("observaciones", Text, nullable=False, default=""),
    Column("creada", DateTime, nullable=False, default=_ahora_utc),
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
    Column("actualizado_por", String(40), nullable=False, default=""),
)
tiktok_restricciones = Table(
    "tiktok_restricciones", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("cuenta_id", Integer, nullable=False, index=True),
    Column("fecha", String(10), nullable=False),          # "aaaa-mm-dd"
    Column("motivo", Text, nullable=False, default=""),
    Column("origen", String(20), nullable=False),
    Column("apelacion", String(20), nullable=False),
    Column("aprendizaje", Text, nullable=False, default=""),
    Column("creada", DateTime, nullable=False, default=_ahora_utc),
    Column("actualizado", DateTime, nullable=False, default=_ahora_utc),
    Column("actualizado_por", String(40), nullable=False, default=""),
)


def tiktok_cuentas_todas() -> list[dict]:
    with motor.connect() as con:
        return [dict(r) for r in con.execute(select(tiktok_cuentas)
                                             .order_by(func.lower(tiktok_cuentas.c.usuario))).mappings()]


def tiktok_cuenta(id_cuenta: int) -> dict | None:
    with motor.connect() as con:
        r = con.execute(select(tiktok_cuentas).where(tiktok_cuentas.c.id == id_cuenta)).mappings().first()
    return dict(r) if r else None


def tiktok_guardar_cuenta(id_cuenta: int | None, datos: dict, por: str) -> int:
    """Crea (id_cuenta None) o cambia una cuenta. ValueError si el usuario ya está en otra cuenta."""
    c = tiktok_cuentas.c
    with _candado, motor.begin() as con:
        repetida = con.execute(select(c.id).where(func.lower(c.usuario) == datos["usuario"].lower())).scalar()
        if repetida and repetida != id_cuenta:
            raise ValueError(f"Ya hay una cuenta con el usuario @{datos['usuario']}.")
        valores = {**datos, "actualizado": _ahora_utc(), "actualizado_por": por}
        if id_cuenta is None:
            return con.execute(tiktok_cuentas.insert().values(**valores, creada=_ahora_utc())).inserted_primary_key[0]
        if not con.execute(tiktok_cuentas.update().where(c.id == id_cuenta).values(**valores)).rowcount:
            raise ValueError("Esa cuenta ya no existe.")
        return id_cuenta


def tiktok_borrar_cuenta(id_cuenta: int) -> None:
    """Borra la cuenta y todas sus restricciones."""
    with _candado, motor.begin() as con:
        con.execute(tiktok_restricciones.delete().where(tiktok_restricciones.c.cuenta_id == id_cuenta))
        con.execute(tiktok_cuentas.delete().where(tiktok_cuentas.c.id == id_cuenta))


def tiktok_restricciones_de(id_cuenta: int | None = None) -> list[dict]:
    """Restricciones (de una cuenta, o de todas), las más nuevas primero, con el usuario de la cuenta."""
    r, c = tiktok_restricciones.c, tiktok_cuentas.c
    consulta = (select(tiktok_restricciones, c.usuario)
                .join(tiktok_cuentas, c.id == r.cuenta_id)
                .order_by(r.fecha.desc(), r.id.desc()))
    if id_cuenta is not None:
        consulta = consulta.where(r.cuenta_id == id_cuenta)
    with motor.connect() as con:
        return [dict(f) for f in con.execute(consulta).mappings()]


def tiktok_guardar_restriccion(id_restriccion: int | None, id_cuenta: int, datos: dict, por: str) -> None:
    r = tiktok_restricciones.c
    with _candado, motor.begin() as con:
        if not con.execute(select(tiktok_cuentas.c.id).where(tiktok_cuentas.c.id == id_cuenta)).first():
            raise ValueError("Esa cuenta ya no existe.")
        valores = {**datos, "actualizado": _ahora_utc(), "actualizado_por": por}
        if id_restriccion is None:
            con.execute(tiktok_restricciones.insert().values(**valores, cuenta_id=id_cuenta, creada=_ahora_utc()))
        elif not con.execute(tiktok_restricciones.update()
                             .where((r.id == id_restriccion) & (r.cuenta_id == id_cuenta)).values(**valores)).rowcount:
            raise ValueError("Esa restricción ya no existe.")


def tiktok_borrar_restriccion(id_restriccion: int, id_cuenta: int) -> None:
    r = tiktok_restricciones.c
    with _candado, motor.begin() as con:
        con.execute(tiktok_restricciones.delete().where((r.id == id_restriccion) & (r.cuenta_id == id_cuenta)))


# ---------------------------------------------------------------------
# Estadísticas del panel
# ---------------------------------------------------------------------
def altas_para_estadisticas(archivos: list[str]) -> list[tuple[str, str, bool, str]]:
    """(fecha_hora, estado, alta_dada, mensaje_enviado) de esos archivos."""
    c = altas.c
    with motor.connect() as con:
        return [tuple(r) for r in con.execute(
            select(c.fecha_hora, c.estado, c.alta_dada, c.mensaje_enviado)
            .where(c.archivo.in_(archivos) & c.descartada.is_(False)))]
