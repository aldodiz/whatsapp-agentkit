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
from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, delete, select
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
    engine = create_async_engine(DATABASE_URL, echo=False, poolclass=NullPool)
else:
    engine = create_async_engine(DATABASE_URL, echo=False, pool_pre_ping=True)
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
    # hipotecario sin asesor: nutricion | no_calificado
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


class Formulario(Base):
    """Un envio del formulario instantaneo de Meta (Lead Ads)."""

    __tablename__ = "formularios"

    leadgen_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    telefono: Mapped[str] = mapped_column(String(10), default="", index=True)  # ultimos 10 digitos
    nombre: Mapped[str] = mapped_column(String(200), default="")
    respuestas: Mapped[dict] = mapped_column(JSON, default=dict)  # lo reconocido
    crudo: Mapped[dict] = mapped_column(JSON, default=dict)  # lo que no se reconocio, tal cual
    # pendiente (falta descargarlo) | listo | error
    estado: Mapped[str] = mapped_column(String(20), default="pendiente", index=True)
    intentos: Mapped[int] = mapped_column(Integer, default=0)
    fecha: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)
    ultimo_intento: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MensajeEnCola(Base):
    """Mensaje recibido, guardado antes de contestar 200 para retomarlo si el proceso se reinicia."""

    __tablename__ = "cola_entrante"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    evento_id: Mapped[str] = mapped_column(String(200), unique=True)
    telefono: Mapped[str] = mapped_column(String(50), index=True)
    texto: Mapped[str] = mapped_column(Text, default="")
    mensaje_id: Mapped[str] = mapped_column(String(200), default="")
    contexto: Mapped[dict] = mapped_column(JSON, default=dict)
    # pendiente | enviando | respondido | fallido | omitido
    estado: Mapped[str] = mapped_column(String(20), default="pendiente", index=True)
    intentos: Mapped[int] = mapped_column(Integer, default=0)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class BajaNutricion(Base):
    """Telefonos que escribieron BAJA: no reciben mensajes de seguimiento."""

    __tablename__ = "bajas_nutricion"

    telefono: Mapped[str] = mapped_column(String(10), primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class EnvioNutricion(Base):
    """Seguimientos ya enviados, para no repetirlos."""

    __tablename__ = "envios_nutricion"

    lead_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    dia: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


async def inicializar_db():
    """Crea las tablas si no existen."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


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


async def guardar_mensaje(telefono: str, role: str, content: str):
    """Guarda un mensaje en el historial de esa conversacion."""
    async with async_session() as session:
        session.add(Mensaje(telefono=telefono, role=role, content=content, timestamp=ahora()))
        await session.commit()


async def obtener_historial(telefono: str, limite: int = 20) -> list[dict]:
    """
    Devuelve los ultimos N mensajes de una conversacion, en orden cronologico.

    Se ordena por id y no por timestamp: dos mensajes guardados en el mismo instante
    tienen el mismo timestamp, y el orden entre ellos quedaria librado al azar.
    """
    async with async_session() as session:
        resultado = await session.execute(
            select(Mensaje)
            .where(Mensaje.telefono == telefono)
            .order_by(Mensaje.id.desc())
            .limit(limite)
        )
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
