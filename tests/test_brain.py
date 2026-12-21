# Ciclo de tool use de brain.py con un cliente de Anthropic simulado (sin red)
from types import SimpleNamespace

import pytest

from agent import brain, leads, tools


def texto(t):
    return SimpleNamespace(type="text", text=t)


def uso(id_, nombre, entrada):
    return SimpleNamespace(type="tool_use", id=id_, name=nombre, input=entrada)


def resp(bloques, stop):
    return SimpleNamespace(content=bloques, stop_reason=stop)


class ClienteFalso:
    def __init__(self, respuestas):
        self.respuestas, self.llamadas = list(respuestas), []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        # copia superficial de la lista de mensajes: brain la sigue modificando
        self.llamadas.append({**kw, "messages": list(kw["messages"])})
        r = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture(autouse=True)
def _restaurar(monkeypatch):
    monkeypatch.setattr(brain, "_soporta_esfuerzo", True)
    yield


async def test_sin_herramientas_devuelve_texto(monkeypatch):
    c = ClienteFalso([resp([texto("Hola, soy el asistente")], "end_turn")])
    monkeypatch.setattr(brain, "client", c)
    out = await brain.generar_respuesta("Hola", [])
    assert out == ("Hola, soy el asistente", True)
    assert c.llamadas[0]["tools"] == tools.HERRAMIENTAS
    assert "Asistente de Crecimiento Plus" in c.llamadas[0]["system"]


async def test_ciclo_de_herramienta(monkeypatch):
    entrada = {"producto": "pyme", "nombre": "Luis", "resumen": "x", "temperatura": "tibio"}
    c = ClienteFalso(
        [
            resp([texto("Un momento"), uso("t1", "registrar_lead", entrada)], "tool_use"),
            resp([texto("Listo, te contactara Ana")], "end_turn"),
        ]
    )
    monkeypatch.setattr(brain, "client", c)
    llamadas = []

    async def ejecutor(nombre, ent, tel):
        llamadas.append((nombre, ent, tel))
        return {"ok": True, "ejecutivo": "Ana"}

    out = await brain.generar_respuesta("Quiero un credito", [], telefono="521555", ejecutar_herramienta=ejecutor)
    assert out == ("Listo, te contactara Ana", True)
    assert llamadas == [("registrar_lead", entrada, "521555")]
    segunda = c.llamadas[1]["messages"]
    assert segunda[-2]["role"] == "assistant" and segunda[-2]["content"][1]["type"] == "tool_use"
    resultado = segunda[-1]["content"][0]
    assert resultado["type"] == "tool_result" and resultado["tool_use_id"] == "t1" and "Ana" in resultado["content"]


async def test_tope_de_iteraciones(monkeypatch):
    c = ClienteFalso([resp([uso("t", "registrar_lead", {})], "tool_use")])
    monkeypatch.setattr(brain, "client", c)

    async def ejecutor(*a):
        return {"ok": True}

    texto_, real = await brain.generar_respuesta("hola", [], ejecutar_herramienta=ejecutor)
    assert real is False and len(c.llamadas) == brain.MAX_ITERACIONES


async def test_error_de_herramienta_se_reporta_al_modelo(monkeypatch):
    c = ClienteFalso([resp([uso("t", "x", {})], "tool_use"), resp([texto("ok")], "end_turn")])
    monkeypatch.setattr(brain, "client", c)

    async def ejecutor(*a):
        raise RuntimeError("boom")

    assert (await brain.generar_respuesta("hola", [], ejecutar_herramienta=ejecutor))[1] is True
    assert c.llamadas[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_fallback_si_el_modelo_no_acepta_effort(monkeypatch):
    class Error400(Exception):
        status_code = 400

    c = ClienteFalso([Error400("output_config no soportado"), resp([texto("bien")], "end_turn")])
    monkeypatch.setattr(brain, "client", c)
    assert await brain.generar_respuesta("hola", []) == ("bien", True)
    assert "output_config" in c.llamadas[0] and "output_config" not in c.llamadas[1]
    assert brain._soporta_esfuerzo is False


async def test_error_generico_devuelve_aviso_tecnico(monkeypatch):
    monkeypatch.setattr(brain, "client", ClienteFalso([RuntimeError("red caida")]))
    texto_, real = await brain.generar_respuesta("hola", [])
    assert real is False and texto_ == brain.obtener_mensaje_error()


async def test_contexto_extra_va_al_system_prompt(monkeypatch):
    c = ClienteFalso([resp([texto("ok")], "end_turn")])
    monkeypatch.setattr(brain, "client", c)
    await brain.generar_respuesta("hola", [], contexto_extra="CLIENTE YA TIENE EJECUTIVO")
    assert "CLIENTE YA TIENE EJECUTIVO" in c.llamadas[0]["system"]


# ── La herramienta real, de punta a punta (sin red) ──

async def test_herramienta_registrar_lead_real_devuelve_nombre_de_pila():
    entrada = {"producto": "pyme", "nombre": "Luis", "ciudad": "CDMX", "resumen": "x", "temperatura": "tibio",
               "datos": {"giro": "taller", "antiguedad": "3 anos", "destino": "capital de trabajo", "monto": 300000}}
    r = await tools.ejecutar_herramienta("registrar_lead", entrada, "5215588880000")
    assert r["ok"] and r["ejecutivo"] == "Ana" and r["duplicado"] is False and r["fuera_de_zona"] is False
    r2 = await tools.ejecutar_herramienta("registrar_lead", entrada, "5215588880000")
    assert r2["duplicado"] is True and r2["lead_id"] == r["lead_id"] and r2["ejecutivo"] == "Ana"
    assert len(await leads.leads_recientes("5215588880000")) == 1


async def test_herramienta_desconocida_y_producto_invalido():
    assert (await tools.ejecutar_herramienta("nada", {}, "1"))["ok"] is False
    assert (await tools.ejecutar_herramienta("registrar_lead", {"producto": "x"}, "1"))["ok"] is False
