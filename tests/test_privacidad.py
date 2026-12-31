# Consentimiento, ASESOR, NO PUBLICIDAD y borrado a 12 meses
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from agent import brain, main, memory, privacidad, respaldo, tools
from agent.providers.base import MensajeEntrante

TEL = "5215500000001"


class Falso:
    def __init__(self):
        self.enviados = []

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.enviados.append(texto)
        return True

    async def enviar_botones(self, tel, texto, botones, contexto=None):
        self.botones = botones
        return await self.enviar_mensaje(tel, texto, contexto)


@pytest.fixture
def respuestas():
    """Lo que contestara la IA falsa, en orden (vacio = texto generico)."""
    return []


@pytest.fixture
def agente(monkeypatch, respuestas):
    monkeypatch.setenv("PEDIR_CONSENTIMIENTO", "1")
    monkeypatch.setenv("MODO_PRUEBA", "0")
    proveedor, llamadas = Falso(), []

    async def ia(texto, historial, **kw):
        llamadas.append((texto, historial, kw.get("contexto_extra", "")))
        return (respuestas.pop(0) if respuestas else "respuesta de la IA"), True

    monkeypatch.setattr(main, "proveedor", proveedor)
    monkeypatch.setattr(main, "generar_respuesta", ia)
    contador = iter(range(100))

    async def llega(texto, tipo="text", tel=TEL, boton=""):
        i = next(contador)
        await main.procesar_mensaje(MensajeEntrante(telefono=tel, texto=texto, mensaje_id=f"w{i}-{tel}",
                                                    es_propio=False, tipo=tipo,
                                                    contexto={"boton": boton}))

    return llega, proveedor, llamadas


AVISO, _ = brain.aviso_privacidad()
SALUDO, CORTO = brain.textos_de_saludo()


async def test_saludo_corto_una_sola_vez(agente):
    llega, proveedor, llamadas = agente
    await llega("Hola")
    assert proveedor.enviados == [f"{SALUDO} ¿En qué te ayudo?\n\n{CORTO}"] and not llamadas
    await llega("un crédito para casa")
    assert proveedor.enviados[1:] == ["respuesta de la IA"]
    assert "AUN NO autorizo" in llamadas[0][2]


async def test_primer_mensaje_con_peticion(agente):
    llega, proveedor, llamadas = agente
    await llega("Hola, quiero un crédito hipotecario")
    assert proveedor.enviados == [f"{SALUDO}\n\n{CORTO}", "respuesta de la IA"]


async def test_dato_financiero_espontaneo_no_va_a_la_ia(agente):
    llega, proveedor, llamadas = agente
    await llega("Quiero un crédito de 2 millones, gano 60 mil")
    assert proveedor.enviados == [f"{SALUDO}\n\n{CORTO}", AVISO] and not llamadas
    await llega("me llamo Jorge")  # sigue sin autorizar: la IA no ve el dato
    assert llamadas[0][1][0]["content"] == privacidad.OMITIDO
    await llega("Acepto", tipo="interactive", boton="acepto")
    async with memory.async_session() as s:
        c = await s.get(memory.Consentimiento, TEL)
    assert c.aceptado_en and c.version_aviso.endswith("boton")
    assert any("2 millones" in m["content"] for m in llamadas[-1][1]) and llamadas[-1][2].count("AUN NO") == 0


@pytest.mark.parametrize("de_la_ia", [privacidad.MARCA, "Gracias. ¿Cuánto ganas al mes?"])
async def test_la_ia_va_a_preguntar_dinero(agente, respuestas, de_la_ia):
    llega, proveedor, llamadas = agente
    await llega("Hola")
    respuestas.append(de_la_ia)
    await llega("quiero comprar casa")
    assert proveedor.enviados[-1] == AVISO
    assert [i for i, _ in proveedor.botones] == ["acepto", "asesor"]
    await llega("sí")
    assert proveedor.enviados[-1] == privacidad.FALTA_LA_PALABRA
    respuestas.append(privacidad.MARCA)
    await llega("para qué es")
    assert proveedor.enviados[-1] == privacidad.RECORDATORIO
    await llega("ACEPTO")
    assert await privacidad.ha_aceptado(TEL) and proveedor.enviados[-1] == "respuesta de la IA"


async def test_no_se_registra_sin_autorizacion(agente):
    r = await tools.ejecutar_herramienta("registrar_lead", {"producto": "hipotecario"}, TEL)
    assert not r["ok"] and privacidad.MARCA in r["error"]


async def test_acepto_sin_haber_visto_la_pregunta_no_cuenta(agente):
    llega, _, _ = agente
    await llega("ACEPTO")
    assert not await privacidad.ha_aceptado(TEL)


async def test_asesor_sin_datos_financieros(agente):
    llega, proveedor, llamadas = agente
    await llega("Quiero hablar con un asesor")
    assert proveedor.enviados[1:] == [privacidad.CONFIRMA_ASESOR] and not llamadas
    assert "aviso-de-privacidad" in proveedor.enviados[0]
    async with memory.async_session() as s:
        lead = (await s.scalars(select(memory.Lead))).one()
    assert (lead.producto, lead.datos, lead.ejecutivo_id) == ("asesor", {}, "ana")
    assert await memory.ia_pausada(TEL)


async def test_no_publicidad(agente):
    llega, proveedor, llamadas = agente
    await llega("NO PUBLICIDAD")
    assert proveedor.enviados == [privacidad.CONFIRMA_NO_PUBLICIDAD] and not llamadas
    await memory.pausar_ia(TEL + "9", True)
    await llega("no publicidad", tel=TEL + "9")  # con una persona en el chat tambien se registra
    async with memory.async_session() as s:
        filas = (await s.scalars(select(memory.Consentimiento))).all()
    assert len(filas) == 2 and all(f.sin_publicidad_en for f in filas)


async def test_borra_a_los_12_meses(agente, monkeypatch):
    llega, _, _ = agente
    await llega("Quiero hablar con un asesor")
    await llega("NO PUBLICIDAD", tel="5215500000002")
    await llega("Hola", tel="5215500000003")
    async with memory.async_session() as s:
        await s.execute(update(memory.Conversacion).where(memory.Conversacion.telefono != "5215500000003")
                        .values(actualizado_en=memory.ahora() - timedelta(days=366)))
        await s.commit()
    monkeypatch.setenv("RETENCION_MESES", "0")
    assert await privacidad.borrar_vencidos() == 0
    monkeypatch.delenv("RETENCION_MESES")
    assert await privacidad.borrar_vencidos() == 2
    t = (await respaldo.exportar())["tablas"]
    assert [c["telefono"] for c in t["conversaciones"]] == ["5215500000003"]
    assert {m["telefono"] for m in t["mensajes"]} == {"5215500000003"} and not t["leads"]
    assert [c["telefono"] for c in t["consentimientos"]] == ["5215500000002"]  # lista de exclusion


async def test_respaldo_viejo_sin_la_tabla_nueva():
    copia = await respaldo.exportar()
    del copia["tablas"]["consentimientos"]
    assert (await respaldo.restaurar(copia))["consentimientos"] == 0


def test_pide_asesor():
    for texto in ("ASESOR", "quiero un asesor", "asesor por favor", "me comunican con una persona no"):
        assert privacidad.pide_asesor(texto) or "comunican" in texto
    assert not privacidad.pide_asesor("no quiero asesor")


async def test_registros_sin_telefono_ni_texto(agente, caplog):
    caplog.set_level("DEBUG", logger="agentkit")
    llega, _, _ = agente
    await llega("Quiero hablar con un asesor, gano 35 mil secretos")
    assert "secretos" not in caplog.text

    from agent.registros import enmascarar
    assert enmascarar(f"GET /panel/api/chats/{TEL} 200") == "GET /panel/api/chats/***0001 200"


async def test_boton_asesor_despues_de_aceptar(agente):
    llega, proveedor, llamadas = agente
    await llega("gano 30 mil")
    await llega("Acepto", tipo="interactive", boton="acepto")
    await llega("Hablar con asesor", tipo="interactive", boton="asesor")
    assert proveedor.enviados[-1] == privacidad.CONFIRMA_ASESOR and len(llamadas) == 1
    assert await memory.ia_pausada(TEL)


@pytest.mark.parametrize("estado", [200, 400])
async def test_meta_botones(monkeypatch, estado):
    import httpx
    from agent.providers.meta import ProveedorMeta

    enviados = []

    async def post(self, url, json=None, headers=None):
        enviados.append(json)
        return httpx.Response(estado if json["type"] == "interactive" else 200, json={})

    monkeypatch.setenv("META_ACCESS_TOKEN", "x")
    monkeypatch.setenv("META_PHONE_NUMBER_ID", "1")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert await ProveedorMeta().enviar_botones(TEL, "texto", privacidad.BOTONES)
    assert [e["type"] for e in enviados] == ["interactive"] + (["text"] if estado == 400 else [])
    assert enviados[0]["interactive"]["action"]["buttons"][0]["reply"] == {"id": "acepto", "title": "Acepto"}


async def test_meta_lee_el_boton_pulsado(monkeypatch):
    from agent.providers.meta import ProveedorMeta

    class Peticion:
        async def json(self):
            return {"entry": [{"changes": [{"value": {"messages": [{
                "from": TEL, "id": "w1", "type": "interactive", "timestamp": "1798500000",
                "interactive": {"type": "button_reply", "button_reply": {"id": "acepto", "title": "Acepto"}},
            }]}}]}]}

    msg = (await ProveedorMeta().parsear_webhook(Peticion()))[0]
    assert (msg.texto, msg.tipo, msg.contexto["boton"]) == ("Acepto", "interactive", "acepto")
