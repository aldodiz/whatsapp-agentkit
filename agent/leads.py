# agent/leads.py — Registro, consulta y cambio de estado de leads
# Generado por AgentKit

"""
Capa de datos de los leads. La decision de temperatura y ejecutivo vive en routing.py;
aqui solo se orquesta y se guarda.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from agent import routing
from agent.memory import Lead, ahora, async_session

logger = logging.getLogger("agentkit")

DIAS_DUPLICADO = 30


def en_utc(dt: datetime | None) -> datetime | None:
    """SQLite devuelve fechas sin zona horaria: se asumen UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def lead_a_dict(lead: Lead) -> dict:
    return {
        "id": lead.id,
        "telefono_cliente": lead.telefono_cliente,
        "producto": lead.producto,
        "nombre": lead.nombre,
        "ciudad": lead.ciudad,
        "datos": lead.datos or {},
        "temperatura": lead.temperatura,
        "fuera_de_zona": lead.fuera_de_zona,
        "urgencia": lead.urgencia,
        "resumen": lead.resumen,
        "ejecutivo_id": lead.ejecutivo_id,
        "estado": lead.estado,
        "intentos": lead.intentos,
        "creado_en": en_utc(lead.creado_en),
        "asignado_en": en_utc(lead.asignado_en),
    }


async def leads_recientes(telefono: str, dias: int = DIAS_DUPLICADO) -> list[dict]:
    """Leads de ese telefono creados en los ultimos N dias (mas nuevo primero)."""
    limite = ahora() - timedelta(days=dias)
    async with async_session() as session:
        resultado = await session.execute(
            select(Lead)
            .where(Lead.telefono_cliente == telefono, Lead.creado_en >= limite)
            .order_by(Lead.id.desc())
        )
        return [lead_a_dict(l) for l in resultado.scalars().all()]


async def obtener_lead(lead_id: int) -> dict | None:
    async with async_session() as session:
        lead = await session.get(Lead, lead_id)
        return lead_a_dict(lead) if lead else None


async def registrar_lead(telefono: str, entrada: dict, ejecutivos: list[dict] | None = None) -> dict:
    """
    Crea el lead (o detecta que ya existe uno del mismo producto en 30 dias) y lo asigna.

    Retorna un dict con:
      lead (dict), ejecutivo (dict | None), duplicado (bool)
    """
    producto = entrada.get("producto")
    if producto not in routing.PRODUCTOS:
        raise ValueError(f"Producto invalido: {producto!r}. Validos: {', '.join(routing.PRODUCTOS)}")

    ejecutivos = ejecutivos if ejecutivos is not None else routing.cargar_ejecutivos()

    # Sin duplicados: mismo telefono + mismo producto en los ultimos 30 dias
    for existente in await leads_recientes(telefono):
        if existente["producto"] == producto:
            ejecutivo = routing.buscar_ejecutivo_por_id(existente["ejecutivo_id"], ejecutivos)
            return {"lead": existente, "ejecutivo": ejecutivo, "duplicado": True}

    datos = entrada.get("datos") if isinstance(entrada.get("datos"), dict) else {}
    ciudad = str(entrada.get("ciudad") or "").strip()
    fuera_de_zona = routing.esta_fuera_de_zona(ciudad)
    temperatura = routing.calcular_temperatura(
        producto, datos, str(entrada.get("temperatura") or ""), fuera_de_zona
    )

    ejecutivo = await routing.asignar_ejecutivo(producto, ejecutivos=ejecutivos)

    ts = ahora()
    async with async_session() as session:
        lead = Lead(
            telefono_cliente=telefono,
            producto=producto,
            nombre=str(entrada.get("nombre") or "").strip()[:200],
            ciudad=ciudad[:200],
            datos=datos,
            temperatura=temperatura,
            fuera_de_zona=fuera_de_zona,
            urgencia=str(entrada.get("urgencia") or "").strip()[:100],
            resumen=str(entrada.get("resumen") or "").strip(),
            ejecutivo_id=ejecutivo["id"] if ejecutivo else None,
            estado="asignado" if ejecutivo else "pendiente",
            intentos=0,
            creado_en=ts,
            asignado_en=ts,
        )
        session.add(lead)
        await session.commit()
        return {"lead": lead_a_dict(lead), "ejecutivo": ejecutivo, "duplicado": False}


async def marcar_atendido(lead_id: int) -> bool:
    async with async_session() as session:
        lead = await session.get(Lead, lead_id)
        if lead is None:
            return False
        lead.estado = "atendido"
        lead.atendido_en = ahora()
        await session.commit()
        return True


async def leads_abiertos_de(ejecutivo_id: str) -> list[dict]:
    async with async_session() as session:
        resultado = await session.execute(
            select(Lead)
            .where(Lead.ejecutivo_id == ejecutivo_id, Lead.estado.in_(("asignado", "reasignado")))
            .order_by(Lead.id)
        )
        return [lead_a_dict(l) for l in resultado.scalars().all()]


async def leads_sin_atender() -> list[dict]:
    """Leads que esperan a un ejecutivo (asignados, reasignados o sin ejecutivo todavia)."""
    async with async_session() as session:
        resultado = await session.execute(
            select(Lead).where(Lead.estado.in_(("asignado", "reasignado", "pendiente"))).order_by(Lead.id)
        )
        return [lead_a_dict(l) for l in resultado.scalars().all()]


async def reasignar_lead(lead_id: int, ejecutivo_id: str, contar_intento: bool = True) -> dict | None:
    """Cambia el ejecutivo, reinicia el reloj y suma un intento."""
    async with async_session() as session:
        lead = await session.get(Lead, lead_id)
        if lead is None:
            return None
        lead.ejecutivo_id = ejecutivo_id
        lead.estado = "reasignado" if contar_intento else "asignado"
        lead.asignado_en = ahora()
        if contar_intento:
            lead.intentos += 1
        await session.commit()
        return lead_a_dict(lead)
