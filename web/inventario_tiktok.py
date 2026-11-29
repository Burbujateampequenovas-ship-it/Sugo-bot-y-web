"""
Inventario de las cuentas de TikTok de la agencia (pestaña "TikTok" del panel, solo el equipo).

Por cada cuenta: estado, si tiene el LIVE o los mensajes bloqueados, titular, dispositivos y
notas. Por cada restricción que recibe: fecha, motivo, origen, cómo va la apelación y qué se aprendió.
Acá están las listas de opciones, la validación de los formularios, el tablero y la exportación a CSV.
Las tablas y las consultas a la base están en db.py.
"""
import csv
import io
import re
from collections import Counter
from datetime import date

ESTADOS = {"activa": "Activa", "bloqueada": "Bloqueada"}
ORIGENES = {"live": "LIVE", "video": "Video", "comentario": "Comentario o mensaje", "perfil": "Perfil",
            "otro": "Otro"}
APELACIONES = {"sin_apelar": "Sin apelar", "en_revision": "En revisión", "aprobada": "Aprobada",
               "rechazada": "Rechazada", "no_apelable": "No se puede apelar"}
# Sugerencias para el campo "Motivo" (se puede escribir cualquier otro).
MOTIVOS = ["Contenido engañoso o spam", "Desnudez o contenido sexual", "Seguridad de menores",
           "Actividades peligrosas", "Lenguaje ofensivo o acoso", "Derechos de autor / música",
           "Bienes o servicios regulados", "Integridad y autenticidad", "Redirigir a otra plataforma",
           "Edad mínima en LIVE", "Otro"]

FECHA_VALIDA = re.compile(r"\d{4}-\d{2}-\d{2}")
MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
MESES_EVOLUCION = 6


def _texto(form, campo: str, largo: int) -> str:
    return " ".join(str(form.get(campo, "")).split())[:largo]


def _texto_largo(form, campo: str, largo: int = 2000) -> str:
    """Como _texto, pero respeta los saltos de línea (notas, aprendizaje)."""
    lineas = [" ".join(l.split()) for l in str(form.get(campo, "")).replace("\r", "").split("\n")]
    return "\n".join(lineas).strip()[:largo]


def leer_cuenta(form) -> dict:
    """Los datos de la ficha de una cuenta, validados. ValueError con un mensaje para mostrar si algo está mal."""
    usuario = _texto(form, "usuario", 60).lstrip("@").replace(" ", "")
    if not usuario:
        raise ValueError("Falta el usuario de la cuenta.")
    estado = form.get("estado", "")
    if estado not in ESTADOS:
        raise ValueError("Elegí el estado de la cuenta.")
    return {"usuario": usuario, "estado": estado,
            "live_bloqueado": form.get("live_bloqueado") == "si",
            "mensajes_bloqueados": form.get("mensajes_bloqueados") == "si",
            "titular": _texto(form, "titular", 80), "dispositivos": _texto(form, "dispositivos", 200),
            "observaciones": _texto_largo(form, "observaciones")}


def leer_restriccion(form, hoy: date) -> dict:
    fecha = str(form.get("fecha", "")).strip()
    if not FECHA_VALIDA.fullmatch(fecha):
        raise ValueError("Poné la fecha de la restricción.")
    try:
        dia = date.fromisoformat(fecha)
    except ValueError:
        raise ValueError("La fecha no es válida.")
    if dia > hoy:
        raise ValueError("La fecha no puede ser futura.")
    motivo = _texto(form, "motivo", 120)
    if not motivo:
        raise ValueError("Falta el motivo de la restricción.")
    origen, apelacion = form.get("origen", ""), form.get("apelacion", "")
    if origen not in ORIGENES:
        raise ValueError("Elegí el origen (LIVE, video…).")
    if apelacion not in APELACIONES:
        raise ValueError("Elegí cómo va la apelación.")
    return {"fecha": fecha, "motivo": motivo, "origen": origen, "apelacion": apelacion,
            "aprendizaje": _texto_largo(form, "aprendizaje")}


def fecha_corta(iso: str) -> str:
    """"2026-11-14" -> "14/11/2026"."""
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if FECHA_VALIDA.fullmatch(iso or "") else (iso or "")


def tablero(cuentas: list[dict], restricciones: list[dict], hoy: date) -> dict:
    """Los números de arriba de la pestaña, y por cada cuenta cuántas restricciones tiene."""
    por_estado = Counter(c["estado"] for c in cuentas)
    por_apelacion = Counter(r["apelacion"] for r in restricciones)
    resueltas = por_apelacion["aprobada"] + por_apelacion["rechazada"]

    por_cuenta = Counter(r["cuenta_id"] for r in restricciones)
    sin_apelar = Counter(r["cuenta_id"] for r in restricciones if r["apelacion"] == "sin_apelar")
    ultima: dict[int, str] = {}
    for r in restricciones:
        ultima[r["cuenta_id"]] = max(ultima.get(r["cuenta_id"], ""), r["fecha"])
    nombres = {c["id"]: c["usuario"] for c in cuentas}
    top = [{"id": i, "usuario": nombres.get(i, "?"), "cantidad": n}
           for i, n in sorted(por_cuenta.items(), key=lambda x: (-x[1], nombres.get(x[0], "")))[:5]]

    # Restricciones por mes, los últimos 6 meses (incluido el actual).
    meses = []
    a, m = hoy.year, hoy.month
    for _ in range(MESES_EVOLUCION):
        meses.append(f"{a:04d}-{m:02d}")
        a, m = (a, m - 1) if m > 1 else (a - 1, 12)
    meses.reverse()
    por_mes = Counter(r["fecha"][:7] for r in restricciones)
    maximo = max([por_mes[x] for x in meses] + [1])
    evolucion = [{"etiqueta": f"{MESES_CORTOS[int(x[5:]) - 1]} {x[2:4]}", "valor": por_mes[x],
                  "alto": round(por_mes[x] * 100 / maximo)} for x in meses]

    return {"cuentas": len(cuentas), "por_estado": {k: por_estado[k] for k in ESTADOS},
            "restricciones": len(restricciones), "por_apelacion": {k: por_apelacion[k] for k in APELACIONES},
            "tasa_exito": round(por_apelacion["aprobada"] * 100 / resueltas) if resueltas else None,
            "resueltas": resueltas, "top": top, "evolucion": evolucion,
            "por_cuenta": dict(por_cuenta), "sin_apelar_por_cuenta": dict(sin_apelar), "ultima": ultima}


def _celda(valor) -> str:
    """Un valor para el CSV. Si empieza con = + - @, Excel lo tomaría como fórmula: se le antepone '."""
    texto = "Sí" if valor is True else "No" if valor is False else str(valor if valor is not None else "")
    return "'" + texto if texto[:1] in ("=", "+", "-", "@", "\t", "\r") else texto


def csv_cuentas(cuentas: list[dict], t: dict) -> str:
    filas = [["Usuario", "Estado", "LIVE bloqueado", "Mensajes bloqueados", "Titular", "Dispositivos",
              "Restricciones", "Sin apelar", "Última restricción", "Observaciones"]]
    for c in cuentas:
        filas.append([c["usuario"], ESTADOS.get(c["estado"], c["estado"]),
                      c["live_bloqueado"], c["mensajes_bloqueados"], c["titular"], c["dispositivos"],
                      t["por_cuenta"].get(c["id"], 0), t["sin_apelar_por_cuenta"].get(c["id"], 0),
                      fecha_corta(t["ultima"].get(c["id"], "")), c["observaciones"]])
    return _a_csv(filas)


def csv_restricciones(restricciones: list[dict]) -> str:
    filas = [["Cuenta", "Fecha", "Motivo", "Origen", "Apelación", "Aprendizaje"]]
    for r in restricciones:
        filas.append([r["usuario"], fecha_corta(r["fecha"]), r["motivo"], ORIGENES.get(r["origen"], r["origen"]),
                      APELACIONES.get(r["apelacion"], r["apelacion"]), r["aprendizaje"]])
    return _a_csv(filas)


def _a_csv(filas: list[list]) -> str:
    """Con ";" y la marca UTF-8 al principio: así Excel en español lo abre bien, con tildes y columnas."""
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";", lineterminator="\r\n")
    for fila in filas:
        escritor.writerow([_celda(v) for v in fila])
    return "﻿" + salida.getvalue()
