"""El panel (altas, paginado, sesiones, /salud) y las consultas de las líderes."""
import json
import random
import re
from datetime import datetime, timedelta

import pytest

import db
import planilla_web
import servidor


@pytest.fixture
def equipo(monkeypatch):
    """Cliente del panel con una sesión del equipo (usuario "admin")."""
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(servidor, "cargar_usuarios", lambda: {"admin": generate_password_hash("clave")})
    cliente = servidor.app.test_client()
    pagina = cliente.get("/admin/ingresar").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    r = cliente.post("/admin/ingresar", data={"csrf": csrf, "usuario": "admin", "clave": "clave"})
    assert r.status_code == 302
    cliente.csrf = csrf
    return cliente


def _cargar_altas(meses, cantidad=120):
    actual, anterior = meses
    az = random.Random(1)
    ahora = datetime.now(planilla_web.ZONA)
    for i in range(cantidad):
        archivo = actual if i % 2 else anterior
        db.guardar_parcial(archivo, 2 + i // 2, {
            "Fecha y hora": (ahora - timedelta(hours=az.randint(0, 600))).strftime("%d/%m/%Y %H:%M:%S"),
            "Nombre Telegram": az.choice(["Ana", "Bea", "Caro"]) + str(i), "ID Telegram": str(1000 + i),
            "ID Sugo": str(10**7 + i), "Estado": az.choice(["OK", "INCOMPLETO", "REVISAR", ""]),
            "Alta dada": "TRUE" if az.random() < .3 else "FALSE"})


def test_sesion_sobrevive_a_un_reinicio(equipo):
    assert equipo.get("/admin").status_code == 200
    # Lo que se perdía al publicar: la memoria del servidor. Ahora la sesión está en la base.
    assert db.motor.connect().execute(db.select(db.func.count()).select_from(db.sesiones_panel)).scalar() == 1
    equipo.post("/admin/salir")
    assert equipo.get("/admin").status_code == 302


def test_sin_sesion_redirige_al_ingreso():
    assert servidor.app.test_client().get("/admin").status_code == 302


def test_paginado_filtros_y_busqueda(equipo, meses):
    _cargar_altas(meses)
    d = equipo.get("/admin/tabla").get_json()
    assert d["paginado"]["total"] == 120 and d["paginado"]["paginas"] == 3
    assert d["html"].count("<tr ") == 50
    d = equipo.get("/admin/tabla?pagina=3").get_json()
    assert d["html"].count("<tr ") == 20
    d = equipo.get("/admin/tabla?q=ana").get_json()
    assert 0 < d["paginado"]["total"] < 120
    d = equipo.get("/admin/tabla?filtro=alta").get_json()
    assert d["paginado"]["total"] == d["resumen"]["altas"]
    # Si nada cambió, la actualización automática no vuelve a mandar la tabla
    d2 = equipo.get(f"/admin/tabla?filtro=alta&firma={d['firma']}").get_json()
    assert d2.get("sin_cambios") is True and "html" not in d2


def test_acciones_del_panel(equipo, meses):
    actual = meses[0]
    db.guardar_parcial(actual, 2, {"ID Telegram": "600", "Nombre Telegram": "Fer", "Estado": "OK"})
    base = {"csrf": equipo.csrf, "archivo": actual, "fila": "2", "id_telegram": "600", "nombre": "Fer"}
    fetch = {"X-Pedido": "fetch"}
    assert equipo.post("/admin/alta", data={**base, "accion": "dar"}, headers=fetch).get_json()["ok"]
    assert db.leer_fila(actual, 2)["Alta dada"] == "TRUE"
    assert equipo.post("/admin/alta", data={**base, "accion": "quitar"}, headers=fetch).get_json()["ok"]
    assert equipo.post("/admin/ya-dada", data=base, headers=fetch).get_json()["ok"]
    assert db.leer_fila(actual, 2)["Mensaje enviado"].startswith("Ya dada")
    r = equipo.post("/admin/alta", data={**base, "id_telegram": "otro", "accion": "dar"}, headers=fetch).get_json()
    assert not r["ok"]   # la fila no es de esa persona
    original = json.dumps(db.leer_fila(actual, 2))
    r = equipo.post("/admin/fila", data={**base, "original": original, "Obs. agencia": "corregido"}).get_json()
    assert r["ok"] and db.leer_fila(actual, 2)["Obs. agencia"] == "corregido"


def test_csrf_vencido_no_cambia_nada(equipo, meses):
    db.guardar_parcial(meses[0], 2, {"ID Telegram": "600", "Estado": "OK"})
    r = equipo.post("/admin/alta", data={"csrf": "malo", "archivo": meses[0], "fila": "2", "id_telegram": "600",
                                         "accion": "dar"}, headers={"X-Pedido": "fetch"}).get_json()
    assert not r["ok"] and db.leer_fila(meses[0], 2)["Alta dada"] == "FALSE"


def test_consulta_de_una_lider_y_respuesta(equipo, monkeypatch):
    import consultas_web
    este = consultas_web.pestanas()[0]
    numero = db.nueva_consulta(este, {"Fecha y hora": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                                      "Nombre Telegram": "Ana", "Usuario Telegram": "web:ana",
                                      "ID Sugo": "12345678", "Consulta": "¿cuándo cobro?", "Estado": "PENDIENTE"})
    avisos = []
    monkeypatch.setattr(servidor.avisos, "encolar", avisos.append)
    datos = {"csrf": equipo.csrf, "pestana": este, "fila": numero, "id_sugo": "12345678"}
    assert equipo.post("/admin/consultas/responder", data={**datos, "respuesta": "el viernes"}).get_json()["ok"]
    assert avisos == ["ana"]
    assert not equipo.post("/admin/consultas/responder", data={**datos, "respuesta": "otra"}).get_json()["ok"]
    assert servidor._atendidas()["atendidas_mes"] == 1
    editar = {**datos, "original": "el viernes", "respuesta": "el jueves"}
    assert equipo.post("/admin/consultas/editar", data=editar).get_json()["ok"]
    assert db.leer_consultas([este])[0]["respuesta"] == "el jueves"
    assert not equipo.post("/admin/consultas/editar", data=editar).get_json()["ok"]   # ya cambió: no se pisa
    assert not equipo.post("/admin/consultas/editar", data={**editar, "original": "el jueves",
                                                             "respuesta": " "}).get_json()["ok"]


def test_consulta_repetida_muestra_las_anteriores_del_mismo_id(equipo):
    import consultas_web
    este = consultas_web.pestanas()[0]
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    base = {"Fecha y hora": ahora, "Nombre Telegram": "Ana", "Usuario Telegram": "web:ana", "Estado": "PENDIENTE"}
    primera = db.nueva_consulta(este, {**base, "ID Sugo": "777", "Consulta": "no le llega el pago"})
    db.responder_consulta(este, primera, "777", "ya se lo pasé a Sugo", "hoy")
    db.nueva_consulta(este, {**base, "ID Sugo": "777", "Consulta": "sigue sin pago"})
    db.nueva_consulta(este, {**base, "ID Sugo": "888", "Consulta": "otra chica"})
    filas = {f["consulta"]: f for f in servidor._filas_consultas()[0]}
    assert [o["respuesta"] for o in filas["sigue sin pago"]["otras"]] == ["ya se lo pasé a Sugo"]
    assert [o["consulta"] for o in filas["no le llega el pago"]["otras"]] == ["sigue sin pago"]
    assert filas["otra chica"]["otras"] == []
    html = equipo.get("/admin/consultas").get_data(as_text=True)
    assert "Ya consultada" in html and "ya se lo pasé a Sugo" in html


def test_descartar_y_restaurar_consulta(equipo):
    import consultas_web
    este = consultas_web.pestanas()[0]
    numero = db.nueva_consulta(este, {"Fecha y hora": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                                      "Usuario Telegram": "web:ana", "ID Sugo": "12345678", "Consulta": "x",
                                      "Estado": "PENDIENTE"})
    datos = {"csrf": equipo.csrf, "pestana": este, "fila": numero, "id_sugo": "12345678"}
    assert equipo.post("/admin/consultas/descartar", data=datos).get_json()["ok"]
    assert equipo.post("/admin/consultas/restaurar", data=datos).get_json()["ok"]


def test_consultas_de_mas_de_15_dias_se_borran_pero_quedan_los_totales():
    vieja = (datetime.now() - timedelta(days=20)).strftime("%d/%m/%Y %H:%M:%S")
    db.nueva_consulta("2026-01", {"Fecha y hora": vieja, "Usuario Telegram": "web:ana", "ID Sugo": "1",
                                  "Consulta": "vieja", "Estado": "RESUELTA"})
    db.borrar_consultas_viejas()
    assert db.leer_consultas(["2026-01"]) == []
    assert sum(t["resueltas"] for t in db.totales_consultas().values()) == 1


def test_salud():
    cliente = servidor.app.test_client()
    d = cliente.get("/salud").get_json()
    assert d["base"] == "ok" and d["bot"] == "sin datos todavía"
    db.latido("bot")
    r = cliente.get("/salud")
    assert r.status_code == 200 and r.get_json()["bot"] == "ok"


def test_bloqueo_por_usuario_desde_muchas_ip(monkeypatch):
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(servidor, "cargar_usuarios", lambda: {"admin": generate_password_hash("clave")})
    servidor._fallos.clear()
    cliente = servidor.app.test_client()
    for i in range(servidor.MAX_INTENTOS_USUARIO):
        monkeypatch.setattr(servidor, "_ip", lambda i=i: f"10.0.0.{i}")
        csrf = re.search(r'name="csrf" value="([^"]+)"', cliente.get("/admin/ingresar").get_data(as_text=True)).group(1)
        cliente.post("/admin/ingresar", data={"csrf": csrf, "usuario": "admin", "clave": "mala"})
    monkeypatch.setattr(servidor, "_ip", lambda: "10.0.1.1")   # IP nueva, contraseña correcta: igual bloqueado
    csrf = re.search(r'name="csrf" value="([^"]+)"', cliente.get("/admin/ingresar").get_data(as_text=True)).group(1)
    r = cliente.post("/admin/ingresar", data={"csrf": csrf, "usuario": "admin", "clave": "clave"})
    assert r.status_code == 401 and "Demasiados intentos" in r.get_data(as_text=True)
    servidor._fallos.clear()


def test_clave_de_cookies_queda_guardada():
    primera = db.valor_config("prueba", lambda: "uno")
    assert primera == "uno" and db.valor_config("prueba", lambda: "dos") == "uno"


def test_estadisticas(equipo, meses):
    ahora = datetime.now(planilla_web.ZONA)
    llegada = (ahora - timedelta(hours=30)).strftime("%d/%m/%Y %H:%M:%S")
    envio = (ahora - timedelta(hours=20)).strftime("%d/%m/%Y %H:%M:%S")
    db.guardar_parcial(meses[0], 2, {"Fecha y hora": llegada, "ID Telegram": "1", "Estado": "OK", "Alta dada": "TRUE",
                                     "Mensaje enviado": f"Enviado {envio}"})
    db.guardar_parcial(meses[0], 3, {"Fecha y hora": llegada, "ID Telegram": "2", "Estado": "REVISAR"})
    import estadisticas
    e = estadisticas.calcular()
    assert (e["total"], e["con_alta"], e["tasa_ok"], e["enviadas"], e["demora_mediana"]) == (2, 1, 50, 1, 10.0)
    assert equipo.get("/admin/estadisticas").status_code == 200


def test_paginas_publicas_legales():
    cliente = servidor.app.test_client()
    for ruta, texto in (("/privacidad", "Política de privacidad"), ("/terminos", "Términos y condiciones")):
        r = cliente.get(ruta)
        assert r.status_code == 200 and texto in r.get_data(as_text=True)
    assert b"/terminos" in cliente.get("/sitemap.xml").data
    inicio = cliente.get("/").get_data(as_text=True)
    assert "adultos" not in inicio.lower() and "binance" not in inicio.lower()
    assert 'href="/privacidad"' in inicio and 'href="/terminos"' in inicio


def test_clic_de_videollamadas_se_cuenta(monkeypatch):
    contados = []
    monkeypatch.setattr(servidor, "_sumar", contados.append)
    cliente = servidor.app.test_client()
    for opcion in ("video", "adultos", "safe", "otra"):
        cliente.post(f"/v?o={opcion}", headers={"User-Agent": "Mozilla/5.0"})
    assert contados == ["clic_adultos", "clic_adultos", "clic_safe"]



def test_descartar_y_restaurar_prospecto(equipo, meses):
    actual = meses[0]
    db.guardar_parcial(actual, 2, {"ID Telegram": "600", "Nombre Telegram": "Fulana", "Estado": "REVISAR"})
    db.guardar_parcial(actual, 3, {"ID Telegram": "601", "Nombre Telegram": "Buena", "Estado": "OK"})
    base = {"csrf": equipo.csrf, "archivo": actual, "fila": "2", "id_telegram": "600", "nombre": "Fulana"}
    fetch = {"X-Pedido": "fetch"}
    r = equipo.post("/admin/descartar", data={**base, "accion": "descartar"}, headers=fetch).get_json()
    assert r["ok"]
    d = equipo.get("/admin/tabla").get_json()
    assert "Fulana" not in d["html"] and "Buena" in d["html"]
    assert d["resumen"]["descartadas"] == 1 and d["resumen"]["revisar"] == 0
    d = equipo.get("/admin/tabla?filtro=descartada").get_json()
    assert "Fulana" in d["html"] and "Buena" not in d["html"] and "Restaurar" in d["html"]
    r = equipo.post("/admin/descartar", data={**base, "accion": "restaurar"}, headers=fetch).get_json()
    assert r["ok"] and "Fulana" in equipo.get("/admin/tabla").get_json()["html"]


def test_no_se_descarta_una_fila_con_alta(equipo, meses):
    db.guardar_parcial(meses[0], 2, {"ID Telegram": "600", "Estado": "OK", "Alta dada": "TRUE"})
    r = equipo.post("/admin/descartar", data={"csrf": equipo.csrf, "archivo": meses[0], "fila": "2",
                                              "id_telegram": "600", "accion": "descartar"},
                    headers={"X-Pedido": "fetch"}).get_json()
    assert not r["ok"] and "alta" in r["mensaje"]


def test_lider_carga_consultas_con_familia():
    from werkzeug.security import generate_password_hash
    db.crear_chica("lucia", "Lucía", "12345678", generate_password_hash("clave"), "admin")
    db.cambiar_chica("lucia", clave_temporal=False)
    cliente = servidor.app.test_client()
    pagina = cliente.get("/consultas/ingresar").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    assert cliente.post("/consultas/ingresar", data={"csrf": csrf, "usuario": "lucia", "clave": "clave"}).status_code == 302
    pagina = cliente.get("/consultas").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    assert 'name="familia"' in pagina and "<option>Lunovas</option>" in pagina
    fetch = {"X-Pedido": "fetch", "Accept": "application/json"}
    base = {"csrf": csrf, "id_sugo": "12345678"}
    d = cliente.post("/consultas/nueva", data={**base, "consulta": "uno", "familia": "Super Novas"},
                     headers=fetch).get_json()
    assert d["ok"] and 'data-familia="Super Novas"' in d["html"]
    d = cliente.post("/consultas/nueva", data={**base, "consulta": "dos"}, headers=fetch).get_json()
    assert d["ok"] and 'data-familia=""' in d["html"]
    d = cliente.post("/consultas/nueva", data={**base, "consulta": "tres", "familia": "Inventada"},
                     headers=fetch).get_json()
    assert not d["ok"]
    familias = sorted(f["familia"] for f in db.consultas_de("lucia", list(__import__("consultas_web").pestanas())))
    assert familias == ["", "Super Novas"]


def test_lider_ve_respuestas_anteriores_del_mismo_id_y_el_admin_la_familia(equipo):
    import consultas_web
    from werkzeug.security import generate_password_hash
    este = consultas_web.pestanas()[0]
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    base = {"Fecha y hora": ahora, "Estado": "PENDIENTE"}
    # Otra líder ya consultó por el 77777777 y se le respondió; una consulta sin responder no se muestra.
    vieja = db.nueva_consulta(este, {**base, "Nombre Telegram": "Marta", "Usuario Telegram": "web:marta",
                                     "ID Sugo": "77777777", "Consulta": "no le llega el pago"})
    db.responder_consulta(este, vieja, "77777777", "ya se lo pasé a Sugo", "20/11/2026 10:30:00")
    db.nueva_consulta(este, {**base, "Nombre Telegram": "Marta", "Usuario Telegram": "web:marta",
                             "ID Sugo": "77777777", "Consulta": "sin responder todavía"})
    db.crear_chica("lucia", "Lucía", "", generate_password_hash("clave"), "admin")
    db.cambiar_chica("lucia", clave_temporal=False)
    cliente = servidor.app.test_client()
    pagina = cliente.get("/consultas/ingresar").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    cliente.post("/consultas/ingresar", data={"csrf": csrf, "usuario": "lucia", "clave": "clave"})
    csrf = re.search(r'name="csrf" value="([^"]+)"', cliente.get("/consultas").get_data(as_text=True)).group(1)
    d = cliente.post("/consultas/nueva", data={"csrf": csrf, "id_sugo": "77777777", "consulta": "sigue sin pago",
                                               "familia": "Vega"},
                     headers={"X-Pedido": "fetch", "Accept": "application/json"}).get_json()
    assert d["ok"] and "Respuestas anteriores de este ID (1)" in d["html"]
    assert "ya se lo pasé a Sugo" in d["html"] and "Marta" in d["html"] and "20/11 10:30" in d["html"]
    assert "sin responder todavía" not in d["html"]
    # Otro ID sin historia: sin bloque.
    d = cliente.post("/consultas/nueva", data={"csrf": csrf, "id_sugo": "88888888", "consulta": "otra"},
                     headers={"X-Pedido": "fetch", "Accept": "application/json"}).get_json()
    assert d["html"].count("Respuestas anteriores") == 1
    # En el panel de admin se ve la familia que eligió.
    html = equipo.get("/admin/consultas").get_data(as_text=True)
    assert '<span class="familia-tag" title="Familia que eligió la líder">Vega</span>' in html


def test_id_privado_no_muestra_consultas_de_otras_lideres():
    import consultas_web
    este = consultas_web.pestanas()[0]
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    base = {"Fecha y hora": ahora, "Estado": "PENDIENTE", "ID Sugo": "322454752"}
    def consulta(quien, texto, respuesta=None):
        n = db.nueva_consulta(este, {**base, "Nombre Telegram": quien, "Usuario Telegram": "web:" + quien,
                                     "Consulta": texto})
        if respuesta:
            db.responder_consulta(este, n, "322454752", respuesta, ahora)
    consulta("marta", "chiste de marta", "jaja de marta")
    consulta("lucia", "chiste de lucia", "jaja de lucia")
    consulta("lucia", "otra de lucia")
    filas = {f["consulta"]: f for f in servidor._mis_filas({"usuario": "lucia"})}
    assert [o["respuesta"] for o in filas["otra de lucia"]["anteriores"]] == ["jaja de lucia"]
    assert filas["chiste de lucia"]["anteriores"] == []


def _archivo_historial(chats, ids, version=1):
    import gzip
    import io
    return io.BytesIO(gzip.compress(json.dumps({"version": version, "chats": chats, "ids": ids}).encode()))


def test_cargar_y_buscar_historial(equipo, meses):
    chats = [["900", "Mariel", "2026-05-09T01:25:39", "2026-11-09T20:50:22", "2026-05-09T02:44:21"],
             ["901", "Sol", "2025-01-02T10:00:00", "2025-01-03T10:00:00", ""]]
    ids = [["245575895", "900", "2026-05-09T02:09:29"]]
    r = equipo.post("/admin/historial/cargar", content_type="multipart/form-data",
                    data={"csrf": equipo.csrf, "archivo": (_archivo_historial(chats, ids), "historial.json.gz")})
    assert "Historial cargado: 2 chats y 1 IDs" in r.get_data(as_text=True)
    assert db.resumen_historial() == {"chats": 2, "con_alta": 1, "ids": 1}
    db.guardar_parcial(meses[0], 2, {"ID Telegram": "900", "Nombre Telegram": "Mariel"})
    pagina = equipo.get("/admin/historial?q=245575895").get_data(as_text=True)
    assert "Mariel" in pagina and "09/05/2026" in pagina and "Sí, está en Altas" in pagina and "Sol" not in pagina
    assert "Sol" in equipo.get("/admin/historial?q=sol").get_data(as_text=True)
    assert "Mariel" in equipo.get("/admin/historial?q=900").get_data(as_text=True)
    # Volver a cargar reemplaza todo
    equipo.post("/admin/historial/cargar", content_type="multipart/form-data",
                data={"csrf": equipo.csrf, "archivo": (_archivo_historial(chats[1:], []), "h.json.gz")})
    assert db.resumen_historial() == {"chats": 1, "con_alta": 0, "ids": 0}


def test_historial_archivo_invalido_no_cambia_nada(equipo):
    db.cargar_historial([{"id_telegram": "1", "nombre": "x", "primer_mensaje": "", "ultimo_mensaje": "",
                          "fecha_alta": ""}], [])
    for archivo in (_archivo_historial([["2", "y", "", "", ""]], [], version=9),
                    __import__("io").BytesIO(b"no es gzip")):
        r = equipo.post("/admin/historial/cargar", content_type="multipart/form-data",
                        data={"csrf": equipo.csrf, "archivo": (archivo, "h.json.gz")})
        assert "no es el historial" in r.get_data(as_text=True)
    r = equipo.post("/admin/historial/cargar", content_type="multipart/form-data",
                    data={"csrf": "malo", "archivo": (_archivo_historial([["3", "z", "", "", ""]], []), "h.gz")})
    assert "vencido" in r.get_data(as_text=True)
    assert db.resumen_historial()["chats"] == 1 and db.en_historial("1")


def test_lider_marca_respuestas_como_leidas(equipo, monkeypatch):
    import consultas_web
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(servidor.avisos, "encolar", lambda usuario: None)
    db.crear_chica("sol", "Sol", "12345678", generate_password_hash("clave"), "admin")
    db.cambiar_chica("sol", clave_temporal=False)
    este = consultas_web.pestanas()[0]
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    numeros = [db.nueva_consulta(este, {"Fecha y hora": ahora, "Usuario Telegram": "web:sol", "ID Sugo": "12345678",
                                        "Consulta": f"pregunta {i}", "Estado": "PENDIENTE"}) for i in range(3)]
    otra = db.nueva_consulta(este, {"Fecha y hora": ahora, "Usuario Telegram": "web:ana", "ID Sugo": "12345678",
                                    "Consulta": "de otra", "Estado": "PENDIENTE"})
    for n in numeros[:2] + [otra]:
        assert equipo.post("/admin/consultas/responder", data={"csrf": equipo.csrf, "pestana": este, "fila": n,
                                                               "id_sugo": "12345678", "respuesta": "sí"}).get_json()["ok"]
    cliente = servidor.app.test_client()
    pagina = cliente.get("/consultas/ingresar").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    cliente.post("/consultas/ingresar", data={"csrf": csrf, "usuario": "sol", "clave": "clave"})
    pagina = cliente.get("/consultas").get_data(as_text=True)
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina).group(1)
    assert pagina.count(" data-sin-leer ") == 2   # las 2 respondidas, no la pendiente
    fetch = {"X-Pedido": "fetch", "Accept": "application/json"}

    def leidas(usuario="sol"):
        return sorted(f["fila"] for f in db.consultas_de(usuario, [este]) if f["leida"])

    d = cliente.post("/consultas/leida", data={"csrf": csrf, "pestana": este, "fila": numeros[0]}, headers=fetch).get_json()
    assert d["ok"] and d["html"].count(" data-sin-leer ") == 1 and leidas() == [numeros[0]]
    d = cliente.post("/consultas/leida", data={"csrf": csrf, "pestana": este, "fila": numeros[0], "leida": "no"},
                     headers=fetch).get_json()
    assert d["ok"] and leidas() == []
    # No puede tocar las de otra líder ni una pendiente
    cliente.post("/consultas/leida", data={"csrf": csrf, "pestana": este, "fila": otra}, headers=fetch)
    cliente.post("/consultas/leida", data={"csrf": csrf, "pestana": este, "fila": numeros[2]}, headers=fetch)
    assert leidas("ana") == [] and leidas() == []
    assert not cliente.post("/consultas/leida", data={"csrf": "malo", "todas": "si"}, headers=fetch).get_json()["ok"]
    d = cliente.post("/consultas/leida", data={"csrf": csrf, "todas": "si"}, headers=fetch).get_json()
    assert d["ok"] and "data-sin-leer" not in d["html"] and leidas() == sorted(numeros[:2])
    # Si el equipo corrige la respuesta, vuelve a quedar sin leer
    assert equipo.post("/admin/consultas/editar", data={"csrf": equipo.csrf, "pestana": este, "fila": numeros[0],
                                                        "id_sugo": "12345678", "original": "sí",
                                                        "respuesta": "no, mejor el lunes"}).get_json()["ok"]
    assert leidas() == [numeros[1]]


# ---------------------------------------------------------------------
# Registro con link de invitación
# ---------------------------------------------------------------------
@pytest.fixture
def con_registro(monkeypatch):
    monkeypatch.setattr(servidor, "REGISTRO_INVITACIONES", True)
    servidor._fallos.clear()
    yield
    servidor._fallos.clear()


def _link_de(pagina: str) -> str:
    return re.search(r'class="enlace">([^<]+)<', pagina).group(1)


def _registrarse(link: str, usuario="nueva", clave="clave-larga-1", repetir=None):
    cliente = servidor.app.test_client()
    codigo = link.split("codigo=")[1]
    pagina = cliente.get(f"/admin/registro?codigo={codigo}")
    if pagina.status_code != 200:
        return cliente, pagina
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina.get_data(as_text=True)).group(1)
    r = cliente.post("/admin/registro", data={"csrf": csrf, "codigo": codigo, "usuario": usuario, "clave": clave,
                                              "repetir": clave if repetir is None else repetir})
    return cliente, r


def test_registro_apagado_no_existe(equipo):
    assert servidor.app.test_client().get("/admin/registro?codigo=x").status_code == 404
    assert equipo.get("/admin/usuarios").status_code == 404
    assert "/admin/usuarios" not in equipo.get("/admin").get_data(as_text=True)


def test_registro_con_invitacion_de_un_solo_uso(equipo, con_registro):
    assert "/admin/usuarios" in equipo.get("/admin").get_data(as_text=True)
    link = _link_de(equipo.post("/admin/usuarios/invitar", data={"csrf": equipo.csrf}).get_data(as_text=True))
    assert db.invitaciones_pendientes() and link.split("codigo=")[1] not in str(db.invitaciones_pendientes())
    # contraseña corta o que no coincide: no se crea nada y el link sigue valiendo
    assert _registrarse(link, clave="corta")[1].status_code == 400
    assert _registrarse(link, repetir="otra-cosa-123")[1].status_code == 400
    cliente, r = _registrarse(link)
    assert r.status_code == 302 and cliente.get("/admin").status_code == 200
    # el mismo link no sirve dos veces
    assert _registrarse(link, usuario="otra")[1].status_code == 404
    # quien se registró no es dueño: no ve "Usuarios"
    assert cliente.get("/admin/usuarios").status_code == 404
    # el dueño lo saca y su sesión deja de valer
    pagina = equipo.post("/admin/usuarios/sacar", data={"csrf": equipo.csrf, "usuario": "nueva"})
    assert "ya no puede entrar" in pagina.get_data(as_text=True)
    assert cliente.get("/admin").status_code == 302


def test_registro_no_pisa_a_un_dueno_ni_usa_links_vencidos(equipo, con_registro):
    link = _link_de(equipo.post("/admin/usuarios/invitar", data={"csrf": equipo.csrf}).get_data(as_text=True))
    assert "ya existe" in _registrarse(link, usuario="admin")[1].get_data(as_text=True)
    with db.motor.begin() as con:
        con.execute(db.invitaciones.update().values(vence=datetime(2000, 1, 1)))
    assert _registrarse(link)[1].status_code == 404


def test_codigos_inventados_bloquean_la_ip(con_registro):
    cliente = servidor.app.test_client()
    for _ in range(servidor.MAX_INTENTOS):   # 5 códigos que no existen desde una misma IP
        assert cliente.get("/admin/registro?codigo=inventado").status_code == 404
    assert cliente.get("/admin/registro?codigo=inventado").status_code == 429


def test_anular_invitacion(equipo, con_registro):
    link = _link_de(equipo.post("/admin/usuarios/invitar", data={"csrf": equipo.csrf}).get_data(as_text=True))
    huella = db.invitaciones_pendientes()[0]["huella"]
    equipo.post("/admin/usuarios/anular", data={"csrf": equipo.csrf, "huella": huella})
    assert _registrarse(link)[1].status_code == 404


def test_dueno_registrado_puede_invitar(equipo, con_registro):
    link = _link_de(equipo.post("/admin/usuarios/invitar", data={"csrf": equipo.csrf}).get_data(as_text=True))
    ella, _ = _registrarse(link, usuario="ella")
    assert ella.get("/admin/usuarios").status_code == 404
    equipo.post("/admin/usuarios/dueno", data={"csrf": equipo.csrf, "usuario": "ella", "dueno": "si"})
    pagina = ella.get("/admin/usuarios")
    assert pagina.status_code == 200
    csrf = re.search(r'name="csrf" value="([^"]+)"', pagina.get_data(as_text=True)).group(1)
    assert "class=\"enlace\"" in ella.post("/admin/usuarios/invitar", data={"csrf": csrf}).get_data(as_text=True)
    # a un dueño de la variable no se lo puede tocar desde el panel
    r = ella.post("/admin/usuarios/sacar", data={"csrf": csrf, "usuario": "admin"}).get_data(as_text=True)
    assert "ADMIN_USUARIOS" in r
