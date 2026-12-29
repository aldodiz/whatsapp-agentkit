# agent/registros.py — Los registros no llevan textos ni telefonos completos
"""Enmascara cualquier numero largo (deja los ultimos 4) en todo lo que se escribe al log."""

import logging
import re

_NUMERO = re.compile(r"\d{8,}")


def enmascarar(texto: str) -> str:
    return _NUMERO.sub(lambda m: "***" + m.group()[-4:], texto)


class _Enmascarado(logging.Formatter):
    def __init__(self, original: logging.Formatter):
        super().__init__()
        self.original = original

    def format(self, record: logging.LogRecord) -> str:
        return enmascarar(self.original.format(record))


def proteger_registros():
    """Envuelve el formato de cada salida: tambien cubre tracebacks y las rutas del panel."""
    for nombre in ("", "agentkit", "uvicorn", "uvicorn.access", "uvicorn.error"):
        for salida in logging.getLogger(nombre).handlers:
            if not isinstance(salida.formatter, _Enmascarado):
                salida.setFormatter(_Enmascarado(salida.formatter or logging.Formatter()))
