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

from agent import main, memory  # noqa: E402
from agent.providers.base import MensajeEntrante  # noqa: E402

CASOS = {
    "si_ok_acepto": ["Hola, quiero un crédito hipotecario", "sí", "ok", "ACEPTO", "Jorge",
                     "Quiero comprar una casa de 2 millones en Querétaro", "Gano 60 mil al mes y tengo 300 mil de enganche"],
    "acepto_directo": ["Buenas, necesito un préstamo para mi negocio", "Acepto", "María"],
    "asesor": ["Hola", "quiero un asesor", "¿sigues ahí?"],
    "no_publicidad": ["Hola", "NO PUBLICIDAD", "ACEPTO", "Luis", "no publicidad", "quiero un seguro de auto"],
}


class Falso:
    enviados: list = []

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.enviados.append(texto)
        return True


async def correr():
    await memory.inicializar_db()
    main.proveedor = Falso()
    for n, (nombre, turnos) in enumerate(CASOS.items()):
        tel = f"52155000000{n:02d}"
        print(f"== {nombre}")
        for i, texto in enumerate(turnos):
            antes = len(Falso.enviados)
            await main.procesar_mensaje(MensajeEntrante(telefono=tel, texto=texto, mensaje_id=f"{n}-{i}", es_propio=False))
            nuevas = [("[AVISO]" if "¿Autorizas" in r else r) for r in Falso.enviados[antes:]]
            print(f"P: {texto}\nR: {' | '.join(nuevas) or '(sin respuesta)'}")
        async with memory.async_session() as s:
            c = await s.get(memory.Consentimiento, tel)
            leads = (await s.scalars(select(memory.Lead).where(memory.Lead.telefono_cliente == tel))).all()
        print(f"-- acepto={bool(c and c.aceptado_en)} no_publicidad={bool(c and c.sin_publicidad_en)} "
              f"leads={[(l.producto, l.datos) for l in leads]} ia_pausada={await memory.ia_pausada(tel)}")


asyncio.run(correr())
