# agent/memory.py — Memoria de conversaciones
# Generado por AgentKit

"""
Guarda el historial de cada conversacion por numero de telefono, y lleva registro de
que eventos de webhook ya se atendieron.

SQLite en local, PostgreSQL en produccion.
"""

import logging
import os
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, delete, inspect, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import NullPool

load_dotenv()
logger = logging.getLogger("agentkit")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./agentkit.db")

# Railway entrega la URL de PostgreSQL con el esquema "postgresql://" (o "postgres://").
# SQLAlchemy en modo asincrono necesita que el driver sea explicito.
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
elif DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)

# En produccion, SQLite vive dentro del contenedor y el disco del contenedor es efimero:
# cada redespliegue borra el historial de todas las conversaciones. Avisarlo fuerte, porque
# el agente arranca igual y el problema recien se nota cuando un cliente vuelve a escribir.
if DATABASE_URL.startswith("sqlite") and os.getenv("ENVIRONMENT") == "production":
    logger.warning(
        "Estas en produccion con SQLite. El historial se va a borrar en cada redespliegue. "
        "Agrega PostgreSQL y configura DATABASE_URL para que el agente recuerde a sus clientes."
    )

# SQLite no necesita pool (y en pruebas evita conexiones atadas a otro event loop).
if DATABASE_URL.startswith("sqlite"):
    engine = create_async_engine(DATABASE_URL, echo=False, poolclass=NullPool, hide_parameters=True)
else:
    engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True, hide_parameters=True)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def ahora() -> datetime:
    """Hora actual en UTC, con zona horaria."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Mensaje(Base):
    """Un mensaje del historial de conversacion."""

    __tablename__ = "mensajes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telefono: Mapped[str] = mapped_column(String(50), index=True)
    role: Mapped[str] = mapped_column(String(20))  # "user" o "assistant"
    content: Mapped[str] = mapped_column(Text)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    # Columnas del panel. Son nulas en filas guardadas antes de que existieran.
    wamid: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    tipo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    media_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    autor: Mapped[str | None] = mapped_column(String(200), nullable=True)  # correo, si contesto una persona
    para_ia: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # False: avisos tecnicos


class Conversacion(Base):
    """Estado de cada chat: nombre, pausa de la IA y ventana de 24 horas."""

    __tablename__ = "conversaciones"

    telefono: Mapped[str] = mapped_column(String(50), primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200), default="")
    ia_pausada: Mapped[bool] = mapped_column(Boolean, default=False)
    pausada_por: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ultimo_entrante_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actualizado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora, index=True)


class Usuario(Base):
    """Persona autorizada a entrar al panel."""

    __tablename__ = "panel_usuarios"

    email: Mapped[str] = mapped_column(String(200), primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200), default="")
    rol: Mapped[str] = mapped_column(String(20), default="ejecutivo")  # admin | ejecutivo
    ejecutivo_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    clave_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    invitacion_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    invitacion_expira: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    llave_admin_usada: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Sesion(Base):
    """Sesion abierta del panel. Solo se guarda el hash del token."""

    __tablename__ = "panel_sesiones"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(200), index=True)
    expira: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UsoIA(Base):
    """Tokens gastados en cada llamada a Claude. No guarda texto."""

    __tablename__ = "uso_ia"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telefono: Mapped[str] = mapped_column(String(50), index=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora, index=True)
    entrada: Mapped[int] = mapped_column(Integer, default=0)
    salida: Mapped[int] = mapped_column(Integer, default=0)
    cache_lectura: Mapped[int] = mapped_column(Integer, default=0)
    cache_escritura: Mapped[int] = mapped_column(Integer, default=0)


class Consentimiento(Base):
    """Aceptacion del aviso de privacidad y rechazo de publicidad, por telefono."""

    __tablename__ = "consentimientos"

    telefono: Mapped[str] = mapped_column(String(50), primary_key=True)
    aceptado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version_aviso: Mapped[str | None] = mapped_column(String(30), nullable=True)
    sin_publicidad_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EnlaceDocumentos(Base):
    """Enlace personal para subir documentos. Solo se guarda la huella del secreto."""

    __tablename__ = "enlaces_documentos"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    telefono: Mapped[str] = mapped_column(String(50), index=True)
    nombre: Mapped[str] = mapped_column(String(200), default="")
    creado_por: Mapped[str] = mapped_column(String(200))
    expira: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    anulado: Mapped[bool] = mapped_column(Boolean, default=False)
    archivos: Mapped[int] = mapped_column(Integer, default=0)
    carpeta_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    autorizado_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    por_borrar: Mapped[bool] = mapped_column(Boolean, default=False)  # vencio: falta mandar la carpeta a la papelera


class EventoProcesado(Base):
    """
    Eventos de webhook que ya se atendieron.

    Los proveedores entregan "al menos una vez": el mismo evento puede llegar dos veces.
    Sin esta tabla, el cliente recibiria la misma respuesta repetida.
    """

    __tablename__ = "eventos_procesados"

    evento_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora, index=True)


class Lead(Base):
    """Un lead calificado por el agente y asignado a un ejecutivo."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telefono_cliente: Mapped[str] = mapped_column(String(50), index=True)
    producto: Mapped[str] = mapped_column(String(30))
    nombre: Mapped[str] = mapped_column(String(200), default="")
    ciudad: Mapped[str] = mapped_column(String(200), default="")
    datos: Mapped[dict] = mapped_column(JSON, default=dict)
    temperatura: Mapped[str] = mapped_column(String(10), default="tibio")
    fuera_de_zona: Mapped[bool] = mapped_column(Boolean, default=False)
    urgencia: Mapped[str] = mapped_column(String(100), default="")
    resumen: Mapped[str] = mapped_column(Text, default="")
    ejecutivo_id: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    # pendiente (sin ejecutivo disponible) | asignado | reasignado | atendido
    estado: Mapped[str] = mapped_column(String(20), default="asignado", index=True)
    intentos: Mapped[int] = mapped_column(Integer, default=0)  # reasignaciones hechas
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    asignado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    atendido_en: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EstadoReparto(Base):
    """Estado del round-robin, persistido para que sobreviva a reinicios."""

    __tablename__ = "estado_reparto"

    clave: Mapped[str] = mapped_column(String(300), primary_key=True)
    ultimo_ejecutivo_id: Mapped[str] = mapped_column(String(50))


async def inicializar_db():
    """Crea las tablas si no existen."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_agregar_columnas_faltantes)


def _agregar_columnas_faltantes(conexion):
    """create_all no altera tablas existentes: aqui se agregan las columnas nuevas de `mensajes`."""
    existentes = {c["name"] for c in inspect(conexion).get_columns("mensajes")}
    for columna in Mensaje.__table__.columns:
        if columna.name not in existentes:
            tipo = columna.type.compile(conexion.dialect)
            conexion.execute(text(f"ALTER TABLE mensajes ADD COLUMN {columna.name} {tipo}"))


async def marcar_evento_procesado(evento_id: str) -> bool:
    """
    Registra un evento. Retorna True si es nuevo, False si ya se habia procesado.

    La unicidad la garantiza la base de datos (clave primaria), no una consulta previa:
    asi dos webhooks que llegan al mismo tiempo no pasan los dos.
    """
    if not evento_id:
        return True  # sin id no podemos deduplicar: se procesa

    async with async_session() as session:
        session.add(EventoProcesado(evento_id=evento_id, creado_en=ahora()))
        try:
            await session.commit()
            return True
        except IntegrityError:
            await session.rollback()
            return False


async def liberar_evento(evento_id: str):
    """
    Borra la marca de un evento para que el reintento del proveedor SI se procese.

    Se usa cuando el mensaje se marco como procesado pero despues fallo el envio de la
    respuesta. Sin esto, el reintento se descartaria por duplicado y el cliente se
    quedaria sin respuesta para siempre.
    """
    if not evento_id:
        return
    async with async_session() as session:
        await session.execute(delete(EventoProcesado).where(EventoProcesado.evento_id == evento_id))
        await session.commit()


async def limpiar_eventos_viejos(dias: int = 7):
    """Borra los eventos de hace mas de N dias para que la tabla no crezca sin fin."""
    limite = ahora() - timedelta(days=dias)
    async with async_session() as session:
        resultado = await session.execute(
            delete(EventoProcesado).where(EventoProcesado.creado_en < limite)
        )
        await session.commit()
    if resultado.rowcount:
        logger.info(f"Se limpiaron {resultado.rowcount} eventos de mas de {dias} dias")


async def guardar_mensaje(
    telefono: str, role: str, content: str, *, wamid: str | None = None, tipo: str = "text",
    media_id: str | None = None, autor: str | None = None, para_ia: bool = True,
):
    """Guarda un mensaje. Un wamid ya guardado no se duplica (reintentos)."""
    async with async_session() as session:
        if wamid and await session.scalar(select(Mensaje.id).where(Mensaje.wamid == wamid).limit(1)):
            return
        session.add(Mensaje(
            telefono=telefono, role=role, content=content, timestamp=ahora(), wamid=wamid,
            tipo=tipo, media_id=media_id, autor=autor, para_ia=para_ia,
        ))
        conv = await session.get(Conversacion, telefono)
        if conv is None:
            conv = Conversacion(telefono=telefono)
            session.add(conv)
        conv.actualizado_en = ahora()
        await session.commit()


async def registrar_entrante(telefono: str, nombre: str = "", enviado_en: datetime | None = None):
    """Actualiza el nombre del cliente y el inicio de la ventana de 24 horas."""
    momento = min(enviado_en or ahora(), ahora())
    async with async_session() as session:
        conv = await session.get(Conversacion, telefono)
        if conv is None:
            conv = Conversacion(telefono=telefono)
            session.add(conv)
        if nombre:
            conv.nombre = nombre[:200]
        previo = conv.ultimo_entrante_en
        if previo is not None and previo.tzinfo is None:
            previo = previo.replace(tzinfo=timezone.utc)
        if previo is None or momento > previo:
            conv.ultimo_entrante_en = momento
        await session.commit()


async def hubo_persona(telefono: str) -> bool:
    async with async_session() as session:
        return bool(await session.scalar(
            select(Mensaje.id).where(Mensaje.telefono == telefono, Mensaje.autor.is_not(None)).limit(1)
        ))


async def ia_pausada(telefono: str) -> bool:
    async with async_session() as session:
        conv = await session.get(Conversacion, telefono)
        return bool(conv and conv.ia_pausada)


async def pausar_ia(telefono: str, pausada: bool, quien: str | None = None):
    async with async_session() as session:
        conv = await session.get(Conversacion, telefono)
        if conv is None:
            conv = Conversacion(telefono=telefono)
            session.add(conv)
        conv.ia_pausada = pausada
        conv.pausada_por = quien if pausada else None
        await session.commit()


async def obtener_historial(telefono: str, limite: int = 20, excluir_wamid: str | None = None) -> list[dict]:
    """
    Devuelve los ultimos N mensajes de una conversacion, en orden cronologico.

    Se ordena por id y no por timestamp: dos mensajes guardados en el mismo instante
    tienen el mismo timestamp, y el orden entre ellos quedaria librado al azar.
    """
    consulta = select(Mensaje).where(
        Mensaje.telefono == telefono, or_(Mensaje.para_ia.is_(None), Mensaje.para_ia.is_(True))
    )
    if excluir_wamid:
        consulta = consulta.where(or_(Mensaje.wamid.is_(None), Mensaje.wamid != excluir_wamid))
    async with async_session() as session:
        resultado = await session.execute(consulta.order_by(Mensaje.id.desc()).limit(limite))
        mensajes = list(resultado.scalars().all())

    mensajes.reverse()  # vienen del mas nuevo al mas viejo: los damos vuelta

    # La API de Claude exige que el historial empiece con un mensaje del usuario.
    # Si por un error anterior quedo un "assistant" suelto al principio, lo sacamos.
    while mensajes and mensajes[0].role != "user":
        mensajes.pop(0)

    return [{"role": m.role, "content": m.content} for m in mensajes]


async def limpiar_historial(telefono: str):
    """Borra todo el historial de una conversacion."""
    async with async_session() as session:
        await session.execute(delete(Mensaje).where(Mensaje.telefono == telefono))
        await session.commit()
