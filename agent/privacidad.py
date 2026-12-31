# agent/privacidad.py — Consentimiento, "NO PUBLICIDAD" y borrado por antiguedad
"""
Lo que promete el aviso de privacidad, hecho en codigo (no depende de la IA):
  - antes de que la IA pregunte nada, se envia el aviso y se espera "ACEPTO";
  - "ASESOR" pasa el chat a una persona sin pedir datos financieros;
  - "NO PUBLICIDAD" queda registrado (lista de exclusion);
  - conversaciones y solicitudes se borran a los 12 meses del ultimo contacto.
"""

import asyncio
import logging
import os
import re
import unicodedata
from datetime import timedelta

from sqlalchemy import delete, select

from agent import routing
from agent.documentos import enlaces
from agent.memory import (
    Consentimiento, Conversacion, Lead, Mensaje, UsoIA, ahora, async_session,
)

logger = logging.getLogger("agentkit")

MESES_POR_DEFECTO = 12
CONFIRMA_NO_PUBLICIDAD = "Listo, registré que no quieres recibir publicidad ni encuestas."
CONFIRMA_ASESOR = (
    "Listo, un asesor te responderá en este mismo chat en horario hábil "
    "(lunes a viernes de 9:00 a 19:00 y sábados de 10:00 a 14:00, hora de CDMX)."
)
BOTONES = [("acepto", "Acepto"), ("asesor", "Hablar con asesor")]  # titulos: max. 20 caracteres
MARCA = "[PEDIR_AUTORIZACION]"  # la IA la responde cuando le toca preguntar datos financieros
SIN_AUTORIZACION = (
    "La persona AUN NO autorizo sus datos financieros ni patrimoniales. Puedes preguntar que necesita, su "
    "nombre, ciudad, uso y urgencia. NO preguntes ingresos, montos, enganche, deudas, buro, saldos, "
    "mensualidades, valor del inmueble ni datos del negocio. Cuando lo siguiente que necesites sea uno de "
    f"esos datos, o vayas a registrar la solicitud, responde unicamente {MARCA}. Si ya dijo que no quiere "
    "autorizar, no insistas: dile que puede escribir ASESOR."
)
OMITIDO = "[mensaje con datos financieros, omitido: falta autorización]"
_DATO_FINANCIERO = re.compile(
    r"\$\s*\d|\d[\d., ]*\s*(mil\b|millon|mdp\b|pesos\b|k\b)|\b\d{4,}\b|\b(gano|sueldo|salario|ingresos?|nomina|"
    r"enganche|deudas?|debo|buro|saldo|mensualidad|millon(es)?)\b"
)
_PREGUNTA_FINANCIERA = re.compile(
    r"\b(ingresos?|ganas|sueldo|nomina|enganche|monto|cuanto|valor|precio|deudas?|buro|saldo|mensualidad|"
    r"gravamen|hipoteca actual|factura[a-z]*|cuesta)\b"
)


def _sin_acentos(texto: str) -> str:
    t = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def trae_dato_financiero(texto: str) -> bool:
    return bool(_DATO_FINANCIERO.search(_sin_acentos(texto)))


def pregunta_financiera(respuesta: str) -> bool:
    """Red de seguridad: la IA pregunto un dato financiero sin usar la marca."""
    preguntas = re.findall(r"[^.!?¿]*\?", _sin_acentos(respuesta).replace("¿", ". "))
    return any(_PREGUNTA_FINANCIERA.search(p) for p in preguntas)


def solo_saluda(texto: str) -> bool:
    palabras = set(normalizar(texto).split())
    return palabras <= {"hola", "buenas", "buenos", "buen", "dia", "dias", "tardes", "noches", "que", "tal",
                        "info", "informacion", "informes"}


RECORDATORIO = "Para orientarte necesito tu autorización: toca *Acepto*, o *Hablar con asesor* si prefieres una persona. También puedes escribir ACEPTO o ASESOR."
FALTA_LA_PALABRA = "Para continuar, toca el botón *Acepto* o escribe la palabra ACEPTO. Si prefieres que te atienda una persona, toca *Hablar con asesor*."
_SI = {"si", "ok", "okay", "oki", "va", "vale", "sale", "claro", "dale", "adelante", "acuerdo", "correcto", "bueno", "autorizo", "simon", "perfecto"}
_ACEPTACIONES = {"acepto", "si acepto"}
_PIDE_ASESOR = re.compile(r"^asesor$|\b(hablar|atienda|comunicar(me)?)\b.*\b(asesor|persona|ejecutivo)\b")


def pide_consentimiento() -> bool:
    return os.getenv("PEDIR_CONSENTIMIENTO", "1").strip().lower() not in ("0", "false", "no")


def normalizar(texto: str) -> str:
    """Minusculas, sin acentos, signos ni emojis."""
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", t).split())


def es_aceptacion(texto: str) -> bool:
    return normalizar(texto) in _ACEPTACIONES


def parece_un_si(texto: str, tipo: str = "text") -> bool:
    """Un intento de aceptar sin escribir ACEPTO ("si", "ok", un pulgar, "acepto gracias")."""
    palabras = normalizar(texto).split()
    if not palabras:
        return tipo == "text" and any(e in (texto or "") for e in ("👍", "✅", "👌"))
    if palabras[0] == "no" or len(palabras) > 4:
        return False
    return bool(_SI.intersection(palabras)) or any(p.startswith(("acept", "acet")) for p in palabras)


def pide_asesor(texto: str) -> bool:
    t = normalizar(texto)
    palabras = t.split()
    corto = "asesor" in palabras and len(palabras) <= 6 and palabras[0] != "no"
    return corto or bool(_PIDE_ASESOR.search(t))


def rechaza_publicidad(texto: str) -> bool:
    return "no publicidad" in normalizar(texto)


def solo_rechaza_publicidad(texto: str) -> bool:
    return normalizar(texto) == "no publicidad"


async def ha_aceptado(telefono: str) -> bool:
    async with async_session() as session:
        c = await session.get(Consentimiento, telefono)
        return bool(c and c.aceptado_en)


async def aviso_enviado(telefono: str, aviso: str) -> bool:
    async with async_session() as session:
        return bool(await session.scalar(select(Mensaje.id).where(
            Mensaje.telefono == telefono, Mensaje.role == "assistant", Mensaje.content == aviso).limit(1)))


async def saludado(telefono: str, aviso_corto: str) -> bool:
    async with async_session() as session:
        return bool(await session.scalar(select(Mensaje.id).where(
            Mensaje.telefono == telefono, Mensaje.role == "assistant",
            Mensaje.content.endswith(aviso_corto, autoescape=True)).limit(1)))


async def ultimo_de_la_ia(telefono: str) -> str:
    async with async_session() as session:
        return await session.scalar(select(Mensaje.content).where(
            Mensaje.telefono == telefono, Mensaje.role == "assistant").order_by(Mensaje.id.desc()).limit(1)) or ""


async def _anotar(telefono: str, **campos):
    async with async_session() as session:
        c = await session.get(Consentimiento, telefono)
        if c is None:
            c = Consentimiento(telefono=telefono)
            session.add(c)
        for clave, valor in campos.items():
            if getattr(c, clave) is None:  # vale la primera fecha
                setattr(c, clave, valor)
        await session.commit()


async def registrar_aceptacion(telefono: str, version: str):
    await _anotar(telefono, aceptado_en=ahora(), version_aviso=version)


async def registrar_no_publicidad(telefono: str):
    await _anotar(telefono, sin_publicidad_en=ahora())


async def pasar_a_asesor(telefono: str, nombre: str = "") -> tuple[dict | None, dict | None]:
    """Crea una solicitud sin datos financieros. Retorna (lead, ejecutivo), o (None, None) si ya habia."""
    from agent.leads import lead_a_dict, leads_recientes

    if await leads_recientes(telefono):
        return None, None
    ejecutivos = routing.cargar_ejecutivos()
    ejecutivo = await routing.asignar_ejecutivo("asesor", ejecutivos=ejecutivos)
    async with async_session() as session:
        lead = Lead(
            telefono_cliente=telefono, producto="asesor", nombre=(nombre or "")[:200], datos={},
            temperatura="tibio", resumen="Pidió que lo atienda una persona. No ha autorizado datos financieros.",
            ejecutivo_id=ejecutivo["id"] if ejecutivo else None,
            estado="asignado" if ejecutivo else "pendiente",
        )
        session.add(lead)
        await session.commit()
        return lead_a_dict(lead), ejecutivo


# ── Borrado por antiguedad ──────────────────────────────────────────────

def meses_de_retencion() -> int:
    try:
        return int(os.getenv("RETENCION_MESES") or MESES_POR_DEFECTO)
    except ValueError:
        return MESES_POR_DEFECTO


async def borrar_vencidos() -> int:
    """Borra todo lo de quien no tiene contacto desde hace mas de N meses. Retorna cuantos chats."""
    meses = meses_de_retencion()
    if meses <= 0:
        return 0
    limite = ahora() - timedelta(days=round(meses * 365 / 12))
    async with async_session() as session:
        telefonos = list((await session.scalars(
            select(Conversacion.telefono).where(Conversacion.actualizado_en < limite)
        )).all())
        if not telefonos:
            await enlaces.vaciar_carpetas_vencidas()  # reintenta lo que haya quedado pendiente
            return 0
        await enlaces.marcar_vencidos(session, telefonos)
        for modelo, columna in (
            (Mensaje, Mensaje.telefono), (Lead, Lead.telefono_cliente),
            (UsoIA, UsoIA.telefono), (Conversacion, Conversacion.telefono),
        ):
            await session.execute(delete(modelo).where(columna.in_(telefonos)))
        # La lista de exclusion de publicidad se conserva; el resto se borra
        await session.execute(delete(Consentimiento).where(
            Consentimiento.telefono.in_(telefonos), Consentimiento.sin_publicidad_en.is_(None)
        ))
        await session.commit()
    logger.info(f"Borrado por antiguedad: {len(telefonos)} chats")
    await enlaces.vaciar_carpetas_vencidas()
    return len(telefonos)


async def bucle_borrado(cada_segundos: int = 24 * 3600):
    while True:
        try:
            await borrar_vencidos()
        except Exception:  # noqa: BLE001 — un fallo no debe matar la tarea
            logger.exception("Fallo el borrado por antiguedad")
        await asyncio.sleep(cada_segundos)
