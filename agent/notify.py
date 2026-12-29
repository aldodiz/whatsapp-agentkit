# agent/notify.py — Aviso al ejecutivo cuando le asignan un lead
# Generado por AgentKit

"""
Manda al ejecutivo un WhatsApp con el resumen del lead.

La regla de las 24 horas: a un ejecutivo que no escribio al numero del agente en las ultimas
24 horas solo se le puede escribir con una PLANTILLA aprobada por Meta. Por eso:
  1. si META_TEMPLATE_NUEVO_LEAD esta configurada, se manda la plantilla;
  2. si no (o si falla), se intenta texto libre, que solo llega si el ejecutivo escribio
     al numero en las ultimas 24 horas (por ejemplo, con el comando "leads"), y se avisa en el log.

Con NOTIFY_DRY_RUN=1 no se envia nada: solo se imprime (para pruebas locales).
"""

import logging
import os
import re

from agent import modo_prueba
from agent.providers.base import ProveedorWhatsApp

logger = logging.getLogger("agentkit")

NOMBRES_PRODUCTO = {
    "hipotecario": "Crédito Hipotecario",
    "sustitucion": "Sustitución de Hipoteca",
    "pyme": "Crédito Empresarial (PyME)",
    "liquidez": "Crédito de Liquidez",
    "portafolio360": "Portafolio 360",
    "asesor": "Atención directa",
}


def dry_run() -> bool:
    if modo_prueba.activo():
        return True  # en pruebas nunca se avisa de verdad a los ejecutivos
    return os.getenv("NOTIFY_DRY_RUN", "").strip().lower() in ("1", "true", "si", "yes")


def _una_linea(texto: str, maximo: int = 600) -> str:
    """Los parametros de plantilla no admiten saltos de linea, tabuladores ni 4+ espacios seguidos."""
    limpio = re.sub(r"\s+", " ", str(texto or "")).strip()
    return limpio[:maximo]


def resumen_datos(datos: dict) -> str:
    partes = [f"{k.replace('_', ' ')}: {v}" for k, v in (datos or {}).items() if v not in (None, "")]
    return "; ".join(partes) or "sin datos adicionales"


def enlace_panel(telefono: str) -> str:
    """
    Enlace al chat del cliente DENTRO del panel. A proposito no se usa wa.me: los ejecutivos
    contestan desde el panel, como Crecimiento Plus, y no desde su WhatsApp personal.
    """
    base = (os.getenv("PANEL_URL") or "").strip().rstrip("/")
    dominio = (os.getenv("RAILWAY_PUBLIC_DOMAIN") or "").strip()  # Railway lo define solo
    if not base and dominio:
        base = f"https://{dominio}"
    if not base:
        return "abre el panel de Crecimiento Plus"
    return f"{base}/panel#chat={re.sub(r'[^0-9]', '', telefono)}"


def parametros_plantilla(lead: dict) -> list[str]:
    """Orden fijo de {{1}}..{{6}}; debe coincidir con la plantilla enviada a Meta (ver README)."""
    producto = NOMBRES_PRODUCTO.get(lead["producto"], lead["producto"])
    detalle = resumen_datos(lead.get("datos"))
    if lead.get("resumen"):
        detalle = f"{lead['resumen']} | {detalle}"
    if lead.get("fuera_de_zona"):
        detalle += " | FUERA DE ZONA"
    return [
        _una_linea(lead.get("nombre") or "Sin nombre", 100),
        _una_linea(producto, 100),
        _una_linea(lead.get("temperatura", ""), 20),
        _una_linea(detalle, 900),
        enlace_panel(lead["telefono_cliente"]),
        str(lead["id"]),
    ]


def texto_libre(lead: dict) -> str:
    n, prod, temp, detalle, link, lid = parametros_plantilla(lead)
    return (
        f"Nuevo lead #{lid} de Crecimiento Plus\n"
        f"Cliente: {n}\n"
        f"Producto: {prod}\n"
        f"Temperatura: {temp}\n"
        f"Resumen: {detalle}\n"
        f"Contesta en el panel: {link}\n"
        f"Responde 'ok {lid}' cuando lo hayas atendido."
    )


async def notificar_ejecutivo(lead: dict, ejecutivo: dict, proveedor: ProveedorWhatsApp | None) -> bool:
    """Avisa al ejecutivo. Retorna True si el mensaje salio (o si es dry-run)."""
    if dry_run():
        if os.getenv("ENVIRONMENT") == "production":  # sin datos del cliente en los registros
            logger.info(f"Aviso simulado del lead #{lead['id']} a {ejecutivo['id']}")
            return True
        print(f"\n[NOTIFY_DRY_RUN] -> {ejecutivo['nombre']} ({ejecutivo['telefono']}):\n{texto_libre(lead)}\n")
        return True
    if len(ejecutivo.get("telefono", "")) < 10:
        logger.warning(f"{ejecutivo['id']} no tiene telefono de avisos: vera el lead #{lead['id']} en el panel")
        return False
    if proveedor is None:
        logger.error("No se puede notificar al ejecutivo: el proveedor de WhatsApp no esta configurado")
        return False

    plantilla = (os.getenv("META_TEMPLATE_NUEVO_LEAD") or "").strip()
    idioma = (os.getenv("META_TEMPLATE_LANG") or "es_MX").strip()

    if plantilla:
        try:
            if await proveedor.enviar_plantilla(
                ejecutivo["telefono"], plantilla, idioma, parametros_plantilla(lead)
            ):
                logger.info(f"Lead #{lead['id']} notificado a {ejecutivo['id']} con plantilla")
                return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"Fallo la plantilla para {ejecutivo['id']}: {e}")
        logger.warning("La plantilla no salio; se intenta texto libre")
    else:
        logger.warning(
            "META_TEMPLATE_NUEVO_LEAD no esta configurada: se envia texto libre, que solo llega si el "
            f"ejecutivo {ejecutivo['id']} escribio a este numero en las ultimas 24 horas. "
            "Configura una plantilla aprobada para que los avisos siempre lleguen."
        )

    try:
        enviado = await proveedor.enviar_mensaje(ejecutivo["telefono"], texto_libre(lead), None)
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error enviando texto libre a {ejecutivo['id']}: {e}")
        return False
    if not enviado:
        logger.error(f"No se pudo avisar al ejecutivo {ejecutivo['id']} del lead #{lead['id']}")
    return enviado
