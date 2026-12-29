# agent/providers/meta.py — Adaptador para Meta WhatsApp Cloud API
# Generado por AgentKit

"""
Conexion directa contra la API oficial de Meta.
Documentacion: https://developers.facebook.com/docs/whatsapp/cloud-api
"""

import hashlib
import hmac
import logging
import os
from datetime import datetime, timezone

import httpx
from fastapi import Request

from agent.providers.base import MensajeEntrante, ProveedorWhatsApp

logger = logging.getLogger("agentkit")


ETIQUETAS = {
    "audio": "[Nota de voz o audio]",
    "image": "[Imagen]",
    "video": "[Video]",
    "document": "[Documento]",
    "sticker": "[Sticker]",
}


def _contenido(msg: dict, tipo: str) -> tuple[str, str]:
    """Texto legible y media_id de cualquier tipo de mensaje."""
    cuerpo = msg.get(tipo) if isinstance(msg.get(tipo), dict) else {}
    if tipo == "text":
        return cuerpo.get("body", ""), ""
    if tipo == "button":
        return cuerpo.get("text", "") or "[Boton]", ""
    if tipo == "interactive":
        opcion = cuerpo.get("button_reply") or cuerpo.get("list_reply") or {}
        return opcion.get("title", "") or "[Respuesta interactiva]", ""
    if tipo == "location":
        partes = [cuerpo.get("name"), cuerpo.get("address")]
        detalle = ", ".join(p for p in partes if p) or f"{cuerpo.get('latitude')}, {cuerpo.get('longitude')}"
        return f"[Ubicacion] {detalle}", ""
    if tipo == "contacts":
        return "[Contacto compartido]", ""
    etiqueta = ETIQUETAS.get(tipo, "[Mensaje no compatible]")
    pie = cuerpo.get("caption") or cuerpo.get("filename") or ""
    return f"{etiqueta} {pie}".strip(), str(cuerpo.get("id") or "")


class ProveedorMeta(ProveedorWhatsApp):
    """Proveedor de WhatsApp usando la API oficial de Meta (Cloud API)."""

    def __init__(self):
        self.access_token = os.getenv("META_ACCESS_TOKEN", "")
        self.phone_number_id = os.getenv("META_PHONE_NUMBER_ID", "")
        # Cuidado: una variable declarada pero vacia en el .env
        # devuelve "" y no el default, asi que se usa "or".
        self.verify_token = os.getenv("META_VERIFY_TOKEN") or "agentkit-verify"
        self.app_secret = os.getenv("META_APP_SECRET", "")
        self.api_version = os.getenv("META_API_VERSION") or "v25.0"

        if not self.access_token or not self.phone_number_id:
            logger.warning(
                "Faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID: el agente no va a poder responder"
            )
        if not self.app_secret:
            logger.warning(
                "META_APP_SECRET no esta configurado: los webhooks NO se verifican. "
                "Sirve para probar, pero no lo dejes asi en produccion."
            )

    # ── Recibir ──────────────────────────────────────────────────────────

    async def validar_webhook(self, request: Request) -> str | None:
        """
        Meta hace un GET con hub.challenge la primera vez, para comprobar que la URL es tuya.
        Hay que devolver el challenge tal cual, como texto plano.
        """
        params = request.query_params
        if (
            params.get("hub.mode") == "subscribe"
            and params.get("hub.verify_token") == self.verify_token
        ):
            return params.get("hub.challenge") or ""
        return None

    async def verificar_firma(self, request: Request) -> bool:
        """Compara el header X-Hub-Signature-256 contra el HMAC-SHA256 del cuerpo crudo."""
        if not self.app_secret:
            return True  # modo pruebas, ya se advirtio al arrancar

        cabecera = request.headers.get("X-Hub-Signature-256", "")
        if not cabecera.startswith("sha256="):
            logger.warning("Llego un webhook sin firma X-Hub-Signature-256: rechazado")
            return False

        cuerpo = await request.body()
        firma_esperada = hmac.new(
            self.app_secret.encode("utf-8"), cuerpo, hashlib.sha256
        ).hexdigest()

        # compare_digest sobre str exige ASCII puro y un header
        # con bytes raros tiraria TypeError, devolviendo 500 en vez de 401.
        try:
            iguales = hmac.compare_digest(firma_esperada, cabecera.removeprefix("sha256="))
        except TypeError:
            logger.warning("La firma del webhook trae caracteres invalidos: rechazado")
            return False

        if not iguales:
            logger.warning("Firma de webhook invalida: rechazado")
            return False
        return True

    async def parsear_webhook(self, request: Request) -> list[MensajeEntrante]:
        """Recorre el payload anidado de Meta Cloud API."""
        body = await request.json()
        mensajes: list[MensajeEntrante] = []

        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value") or {}
                nombres = {
                    c.get("wa_id"): (c.get("profile") or {}).get("name", "")
                    for c in value.get("contacts", [])
                }
                for msg in value.get("messages", []):
                    tipo = msg.get("type", "")
                    # Reacciones y avisos del sistema no son mensajes que haya que contestar
                    if tipo in ("reaction", "system"):
                        continue
                    texto, media_id = _contenido(msg, tipo)
                    pulsado = (msg.get("interactive") or {}).get("button_reply") or {}
                    try:
                        enviado_en = datetime.fromtimestamp(int(msg["timestamp"]), timezone.utc)
                    except (KeyError, ValueError, TypeError, OverflowError, OSError):
                        enviado_en = None
                    mensajes.append(
                        MensajeEntrante(
                            telefono=msg.get("from", ""),
                            texto=texto,
                            mensaje_id=msg.get("id", ""),
                            # Meta solo entrega mensajes entrantes por este canal
                            es_propio=False,
                            contexto={"evento_id": msg.get("id", ""), "boton": pulsado.get("id", "")},
                            tipo=tipo,
                            media_id=media_id,
                            nombre=nombres.get(msg.get("from"), ""),
                            enviado_en=enviado_en,
                        )
                    )
        return mensajes

    async def descargar_media(self, media_id: str) -> tuple[bytes, str] | None:
        """Baja un archivo que mando el cliente. Retorna (contenido, mime) o None."""
        if not self.access_token or not media_id.isalnum():
            return None
        cabeceras = {"Authorization": f"Bearer {self.access_token}"}
        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                info = await cliente.get(
                    f"https://graph.facebook.com/{self.api_version}/{media_id}", headers=cabeceras
                )
                if info.status_code != 200:
                    return None
                datos = info.json()
                archivo = await cliente.get(datos["url"], headers=cabeceras)
                if archivo.status_code != 200:
                    return None
                return archivo.content, datos.get("mime_type", "application/octet-stream")
        except (httpx.HTTPError, KeyError, ValueError) as e:
            logger.error(f"No se pudo descargar el archivo de Meta: {e}")
            return None

    # ── Enviar ───────────────────────────────────────────────────────────

    def _cuerpo(self, datos: dict) -> dict:
        """Cuerpo de un envio. Indica la cuenta de mensajeria solo si esta configurada."""
        base = {"messaging_product": "whatsapp", **datos}
        cuenta = os.getenv("META_MESSAGING_ACCOUNT_ID", "").strip()
        if cuenta:
            base["messaging_account_id"] = cuenta
        return base

    async def enviar_mensaje(
        self, telefono: str, mensaje: str, contexto: dict | None = None
    ) -> bool:
        """Envia un mensaje de texto por la Cloud API. Meta no necesita el contexto."""
        if not self.access_token or not self.phone_number_id:
            logger.error("No se puede enviar: faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID")
            return False

        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages"

        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                r = await cliente.post(
                    url,
                    json=self._cuerpo({"to": telefono, "type": "text", "text": {"body": mensaje}}),
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.HTTPError as e:
            logger.error(f"Error de red hablando con Meta: {e}")
            return False

        if r.status_code == 200:
            return True

        logger.error(f"Meta rechazo el envio [{r.status_code}]: {r.text[:500]}")
        return False

    async def enviar_botones(
        self, telefono: str, mensaje: str, botones: list[tuple[str, str]], contexto: dict | None = None
    ) -> bool:
        """Mensaje interactivo (max. 3 botones, titulos de 20). Si Meta lo rechaza, sale como texto."""
        if not self.access_token or not self.phone_number_id:
            logger.error("No se puede enviar: faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID")
            return False
        interactivo = {
            "type": "button",
            "body": {"text": mensaje},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t}} for i, t in botones]},
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                r = await cliente.post(
                    f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages",
                    json=self._cuerpo({"to": telefono, "type": "interactive", "interactive": interactivo}),
                    headers={"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"},
                )
        except httpx.HTTPError as e:
            # Sin reintento: no se sabe si Meta llego a recibirlo
            logger.error(f"Error de red hablando con Meta: {e}")
            return False
        if r.status_code == 200:
            return True
        logger.error(f"Meta rechazo los botones [{r.status_code}], se manda como texto: {r.text[:500]}")
        return await self.enviar_mensaje(telefono, mensaje, contexto)

    async def enviar_plantilla(
        self, telefono: str, nombre: str, idioma: str, parametros: list[str]
    ) -> bool:
        """Envia una plantilla aprobada por Meta; los parametros llenan {{1}}, {{2}}... del cuerpo."""
        if not self.access_token or not self.phone_number_id:
            logger.error("No se puede enviar la plantilla: faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID")
            return False

        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages"
        plantilla: dict = {"name": nombre, "language": {"code": idioma}}
        if parametros:
            plantilla["components"] = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(p)} for p in parametros],
                }
            ]

        try:
            async with httpx.AsyncClient(timeout=30.0) as cliente:
                r = await cliente.post(
                    url,
                    json=self._cuerpo({"to": telefono, "type": "template", "template": plantilla}),
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.HTTPError as e:
            logger.error(f"Error de red enviando la plantilla a Meta: {e}")
            return False

        if r.status_code == 200:
            return True

        logger.error(f"Meta rechazo la plantilla [{r.status_code}]: {r.text[:500]}")
        return False

    # ── Diagnostico ──────────────────────────────────────────────────────

    async def verificar_conexion(self) -> tuple[bool, str]:
        """Lee el numero desde la Graph API para confirmar que el token sirve."""
        if not self.access_token or not self.phone_number_id:
            return False, "Faltan META_ACCESS_TOKEN o META_PHONE_NUMBER_ID"

        try:
            async with httpx.AsyncClient(timeout=15.0) as cliente:
                r = await cliente.get(
                    f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}",
                    params={"fields": "display_phone_number,verified_name,quality_rating"},
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
        except httpx.HTTPError as e:
            return False, f"No se pudo contactar a Meta: {e}"

        if r.status_code != 200:
            return False, f"Meta respondio {r.status_code}: {r.text[:200]}"

        datos = r.json()
        return True, (
            f"Numero {datos.get('display_phone_number', '?')} conectado "
            f"(calidad: {datos.get('quality_rating', '?')})"
        )
