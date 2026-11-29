"""Inventario de cuentas de TikTok (pestaña "TikTok" del panel)."""
import re
from datetime import date, datetime, timedelta

import db
import inventario_tiktok
import planilla_web
from test_web import equipo  # noqa: F401  (fixture del cliente con sesión)


def _hoy() -> date:
    """La fecha de hoy en Argentina (la que usa la web), no la de la máquina que corre las pruebas."""
    return datetime.now(planilla_web.ZONA).date()


def _id_de(respuesta) -> int:
    return int(re.search(r"/admin/tiktok/cuenta/(\d+)", respuesta.headers["Location"]).group(1))


def _cuenta(equipo, usuario="@NovaShop", **extra):
    datos = {"csrf": equipo.csrf, "usuario": usuario, "estado": "activa",
             "titular": "Nova", "dispositivos": "Samsung A54", **extra}
    return equipo.post("/admin/tiktok/cuenta", data=datos)


def test_solo_el_equipo_entra():
    import servidor
    r = servidor.app.test_client().get("/admin/tiktok")
    assert r.status_code == 302 and "/admin/ingresar" in r.headers["Location"]


def test_alta_edicion_y_usuario_repetido(equipo):
    r = _cuenta(equipo, live_bloqueado="si")
    assert r.status_code == 302
    id_cuenta = _id_de(r)
    c = db.tiktok_cuenta(id_cuenta)
    assert c["usuario"] == "NovaShop" and c["live_bloqueado"] and not c["mensajes_bloqueados"]
    # Otro con el mismo usuario (sin importar mayúsculas): no se carga.
    r = _cuenta(equipo, usuario="novashop")
    assert r.status_code == 400 and "Ya hay una cuenta" in r.get_data(as_text=True)
    assert len(db.tiktok_cuentas_todas()) == 1
    # Editar la misma sí se puede.
    r = _cuenta(equipo, id=str(id_cuenta), estado="bloqueada")
    assert r.status_code == 302 and db.tiktok_cuenta(id_cuenta)["estado"] == "bloqueada"
    assert not db.tiktok_cuenta(id_cuenta)["live_bloqueado"]   # se destildó


def test_datos_invalidos_no_se_guardan(equipo):
    assert _cuenta(equipo, usuario="  ").status_code == 400
    assert _cuenta(equipo, estado="eliminada").status_code == 400
    r = equipo.post("/admin/tiktok/cuenta", data={"csrf": "vencido", "usuario": "x", "estado": "activa"})
    assert r.status_code == 400 and not db.tiktok_cuentas_todas()


def test_restricciones_tablero_y_borrado(equipo):
    a = _id_de(_cuenta(equipo, usuario="a"))
    b = _id_de(_cuenta(equipo, usuario="b"))
    hoy = _hoy()
    base = {"csrf": equipo.csrf, "motivo": "Spam", "origen": "live"}
    for cuenta, apelacion in ((a, "sin_apelar"), (a, "aprobada"), (a, "rechazada"), (b, "aprobada")):
        r = equipo.post("/admin/tiktok/restriccion", data={**base, "cuenta": str(cuenta), "apelacion": apelacion,
                                                           "fecha": hoy.isoformat()})
        assert r.status_code == 302
    # Fecha futura: no.
    r = equipo.post("/admin/tiktok/restriccion", data={**base, "cuenta": str(a), "apelacion": "sin_apelar",
                                                       "fecha": (hoy + timedelta(days=2)).isoformat()})
    assert r.status_code == 400 and "futura" in r.get_data(as_text=True)

    t = inventario_tiktok.tablero(db.tiktok_cuentas_todas(), db.tiktok_restricciones_de(), hoy)
    assert t["restricciones"] == 4 and t["por_apelacion"]["sin_apelar"] == 1
    assert t["tasa_exito"] == 67                     # 2 aprobadas de 3 resueltas
    assert t["top"][0]["usuario"] == "a" and t["top"][0]["cantidad"] == 3
    assert t["evolucion"][-1]["valor"] == 4

    pagina = equipo.get("/admin/tiktok").get_data(as_text=True)
    assert "@a" in pagina and "67%" in pagina and "1 sin apelar" in pagina

    # Editar una restricción y borrarla.
    rid = db.tiktok_restricciones_de(b)[0]["id"]
    equipo.post("/admin/tiktok/restriccion", data={**base, "cuenta": str(b), "id": str(rid), "apelacion": "en_revision",
                                                   "fecha": hoy.isoformat(), "aprendizaje": "No mostrar el link"})
    assert db.tiktok_restricciones_de(b)[0]["apelacion"] == "en_revision"
    equipo.post("/admin/tiktok/restriccion/borrar", data={"csrf": equipo.csrf, "cuenta": str(b), "id": str(rid)})
    assert not db.tiktok_restricciones_de(b)

    # Borrar la cuenta se lleva sus restricciones.
    equipo.post("/admin/tiktok/cuenta/borrar", data={"csrf": equipo.csrf, "id": str(a)})
    assert db.tiktok_cuenta(a) is None and not db.tiktok_restricciones_de()


def test_exportar_csv(equipo):
    a = _id_de(_cuenta(equipo, usuario="a", titular="=HYPERLINK(1)"))
    equipo.post("/admin/tiktok/restriccion", data={"csrf": equipo.csrf, "cuenta": str(a), "motivo": "Spam",
                                                   "origen": "video", "apelacion": "sin_apelar",
                                                   "fecha": _hoy().isoformat()})
    r = equipo.get("/admin/tiktok/exportar/cuentas.csv")
    texto = r.get_data().decode("utf-8")
    assert r.mimetype == "text/csv" and texto.startswith("﻿Usuario;Estado")
    assert "'=HYPERLINK(1)" in texto                  # no queda como fórmula en Excel
    texto = equipo.get("/admin/tiktok/exportar/restricciones.csv").get_data().decode("utf-8")
    assert "a;" in texto and "Sin apelar" in texto
    assert equipo.get("/admin/tiktok/exportar/otra.csv").status_code == 404
