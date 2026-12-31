# agent/tools.py — Herramientas que Claude puede llamar (tool use)
# Generado por AgentKit

"""
Herramientas del agente. brain.py se las presenta a Claude y, cuando Claude pide una,
ejecutar_herramienta() la corre y devuelve el resultado.

Hoy hay una: registrar_lead. El modelo SUGIERE la temperatura; la decision final de
temperatura y de ejecutivo la toma el codigo (routing.py).
"""

import logging

from agent import horario, leads, privacidad, routing
from agent.memory import ahora
from agent.notify import notificar_ejecutivo
from agent.providers.base import ProveedorWhatsApp

logger = logging.getLogger("agentkit")

# main.py lo asigna al arrancar; con NOTIFY_DRY_RUN=1 no hace falta.
_proveedor: ProveedorWhatsApp | None = None


def configurar_proveedor(proveedor: ProveedorWhatsApp | None) -> None:
    global _proveedor
    _proveedor = proveedor


HERRAMIENTAS = [
    {
        "name": "registrar_lead",
        "description": (
            "Registra al cliente como lead y lo asigna a un ejecutivo de Crecimiento Plus. "
            "Llamala UNA vez cuando ya tengas lo esencial del caso, o cuando el cliente pida hablar "
            "con un asesor. Devuelve el nombre del ejecutivo que seguira la conversacion en este mismo chat."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "producto": {
                    "type": "string",
                    "enum": list(routing.PRODUCTOS),
                    "description": "Producto de interes del cliente.",
                },
                "nombre": {"type": "string", "description": "Nombre del cliente."},
                "ciudad": {"type": "string", "description": "Ciudad o estado del cliente."},
                "datos": {
                    "type": "object",
                    "description": (
                        "Datos del caso con las claves indicadas en el prompt para ese producto "
                        "(uso, valor_inmueble, enganche, tipo_ingreso, comprueba_ingresos, banco_actual, saldo, "
                        "mensualidad, anos_restantes, al_corriente, giro, antiguedad, destino, monto, "
                        "inmueble_a_su_nombre, libre_de_gravamen, solucion, detalle). Nunca datos de salud ni otros sensibles: "
                        "si el destino es un gasto medico, escribe 'gasto personal urgente'."
                    ),
                    "additionalProperties": True,
                },
                "urgencia": {"type": "string", "description": "Que tan pronto lo necesita."},
                "resumen": {
                    "type": "string",
                    "description": "Resumen de 2 a 4 frases para el ejecutivo. Nunca datos de salud ni otros datos sensibles.",
                },
                "temperatura": {
                    "type": "string",
                    "enum": list(routing.TEMPERATURAS),
                    "description": "Tu sugerencia: caliente, tibio o frio. El sistema la valida.",
                },
            },
            "required": ["producto", "nombre", "resumen", "temperatura"],
        },
    }
]


async def registrar_lead(telefono: str, entrada: dict) -> dict:
    """Ejecuta registrar_lead y devuelve lo que el modelo necesita saber (nada de datos internos)."""
    try:
        resultado = await leads.registrar_lead(telefono, entrada)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    lead, ejecutivo, duplicado = resultado["lead"], resultado["ejecutivo"], resultado["duplicado"]

    if ejecutivo is not None and not duplicado:
        try:
            await notificar_ejecutivo(lead, ejecutivo, _proveedor)
        except Exception as e:  # noqa: BLE001
            # El lead ya quedo guardado; si el aviso falla, la reasignacion lo reintenta.
            logger.error(f"Lead #{lead['id']} guardado pero no se pudo notificar: {e}")

    return {
        "ok": True,
        "duplicado": duplicado,
        "lead_id": lead["id"],
        "ejecutivo": routing.primer_nombre(ejecutivo["nombre"]) if ejecutivo else "",
        "fuera_de_zona": bool(lead["fuera_de_zona"]),
        "fuera_de_horario": not horario.dentro_de_horario(ahora()),
    }


async def ejecutar_herramienta(nombre: str, entrada: dict, telefono: str) -> dict:
    """Despachador: brain.py llama aqui por cada tool_use."""
    if nombre == "registrar_lead":
        if privacidad.pide_consentimiento() and not await privacidad.ha_aceptado(telefono):
            return {"ok": False, "error": f"Falta la autorizacion. Responde unicamente {privacidad.MARCA}"}
        return await registrar_lead(telefono, entrada or {})
    return {"ok": False, "error": f"Herramienta desconocida: {nombre}"}
