# Registro de tokens y topes de gasto por numero
from types import SimpleNamespace

from agent import brain, consumo, main, memory
from agent.providers.base import MensajeEntrante

USO = SimpleNamespace(input_tokens=3000, output_tokens=100)


async def test_tope_por_numero_no_afecta_a_otro(monkeypatch):
    monkeypatch.setenv("LIMITE_IA_NUMERO_DIA", "2")
    await consumo.registrar("521", "claude-haiku-5-5", USO)
    assert not await consumo.limite_alcanzado("521")
    await consumo.registrar("521", "claude-haiku-5-5", USO)
    assert await consumo.limite_alcanzado("521")
    assert not await consumo.limite_alcanzado("522")


async def test_tope_total_y_cero_lo_desactiva(monkeypatch):
    monkeypatch.setenv("LIMITE_IA_TOTAL_DIA", "1")
    await consumo.registrar("521", "claude-haiku-5-5", USO)
    assert await consumo.limite_alcanzado("522")
    monkeypatch.setenv("LIMITE_IA_TOTAL_DIA", "0")
    assert not await consumo.limite_alcanzado("522")


async def test_cada_llamada_se_anota_y_se_recorta_el_texto_largo(monkeypatch):
    enviados = []

    async def crear(**kw):
        enviados.append(kw["messages"][-1]["content"])
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn", usage=USO)

    monkeypatch.setattr(brain, "client", SimpleNamespace(messages=SimpleNamespace(create=crear)))
    monkeypatch.setenv("LIMITE_IA_NUMERO_DIA", "1")
    assert await brain.generar_respuesta("a" * 5000, [], telefono="521") == ("ok", True)
    assert len(enviados[0]) == brain.MAX_CARACTERES
    assert await consumo.limite_alcanzado("521")


async def test_pasado_el_tope_avisa_una_vez_y_no_llama_a_claude(monkeypatch):
    enviados = []

    class Proveedor:
        async def enviar_mensaje(self, telefono, mensaje, contexto=None):
            enviados.append(mensaje)
            return True

    async def prohibido(*args, **kwargs):
        raise AssertionError("no debe llamarse a la IA")

    monkeypatch.setattr(main, "proveedor", Proveedor())
    monkeypatch.setattr(main, "generar_respuesta", prohibido)
    monkeypatch.setenv("MODO_PRUEBA", "0")
    monkeypatch.setenv("LIMITE_IA_NUMERO_DIA", "1")
    await consumo.registrar("5215599990000", "claude-haiku-5-5", USO)
    for i in ("a", "b"):
        await main.procesar_mensaje(
            MensajeEntrante(telefono="5215599990000", texto="hola", mensaje_id=i, es_propio=False)
        )
    assert enviados == [consumo.AVISO_LIMITE]
    # Lo que escribio el cliente sigue guardado para el panel
    async with memory.async_session() as session:
        from sqlalchemy import func, select

        assert await session.scalar(select(func.count(memory.Mensaje.id)).where(memory.Mensaje.role == "user")) == 2
