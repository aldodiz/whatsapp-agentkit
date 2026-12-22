# agent/nutricion.py — Seguimiento a leads hipotecarios frios
# Generado por AgentKit

"""
APAGADO por defecto (NUTRICION_ACTIVA=0) porque envia mensajes a clientes.

Con NUTRICION_ACTIVA=1 y META_TEMPLATE_NUTRICION (plantilla aprobada), a los leads en estado
"nutricion" se les manda un seguimiento a los 7, 14 y 30 dias, solo en horario de atencion.
Se detiene si responden, si se les asigna un asesor o si escriben BAJA.
"""

import logging
import os
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agent import embudo, horario, routing
from agent.memory import BajaNutricion, EnvioNutricion, Lead, Mensaje, ahora, async_session

logger = logging.getLogger("agentkit")

MENSAJE_BAJA = (
    "Listo, ya no te enviaremos mensajes de seguimiento. Si más adelante quieres asesoría, "
    "escríbenos por aquí."
)
# Lo que el cliente escriba durante la primera conversacion no cuenta como respuesta al seguimiento
MARGEN_CONVERSACION = timedelta(hours=24)
# Pasado este margen desde el ultimo dia ya no se manda nada (p. ej. si se activa tarde)
GRACIA_DIAS = 7


def activa() -> bool:
    return os.getenv("NUTRICION_ACTIVA", "0").strip().lower() in ("1", "true", "si", "yes")


def es_baja(texto: str) -> bool:
    return embudo.normalizar(texto) == "baja"


async def dar_de_baja(telefono: str) -> None:
    async with async_session() as session:
        session.add(BajaNutricion(telefono=routing.normalizar_telefono(telefono), creado_en=ahora()))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()  # ya estaba dado de baja


async def revisar_una_vez(proveedor, ahora_: datetime | None = None) -> int:
    """Una pasada. Retorna cuantos seguimientos se enviaron."""
    from agent.leads import en_utc

    if not activa() or proveedor is None:
        return 0
    plantilla = (os.getenv("META_TEMPLATE_NUTRICION") or "").strip()
    if not plantilla:
        logger.warning("NUTRICION_ACTIVA=1 pero falta META_TEMPLATE_NUTRICION: no se envia nada")
        return 0
    ahora_ = ahora_ or ahora()
    if not horario.dentro_de_horario(ahora_):
        return 0
    idioma = (os.getenv("META_TEMPLATE_LANG") or "es_MX").strip()
    dias = sorted((embudo.cargar_config().get("nutricion") or {}).get("dias") or [7, 14, 30])

    enviados = 0
    async with async_session() as session:
        frios = (await session.execute(select(Lead).where(Lead.estado == "nutricion"))).scalars().all()

    for lead in frios:
        creado = en_utc(lead.creado_en)
        transcurrido = (ahora_ - creado).days
        vencidos = [d for d in dias if d <= transcurrido]
        if not vencidos or transcurrido > dias[-1] + GRACIA_DIAS:
            continue
        dia = vencidos[-1]  # solo el mas reciente: nunca varios de golpe

        async with async_session() as session:
            if await session.get(BajaNutricion, routing.normalizar_telefono(lead.telefono_cliente)):
                continue
            asignado = await session.scalar(
                select(Lead.id)
                .where(Lead.telefono_cliente == lead.telefono_cliente, Lead.id > lead.id, Lead.ejecutivo_id.is_not(None))
                .limit(1)
            )
            if asignado:
                continue  # ya lo atiende un asesor
            previos = (
                await session.execute(select(EnvioNutricion).where(EnvioNutricion.lead_id == lead.id))
            ).scalars().all()
            if any(e.dia >= dia for e in previos):
                continue
            ultimo = await session.scalar(
                select(Mensaje.timestamp)
                .where(Mensaje.telefono == lead.telefono_cliente, Mensaje.role == "user")
                .order_by(Mensaje.id.desc())
                .limit(1)
            )
            if ultimo is not None:
                corte = min([en_utc(e.creado_en) for e in previos] + [creado + MARGEN_CONVERSACION])
                if en_utc(ultimo) > corte:
                    continue  # respondio
            # Se anota ANTES de enviar: ante una caida es preferible no enviar que repetir
            session.add(EnvioNutricion(lead_id=lead.id, dia=dia, creado_en=ahora_))
            await session.commit()

        try:
            ok = await proveedor.enviar_plantilla(
                lead.telefono_cliente, plantilla, idioma, [routing.primer_nombre(lead.nombre) or "cliente"]
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error en el seguimiento del lead #{lead.id}: {e}")
            continue
        if ok:
            enviados += 1
            logger.info(f"Seguimiento dia {dia} enviado al lead #{lead.id}")
        else:
            logger.error(f"No salio el seguimiento dia {dia} del lead #{lead.id}")
    return enviados
