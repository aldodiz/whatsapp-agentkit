# agent/comandos.py — Comandos que mandan los ejecutivos por WhatsApp
# Generado por AgentKit

"""
Los mensajes de un telefono listado en config/ejecutivos.yaml NO van a Claude: se
interpretan aqui. Comandos (sin importar mayusculas):

  ok <id>        marca el lead como atendido
  atendido <id>  igual que ok
  leads          lista sus leads abiertos
  (otra cosa)    ayuda corta

Que el ejecutivo escriba al numero del agente tambien abre la ventana de 24 horas,
asi que los avisos en texto libre le llegan.
"""

import re

from agent import leads
from agent.notify import NOMBRES_PRODUCTO, enlace_panel

AYUDA = (
    "Comandos disponibles:\n"
    "ok <id> - marca el lead como atendido (ej. ok 12)\n"
    "Al cliente contestale solo desde el panel.\n"
    "leads - lista tus leads pendientes"
)


def parsear_comando(texto: str) -> tuple[str, int | None]:
    """Retorna (comando, id). comando: 'atendido' | 'leads' | 'ayuda'."""
    t = (texto or "").strip().lower()
    m = re.fullmatch(r"(ok|atendido)\s+#?(\d+)", t)
    if m:
        return "atendido", int(m.group(2))
    if t == "leads":
        return "leads", None
    return "ayuda", None


async def manejar_mensaje_ejecutivo(ejecutivo: dict, texto: str) -> str:
    """Ejecuta el comando y devuelve el texto de respuesta para el ejecutivo."""
    comando, lead_id = parsear_comando(texto)

    if comando == "atendido":
        lead = await leads.obtener_lead(lead_id)
        if lead is None:
            return f"No encontre el lead #{lead_id}."
        if lead["ejecutivo_id"] != ejecutivo["id"]:
            return f"El lead #{lead_id} no esta asignado a ti."
        if lead["estado"] == "atendido":
            return f"El lead #{lead_id} ya estaba marcado como atendido."
        await leads.marcar_atendido(lead_id)
        return f"Listo, lead #{lead_id} marcado como atendido."

    if comando == "leads":
        abiertos = await leads.leads_abiertos_de(ejecutivo["id"])
        if not abiertos:
            return "No tienes leads pendientes."
        lineas = [
            f"#{l['id']} {l['nombre'] or 'Sin nombre'} - {NOMBRES_PRODUCTO.get(l['producto'], l['producto'])} "
            f"({l['temperatura']}) {enlace_panel(l['telefono_cliente'])}"
            for l in abiertos
        ]
        return "Leads pendientes:\n" + "\n".join(lineas) + "\nResponde 'ok <id>' al atenderlos."

    return AYUDA
