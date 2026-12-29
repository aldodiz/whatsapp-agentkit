# agent/documentos/enlaces.py — Enlaces personales con vencimiento
"""El enlace lleva un secreto aleatorio; en la base solo se guarda su huella SHA-256."""

import hashlib
import logging
import secrets
from datetime import timedelta, timezone

from sqlalchemy import delete, select, update

from agent.documentos import drive
from agent.memory import Conversacion, EnlaceDocumentos, ahora, async_session

logger = logging.getLogger("agentkit")

HORAS_VIGENCIA = 72
MAX_ARCHIVOS = 20


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def crear(telefono: str, nombre: str, creado_por: str) -> str:
    """Crea un enlace nuevo y anula los anteriores del mismo cliente. Retorna el secreto."""
    token = secrets.token_urlsafe(32)
    async with async_session() as session:
        await session.execute(update(EnlaceDocumentos)
                              .where(EnlaceDocumentos.telefono == telefono).values(anulado=True))
        session.add(EnlaceDocumentos(
            token_hash=_huella(token), telefono=telefono, nombre=(nombre or "")[:200],
            creado_por=creado_por, expira=ahora() + timedelta(hours=HORAS_VIGENCIA),
        ))
        await session.commit()
    return token


async def vigente(token: str) -> EnlaceDocumentos | None:
    if not token or len(token) > 100:
        return None
    async with async_session() as session:
        enlace = await session.get(EnlaceDocumentos, _huella(token))
    if enlace is None or enlace.anulado:
        return None
    expira = enlace.expira if enlace.expira.tzinfo else enlace.expira.replace(tzinfo=timezone.utc)
    return enlace if expira > ahora() else None


async def reservar_lugar(token_hash: str) -> bool:
    """Aparta un lugar antes de subir; atomico, para que envios simultaneos no pasen el tope."""
    async with async_session() as session:
        r = await session.execute(update(EnlaceDocumentos).where(
            EnlaceDocumentos.token_hash == token_hash, EnlaceDocumentos.archivos < MAX_ARCHIVOS,
        ).values(archivos=EnlaceDocumentos.archivos + 1))
        await session.commit()
        return r.rowcount == 1


async def liberar_lugar(token_hash: str):
    async with async_session() as session:
        await session.execute(update(EnlaceDocumentos).where(EnlaceDocumentos.token_hash == token_hash)
                              .values(archivos=EnlaceDocumentos.archivos - 1))
        await session.commit()


async def anotar_subida(token_hash: str, carpeta_id: str):
    async with async_session() as session:
        await session.execute(update(EnlaceDocumentos).where(EnlaceDocumentos.token_hash == token_hash)
                              .values(carpeta_id=carpeta_id, autorizado_en=ahora()))
        await session.commit()


async def carpeta_de(telefono: str) -> tuple[str | None, int]:
    """(id de la carpeta en Drive, archivos recibidos) de un cliente."""
    async with async_session() as session:
        filas = list((await session.scalars(
            select(EnlaceDocumentos).where(EnlaceDocumentos.telefono == telefono))).all())
    carpeta = next((f.carpeta_id for f in filas if f.carpeta_id), None)
    return carpeta, sum(f.archivos for f in filas)


async def marcar_vencidos(session, telefonos: list[str]):
    """Dentro del borrado por antiguedad: anula enlaces; los que tienen carpeta quedan pendientes."""
    suyos = EnlaceDocumentos.telefono.in_(telefonos)
    await session.execute(delete(EnlaceDocumentos).where(suyos, EnlaceDocumentos.carpeta_id.is_(None)))
    await session.execute(update(EnlaceDocumentos).where(suyos).values(anulado=True, por_borrar=True, nombre=""))


async def vaciar_carpetas_vencidas() -> int:
    """Manda a la papelera las carpetas pendientes. Lo que falle se reintenta en la siguiente vuelta."""
    async with async_session() as session:
        pendientes = list((await session.execute(
            select(EnlaceDocumentos.telefono, EnlaceDocumentos.carpeta_id)
            .where(EnlaceDocumentos.por_borrar).distinct())).all())
    borradas = 0
    for telefono, carpeta in pendientes:
        async with async_session() as session:
            if await session.get(Conversacion, telefono):
                # Volvio a escribir antes de que se pudiera borrar: el plazo empieza de nuevo
                await session.execute(update(EnlaceDocumentos)
                                      .where(EnlaceDocumentos.telefono == telefono).values(por_borrar=False))
                await session.commit()
                continue
        if not drive.configurado():
            logger.warning("Documentos vencidos sin borrar: Drive no esta conectado")
            break
        try:
            await drive.a_la_papelera(carpeta)
        except Exception as e:  # noqa: BLE001 — Drive o la red
            logger.error(f"No se pudo borrar una carpeta vencida ({type(e).__name__})")
            continue
        async with async_session() as session:
            await session.execute(delete(EnlaceDocumentos).where(EnlaceDocumentos.carpeta_id == carpeta))
            await session.commit()
        borradas += 1
    if borradas:
        logger.info(f"Borrado por antiguedad: {borradas} carpetas a la papelera de Drive")
    return borradas
