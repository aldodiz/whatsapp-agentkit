# Respaldo: solo admin, sin secretos, y se restaura en una base vacia
import json

import pytest
from sqlalchemy import delete

from agent import leads, memory, respaldo
from tests.test_panel import H, admin_de, ejecutivo_de, entorno  # noqa: F401


async def sembrar():
    await memory.registrar_entrante("5215500000001", "Cliente Ficticio")
    await memory.guardar_mensaje("5215500000001", "user", "Hola, quiero un crédito")
    await leads.registrar_lead("5215500000001", {"producto": "hipotecario", "nombre": "Cliente Ficticio",
                                                 "datos": {"monto": 1000000}, "temperatura": "tibio"})


async def vaciar():
    async with memory.engine.begin() as conn:
        for tabla in reversed(memory.Base.metadata.sorted_tables):
            await conn.execute(delete(tabla))


async def test_solo_admin_y_sin_secretos(entorno):  # noqa: F811
    app, _ = entorno
    admin = admin_de(app)
    ejecutivo = ejecutivo_de(app, admin, "eje@example.com", "judith")
    assert ejecutivo.post("/panel/api/respaldo", headers=H).status_code == 403
    assert admin.post("/panel/api/respaldo").status_code == 403  # sin cabecera anti CSRF
    await sembrar()
    r = admin.post("/panel/api/respaldo", headers=H)
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert "clave_hash" not in r.text and "invitacion" not in r.text and "llave_admin" not in r.text
    assert len(r.json()["tablas"]["leads"]) == 1


async def test_restaurar_igual_y_solo_en_base_vacia(entorno):  # noqa: F811
    await sembrar()
    copia = json.loads(json.dumps(await respaldo.exportar()))
    with pytest.raises(respaldo.ErrorRespaldo):
        await respaldo.restaurar(copia)
    await vaciar()
    cargadas = await respaldo.restaurar(copia)
    assert cargadas["mensajes"] == 1 and cargadas["leads"] == 1
    assert (await respaldo.exportar())["tablas"] == copia["tablas"]
    # despues de restaurar se puede seguir insertando sin chocar ids
    await memory.guardar_mensaje("5215500000001", "assistant", "ok")


async def test_archivo_ajeno_no_toca_nada():
    for malo in ({}, {"formato": 1, "tablas": {}}, []):
        with pytest.raises(respaldo.ErrorRespaldo):
            await respaldo.restaurar(malo)
