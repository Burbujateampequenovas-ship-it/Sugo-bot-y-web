"""Cómo se le pide a Claude que lea una captura (sin llamar de verdad a la API)."""
import asyncio
import json
from types import SimpleNamespace

import ia


def _respuesta(datos: dict):
    return SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(datos))],
        usage=SimpleNamespace(input_tokens=1500, output_tokens=200, cache_read_input_tokens=1100,
                              cache_creation_input_tokens=0))


def test_pedido_con_instrucciones_en_cache_y_lectura_de_perfil(monkeypatch):
    pedidos = []

    async def falso(**parametros):
        pedidos.append(parametros)
        return _respuesta({"tipo": "perfil", "confianza": "alta", "genero": "femenino", "es_sugo": True,
                           "id_sugo": "322454752", "nombre": "Ana", "fecha_registro": "2026/11/01",
                           **{c: "" for c in ("agencia_nombre", "agencia_id", "jefe_id", "estado_solicitud",
                                              "motivo_rechazo", "fecha_solicitud", "observacion")}})

    monkeypatch.setattr(ia, "_llamar", falso)
    lectura = asyncio.run(ia.leer_captura(b"\x89PNG...", "image/png"))
    assert (lectura.tipo, lectura.id_sugo, lectura.observacion) == ("perfil", "322454752", "")
    p = pedidos[0]
    # Las instrucciones fijas van primero y marcadas para la caché; la imagen (que cambia) después.
    assert p["system"][0]["text"] == ia.PROMPT_CAPTURA
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert p["messages"][0]["content"][0]["type"] == "image"


def test_perfil_masculino_queda_para_revisar(monkeypatch):
    async def falso(**parametros):
        return _respuesta({"tipo": "perfil", "confianza": "alta", "genero": "masculino", "es_sugo": True,
                           "id_sugo": "322454752", "nombre": "x", "fecha_registro": "",
                           **{c: "" for c in ("agencia_nombre", "agencia_id", "jefe_id", "estado_solicitud",
                                              "motivo_rechazo", "fecha_solicitud", "observacion")}})
    monkeypatch.setattr(ia, "_llamar", falso)
    assert "MASCULINO" in asyncio.run(ia.leer_captura(b"x", "image/png")).observacion


def test_pestana_yo_sin_boton_mi_agencia_cuenta_como_agencia_para_revisar(monkeypatch):
    async def falso(**parametros):
        return _respuesta({"tipo": "sin_boton_agencia", "confianza": "alta", "genero": "no se ve", "es_sugo": True,
                           **{c: "" for c in ("id_sugo", "nombre", "fecha_registro", "agencia_nombre", "agencia_id",
                                              "jefe_id", "estado_solicitud", "motivo_rechazo", "fecha_solicitud",
                                              "observacion")}})
    monkeypatch.setattr(ia, "_llamar", falso)
    lectura = asyncio.run(ia.leer_captura(b"x", "image/png"))
    assert (lectura.tipo, lectura.agencia_id, lectura.observacion) == ("agencia", "", ia.OBS_SIN_BOTON_AGENCIA)
