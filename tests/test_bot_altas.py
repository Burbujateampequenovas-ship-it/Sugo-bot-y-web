"""Lo que hace el bot con las capturas, los saludos y las altas (base_altas.py)."""
import asyncio

import pytest

import base_altas
import db

PERSONA = {"Fecha y hora": "12/11/2026 01:00:00", "Nombre Telegram": "Eva", "Usuario Telegram": "@eva",
           "ID Telegram": "500"}
PERFIL = {"ID Sugo": "55555555", "Nombre Sugo": "eva"}
AGENCIA = {"ID agencia": "777", "Estado solicitud": "Pendiente", "Fecha solicitud": "12/11"}


@pytest.fixture
def bot():
    return base_altas.BaseAltas()


def correr(corrutina):
    return asyncio.run(corrutina)


def test_perfil_y_agencia_quedan_ok(bot, meses):
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    assert (r.accion, r.archivo, r.fila["Estado"]) == ("nueva", meses[0], "INCOMPLETO")
    r = correr(bot.guardar(PERSONA, "agencia", AGENCIA))
    assert (r.accion, r.fila["Estado"], r.estado_anterior) == ("actualizada", "OK", "INCOMPLETO")
    assert correr(bot.guardar(PERSONA, "agencia", AGENCIA)).accion == "repetida"


def test_agencia_de_otra_agencia(bot):
    correr(bot.guardar(PERSONA, "perfil", PERFIL))
    r = correr(bot.guardar(PERSONA, "agencia", {**AGENCIA, "ID agencia": "123"}))
    assert r.fila["Estado"] == "AGENCIA INCORRECTA"


def test_id_sugo_de_otra_persona_es_duplicada(bot):
    correr(bot.guardar(PERSONA, "perfil", PERFIL))
    assert correr(bot.guardar({**PERSONA, "ID Telegram": "999"}, "perfil", PERFIL)).accion == "duplicada"


def test_id_sugo_se_busca_en_toda_la_historia(bot):
    db.guardar_parcial("Altas SUGO 2025-03", 7, {"ID Telegram": "42", "ID Sugo": "99999999", "Estado": "OK"})
    r = correr(bot.guardar({**PERSONA, "ID Telegram": "42"}, "perfil", {"ID Sugo": "99999999"}))
    assert (r.accion, r.archivo, r.numero) == ("repetida", "Altas SUGO 2025-03", 7)
    r = correr(bot.guardar({**PERSONA, "ID Telegram": "43"}, "perfil", {"ID Sugo": "99999999"}))
    assert r.accion == "duplicada"


def test_agencia_con_alta_dada_se_ignora(bot, meses):
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    db.panel_cambiar_alta(meses[0], r.numero, "500", True)
    assert correr(bot.guardar(PERSONA, "agencia", AGENCIA)).accion == "con_alta"


def test_sin_boton_mi_agencia_queda_en_revisar_y_despues_se_completa(bot):
    import ia
    correr(bot.guardar(PERSONA, "perfil", PERFIL))
    r = correr(bot.guardar(PERSONA, "agencia", {"ID agencia": "", "Obs. agencia": ia.OBS_SIN_BOTON_AGENCIA}))
    assert r.fila["Estado"] == "REVISAR"
    # Le habilitan el botón y manda Mi Agencia: pisa la observación y queda OK.
    r = correr(bot.guardar(PERSONA, "agencia", {**AGENCIA, "Obs. agencia": ""}))
    assert r.fila["Estado"] == "OK"


def test_imagen_ilegible_queda_en_revisar(bot):
    r = correr(bot.registrar_falla(PERSONA, "No se leyó"))
    assert (r.accion, r.fila["Estado"], r.fila["Obs. perfil"]) == ("nueva", "REVISAR", "No se leyó")


def test_filas_nuevas_numeradas_en_orden(bot):
    numeros = [correr(bot.guardar({**PERSONA, "ID Telegram": str(i)}, "perfil", {"ID Sugo": str(10**7 + i)})).numero
               for i in range(3)]
    assert numeros == [2, 3, 4]


def test_alta_desde_el_panel_y_capacitacion(bot, meses):
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    assert correr(bot.altas_por_avisar()) == []
    db.panel_cambiar_alta(meses[0], r.numero, "500", True)
    pendientes = correr(bot.altas_por_avisar())
    assert [(a.nombre, a.numero) for a in pendientes] == [("Eva", r.numero)]
    correr(bot.marcar_enviado(pendientes[0], "Enviado", "13/11/2026 22:00"))
    assert correr(bot.altas_por_avisar()) == []
    with pytest.raises(ValueError):   # ya se le mandó: no se puede quitar el alta
        db.panel_cambiar_alta(meses[0], r.numero, "500", False)


def test_ya_la_di_no_manda_nada(bot, meses):
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    db.panel_ya_dada(meses[0], r.numero, "500", "admin")
    assert correr(bot.altas_por_avisar()) == []
    assert "Ya dada" in correr(bot.fila_de("500"))["Mensaje enviado"]


def test_recordatorios(bot, meses):
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    db.panel_cambiar_alta(meses[0], r.numero, "500", True)
    correr(bot.marcar_enviado(correr(bot.altas_por_avisar())[0], "Enviado", "13/11/2026 22:00"))
    pendientes = correr(bot.por_recordar("13/11/2026 22:00"))
    assert [a.nombre for a in pendientes] == ["Eva"]
    correr(bot.marcar_recordatorio(pendientes[0], "Enviado", "13/11/2026 22:00"))
    assert correr(bot.por_recordar("13/11/2026 22:00")) == []


def test_saludos_y_seguimientos(bot):
    correr(bot.registrar_saludo({**PERSONA, "ID Telegram": "700", "Nombre Telegram": "Gabi"}, "hola"))
    assert "700" in correr(bot.ids_conocidos())
    pendientes = correr(bot.seguimientos_pendientes())
    assert [(p.nombre, p.mando_capturas) for p in pendientes] == [("Gabi", False)]
    correr(bot.marcar_seguimiento(pendientes[0], "Enviado"))
    assert correr(bot.seguimientos_pendientes()) == []


def test_motivo_para_no_pedir(bot, meses):
    correr(bot.registrar_saludo({**PERSONA, "ID Telegram": "700"}, "hola"))
    assert correr(bot.motivo_para_no_pedir("700")) == ""
    assert "video" in correr(bot.motivo_para_no_pedir("701"))
    correr(bot.marcar_atendido({**PERSONA, "ID Telegram": "800"}))
    assert "atendiendo vos" in correr(bot.motivo_para_no_pedir("800"))
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    db.panel_cambiar_alta(meses[0], r.numero, "500", True)
    assert correr(bot.motivo_para_no_pedir("500")) == "ya tiene el alta dada"


def test_estados_para_el_aviso_de_ok_a_mano(bot):
    correr(bot.guardar(PERSONA, "perfil", PERFIL))
    estados = correr(bot.estados_de_filas())
    assert [(e.id_telegram, e.estado, e.alta_dada) for e in estados] == [("500", "INCOMPLETO", False)]


def test_latido_para_salud(bot):
    correr(bot.latido())
    assert db.segundos_desde_latido("bot") < 5


def test_el_bot_ignora_las_filas_descartadas(bot, meses):
    # Fila mal cargada con un ID de Sugo equivocado, que se descarta desde el panel.
    r = correr(bot.guardar(PERSONA, "perfil", PERFIL))
    db.panel_descartar(meses[0], r.numero, "500", True)
    assert correr(bot.fila_de("500")) is None
    # Otra persona con ese mismo ID de Sugo ya no es "duplicada" y se carga normal.
    otra = correr(bot.guardar({**PERSONA, "ID Telegram": "501"}, "perfil", PERFIL))
    assert otra.accion == "nueva"
    # Si la descartada vuelve a mandar su perfil, arranca en una fila nueva (no la descartada).
    nueva = correr(bot.guardar(PERSONA, "perfil", {**PERFIL, "ID Sugo": "55555556"}))
    assert nueva.accion == "nueva" and nueva.numero != r.numero
    assert all(e.numero != r.numero for e in correr(bot.estados_de_filas()))


def test_en_historial(bot):
    assert not correr(bot.en_historial("8577387394"))
    db.cargar_historial([{"id_telegram": "8577387394", "nombre": "Yo", "primer_mensaje": "2026-05-09T01:25:39",
                          "ultimo_mensaje": "2026-11-09T20:50:22", "fecha_alta": "2026-05-09T02:44:21"}], [])
    assert correr(bot.en_historial("8577387394"))
    assert "8577387394" not in correr(bot.ids_conocidos())  # no se cargan todos: se consulta de a uno
