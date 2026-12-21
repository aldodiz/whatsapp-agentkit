# tests/test_local.py — Simulador de chat en terminal
# Generado por AgentKit

"""
Prueba tu agente sin necesitar WhatsApp.
Simula una conversacion en la terminal, con tool use real contra Claude.

Cuando el agente registra un lead, se imprime el lead y el ejecutivo asignado.
Los avisos a ejecutivos NO se mandan por WhatsApp: se imprimen (NOTIFY_DRY_RUN=1 se activa solo
aqui, salvo que lo definas tu).
"""

import asyncio
import os
import sys

# Agregar el directorio raiz al path para poder importar "agent"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("NOTIFY_DRY_RUN", "1")  # antes de importar el agente

from agent import tools  # noqa: E402
from agent.brain import generar_respuesta  # noqa: E402
from agent.contexto import construir_contexto  # noqa: E402
from agent.memory import (  # noqa: E402
    guardar_mensaje,
    inicializar_db,
    limpiar_historial,
    obtener_historial,
)

TELEFONO_TEST = "5215500000000"


async def herramienta_con_aviso(nombre: str, entrada: dict, telefono: str) -> dict:
    """Ejecuta la herramienta real y muestra en pantalla lo que paso."""
    print(f"\n  [herramienta] {nombre}({entrada})")
    salida = await tools.ejecutar_herramienta(nombre, entrada, telefono)
    if nombre == "registrar_lead" and salida.get("ok"):
        if salida.get("duplicado"):
            print(f"  [lead] ya existia el lead #{salida['lead_id']} -> ejecutivo {salida['ejecutivo']}")
        else:
            print(f"  [lead] registrado #{salida['lead_id']} -> asignado a {salida['ejecutivo'] or '(nadie disponible)'}")
    return salida


async def main():
    """Loop principal del chat de prueba."""
    await inicializar_db()

    print()
    print("=" * 55)
    print("   AgentKit — Test Local (Crecimiento Plus)")
    print("=" * 55)
    print()
    print("  Escribe mensajes como si fueras un cliente.")
    print("  Comandos especiales:")
    print("    'limpiar'  — borra el historial")
    print("    'salir'    — termina el test")
    print()
    print("-" * 55)
    print()

    while True:
        try:
            mensaje = input("Tu: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\nTest finalizado.")
            break

        if not mensaje:
            continue

        if mensaje.lower() == "salir":
            print("\nTest finalizado.")
            break

        if mensaje.lower() == "limpiar":
            await limpiar_historial(TELEFONO_TEST)
            print("[Historial borrado]\n")
            continue

        # El historial se lee ANTES de guardar (brain.py agrega el mensaje actual)
        historial = await obtener_historial(TELEFONO_TEST)
        contexto = await construir_contexto(TELEFONO_TEST)

        respuesta, es_respuesta_real = await generar_respuesta(
            mensaje,
            historial,
            telefono=TELEFONO_TEST,
            ejecutar_herramienta=herramienta_con_aviso,
            contexto_extra=contexto,
        )
        print(f"\nAgente: {respuesta}\n")

        # Igual que en produccion: los avisos tecnicos no entran al historial
        if es_respuesta_real:
            await guardar_mensaje(TELEFONO_TEST, "user", mensaje)
            await guardar_mensaje(TELEFONO_TEST, "assistant", respuesta)


if __name__ == "__main__":
    asyncio.run(main())
