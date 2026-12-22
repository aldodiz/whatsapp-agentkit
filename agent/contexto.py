# agent/contexto.py — Contexto dinamico que se le da al modelo en cada mensaje
# Generado por AgentKit

"""Horario actual, respuestas del formulario y estado del cliente (si ya tiene un ejecutivo asignado)."""

from agent import embudo, formularios, horario, leads, routing
from agent.memory import ahora
from agent.notify import NOMBRES_PRODUCTO


ETIQUETAS_FORMULARIO = {
    "propiedad_vista": "propiedad vista",
    "valor_inmueble": "valor de la propiedad",
    "ingreso": "ingreso mensual",
    "enganche": "enganche",
    "plazo": "plazo para comprar",
    "tipo_credito": "tipo de credito",
}


async def construir_contexto(telefono: str) -> str:
    """Estado que el modelo debe conocer: horario y si el cliente ya tiene ejecutivo asignado."""
    lineas = []
    if horario.dentro_de_horario(ahora()):
        lineas.append("Ahora mismo los ejecutivos estan dentro de su horario de atencion.")
    else:
        lineas.append(
            "Ahora mismo es FUERA del horario de atencion de los ejecutivos: si al registrar un lead se "
            "asigna un ejecutivo, dile que lo contactaran en el siguiente horario habil."
        )

    previos = await leads.leads_recientes(telefono)

    formulario = await formularios.formulario_reciente(telefono)
    if formulario and (formulario["respuestas"] or formulario["nombre"]):
        respuestas = "; ".join(
            f"{ETIQUETAS_FORMULARIO.get(k, k)}: {v}" for k, v in formulario["respuestas"].items()
        )
        nombre = f" Nombre: {formulario['nombre']}." if formulario["nombre"] else ""
        lineas.append(
            f"Este cliente ya lleno el formulario de Meta (credito hipotecario).{nombre} "
            f"Respuestas (NO las vuelvas a preguntar): {respuestas or 'ninguna reconocida'}."
        )
        ya_tiene = any(
            l["producto"] == "hipotecario" and l["estado"] not in embudo.ESTADOS_SIN_ASESOR for l in previos
        )
        if not ya_tiene and embudo.clasificar(formulario["respuestas"])[0] == "caliente":
            lineas.append(
                "Con esas respuestas ya puedes registrarlo: llama registrar_lead (hipotecario) de "
                "inmediato, sin mas preguntas de calificacion, salvo que diga que solo esta investigando."
            )

    if previos:
        ejecutivos = routing.cargar_ejecutivos()
        for lead in previos:
            producto = NOMBRES_PRODUCTO.get(lead["producto"], lead["producto"])
            if lead["estado"] in embudo.ESTADOS_SIN_ASESOR:
                lineas.append(
                    f"Este cliente tiene un registro previo de {producto} SIN asesor asignado: no digas que "
                    "lo contactaran ni que fue rechazado. Si cambio su situacion o pide un asesor, llama "
                    "registrar_lead de nuevo con lo actualizado."
                )
                continue
            ejecutivo = routing.buscar_ejecutivo_por_id(lead["ejecutivo_id"], ejecutivos)
            quien = routing.primer_nombre(ejecutivo["nombre"]) if ejecutivo else "un ejecutivo"
            lineas.append(
                f"Este cliente YA tiene un lead de {producto} "
                f"(producto: {lead['producto']}) asignado a {quien}. No lo recalifiques para ese producto; "
                f"recuerdale que {quien} lo contactara. Solo si pide un producto DISTINTO puedes calificarlo."
            )
    return "\n".join(lineas)
