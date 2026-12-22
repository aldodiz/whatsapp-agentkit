# agent/adjuntos.py — Respuesta a mensajes que no son texto
"""
El agente no escucha audios ni lee archivos. En vez de dejar al cliente sin respuesta,
se le contesta con un texto fijo (sin llamar a Claude) y el ejecutivo ve el archivo en el panel.
"""

from datetime import timedelta

from sqlalchemy import select

from agent.memory import Mensaje, ahora, async_session

AUDIO = "Recibí tu audio, pero por este medio todavía no puedo escucharlo. ¿Me lo puedes escribir, por favor?"
ARCHIVO = (
    "Recibí tu archivo, pero no puedo revisarlo. Por seguridad no necesitamos documentos en este momento. "
    "¿Me cuentas por escrito en qué te puedo ayudar?"
)
OTRO = "Por ahora solo puedo leer mensajes de texto. ¿Me cuentas por escrito en qué te puedo ayudar?"

# Estos tipos ya traen texto util y siguen el camino normal (Claude)
CON_TEXTO = ("text", "button", "interactive", "location")


def respuesta_para(tipo: str) -> str | None:
    """Texto fijo para este tipo de mensaje, o None si debe contestar Claude."""
    if tipo in CON_TEXTO:
        return None
    if tipo == "audio":
        return AUDIO
    if tipo in ("image", "video", "document"):
        return ARCHIVO
    return OTRO


async def ya_avisado(telefono: str, texto: str, minutos: int = 2) -> bool:
    """True si lo ultimo que se le mando fue este mismo aviso hace muy poco."""
    async with async_session() as session:
        ultimo = await session.scalar(
            select(Mensaje)
            .where(Mensaje.telefono == telefono, Mensaje.role == "assistant")
            .order_by(Mensaje.id.desc())
            .limit(1)
        )
    if ultimo is None or ultimo.content != texto:
        return False
    momento = ultimo.timestamp
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=ahora().tzinfo)
    return ahora() - momento < timedelta(minutes=minutos)
