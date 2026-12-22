# Registro de leads, deduplicacion y handoff
from datetime import timedelta

from sqlalchemy import update

from agent import leads
from agent.contexto import construir_contexto
from agent.memory import Lead, ahora, async_session
from tests.conftest import DATOS_HIPOTECARIO

TEL = "5215599990000"


def entrada(**extra):
    base = {
        "producto": "hipotecario",
        "nombre": "Maria Perez",
        "ciudad": "CDMX",
        "datos": DATOS_HIPOTECARIO,
        "resumen": "Busca depto",
        "temperatura": "caliente",
    }
    base.update(extra)
    return base


async def test_registra_y_asigna():
    completos = dict(DATOS_HIPOTECARIO, situacion="ya tengo propiedad vista", plazo="1 a 3 meses")
    r = await leads.registrar_lead(TEL, entrada(datos=completos))
    assert r["duplicado"] is False
    assert r["ejecutivo"]["id"] == "ana"
    assert r["lead"]["estado"] == "asignado" and r["lead"]["temperatura"] == "caliente"
    assert r["lead"]["fuera_de_zona"] is False and r["lead"]["intentos"] == 0


async def test_fuera_de_zona_se_marca_pero_se_asigna():
    r = await leads.registrar_lead(TEL, entrada(ciudad="Monterrey"))
    assert r["lead"]["fuera_de_zona"] is True
    assert r["lead"]["temperatura"] == "tibio"
    assert r["ejecutivo"] is not None


async def test_no_duplica_mismo_producto_en_30_dias():
    primero = await leads.registrar_lead(TEL, entrada())
    segundo = await leads.registrar_lead(TEL, entrada())
    assert segundo["duplicado"] is True
    assert segundo["lead"]["id"] == primero["lead"]["id"]
    assert segundo["ejecutivo"]["id"] == primero["ejecutivo"]["id"]
    assert len(await leads.leads_recientes(TEL)) == 1


async def test_producto_distinto_si_crea_lead_nuevo():
    await leads.registrar_lead(TEL, entrada())
    otro = await leads.registrar_lead(TEL, entrada(producto="pyme", datos={}))
    assert otro["duplicado"] is False
    assert len(await leads.leads_recientes(TEL)) == 2


async def test_pasados_30_dias_crea_lead_nuevo():
    primero = await leads.registrar_lead(TEL, entrada())
    async with async_session() as s:
        await s.execute(update(Lead).values(creado_en=ahora() - timedelta(days=31)))
        await s.commit()
    nuevo = await leads.registrar_lead(TEL, entrada())
    assert nuevo["duplicado"] is False and nuevo["lead"]["id"] != primero["lead"]["id"]


async def test_producto_invalido_falla():
    import pytest

    with pytest.raises(ValueError):
        await leads.registrar_lead(TEL, entrada(producto="tarjeta"))


async def test_sin_ejecutivos_queda_pendiente():
    from tests.conftest import escribir_ejecutivos

    escribir_ejecutivos("ejecutivos: []\n")
    r = await leads.registrar_lead(TEL, entrada())
    assert r["ejecutivo"] is None and r["lead"]["estado"] == "pendiente"


async def test_contexto_de_handoff_menciona_al_ejecutivo():
    assert "YA tiene" not in await construir_contexto(TEL)
    await leads.registrar_lead(TEL, entrada())
    ctx = await construir_contexto(TEL)
    assert "YA tiene un lead" in ctx and "Ana" in ctx and "No lo recalifiques" in ctx
