# tests/sim_privacidad.py — ACEPTO, ASESOR y NO PUBLICIDAD con Claude de verdad
"""
Uso (desde la raiz, con ANTHROPIC_API_KEY): python tests/sim_privacidad.py
Base SQLite temporal y WhatsApp falso: no toca datos reales ni envia nada.
"""

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.getcwd())
os.environ.update(
    DATABASE_URL=f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/sim.db", NOTIFY_DRY_RUN="1",
    ENVIRONMENT="production", MODO_PRUEBA="0", PEDIR_CONSENTIMIENTO="1",
)

from sqlalchemy import select  # noqa: E402

from agent import main, memory, privacidad  # noqa: E402
from agent.providers.base import MensajeEntrante  # noqa: E402

# Conversacion completa: se contesta hasta que el agente registra la solicitud
CASOS = {
    "lead_completo_con_boton": [
        "Hola, quiero un crédito hipotecario", "Me llamo Jorge Prueba",
        "Quiero comprar una casa de 2 millones en Querétaro, ya la tengo elegida", "Tengo 300 mil de enganche",
        "Gano 60 mil al mes por nómina, 5 años en mi trabajo", "Tengo 35 años, sin deudas y buen historial en buró",
        "Quiero comprar en 2 meses", "Sí, soy derechohabiente de Infonavit", "Por las tardes me pueden contactar",
        "Sí, todo correcto, regístrame por favor", "Sí, adelante",
    ],
}


class Falso:
    enviados: list = []

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.enviados.append(texto)
        return True

    async def enviar_botones(self, tel, texto, botones, contexto=None):
        self.enviados.append(f"{texto} [botones: {', '.join(t for _, t in botones)}]")
        return True


async def correr():
    await memory.inicializar_db()
    main.proveedor = Falso()
    for n, (nombre, turnos) in enumerate(CASOS.items()):
        tel = f"52155000000{n:02d}"
        print(f"== {nombre}")
        for i, texto in enumerate(turnos):
            antes = len(Falso.enviados)
            if Falso.enviados and "[botones" in Falso.enviados[-1] and not await privacidad.ha_aceptado(tel):
                await main.procesar_mensaje(MensajeEntrante(
                    telefono=tel, texto="Acepto", mensaje_id=f"{n}-{i}b", es_propio=False,
                    tipo="interactive", contexto={"boton": "acepto"}))
                print(f"P: [Acepto]\nR: {Falso.enviados[-1]}")
            boton = texto == "[Acepto]"
            await main.procesar_mensaje(MensajeEntrante(
                telefono=tel, texto="Acepto" if boton else texto, mensaje_id=f"{n}-{i}", es_propio=False,
                tipo="interactive" if boton else "text", contexto={"boton": "acepto" if boton else ""},
            ))
            nuevas = [("[AVISO con botones]" if "¿Autorizas" in r else r) for r in Falso.enviados[antes:]]
            print(f"P: {texto}\nR: {' | '.join(nuevas) or '(sin respuesta)'}")
            async with memory.async_session() as s:
                registrado = (await s.scalars(select(memory.Lead).where(memory.Lead.telefono_cliente == tel))).first()
            if registrado:
                print(f"-- LEAD producto={registrado.producto} temp={registrado.temperatura} "
                      f"ejecutivo={registrado.ejecutivo_id} datos={registrado.datos}\n-- resumen={registrado.resumen}")
                if i + 1 < len(turnos):
                    await main.procesar_mensaje(MensajeEntrante(
                        telefono=tel, texto="Gracias, ¿cuándo me contactan?", mensaje_id=f"{n}-fin", es_propio=False))
                    print(f"P: Gracias, ¿cuándo me contactan?\nR: {Falso.enviados[-1]}")
                break
        async with memory.async_session() as s:
            c = await s.get(memory.Consentimiento, tel)
            leads = (await s.scalars(select(memory.Lead).where(memory.Lead.telefono_cliente == tel))).all()
        print(f"-- acepto={bool(c and c.aceptado_en)} no_publicidad={bool(c and c.sin_publicidad_en)} "
              f"leads={[(l.producto, l.datos) for l in leads]} ia_pausada={await memory.ia_pausada(tel)}")


asyncio.run(correr())
