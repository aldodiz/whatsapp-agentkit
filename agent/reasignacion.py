# agent/reasignacion.py — Reasigna leads que nadie atiende
# Generado por AgentKit

"""
Tarea de fondo (se arranca en el lifespan de main.py) que cada minuto revisa los leads
sin atender:

  - Un lead "pendiente" (no habia ejecutivo disponible) se asigna en cuanto haya uno.
  - Un lead "asignado"/"reasignado" que lleva REASIGNAR_MINUTOS (default 30) minutos HABILES
    sin marcarse atendido pasa al siguiente ejecutivo (round-robin, saltando al actual).
  - Maximo 2 reasignaciones por lead; despues se deja de insistir y solo se registra en el log.

Aproximacion del horario: solo se reasigna cuando AHORA esta dentro del horario de atencion, y
el tiempo transcurrido se cuenta unicamente con los minutos dentro de ese horario (ver horario.py).
Fuera de horario el reloj esta en pausa.
"""

import asyncio
import logging
import os
from datetime import datetime

from agent import horario, leads, routing
from agent.memory import ahora
from agent.notify import notificar_ejecutivo
from agent.providers.base import ProveedorWhatsApp

logger = logging.getLogger("agentkit")

MAX_REASIGNACIONES = 2
_agotados_avisados: set[int] = set()  # para avisar una sola vez por lead


def minutos_limite() -> int:
    try:
        return int(os.getenv("REASIGNAR_MINUTOS") or "30")
    except ValueError:
        return 30


def seleccionar_para_reasignar(
    sin_atender: list[dict], ahora_: datetime, limite_min: int, h: dict | None = None
) -> list[dict]:
    """Funcion pura: de los leads sin atender, cuales toca reasignar (o asignar) ahora."""
    h = h or horario.cargar_horario()
    if not horario.dentro_de_horario(ahora_, h):
        return []
    elegidos = []
    for lead in sin_atender:
        if lead["estado"] == "pendiente":
            elegidos.append(lead)
        elif lead["intentos"] < MAX_REASIGNACIONES and (
            horario.minutos_habiles(lead["asignado_en"], ahora_, h) >= limite_min
        ):
            elegidos.append(lead)
    return elegidos


async def revisar_una_vez(proveedor: ProveedorWhatsApp | None, ahora_: datetime | None = None) -> int:
    """Una pasada de revision. Retorna cuantos leads se movieron."""
    ahora_ = ahora_ or ahora()
    ejecutivos = routing.cargar_ejecutivos()
    movidos = 0

    for lead in seleccionar_para_reasignar(await leads.leads_sin_atender(), ahora_, minutos_limite()):
        pendiente = lead["estado"] == "pendiente"
        nuevo = await routing.asignar_ejecutivo(
            lead["producto"], excluir_id=None if pendiente else lead["ejecutivo_id"], ejecutivos=ejecutivos
        )
        if nuevo is None:
            logger.warning(f"Lead #{lead['id']}: no hay otro ejecutivo activo al cual reasignarlo")
            continue

        actualizado = await leads.reasignar_lead(lead["id"], nuevo["id"], contar_intento=not pendiente)
        logger.info(
            f"Lead #{lead['id']} {'asignado' if pendiente else 'reasignado'} a {nuevo['id']} "
            f"(intentos={actualizado['intentos']})"
        )
        movidos += 1
        try:
            await notificar_ejecutivo(actualizado, nuevo, proveedor)
        except Exception as e:  # noqa: BLE001
            logger.error(f"No se pudo notificar la reasignacion del lead #{lead['id']}: {e}")

    # Avisar (una vez por pasada) de los que ya agotaron sus reasignaciones
    for lead in await leads.leads_sin_atender():
        if lead["estado"] != "pendiente" and lead["intentos"] >= MAX_REASIGNACIONES:
            if lead["id"] not in _agotados_avisados and (
                horario.minutos_habiles(lead["asignado_en"], ahora_) >= minutos_limite()
            ):
                _agotados_avisados.add(lead["id"])
                logger.warning(
                    f"Lead #{lead['id']} sin atender tras {lead['intentos']} reasignaciones: se deja de insistir"
                )
    return movidos


async def bucle_reasignacion(proveedor: ProveedorWhatsApp | None, cada_segundos: int = 60):
    """Corre para siempre; un error en una pasada no mata la tarea."""
    while True:
        try:
            await revisar_una_vez(proveedor)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error en la revision de reasignaciones: {e}")
        await asyncio.sleep(cada_segundos)
