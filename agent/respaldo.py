# agent/respaldo.py — Respaldo de la base en un archivo JSON y su restauracion
"""
El panel (solo administrador) descarga el archivo; para restaurarlo en una base VACIA:

    python -m agent.respaldo restaurar respaldo.json      (usa DATABASE_URL)

No se guardan contrasenas ni enlaces de invitacion, sesiones ni eventos de webhook.
"""

import asyncio
import json
import sys
from datetime import datetime

from sqlalchemy import DateTime, func, insert, select, text

from agent.memory import (
    Consentimiento, Conversacion, EnlaceDocumentos, EstadoReparto, Lead, Mensaje, UsoIA, Usuario, ahora, engine, inicializar_db,
)

FORMATO = 1
TABLAS = [m.__table__ for m in (Mensaje, Conversacion, Lead, Usuario, EstadoReparto, UsoIA, Consentimiento, EnlaceDocumentos)]
# Tablas agregadas despues del primer respaldo: pueden faltar en un archivo viejo
OPCIONALES = {"consentimientos", "enlaces_documentos"}
# Sirven para entrar al panel: no deben viajar en un archivo
SECRETAS = {"panel_usuarios": {"clave_hash", "invitacion_hash", "invitacion_expira", "llave_admin_usada"}}
# Si alguna de estas ya tiene filas, la base no es nueva y no se restaura encima
DEBEN_ESTAR_VACIAS = ("mensajes", "conversaciones", "leads")


class ErrorRespaldo(Exception):
    pass


async def exportar() -> dict:
    """Todas las tablas leidas en una sola transaccion, para que el archivo sea coherente."""
    opciones = {} if engine.dialect.name == "sqlite" else {"isolation_level": "REPEATABLE READ"}
    tablas = {}
    async with engine.connect() as conn:
        conn = await conn.execution_options(**opciones)
        for tabla in TABLAS:
            columnas = [c for c in tabla.columns if c.name not in SECRETAS.get(tabla.name, set())]
            filas = await conn.execute(select(*columnas).order_by(*tabla.primary_key.columns))
            tablas[tabla.name] = [
                {k: v.isoformat() if isinstance(v, datetime) else v for k, v in fila.items()}
                for fila in filas.mappings()
            ]
    return {"formato": FORMATO, "creado_en": ahora().isoformat(), "tablas": tablas}


def _fila(tabla, fila: dict) -> dict:
    salida = {}
    for columna in tabla.columns:
        if columna.name not in fila:
            continue
        valor = fila[columna.name]
        if valor is not None and isinstance(columna.type, DateTime):
            valor = datetime.fromisoformat(valor)
        salida[columna.name] = valor
    return salida


async def restaurar(datos: dict) -> dict[str, int]:
    """Carga el archivo en una base nueva. Todo o nada. Retorna filas cargadas por tabla."""
    if not isinstance(datos, dict) or datos.get("formato") != FORMATO:
        raise ErrorRespaldo("El archivo no es un respaldo de este panel")
    faltan = [t.name for t in TABLAS if t.name not in OPCIONALES and t.name not in datos.get("tablas", {})]
    if faltan:
        raise ErrorRespaldo(f"El archivo esta incompleto, faltan: {', '.join(faltan)}")

    await inicializar_db()
    cargadas = {}
    async with engine.begin() as conn:
        for tabla in TABLAS:
            if tabla.name in DEBEN_ESTAR_VACIAS and await conn.scalar(select(func.count()).select_from(tabla)):
                raise ErrorRespaldo(f"La base ya tiene datos en '{tabla.name}': usa una base nueva")
        for tabla in TABLAS:
            llave = list(tabla.primary_key.columns)[0]
            # Si el agente ya arranco contra la base nueva puede existir el admin: se respeta
            existentes = set((await conn.execute(select(llave))).scalars())
            filas = [_fila(tabla, f) for f in datos["tablas"].get(tabla.name, [])]
            filas = [f for f in filas if f[llave.name] not in existentes]
            if filas:
                await conn.execute(insert(tabla), filas)
            cargadas[tabla.name] = len(filas)
        if engine.dialect.name == "postgresql":
            # Al insertar ids a mano el contador de Postgres no avanza: se ajusta
            for nombre in ("mensajes", "leads", "uso_ia"):
                await conn.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{nombre}', 'id'), "
                    f"COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {nombre}"
                ))
    return cargadas


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "restaurar":
        print("Uso: python -m agent.respaldo restaurar <archivo.json>")
        return 2
    with open(argv[1], encoding="utf-8") as f:
        datos = json.load(f)
    try:
        cargadas = asyncio.run(restaurar(datos))
    except ErrorRespaldo as e:
        print(f"No se restauro nada: {e}")
        return 1
    print(f"Respaldo del {datos['creado_en']} restaurado:")
    for tabla, n in cargadas.items():
        print(f"  {tabla}: {n}")
    print("Las contrasenas no viajan en el respaldo: crea enlaces nuevos desde Accesos.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
