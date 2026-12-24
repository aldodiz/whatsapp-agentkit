"""
Modo de prueba para estrenar el webhook en un numero que ya usan clientes reales.

Con MODO_PRUEBA activo, el agente solo contesta a los numeros de NUMEROS_PRUEBA
(separados por coma) y no manda avisos reales a los ejecutivos. Los mensajes de los demas
se guardan en el panel sin responder. Si la lista esta vacia o mal escrita, no le
contesta a nadie. Los numeros van en Railway, nunca en el repo.
"""

import os
import re


def activo() -> bool:
    # Cualquier valor que no sea claramente "no" lo activa: ante la duda, no contestar
    return os.getenv("MODO_PRUEBA", "").strip().lower() not in ("", "0", "false", "no")


def _ultimos_10(numero: str) -> str:
    # Meta manda los numeros de Mexico como 521 + 10 digitos; se comparan los ultimos 10
    digitos = re.sub(r"\D", "", numero)
    return digitos[-10:] if len(digitos) >= 10 else ""


def numeros_permitidos() -> set[str]:
    partes = re.split(r"[,;]", os.getenv("NUMEROS_PRUEBA", ""))
    return {n for n in (_ultimos_10(p) for p in partes) if n}


def debe_ignorar(telefono: str) -> bool:
    return activo() and _ultimos_10(telefono) not in numeros_permitidos()
