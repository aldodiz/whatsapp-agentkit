# Comandos de ejecutivos
from agent import comandos, leads
from agent.routing import cargar_ejecutivos

TEL = "5215599990000"


def test_parseo_de_comandos():
    p = comandos.parsear_comando
    assert p("ok 12") == ("atendido", 12)
    assert p("  OK #7 ") == ("atendido", 7)
    assert p("Atendido 3") == ("atendido", 3)
    assert p("LEADS") == ("leads", None)
    assert p("ok") == ("ayuda", None)
    assert p("ok abc") == ("ayuda", None)
    assert p("hola") == ("ayuda", None)


async def _lead_para_ana():
    r = await leads.registrar_lead(TEL, {"producto": "pyme", "nombre": "Luis", "resumen": "x", "temperatura": "tibio"})
    assert r["ejecutivo"]["id"] == "ana"
    return r["lead"]["id"]


async def test_ok_marca_atendido():
    ana = cargar_ejecutivos()[0]
    lid = await _lead_para_ana()
    assert "atendido" in await comandos.manejar_mensaje_ejecutivo(ana, f"OK {lid}")
    assert (await leads.obtener_lead(lid))["estado"] == "atendido"
    assert "ya estaba" in await comandos.manejar_mensaje_ejecutivo(ana, f"ok {lid}")


async def test_no_puede_marcar_lead_de_otro_ni_inexistente():
    beto = cargar_ejecutivos()[1]
    lid = await _lead_para_ana()
    assert "no esta asignado" in await comandos.manejar_mensaje_ejecutivo(beto, f"ok {lid}")
    assert "No encontre" in await comandos.manejar_mensaje_ejecutivo(beto, "ok 999")
    assert (await leads.obtener_lead(lid))["estado"] == "asignado"


async def test_leads_lista_abiertos():
    ana = cargar_ejecutivos()[0]
    assert "No tienes" in await comandos.manejar_mensaje_ejecutivo(ana, "leads")
    lid = await _lead_para_ana()
    out = await comandos.manejar_mensaje_ejecutivo(ana, "leads")
    assert f"#{lid}" in out and "Luis" in out and "wa.me/5215599990000" in out
    await leads.marcar_atendido(lid)
    assert "No tienes" in await comandos.manejar_mensaje_ejecutivo(ana, "leads")


async def test_otro_texto_devuelve_ayuda():
    ana = cargar_ejecutivos()[0]
    assert await comandos.manejar_mensaje_ejecutivo(ana, "hola") == comandos.AYUDA


async def test_mensaje_de_ejecutivo_no_llega_a_claude(monkeypatch):
    from agent import main
    from agent.providers.base import MensajeEntrante

    enviados = []

    class Prov:
        async def enviar_mensaje(self, tel, texto, contexto=None):
            enviados.append((tel, texto))
            return True

    async def no_debe_llamarse(*a, **k):
        raise AssertionError("un ejecutivo no debe pasar por Claude")

    monkeypatch.setattr(main, "proveedor", Prov())
    monkeypatch.setattr(main, "generar_respuesta", no_debe_llamarse)
    await main.procesar_mensaje(
        MensajeEntrante("5215511111111", "leads", "w1", False, {"evento_id": "e1"})
    )
    assert enviados and "No tienes" in enviados[0][1]
