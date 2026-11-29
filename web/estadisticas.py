"""
Números de la pestaña Estadísticas, calculados con lo que ya está en la base: capturas que
llegan, estados, capacitaciones enviadas, cuánto se tarda, horarios, consultas y visitas.
"""
from datetime import date, datetime, timedelta
from statistics import median

import db
import planilla_web

DIAS = 30
ORDEN_ESTADOS = ["OK", "INCOMPLETO", "REVISAR", "SIN VERIFICAR", "AGENCIA INCORRECTA", "RECHAZADA",
                 "YA ES MIEMBRO", "—"]


def _fecha(texto: str) -> datetime | None:
    try:
        return datetime.strptime(texto.strip()[:19], "%d/%m/%Y %H:%M:%S")
    except ValueError:
        return None


def _archivos_desde(desde: date) -> list[str]:
    """Los "archivos" (meses) que cubren desde ese día hasta hoy."""
    meses, d = [], date(desde.year, desde.month, 1)
    hoy = datetime.now(planilla_web.ZONA).date()
    while d <= hoy:
        meses.append(f"{planilla_web.PREFIJO} {d:%Y-%m}")
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return meses


def calcular() -> dict:
    hoy = datetime.now(planilla_web.ZONA).date()
    desde = hoy - timedelta(days=DIAS - 1)
    dias = [desde + timedelta(days=i) for i in range(DIAS)]
    capturas = {d: 0 for d in dias}
    enviadas = {d: 0 for d in dias}
    por_hora = [0] * 24
    estados: dict[str, int] = {}
    demoras = []
    total = con_alta = ok = 0
    for fecha_hora, estado, alta_dada, mensaje in db.altas_para_estadisticas(_archivos_desde(desde)):
        llegada = _fecha(fecha_hora)
        envio = _fecha(mensaje[len("Enviado "):]) if mensaje.startswith("Enviado ") else None
        if envio and envio.date() in enviadas:
            enviadas[envio.date()] += 1
            if llegada and envio >= llegada:
                demoras.append((envio - llegada).total_seconds() / 3600)
        if not llegada or llegada.date() not in capturas:
            continue
        capturas[llegada.date()] += 1
        por_hora[llegada.hour] += 1
        total += 1
        estado = estado.strip() or "—"
        estados[estado] = estados.get(estado, 0) + 1
        ok += estado == "OK"
        con_alta += bool(alta_dada or mensaje.strip())

    consultas = db.totales_consultas(desde.strftime("%Y-%m-%d"))
    atendidas = {d: consultas.get(d.strftime("%Y-%m-%d"), {}).get("resueltas", 0) for d in dias}
    visitas = clics = 0
    for v in db.leer_visitas():
        try:
            dia = datetime.strptime(v["dia"], "%d/%m/%Y").date()
        except ValueError:
            continue
        if dia >= desde:
            visitas += v.get("visitas", 0)
            clics += v.get("clic_safe", 0) + v.get("clic_adultos", 0)

    def serie(valores: dict) -> list[dict]:
        maximo = max(list(valores.values()) + [1])
        return [{"dia": d, "etiqueta": d.strftime("%d/%m"), "valor": n, "alto": round(n * 100 / maximo, 1)}
                for d, n in valores.items()]

    orden = sorted(estados.items(), key=lambda e: (ORDEN_ESTADOS.index(e[0]) if e[0] in ORDEN_ESTADOS else 99, -e[1]))
    maximo_hora = max(por_hora + [1])
    return {
        "dias": DIAS, "total": total, "con_alta": con_alta,
        "tasa_ok": round(ok * 100 / total) if total else None,
        "enviadas": sum(enviadas.values()),
        "demora_mediana": round(median(demoras), 1) if demoras else None,
        "visitas": visitas, "clics": clics,
        "conversion": round(clics * 100 / visitas, 1) if visitas else None,
        "serie_capturas": serie(capturas), "serie_enviadas": serie(enviadas), "serie_atendidas": serie(atendidas),
        "atendidas": sum(atendidas.values()),
        "estados": [{"nombre": n, "valor": v, "porcentaje": round(v * 100 / total) if total else 0,
                     "ancho": round(v * 100 / max(estados.values()), 1)} for n, v in orden],
        "por_hora": [{"hora": h, "valor": n, "alto": round(n * 100 / maximo_hora, 1)} for h, n in enumerate(por_hora)],
    }


def vacio() -> dict:
    """Lo que se muestra si no se pudo calcular (la página igual se ve)."""
    return {"dias": DIAS, "total": 0, "con_alta": 0, "tasa_ok": None, "enviadas": 0, "demora_mediana": None,
            "visitas": 0, "clics": 0, "conversion": None, "serie_capturas": [], "serie_enviadas": [],
            "serie_atendidas": [], "atendidas": 0, "estados": [], "por_hora": []}
