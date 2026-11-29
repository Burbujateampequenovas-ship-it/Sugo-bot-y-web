"""
Objetivo del mes (reemplaza la planilla "_OBJETIVO <MES>.xlsx").

Se carga a mano: los diamantes de cada día (en el código, "puntos"), los gastos y la configuración del mes (niveles de
objetivo con su bono, % de comisión, diamantes por dólar y valor del dólar). Todo lo demás se
calcula acá, igual que las fórmulas de la planilla:

  • Faltan = meta − total;  Diario = meta / días del mes;  Necesario por día = faltan / días restantes
  • Comisión (USD) = meta × comisión% / diamantes por dólar
  • Bonos (USD): al llegar a un nivel se cobran los bonos de ese nivel y de los anteriores
  • Ganancia = comisión + bonos;  Ganancia limpia = ganancia − gastos (los gastos en pesos se pasan a dólares)
"""
import calendar
import copy
import re
from datetime import date

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
MES_VALIDO = re.compile(r"\d{4}-(0[1-9]|1[0-2])")

# Para el primer mes (los siguientes copian la configuración del anterior).
CONFIG_INICIAL = {
    "niveles": [{"nombre": "Objetivo 1", "meta": 0, "bono": 0},
                {"nombre": "Objetivo 2", "meta": 0, "bono": 0},
                {"nombre": "Objetivo 3", "meta": 0, "bono": 0}],
    "comision": 22.0,
    "puntos_por_usd": 5000,
    "dolar": 1640.0,
}
GASTOS_INICIALES = ["Monedas", "Premios", "Recargas celus", "Otros"]


def nombre_mes(mes: str) -> str:
    anio, m = map(int, mes.split("-"))
    return f"{MESES[m - 1]} {anio}"


def mes_vecino(mes: str, salto: int) -> str:
    anio, m = map(int, mes.split("-"))
    total = anio * 12 + (m - 1) + salto
    return f"{total // 12}-{total % 12 + 1:02d}"


def dias_del_mes(mes: str) -> int:
    anio, m = map(int, mes.split("-"))
    return calendar.monthrange(anio, m)[1]


def leer_monto(texto: str) -> float:
    """
    "1300000", "1.300.000", "80+240+150", "92,5" -> número. Acepta sumas como en la planilla.
    Lanza ValueError si no se entiende.
    """
    texto = (texto or "").strip().replace(" ", "").replace("$", "")
    if not texto:
        return 0.0
    total = 0.0
    for parte in texto.split("+"):
        if not parte:
            raise ValueError("monto")
        if "," in parte:                       # 1.300,50 -> 1300.50
            parte = parte.replace(".", "").replace(",", ".")
        elif parte.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", parte):
            parte = parte.replace(".", "")     # 1.300.000 -> 1300000
        if not re.fullmatch(r"\d+(\.\d+)?", parte):
            raise ValueError("monto")
        total += float(parte)
    return total


def leer_puntos(texto: str) -> int | None:
    """Puntos de un día: solo números (los puntos y espacios se ignoran). Vacío -> None."""
    limpio = re.sub(r"[.\s,]", "", texto or "")
    if not limpio:
        return None
    if not limpio.isdigit() or len(limpio) > 12:
        raise ValueError("puntos")
    return int(limpio)


def config_valida(datos: dict) -> dict:
    """Normaliza lo que manda el formulario de configuración (lanza ValueError con un mensaje claro)."""
    config = copy.deepcopy(CONFIG_INICIAL)
    niveles = []
    for n in datos.get("niveles", []):
        nombre = " ".join(str(n.get("nombre", "")).split())[:40]
        if not nombre and not n.get("meta"):
            continue
        meta = leer_puntos(str(n.get("meta", ""))) or 0
        bono = leer_puntos(str(n.get("bono", ""))) or 0
        niveles.append({"nombre": nombre or f"Objetivo {len(niveles) + 1}", "meta": meta, "bono": bono})
    if not niveles:
        raise ValueError("Tiene que haber al menos un objetivo.")
    config["niveles"] = sorted(niveles, key=lambda n: n["meta"])
    try:
        config["comision"] = float(str(datos.get("comision", "")).replace(",", "."))
        config["puntos_por_usd"] = int(leer_puntos(str(datos.get("puntos_por_usd", ""))) or 0)
        config["dolar"] = leer_monto(str(datos.get("dolar", "")))
    except ValueError:
        raise ValueError("Revisá la comisión, los diamantes por dólar y el valor del dólar.") from None
    if not (0 <= config["comision"] <= 100) or config["puntos_por_usd"] <= 0 or config["dolar"] <= 0:
        raise ValueError("La comisión va de 0 a 100, y los diamantes por dólar y el dólar tienen que ser mayores a 0.")
    return config


def calcular(mes: str, config: dict, puntos: dict[int, int], gastos: list[dict], hoy: date | None = None) -> dict:
    """Todos los números de la página a partir de lo cargado."""
    dias_mes = dias_del_mes(mes)
    ppu = config["puntos_por_usd"] or 1
    dolar = config["dolar"] or 1
    pct = config["comision"] / 100
    niveles = config["niveles"]

    cargados = {d: p for d, p in puntos.items() if p is not None and 1 <= d <= dias_mes}
    total = sum(cargados.values())
    ultimo = max(cargados, default=0)
    restantes = dias_mes - ultimo
    promedio = total / len(cargados) if cargados else 0
    proyeccion = total + promedio * restantes

    # Gastos (los que están en pesos se pasan a dólares)
    filas_gastos, gastos_usd = [], 0.0
    for g in gastos:
        try:
            monto = leer_monto(g["monto"])
            valido = True
        except ValueError:
            monto, valido = 0.0, False
        usd = monto / dolar if g["moneda"] == "ARS" else monto
        gastos_usd += usd
        filas_gastos.append({**g, "valor": monto, "usd": usd, "valido": valido})

    filas_niveles, bonos_acumulados = [], 0
    for n in niveles:
        bonos_acumulados += n["bono"]
        comision_usd = n["meta"] * pct / ppu
        bonos_usd = bonos_acumulados / ppu
        ganancia_usd = comision_usd + bonos_usd
        faltan = max(n["meta"] - total, 0)
        filas_niveles.append({
            **n,
            "faltan": faltan,
            "diario_plan": n["meta"] / dias_mes,
            "necesario": (faltan / restantes) if restantes else (0 if not faltan else None),
            "avance": (total / n["meta"]) if n["meta"] else 0,
            "alcanzado": bool(n["meta"]) and total >= n["meta"],
            "llega_al_ritmo": bool(n["meta"]) and proyeccion >= n["meta"],
            "bono_usd": n["bono"] / ppu,
            "bono_ars": n["bono"] / ppu * dolar,
            "comision_usd": comision_usd,
            "bonos_usd": bonos_usd,
            "ganancia_usd": ganancia_usd,
            "ganancia_ars": ganancia_usd * dolar,
            "limpia_usd": ganancia_usd - gastos_usd,
            "limpia_ars": (ganancia_usd - gastos_usd) * dolar,
        })

    # "Si el mes cerrara hoy": comisión sobre lo hecho + bonos de los niveles ya alcanzados
    bonos_hoy = sum(n["bono"] for n in niveles if n["meta"] and total >= n["meta"])
    hoy_usd = total * pct / ppu + bonos_hoy / ppu

    principal = filas_niveles[-1] if filas_niveles else None   # el objetivo más alto
    maximo = max([n["meta"] for n in niveles] + [total, 1])
    anio, m = map(int, mes.split("-"))
    hoy = hoy or date.today()
    # Objetivo de cada día, ajustado: lo que faltaba para el objetivo más alto ese día, dividido los días
    # que quedaban sin cargar (incluido ese). Si un día se supera, el de los siguientes baja; si no se llega,
    # sube. Un día todavía sin cargar no cuenta como un día en cero.
    meta = principal["meta"] if principal else 0
    filas_dias, acumulado, hechos = [], 0, 0
    for d in range(1, dias_mes + 1):
        p = cargados.get(d)
        objetivo_dia = max(meta - acumulado, 0) / (dias_mes - hechos) if meta else 0
        acumulado += p or 0
        hechos += p is not None
        dia = date(anio, m, d)
        filas_dias.append({
            "dia": d, "etiqueta": f"{DIAS_SEMANA[dia.weekday()]} {d:02d}/{m:02d}", "puntos": p,
            "acumulado": acumulado if p is not None else None, "es_hoy": dia == hoy, "futuro": dia > hoy,
            "objetivo": objetivo_dia, "llego": p is not None and p >= objetivo_dia,
        })

    if (anio, m) == (hoy.year, hoy.month):
        sugerido = hoy.day                      # mes actual: el día de hoy
    elif date(anio, m, 1) < hoy:
        sugerido = ultimo or 1                  # mes pasado: el último cargado
    else:
        sugerido = 1
    return {
        "inicio_semana": date(anio, m, 1).weekday(), "dia_sugerido": sugerido,
        "mes": mes, "nombre_mes": nombre_mes(mes), "dias_mes": dias_mes, "total": total, "ultimo": ultimo,
        "cargados": len(cargados), "restantes": restantes, "promedio": promedio, "proyeccion": proyeccion,
        "niveles": filas_niveles, "principal": principal, "maximo": maximo,
        "gastos": filas_gastos, "gastos_usd": gastos_usd, "gastos_ars": gastos_usd * dolar,
        "hoy_usd": hoy_usd, "hoy_ars": hoy_usd * dolar, "dias": filas_dias, "config": config,
    }
