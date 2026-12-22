# Embudo de punta a punta: webhook, formulario, reparto, cola, seguimiento (sin red)
import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select, update

from agent import cola, contexto, formularios, leads, main, nutricion, routing, tools
from agent.memory import Formulario, Lead, MensajeEnCola, ahora, async_session, obtener_historial
from agent.providers.base import MensajeEntrante
from agent.providers.meta import ProveedorMeta
from tests.conftest import escribir_ejecutivos
from tests.test_meta import FakeRequest

TEL = "5215500000001"  # el formulario lo trae como +52 55 0000 0001
SALUDO = "Hola, vengo del formulario de Crecimiento PLUS"


def field_data(plazo="1 a 3 meses", ingreso="$30,000 a $60,000", valor="$1.5 M a $3 M"):
    pares = {
        "¿Ya tienes una propiedad vista?": "Sí",
        "¿Cuál es el valor aproximado de la propiedad?": valor,
        "¿Cuál es tu ingreso mensual aproximado?": ingreso,
        "¿Cuánto tienes disponible para enganche?": "$150,000 a $300,000",
        "¿Cuándo te gustaría avanzar con la compra?": plazo,
        "full_name": "Persona Prueba",
        "phone_number": "+525500000001",
    }
    return [{"name": k, "values": [v]} for k, v in pares.items()]


async def con_formulario(monkeypatch, leadgen_id="1", **kw):
    async def descargar(_):
        return {"field_data": field_data(**kw)}

    monkeypatch.setattr(formularios, "descargar_lead", descargar)
    assert await formularios.encolar(leadgen_id)
    assert await formularios.procesar(leadgen_id)


def entrada(**extra):
    return {"producto": "hipotecario", "nombre": "Persona", "resumen": "x", "temperatura": "caliente", **extra}


class Prov:
    def __init__(self, ok=True):
        self.ok, self.textos, self.plantillas = ok, [], []

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.textos.append((tel, texto))
        return self.ok

    async def enviar_plantilla(self, tel, nombre, idioma, params):
        self.plantillas.append((tel, nombre, params))
        return True


@pytest.fixture
def bot(monkeypatch):
    prov, llamadas = Prov(), []

    async def generar(texto, historial, telefono="", contexto_extra=""):
        llamadas.append((texto, contexto_extra))
        return "respuesta", True

    monkeypatch.setattr(main, "proveedor", prov)
    monkeypatch.setattr(main, "generar_respuesta", generar)
    return prov, llamadas


def msg(texto, id_, **contexto_):
    return MensajeEntrante(TEL, texto, id_, False, {"evento_id": id_, **contexto_})


# ── Formulario y webhook ──

PAGINA = {"object": "page", "entry": [{"id": "1", "changes": [{"field": "leadgen", "value": {"leadgen_id": "99"}}]}]}


async def test_webhook_leadgen_idempotente_y_con_firma(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "secreto")
    monkeypatch.setattr(main, "proveedor", ProveedorMeta())
    firma = "sha256=" + hmac.new(b"secreto", json.dumps(PAGINA).encode(), hashlib.sha256).hexdigest()
    req = FakeRequest(PAGINA, {"X-Hub-Signature-256": firma})
    tareas = BackgroundTasks()
    assert (await main.webhook_handler(req, tareas))["encolados"] == 1
    assert (await main.webhook_handler(req, tareas))["encolados"] == 0
    assert len(tareas.tasks) == 1
    with pytest.raises(Exception) as e:
        await main.webhook_handler(FakeRequest(PAGINA), BackgroundTasks())
    assert e.value.status_code == 401


async def test_produccion_sin_secreto_rechaza(monkeypatch):
    monkeypatch.delenv("META_APP_SECRET", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert await ProveedorMeta().verificar_firma(FakeRequest(PAGINA)) is False


async def test_descarga_fallida_queda_pendiente_y_se_reintenta(monkeypatch):
    async def falla(_):
        raise RuntimeError("sin red")

    monkeypatch.setattr(formularios, "descargar_lead", falla)
    await formularios.encolar("7")
    assert await formularios.procesar("7") is False
    async with async_session() as s:
        assert (await s.get(Formulario, "7")).estado == "pendiente"
    assert await formularios.procesar_pendientes() == 0  # todavia en espera

    async def ok(_):
        return {"field_data": field_data()}

    monkeypatch.setattr(formularios, "descargar_lead", ok)
    assert await formularios.procesar_pendientes(todos=True) == 1
    assert await formularios.formulario_reciente(TEL) is not None  # 521... = +52...
    assert await formularios.procesar("7") is False  # ya estaba listo


async def test_formulario_viejo_no_se_usa_y_va_al_contexto(monkeypatch):
    await con_formulario(monkeypatch)
    ctx = await contexto.construir_contexto(TEL)
    assert "NO las vuelvas a preguntar" in ctx and "1 a 3 meses" in ctx and "de inmediato" in ctx
    async with async_session() as s:
        await s.execute(update(Formulario).values(fecha=ahora() - timedelta(days=31)))
        await s.commit()
    assert await formularios.formulario_reciente(TEL) is None


async def test_saludo_con_formulario_caliente_registra_de_inmediato(monkeypatch, bot):
    await con_formulario(monkeypatch)
    await main.procesar_mensaje(msg(SALUDO, "a"))
    [lead] = await leads.leads_recientes(TEL)
    assert lead["temperatura"] == "caliente" and lead["ejecutivo_id"] == "ana"
    assert lead["nombre"] == "Persona Prueba"
    assert "YA tiene un lead" in bot[1][0][1]
    await main.procesar_mensaje(msg(SALUDO, "b"))
    assert len(await leads.leads_recientes(TEL)) == 1


async def test_saludo_sin_datos_no_registra(bot):
    await main.procesar_mensaje(msg(SALUDO, "a"))
    assert await leads.leads_recientes(TEL) == []
    assert "formulario de Meta" not in bot[1][0][1]


# ── Destino ──

@pytest.mark.parametrize("kw,temperatura,estado", [
    ({"plazo": "Más adelante"}, "frio", "nutricion"),
    ({"ingreso": "Menos de $15,000"}, "no_viable", "no_calificado"),
])
async def test_frio_y_no_viable_no_se_asignan(monkeypatch, kw, temperatura, estado):
    await con_formulario(monkeypatch, **kw)
    r = await tools.ejecutar_herramienta("registrar_lead", entrada(), TEL)
    assert r["asesor_asignado"] is False and r["ejecutivo"] == "" and "NO se asigno" in r["nota"]
    lead = await leads.obtener_lead(r["lead_id"])
    assert (lead["temperatura"], lead["estado"], lead["ejecutivo_id"]) == (temperatura, estado, None)
    assert await leads.leads_sin_atender() == []
    ctx = await contexto.construir_contexto(TEL)
    assert "SIN asesor" in ctx and "asignado a" not in ctx
    # no gasto turno del reparto
    assert (await routing.asignar_ejecutivo("hipotecario"))["id"] == "ana"


async def test_pide_asesor_asigna_y_marca_el_motivo(capsys):
    datos = {"situacion": "solo estoy investigando"}
    r = await tools.ejecutar_herramienta("registrar_lead", entrada(datos=datos), TEL)
    assert r["asesor_asignado"] is False
    r2 = await tools.ejecutar_herramienta("registrar_lead", entrada(datos=datos, pide_asesor=True), TEL)
    assert r2["asesor_asignado"] is True and r2["lead_id"] == r["lead_id"] and r2["ejecutivo"] == "Ana"
    salida = capsys.readouterr().out
    assert "ASIGNADO PORQUE PIDIO HABLAR CON UN ASESOR" in salida and "Temperatura: frio" in salida


async def test_reevaluacion_cuando_cambia_la_situacion(monkeypatch):
    await con_formulario(monkeypatch, plazo="Más adelante")
    r = await tools.ejecutar_herramienta("registrar_lead", entrada(), TEL)
    r2 = await tools.ejecutar_herramienta("registrar_lead", entrada(datos={"plazo": "este mes"}), TEL)
    assert r2["lead_id"] == r["lead_id"] and r2["duplicado"] is False and r2["asesor_asignado"] is True
    assert (await leads.obtener_lead(r["lead_id"]))["temperatura"] == "caliente"
    r3 = await tools.ejecutar_herramienta("registrar_lead", entrada(), TEL)
    assert r3["duplicado"] is True


async def test_inconsistencia_se_avisa_al_ejecutivo(monkeypatch, capsys):
    await con_formulario(monkeypatch)
    r = await tools.ejecutar_herramienta(
        "registrar_lead", entrada(datos={"situacion": "solo estoy investigando"}), TEL
    )
    assert (await leads.obtener_lead(r["lead_id"]))["temperatura"] == "tibio"
    assert "INCONSISTENCIA" in capsys.readouterr().out


async def test_objetivo_sustitucion_cambia_de_producto():
    r = await tools.ejecutar_herramienta(
        "registrar_lead", entrada(datos={"objetivo": "Sustitución de hipoteca"}), TEL
    )
    assert r["ok"] is False and "sustitucion" in r["error"]
    assert await leads.leads_recientes(TEL) == []


async def test_ejecutivo_con_telefono_invalido_no_recibe(caplog):
    escribir_ejecutivos(
        "ejecutivos:\n  - {id: mal, nombre: Mal, telefono: '52XXXXXXXXXX'}\n"
        "  - {id: bien, nombre: Bien, telefono: '525500000009'}\n"
    )
    assert [(await routing.asignar_ejecutivo("pyme"))["id"] for _ in range(2)] == ["bien", "bien"]
    assert "telefono invalido" in caplog.text


def test_alcaldias_de_cdmx():
    for alcaldia in ("Iztapalapa", "Tlalpan", "Gustavo A. Madero", "Cuajimalpa", "Xochimilco"):
        assert routing.esta_fuera_de_zona(alcaldia) is False


# ── Mensajes ──

async def test_botones_usan_su_texto_reacciones_se_ignoran_y_fallos_se_registran(caplog):
    mensajes = [
        {"from": TEL, "id": "1", "type": "button", "button": {"text": "Sí", "payload": "x"}},
        {"from": TEL, "id": "2", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "a", "title": "Este mes"}}},
        {"from": TEL, "id": "3", "type": "interactive",
         "interactive": {"type": "list_reply", "list_reply": {"id": "b", "title": "Tasas"}}},
        {"from": TEL, "id": "4", "type": "reaction", "reaction": {"emoji": "x"}},
    ]
    estados = [{"id": "wamid.Z", "status": "failed", "recipient_id": TEL,
                "errors": [{"code": 131047, "title": "Re-engagement message"}]}]
    cuerpo = {"entry": [{"changes": [{"value": {"messages": mensajes, "statuses": estados}}]}]}
    out = await ProveedorMeta().parsear_webhook(FakeRequest(cuerpo))
    assert [m.texto for m in out] == ["Sí", "Este mes", "Tasas"]
    assert "131047" in caplog.text


async def test_no_texto_se_contesta_una_sola_vez(bot):
    await main.procesar_mensaje(msg("", "a", no_texto=True))
    await main.procesar_mensaje(msg("", "b", no_texto=True))
    assert [t for _, t in bot[0].textos] == [main.AVISO_SOLO_TEXTO]


async def test_un_caracter_se_procesa(monkeypatch):
    from agent import brain
    from tests.test_brain import ClienteFalso, resp, texto

    monkeypatch.setattr(brain, "client", ClienteFalso([resp([texto("va")], "end_turn")]))
    assert await brain.generar_respuesta("3", []) == ("va", True)


# ── Cola ──

async def estado(id_):
    async with async_session() as s:
        return await s.scalar(select(MensajeEnCola.estado).where(MensajeEnCola.evento_id == id_))


async def test_retoma_solo_lo_no_contestado(bot):
    for id_ in ("a", "b", "c"):
        assert await cola.encolar(msg(f"texto {id_}", id_))
    assert await cola.encolar(msg("texto a", "a")) is False
    await main.procesar_mensaje(msg("texto a", "a"))  # contestado antes del reinicio
    await cola.marcar("b", "enviando")  # se cayo a media entrega: no se repite
    assert [m.mensaje_id for m in await cola.pendientes()] == ["c"]
    assert await main.retomar_pendientes() == 1
    for tarea in list(main._tareas_retomadas):
        await tarea
    assert [c[0] for c in bot[1]] == ["texto a", "texto c"]
    assert await estado("c") == "respondido" and await estado("b") == "omitido"
    assert await cola.pendientes() == []


async def test_envio_fallido_queda_pendiente_con_tope(bot):
    bot[0].ok = False
    await cola.encolar(msg("hola", "a"))
    for _ in range(cola.MAX_INTENTOS):
        [m] = await cola.pendientes()
        await main.procesar_mensaje(m)
    assert await cola.pendientes() == []
    assert await obtener_historial(TEL) == []


# ── Seguimiento ──

def lunes_en(dias):
    """Un lunes a mediodia (CDMX) al menos 'dias' dias despues de hoy, y cuantos son."""
    from zoneinfo import ZoneInfo

    t = ahora().astimezone(ZoneInfo("America/Mexico_City")).replace(hour=12) + timedelta(days=dias)
    return t + timedelta(days=-t.weekday() % 7)


async def frio():
    r = await leads.registrar_lead(TEL, entrada(datos={"situacion": "solo estoy investigando"}))
    momento = lunes_en(8)  # entre 8 y 14 dias
    async with async_session() as s:
        await s.execute(update(Lead).values(creado_en=momento - timedelta(days=8)))
        await s.commit()
    return r["lead"]["id"], momento


@pytest.fixture
def seguimiento(monkeypatch):
    monkeypatch.setenv("NUTRICION_ACTIVA", "1")
    monkeypatch.setenv("META_TEMPLATE_NUTRICION", "seguimiento")


async def test_seguimiento_apagado_por_defecto(monkeypatch):
    monkeypatch.delenv("NUTRICION_ACTIVA", raising=False)
    monkeypatch.setenv("META_TEMPLATE_NUTRICION", "seguimiento")
    _, momento = await frio()
    prov = Prov()
    assert await nutricion.revisar_una_vez(prov, momento) == 0 and prov.plantillas == []


async def test_seguimiento_una_vez_por_etapa(seguimiento):
    _, momento = await frio()
    prov = Prov()
    assert await nutricion.revisar_una_vez(prov, momento) == 1
    assert await nutricion.revisar_una_vez(prov, momento) == 0
    assert await nutricion.revisar_una_vez(prov, momento + timedelta(days=7)) == 1  # dia 14
    assert await nutricion.revisar_una_vez(prov, momento + timedelta(days=60)) == 0


@pytest.mark.parametrize("motivo", ["responde", "baja", "asignado"])
async def test_seguimiento_se_detiene(seguimiento, bot, motivo):
    _, momento = await frio()
    if motivo == "responde":
        assert await nutricion.revisar_una_vez(Prov(), momento) == 1
        from agent.memory import Mensaje

        async with async_session() as s:
            s.add(Mensaje(telefono=TEL, role="user", content="hola", timestamp=momento + timedelta(days=1)))
            await s.commit()
        momento += timedelta(days=7)
    elif motivo == "baja":
        await main.procesar_mensaje(msg(" BAJA. ", "a"))
        assert bot[0].textos[0][1] == nutricion.MENSAJE_BAJA and bot[1] == []
    else:
        await leads.registrar_lead(TEL, entrada(pide_asesor=True))
    assert await nutricion.revisar_una_vez(Prov(), momento) == 0
