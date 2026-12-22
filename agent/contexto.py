# agent/contexto.py — Contexto dinamico que se le da al modelo en cada mensaje
# Generado por AgentKit

"""Horario actual y estado del cliente (si ya tiene un ejecutivo asignado)."""

from agent import horario, leads, routing
from agent.memory import ahora, hubo_persona
from agent.notify import NOMBRES_PRODUCTO


async def construir_contexto(telefono: str) -> str:
    """Estado que el modelo debe conocer: horario y si el cliente ya tiene ejecutivo asignado."""
    lineas = []
    if horario.dentro_de_horario(ahora()):
        lineas.append("Ahora mismo los ejecutivos estan dentro de su horario de atencion.")
    else:
        lineas.append(
            "Ahora mismo es FUERA del horario de atencion de los ejecutivos: si registras un lead, "
            "dile que le responderan en este mismo chat en el siguiente horario habil."
        )

    if await hubo_persona(telefono):
        lineas.append(
            "Antes en este chat contesto una persona del equipo (aparece como mensajes del asistente). "
            "No contradigas ni repitas lo que dijo, y no hagas promesas en su nombre."
        )

    previos = await leads.leads_recientes(telefono)
    if previos:
        ejecutivos = routing.cargar_ejecutivos()
        for lead in previos:
            ejecutivo = routing.buscar_ejecutivo_por_id(lead["ejecutivo_id"], ejecutivos)
            quien = routing.primer_nombre(ejecutivo["nombre"]) if ejecutivo else "un ejecutivo"
            lineas.append(
                f"Este cliente YA tiene un lead de {NOMBRES_PRODUCTO.get(lead['producto'], lead['producto'])} "
                f"(producto: {lead['producto']}) asignado a {quien}. No lo recalifiques para ese producto; "
                f"recuerdale que {quien} le respondera en este mismo chat. Solo si pide un producto DISTINTO puedes calificarlo."
            )
    return "\n".join(lineas)
