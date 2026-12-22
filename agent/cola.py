# agent/cola.py — Cola persistida de mensajes entrantes
# Generado por AgentKit

"""
Cada mensaje se guarda ANTES de contestar 200. Si el proceso se reinicia, los que quedaron
"pendiente" se retoman. Antes de enviar la respuesta pasan a "enviando": si el proceso muere
justo ahi no se sabe si salio, y es preferible no contestar dos veces.
"""

import logging
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from agent.memory import EventoProcesado, Mensaje, MensajeEnCola, ahora, async_session
from agent.providers.base import MensajeEntrante

logger = logging.getLogger("agentkit")

MAX_INTENTOS = 3


def evento_de(msg: MensajeEntrante) -> str:
    return msg.contexto.get("evento_id") or msg.mensaje_id


async def encolar(msg: MensajeEntrante) -> bool:
    """Marca el evento y guarda el mensaje en una sola transaccion. False si es repetido."""
    evento_id = evento_de(msg)
    if not evento_id:
        return True  # sin id no se puede deduplicar ni persistir: solo se procesa
    async with async_session() as session:
        if await session.get(EventoProcesado, evento_id):
            return False
        # un intento anterior cuyo envio fallo (evento liberado) se reemplaza
        await session.execute(delete(MensajeEnCola).where(MensajeEnCola.evento_id == evento_id))
        session.add(EventoProcesado(evento_id=evento_id, creado_en=ahora()))
        session.add(
            MensajeEnCola(
                evento_id=evento_id,
                telefono=msg.telefono,
                texto=msg.texto,
                mensaje_id=msg.mensaje_id,
                contexto=msg.contexto,
                creado_en=ahora(),
            )
        )
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def marcar(evento_id: str, estado: str, sumar_intento: bool = False) -> None:
    valores: dict = {"estado": estado}
    if sumar_intento:
        valores["intentos"] = MensajeEnCola.intentos + 1
    async with async_session() as session:
        await session.execute(
            update(MensajeEnCola).where(MensajeEnCola.evento_id == evento_id).values(**valores)
        )
        await session.commit()


async def completar(evento_id: str, telefono: str, turnos: list[tuple[str, str]]) -> None:
    """Guarda el historial y marca respondido en la misma transaccion."""
    async with async_session() as session:
        for role, content in turnos:
            session.add(Mensaje(telefono=telefono, role=role, content=content, timestamp=ahora()))
        await session.execute(
            update(MensajeEnCola).where(MensajeEnCola.evento_id == evento_id).values(estado="respondido")
        )
        await session.commit()


async def pendientes() -> list[MensajeEntrante]:
    """Lo que quedo sin contestar y todavia tiene sentido contestar, en orden de llegada."""
    limite = ahora() - timedelta(hours=24)  # fuera de la ventana de WhatsApp ya no sale
    async with async_session() as session:
        await session.execute(delete(MensajeEnCola).where(MensajeEnCola.creado_en < ahora() - timedelta(days=7)))
        await session.execute(
            update(MensajeEnCola)
            .where(MensajeEnCola.estado == "pendiente", MensajeEnCola.creado_en < limite)
            .values(estado="omitido")
        )
        for fila in (
            await session.execute(select(MensajeEnCola).where(MensajeEnCola.estado == "enviando"))
        ).scalars():
            logger.warning(f"Mensaje {fila.evento_id}: se interrumpio al enviar; no se reintenta")
            fila.estado = "omitido"
        filas = (
            await session.execute(
                select(MensajeEnCola).where(MensajeEnCola.estado == "pendiente").order_by(MensajeEnCola.id)
            )
        ).scalars().all()
        resultado = []
        for f in filas:
            posterior = await session.scalar(
                select(MensajeEnCola.id)
                .where(
                    MensajeEnCola.telefono == f.telefono,
                    MensajeEnCola.id > f.id,
                    MensajeEnCola.estado == "respondido",
                )
                .limit(1)
            )
            if posterior or f.intentos >= MAX_INTENTOS:
                f.estado = "omitido"
                continue
            resultado.append(
                MensajeEntrante(f.telefono, f.texto, f.mensaje_id, False, dict(f.contexto or {}))
            )
        await session.commit()
    return resultado
