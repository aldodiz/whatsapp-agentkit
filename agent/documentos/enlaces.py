# agent/documentos/enlaces.py — Enlaces personales con vencimiento
"""El enlace lleva un secreto aleatorio; en la base solo se guarda su huella SHA-256."""

import hashlib
import secrets
from datetime import timedelta, timezone

from sqlalchemy import select, update

from agent.memory import EnlaceDocumentos, ahora, async_session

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
