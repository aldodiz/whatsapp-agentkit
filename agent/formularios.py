# agent/formularios.py — Respuestas del formulario instantaneo de Meta (Lead Ads)
# Generado por AgentKit

"""
El webhook "leadgen" solo trae un leadgen_id. Se guarda ese id (idempotente) antes de contestar
200, se descarga el lead de la Graph API en segundo plano y se guardan las respuestas reconocidas.
Si la descarga falla, se reintenta con espera creciente (tambien despues de un reinicio).
"""

import asyncio
import logging
import os
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agent import embudo, nutricion
from agent.memory import Formulario, ahora, async_session

logger = logging.getLogger("agentkit")

MAX_INTENTOS = 24
CAMPOS_DINERO = ("valor_inmueble", "ingreso", "enganche")


def extraer_leadgen_ids(body: dict) -> list[str]:
    """Los leadgen_id de un webhook con object="page"."""
    ids = []
    for entry in body.get("entry") or []:
        for change in entry.get("changes") or []:
            valor = change.get("value") or {}
            if change.get("field") == "leadgen" and valor.get("leadgen_id"):
                ids.append(str(valor["leadgen_id"])[:100])
    return ids


def _identificar_pregunta(nombre: str) -> str | None:
    n = embudo.normalizar(nombre)
    for campo, reglas in (embudo.cargar_config().get("preguntas") or {}).items():
        if n in (embudo.normalizar(x) for x in reglas.get("igual") or []):
            return campo
        if any(embudo.normalizar(x) in n for x in reglas.get("contiene") or []):
            return campo
    return None


def interpretar(field_data: list[dict]) -> dict:
    """
    Convierte el field_data de la Graph API en {telefono, nombre, respuestas, crudo}.
    Lo que no se reconoce (pregunta u opcion) va a "crudo", sin adivinar.
    """
    telefono, nombre, apellido = "", "", ""
    respuestas: dict = {}
    crudo: dict = {}
    for campo_meta in field_data or []:
        clave = str(campo_meta.get("name") or "")
        # una sola linea: estos textos llegan al contexto del modelo
        texto = " ".join(", ".join(str(v) for v in campo_meta.get("values") or []).split())[:300]
        if not texto:
            continue
        campo = _identificar_pregunta(clave)
        valor = None
        if campo == "telefono":
            digitos = "".join(c for c in texto if c.isdigit())
            if len(digitos) >= 10:
                telefono = digitos[-10:]
                continue
        elif campo == "nombre":
            nombre = texto
            continue
        elif campo == "apellido":
            apellido = texto
            continue
        elif campo in CAMPOS_DINERO:
            if embudo.parsear_dinero(texto) is not None:
                valor = texto.replace("_", " ")
        elif campo in ("propiedad_vista", "plazo"):
            if embudo.reconocer_opcion(campo, texto) is not None:
                valor = texto.replace("_", " ")
        elif campo == "tipo_credito":
            valor = texto.replace("_", " ")

        if valor is None:
            crudo[clave] = texto
            # solo el nombre del campo: el valor puede ser un dato personal
            logger.warning(f"Formulario: no se reconocio el campo o su opcion: {clave!r}")
        else:
            respuestas[campo] = valor
    return {
        "telefono": telefono,
        "nombre": f"{nombre} {apellido}".strip()[:200],
        "respuestas": respuestas,
        "crudo": crudo,
    }


async def encolar(leadgen_id: str) -> bool:
    """Guarda el leadgen_id como pendiente. False si ya se habia recibido."""
    async with async_session() as session:
        session.add(Formulario(leadgen_id=leadgen_id, estado="pendiente", fecha=ahora()))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def descargar_lead(leadgen_id: str) -> dict:
    """GET del lead en la Graph API con el token de la pagina (permiso leads_retrieval)."""
    token = os.getenv("META_PAGE_ACCESS_TOKEN", "")
    if not token:
        raise RuntimeError("Falta META_PAGE_ACCESS_TOKEN")
    version = os.getenv("META_API_VERSION") or "v25.0"
    async with httpx.AsyncClient(timeout=30.0) as cliente:
        r = await cliente.get(
            f"https://graph.facebook.com/{version}/{leadgen_id}",
            params={"fields": "created_time,field_data"},
            headers={"Authorization": f"Bearer {token}"},
        )
    if r.status_code != 200:
        raise RuntimeError(f"Meta respondio {r.status_code}: {r.text[:300]}")
    return r.json()


async def procesar(leadgen_id: str) -> bool:
    """Descarga y guarda un formulario pendiente. Retorna True si quedo listo."""
    async with async_session() as session:
        fila = await session.get(Formulario, leadgen_id)
        if fila is None or fila.estado != "pendiente":
            return False
    try:
        datos = interpretar((await descargar_lead(leadgen_id)).get("field_data"))
        error = None
    except Exception as e:  # noqa: BLE001
        datos, error = None, e

    async with async_session() as session:
        fila = await session.get(Formulario, leadgen_id)
        fila.intentos += 1
        fila.ultimo_intento = ahora()
        if error is None:
            fila.telefono = datos["telefono"]
            fila.nombre = datos["nombre"]
            fila.respuestas = datos["respuestas"]
            fila.crudo = datos["crudo"]
            fila.estado = "listo"
            if not datos["telefono"]:
                logger.warning(f"Formulario {leadgen_id} sin telefono: no se podra relacionar con un chat")
        else:
            logger.error(f"No se pudo descargar el formulario {leadgen_id} (intento {fila.intentos}): {error}")
            if fila.intentos >= MAX_INTENTOS:
                fila.estado = "error"
        await session.commit()
    return error is None


async def procesar_pendientes(todos: bool = False) -> int:
    """Reintenta los pendientes cuya espera ya paso (o todos, al arrancar)."""
    from agent.leads import en_utc

    async with async_session() as session:
        filas = (await session.execute(select(Formulario).where(Formulario.estado == "pendiente"))).scalars().all()
    listos = 0
    for f in filas:
        espera = timedelta(minutes=min(2 ** f.intentos, 60))
        # sin ningun intento y recien llegado: lo esta atendiendo la tarea del webhook
        referencia = en_utc(f.ultimo_intento or f.fecha)
        if todos or ahora() - referencia >= espera:
            listos += await procesar(f.leadgen_id)
    return listos


async def formulario_reciente(telefono: str) -> dict | None:
    """El ultimo formulario de ese telefono (ultimos 10 digitos) dentro del plazo configurado."""
    from agent.leads import en_utc

    diez = "".join(c for c in telefono or "" if c.isdigit())[-10:]
    if len(diez) < 10:
        return None
    limite = ahora() - timedelta(days=embudo.umbral("dias_formulario", 30))
    async with async_session() as session:
        f = await session.scalar(
            select(Formulario)
            .where(Formulario.telefono == diez, Formulario.estado == "listo", Formulario.fecha >= limite)
            .order_by(Formulario.fecha.desc())
            .limit(1)
        )
    if f is None:
        return None
    return {"nombre": f.nombre, "respuestas": dict(f.respuestas or {}), "fecha": en_utc(f.fecha)}


async def bucle_embudo(proveedor, cada_segundos: int = 60):
    """Tarea de fondo: reintentos de formularios y seguimiento a frios."""
    primera = True
    while True:
        try:
            await procesar_pendientes(todos=primera)
            primera = False
            await nutricion.revisar_una_vez(proveedor)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error en la tarea del embudo: {e}")
        await asyncio.sleep(cada_segundos)
