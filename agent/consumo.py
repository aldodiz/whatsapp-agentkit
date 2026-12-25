# agent/consumo.py — Registro del gasto en IA y topes por numero
"""
Cada llamada a Claude se anota (tokens, no texto). Con eso se corta en codigo el abuso:
el tope no depende de que el modelo obedezca el prompt.

LIMITE_IA_NUMERO_DIA (40) y LIMITE_IA_TOTAL_DIA (1000) son llamadas en 24 horas; 0 = sin tope.
"""

import logging
import os
from datetime import timedelta

from sqlalchemy import func, select

from agent.memory import UsoIA, ahora, async_session

logger = logging.getLogger("agentkit")

AVISO_LIMITE = (
    "Por hoy ya no puedo seguir respondiendo automáticamente. Tu mensaje queda guardado en este chat "
    "para que lo revise una persona del equipo."
)

# USD por millon de tokens: entrada, salida, lectura de cache, escritura de cache
PRECIOS = {"claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125)}


def _tope(variable: str, por_defecto: int) -> int:
    try:
        return int(os.getenv(variable) or por_defecto)
    except ValueError:
        return por_defecto


async def registrar(telefono: str, modelo: str, usage) -> None:
    """Anota el uso de una llamada. Un fallo aqui nunca debe dejar sin respuesta al cliente."""
    try:
        tokens = [
            int(getattr(usage, campo, 0) or 0)
            for campo in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        ]
        costo = ""
        if modelo in PRECIOS:
            costo = f" (US${sum(t * p for t, p in zip(tokens, PRECIOS[modelo])) / 1e6:.6f})"
        logger.info(
            "Tokens: entrada=%s salida=%s cache_lectura=%s cache_escritura=%s%s", *tokens, costo
        )
        async with async_session() as session:
            session.add(UsoIA(
                telefono=telefono, creado_en=ahora(), entrada=tokens[0], salida=tokens[1],
                cache_lectura=tokens[2], cache_escritura=tokens[3],
            ))
            await session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo registrar el uso de tokens")


async def limite_alcanzado(telefono: str) -> bool:
    """True si este numero, o todos juntos, agotaron las llamadas de las ultimas 24 horas."""
    desde = ahora() - timedelta(hours=24)
    topes = (
        (_tope("LIMITE_IA_NUMERO_DIA", 40), [UsoIA.telefono == telefono]),
        (_tope("LIMITE_IA_TOTAL_DIA", 1000), []),
    )
    async with async_session() as session:
        for tope, filtro in topes:
            if tope <= 0:
                continue
            usadas = await session.scalar(
                select(func.count(UsoIA.id)).where(UsoIA.creado_en >= desde, *filtro)
            )
            if usadas >= tope:
                return True
    return False
