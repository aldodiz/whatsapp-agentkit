# agent/leads.py — Registro, consulta y cambio de estado de leads
# Generado por AgentKit

"""
Capa de datos de los leads. La decision de temperatura y ejecutivo vive en routing.py;
aqui solo se orquesta y se guarda.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from agent import embudo, formularios, routing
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

    En hipotecario se suman las respuestas del formulario, la temperatura la decide el codigo y
    los frios / no viables quedan sin ejecutivo (salvo que pidan un asesor). Un lead que quedo
    sin asesor no cuenta como duplicado: se vuelve a evaluar sobre el mismo registro.

    Retorna un dict con:
      lead (dict), ejecutivo (dict | None), duplicado (bool)
    """
    producto = entrada.get("producto")
    if producto not in routing.PRODUCTOS:
        raise ValueError(f"Producto invalido: {producto!r}. Validos: {', '.join(routing.PRODUCTOS)}")

    ejecutivos = ejecutivos if ejecutivos is not None else routing.cargar_ejecutivos()

    # Sin duplicados: mismo telefono + mismo producto en los ultimos 30 dias
    previo = None
    for existente in await leads_recientes(telefono):
        if existente["producto"] == producto:
            if existente["estado"] in embudo.ESTADOS_SIN_ASESOR:
                previo = existente
                break
            ejecutivo = routing.buscar_ejecutivo_por_id(existente["ejecutivo_id"], ejecutivos)
            return {"lead": existente, "ejecutivo": ejecutivo, "duplicado": True}

    datos = entrada.get("datos") if isinstance(entrada.get("datos"), dict) else {}
    ciudad = str(entrada.get("ciudad") or "").strip()
    nombre = str(entrada.get("nombre") or "").strip()
    if previo:
        ciudad = ciudad or previo["ciudad"]
        nombre = nombre or previo["nombre"]
    formulario = None
    if producto == "hipotecario":
        formulario = await formularios.formulario_reciente(telefono)
        datos = _combinar_datos(datos, formulario, previo)
        # el modelo a veces pone el plazo solo en "urgencia"
        if not datos.get("plazo") and embudo.reconocer_opcion("plazo", entrada.get("urgencia")):
            datos["plazo"] = entrada["urgencia"]
        nombre = nombre or (formulario["nombre"] if formulario else "")
    fuera_de_zona = routing.esta_fuera_de_zona(ciudad)
    temperatura = routing.calcular_temperatura(
        producto, datos, str(entrada.get("temperatura") or ""), fuera_de_zona
    )

    sin_asesor = None  # estado si no se asigna
    if producto == "hipotecario":
        if embudo.clasificar(datos)[1]:
            datos["inconsistencia"] = embudo.INCONSISTENCIA
        if temperatura in ("frio", "no_viable"):
            if entrada.get("pide_asesor") is True:
                datos["motivo_asignacion"] = "pidio hablar con un asesor"
            else:
                sin_asesor = "nutricion" if temperatura == "frio" else "no_calificado"

    ejecutivo = None
    if not sin_asesor:
        ejecutivo = await routing.asignar_ejecutivo(producto, ejecutivos=ejecutivos)

    ts = ahora()
    async with async_session() as session:
        if previo:
            lead = await session.get(Lead, previo["id"])
        else:
            lead = Lead(telefono_cliente=telefono, producto=producto, intentos=0, creado_en=ts)
            session.add(lead)
        lead.nombre = nombre[:200]
        lead.ciudad = ciudad[:200]
        lead.datos = datos
        lead.temperatura = temperatura
        lead.fuera_de_zona = fuera_de_zona
        lead.urgencia = str(entrada.get("urgencia") or "").strip()[:100]
        lead.resumen = str(entrada.get("resumen") or "").strip()
        lead.ejecutivo_id = ejecutivo["id"] if ejecutivo else None
        lead.estado = sin_asesor or ("asignado" if ejecutivo else "pendiente")
        lead.asignado_en = ts
        if previo and not sin_asesor:
            lead.creado_en = ts  # la ventana de duplicados empieza cuando pasa a un asesor
        await session.commit()
        return {"lead": lead_a_dict(lead), "ejecutivo": ejecutivo, "duplicado": False}


def _combinar_datos(chat: dict, formulario: dict | None, previo: dict | None) -> dict:
    """
    Junta lo ya guardado, el formulario y lo dicho en el chat (gana lo mas reciente).
    "propiedad_vista" solo viene del formulario; en el chat se usa "situacion".
    """
    del_codigo = ("propiedad_vista", "inconsistencia", "motivo_asignacion")
    chat = {k: v for k, v in chat.items() if k not in del_codigo and v not in (None, "")}
    del_form = dict(formulario["respuestas"]) if formulario else {}
    anterior = dict(previo["datos"]) if previo else {}
    for clave in ("inconsistencia", "motivo_asignacion"):
        anterior.pop(clave, None)
    if formulario and previo and formulario["fecha"] <= previo["creado_en"]:
        base = {**del_form, **anterior}
    else:
        base = {**anterior, **del_form}
    # Del chat solo reemplaza al formulario lo que de verdad se entiende
    for clave, valor in chat.items():
        if clave in base:
            if clave in ("valor_inmueble", "ingreso", "enganche") and embudo.parsear_dinero(valor) is None:
                continue
            if clave in ("plazo", "situacion") and embudo.reconocer_opcion(clave, valor) is None:
                continue
        base[clave] = valor
    return base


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
