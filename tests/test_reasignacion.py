# Horario habil y seleccion/ejecucion de reasignaciones
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import update

from agent import horario, leads, reasignacion
from agent.memory import Lead, async_session

MX = ZoneInfo("America/Mexico_City")
TEL = "5215599990000"
H = horario.HORARIO_POR_DEFECTO


def mx(dia, h, m=0):  # 2026-12-21 es lunes
    return datetime(2026, 12, dia, h, m, tzinfo=MX)


def test_dentro_de_horario():
    assert horario.dentro_de_horario(mx(21, 10), H)  # lunes
    assert not horario.dentro_de_horario(mx(21, 19), H)  # cierre
    assert not horario.dentro_de_horario(mx(21, 8, 59), H)
    assert horario.dentro_de_horario(mx(26, 11), H)  # sabado
    assert not horario.dentro_de_horario(mx(26, 15), H)
    assert not horario.dentro_de_horario(mx(27, 12), H)  # domingo


def test_minutos_habiles_pausa_fuera_de_horario():
    assert horario.minutos_habiles(mx(21, 10), mx(21, 10, 40), H) == 40
    # viernes 18:50 -> sabado 10:10: 10 min del viernes + 10 del sabado
    assert horario.minutos_habiles(mx(25, 18, 50), mx(26, 10, 10), H) == 20
    # sabado 13:50 -> lunes 9:15: 10 + 15
    assert horario.minutos_habiles(mx(26, 13, 50), mx(28, 9, 15), H) == 25
    assert horario.minutos_habiles(mx(21, 12), mx(21, 11), H) == 0


def lead(id_, estado="asignado", intentos=0, asignado=None):
    return {"id": id_, "estado": estado, "intentos": intentos, "asignado_en": asignado or mx(21, 10)}


def test_seleccion_respeta_umbral_y_maximo():
    ahora_ = mx(21, 11)  # 60 min despues
    sel = reasignacion.seleccionar_para_reasignar
    assert [l["id"] for l in sel([lead(1)], ahora_, 30, H)] == [1]
    assert sel([lead(1, asignado=mx(21, 10, 45))], ahora_, 30, H) == []  # solo 15 min
    assert sel([lead(1, estado="reasignado", intentos=2)], ahora_, 30, H) == []  # agotado
    assert [l["id"] for l in sel([lead(1, estado="reasignado", intentos=1)], ahora_, 30, H)] == [1]
    assert [l["id"] for l in sel([lead(1, estado="pendiente", asignado=ahora_)], ahora_, 30, H)] == [1]


def test_nada_se_reasigna_fuera_de_horario():
    sel = reasignacion.seleccionar_para_reasignar
    assert sel([lead(1, asignado=mx(21, 10))], mx(21, 20), 30, H) == []  # lunes 20:00


async def _crear(estado_asignado_en):
    r = await leads.registrar_lead(TEL, {"producto": "pyme", "nombre": "Luis", "resumen": "x", "temperatura": "tibio"})
    async with async_session() as s:
        await s.execute(update(Lead).where(Lead.id == r["lead"]["id"]).values(asignado_en=estado_asignado_en))
        await s.commit()
    return r["lead"]["id"]


async def test_revisar_reasigna_al_siguiente_notifica_y_cuenta_intento(capsys):
    lid = await _crear(mx(21, 10))  # asignado a ana
    assert (await leads.obtener_lead(lid))["ejecutivo_id"] == "ana"
    assert await reasignacion.revisar_una_vez(None, mx(21, 11)) == 1
    l = await leads.obtener_lead(lid)
    assert (l["ejecutivo_id"], l["estado"], l["intentos"]) == ("beto", "reasignado", 1)
    assert "Beto Ruiz" in capsys.readouterr().out  # aviso (dry-run) al nuevo ejecutivo
    # el reloj se reinicio: una pasada inmediata no lo mueve otra vez
    assert await reasignacion.revisar_una_vez(None, mx(21, 11, 5)) == 0


async def test_tras_dos_reasignaciones_deja_de_insistir():
    lid = await _crear(mx(21, 10))
    assert await reasignacion.revisar_una_vez(None, mx(21, 11)) == 1  # ana -> beto
    async with async_session() as s:
        await s.execute(update(Lead).values(asignado_en=mx(21, 11)))
        await s.commit()
    assert await reasignacion.revisar_una_vez(None, mx(21, 12)) == 1  # beto -> ana
    async with async_session() as s:
        await s.execute(update(Lead).values(asignado_en=mx(21, 12)))
        await s.commit()
    assert await reasignacion.revisar_una_vez(None, mx(21, 14)) == 0  # ya no
    assert (await leads.obtener_lead(lid))["intentos"] == 2


async def test_atendido_no_se_reasigna():
    lid = await _crear(mx(21, 10))
    await leads.marcar_atendido(lid)
    assert await reasignacion.revisar_una_vez(None, mx(21, 15)) == 0


async def test_pendiente_se_asigna_cuando_hay_ejecutivo():
    from tests.conftest import escribir_ejecutivos

    escribir_ejecutivos("ejecutivos: []\n")
    r = await leads.registrar_lead(TEL, {"producto": "pyme", "nombre": "Luis", "resumen": "x", "temperatura": "tibio"})
    assert r["lead"]["estado"] == "pendiente"
    escribir_ejecutivos()
    assert await reasignacion.revisar_una_vez(None, mx(21, 11)) == 1
    l = await leads.obtener_lead(r["lead"]["id"])
    assert l["estado"] == "asignado" and l["ejecutivo_id"] == "ana" and l["intentos"] == 0
