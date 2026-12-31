# agent/panel/rutas.py — API y paginas del panel
"""
Permisos:
  - admin: ve todo y administra accesos.
  - ejecutivo: ve los chats de sus leads asignados y los chats que todavia no tienen lead.
"""

import json
import logging
import os
from datetime import timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from agent import leads, privacidad, respaldo, routing
from agent.brain import aviso_privacidad, textos_de_saludo
from agent.documentos import drive, enlaces
from agent.memory import (
    Consentimiento, Conversacion, Lead, Mensaje, Usuario, ahora, async_session, guardar_mensaje, pausar_ia,
)
from agent.notify import NOMBRES_PRODUCTO
from agent.panel import auth

logger = logging.getLogger("agentkit")

COOKIE = "panel_sesion"
ESTATICOS = Path(__file__).parent / "static"
VENTANA = timedelta(hours=24)
CABECERAS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
# Lo demas se descarga como archivo: nunca se interpreta contenido ajeno en el navegador
# Debe coincidir con la plantilla aprobada en Meta (ver README)
TEXTO_RETOMAR = (
    "Hola {}, te escribe {} de Crecimiento Plus sobre la solicitud de asesoría que nos compartiste. "
    "Responde a este mensaje para continuar por este chat."
)
MIME_EN_LINEA = ("image/jpeg", "image/png", "image/webp", "audio/ogg", "audio/mpeg", "audio/mp4", "audio/aac",
                 "audio/amr", "video/mp4")


class Entrada(BaseModel):
    email: str = Field(max_length=200)
    clave: str = Field(max_length=200)


class Activacion(BaseModel):
    token: str = Field(max_length=300)
    clave: str = Field(max_length=200)


class Texto(BaseModel):
    texto: str = Field(min_length=1, max_length=4000)


class Pausa(BaseModel):
    pausada: bool


class NuevoUsuario(BaseModel):
    email: str = Field(max_length=200)
    nombre: str = Field(default="", max_length=200)
    rol: str = "ejecutivo"
    ejecutivo_id: str | None = Field(default=None, max_length=50)


class CambioUsuario(BaseModel):
    activo: bool


def _ip(request: Request) -> str:
    # Railway agrega la IP real al final de X-Forwarded-For
    reenviada = request.headers.get("x-forwarded-for", "")
    if reenviada:
        return reenviada.split(",")[-1].strip()
    return request.client.host if request.client else ""


def exigir_cabecera(request: Request):
    """Contra CSRF: otro sitio no puede mandar esta cabecera sin permiso CORS (no se da)."""
    if request.method not in ("GET", "HEAD") and request.headers.get("x-panel") != "1":
        raise HTTPException(403, "Peticion no permitida")


async def usuario_actual(request: Request) -> Usuario:
    usuario = await auth.usuario_de_sesion(request.cookies.get(COOKIE, ""))
    if usuario is None:
        raise HTTPException(401, "Inicia sesión")
    return usuario


async def solo_admin(usuario: Usuario = Depends(usuario_actual)) -> Usuario:
    if usuario.rol != "admin":
        raise HTTPException(403, "Solo el administrador")
    return usuario


def _utc(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _iso(dt):
    return _utc(dt).isoformat() if dt else None


async def _autorizacion(telefono: str) -> dict:
    """Estado del consentimiento para datos financieros: aceptada, pendiente o sin_pedir."""
    async with async_session() as session:
        c = await session.get(Consentimiento, telefono)
    if c and c.aceptado_en:
        return {"estado": "aceptada", "fecha": _iso(c.aceptado_en)}
    pedida = await privacidad.aviso_enviado(telefono, aviso_privacidad()[0])
    return {"estado": "pendiente" if pedida else "sin_pedir", "fecha": None}


def _ventana_abierta(conv: Conversacion) -> bool:
    ultimo = _utc(conv.ultimo_entrante_en)
    return bool(ultimo and ahora() - ultimo < VENTANA)


async def _leads_por_telefono(session) -> dict[str, list[Lead]]:
    por_telefono: dict[str, list[Lead]] = {}
    for lead in (await session.scalars(select(Lead).order_by(Lead.id.desc()))).all():
        por_telefono.setdefault(lead.telefono_cliente, []).append(lead)
    return por_telefono


def _puede_ver(usuario: Usuario, sus_leads: list[Lead]) -> bool:
    if usuario.rol == "admin" or not sus_leads:
        return True
    return bool(usuario.ejecutivo_id) and any(l.ejecutivo_id == usuario.ejecutivo_id for l in sus_leads)


async def _conversacion_permitida(usuario: Usuario, telefono: str):
    async with async_session() as session:
        conv = await session.get(Conversacion, telefono)
        sus_leads = list((await session.scalars(
            select(Lead).where(Lead.telefono_cliente == telefono).order_by(Lead.id.desc())
        )).all())
    # Misma respuesta si no existe o no es suya: no se revela que telefonos hay
    if conv is None or not _puede_ver(usuario, sus_leads):
        raise HTTPException(404, "Chat no encontrado")
    return conv, sus_leads


def _lead_publico(lead: Lead, nombres: dict) -> dict:
    return {
        "id": lead.id, "telefono": lead.telefono_cliente, "nombre": lead.nombre, "ciudad": lead.ciudad,
        "producto": NOMBRES_PRODUCTO.get(lead.producto, lead.producto), "temperatura": lead.temperatura,
        "estado": lead.estado, "resumen": lead.resumen, "urgencia": lead.urgencia, "datos": lead.datos or {},
        "fuera_de_zona": lead.fuera_de_zona, "creado_en": _iso(lead.creado_en),
        "ejecutivo": nombres.get(lead.ejecutivo_id, lead.ejecutivo_id or "Sin asignar"),
    }


def _nombres_ejecutivos() -> dict:
    return {e["id"]: e["nombre"] for e in routing.cargar_ejecutivos()}


async def _marcar_respondidos(sus_leads: list[Lead]):
    """Ya contesto una persona: esos leads no se reasignan."""
    for lead in sus_leads:
        if lead.estado != "atendido":
            await leads.marcar_atendido(lead.id)


def _plantilla_retomar() -> str:
    return (os.getenv("META_TEMPLATE_RETOMAR") or "").strip()


async def _documentos(telefono: str) -> dict:
    carpeta, total = await enlaces.carpeta_de(telefono)
    return {"activo": drive.configurado(), "total": total,
            "carpeta": f"https://drive.google.com/drive/folders/{carpeta}" if carpeta else None}


def crear_router(proveedor) -> APIRouter:
    api = APIRouter(prefix="/panel/api", dependencies=[Depends(exigir_cabecera)])

    def poner_cookie(response: Response, request: Request, token: str):
        seguro = os.getenv("ENVIRONMENT") == "production" or request.url.scheme == "https"
        response.set_cookie(COOKIE, token, max_age=auth.HORAS_SESION * 3600, httponly=True,
                            secure=seguro, samesite="strict", path="/panel")

    @api.post("/entrar")
    async def entrar(datos: Entrada, request: Request, response: Response):
        try:
            token = await auth.entrar(datos.email, datos.clave, _ip(request))
        except auth.ErrorAcceso as e:
            raise HTTPException(401, str(e))
        poner_cookie(response, request, token)
        return {"ok": True}

    @api.post("/activar")
    async def activar(datos: Activacion, request: Request, response: Response):
        try:
            token = await auth.activar(datos.token, datos.clave, _ip(request))
        except auth.ErrorAcceso as e:
            raise HTTPException(400, str(e))
        poner_cookie(response, request, token)
        return {"ok": True}

    @api.post("/salir")
    async def salir(request: Request, response: Response):
        await auth.cerrar_sesion(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/panel")
        return {"ok": True}

    @api.get("/yo")
    async def yo(usuario: Usuario = Depends(usuario_actual)):
        return {"email": usuario.email, "nombre": usuario.nombre, "rol": usuario.rol}

    @api.get("/chats")
    async def chats(usuario: Usuario = Depends(usuario_actual)):
        nombres = _nombres_ejecutivos()
        async with async_session() as session:
            por_telefono = await _leads_por_telefono(session)
            convs = (await session.scalars(
                select(Conversacion).order_by(Conversacion.actualizado_en.desc()).limit(300)
            )).all()
            ultimos = select(func.max(Mensaje.id)).group_by(Mensaje.telefono)
            roles = dict((await session.execute(
                select(Mensaje.telefono, Mensaje.role).where(Mensaje.id.in_(ultimos))
            )).all())
        salida = []
        for c in convs:
            sus = por_telefono.get(c.telefono, [])
            if not _puede_ver(usuario, sus):
                continue
            salida.append({
                "telefono": c.telefono, "nombre": (sus[0].nombre if sus else "") or c.nombre,
                "ia_pausada": c.ia_pausada,
                "sin_responder": c.ia_pausada and roles.get(c.telefono) == "user", "actualizado_en": _iso(c.actualizado_en),
                "ejecutivo": nombres.get(sus[0].ejecutivo_id, "") if sus else "",
            })
        return salida

    @api.get("/chats/{telefono}")
    async def chat(telefono: str, usuario: Usuario = Depends(usuario_actual)):
        conv, sus_leads = await _conversacion_permitida(usuario, telefono)
        async with async_session() as session:
            mensajes = list((await session.scalars(
                select(Mensaje).where(Mensaje.telefono == telefono).order_by(Mensaje.id.desc()).limit(200)
            )).all())
        nombres = _nombres_ejecutivos()
        return {
            "telefono": telefono, "nombre": (sus_leads[0].nombre if sus_leads else "") or conv.nombre,
            "ia_pausada": conv.ia_pausada, "pausada_por": conv.pausada_por,
            "ventana_abierta": _ventana_abierta(conv),
            "puede_retomar": bool(_plantilla_retomar()),
            "documentos": await _documentos(telefono),
            "autorizacion": await _autorizacion(telefono),
            "leads": [_lead_publico(l, nombres) for l in sus_leads],
            "mensajes": [
                {"id": m.id, "role": m.role, "texto": m.content, "tipo": m.tipo or "text",
                 "autor": m.autor, "fecha": _iso(m.timestamp), "adjunto": bool(m.media_id)}
                for m in reversed(mensajes)
            ],
        }

    @api.post("/chats/{telefono}/pausa")
    async def pausa(telefono: str, datos: Pausa, usuario: Usuario = Depends(usuario_actual)):
        await _conversacion_permitida(usuario, telefono)
        await pausar_ia(telefono, datos.pausada, usuario.email)
        return {"ok": True}

    @api.post("/chats/{telefono}/mensajes")
    async def responder(telefono: str, datos: Texto, usuario: Usuario = Depends(usuario_actual)):
        conv, sus_leads = await _conversacion_permitida(usuario, telefono)
        texto = datos.texto.strip()
        if not texto:
            raise HTTPException(400, "El mensaje está vacío")
        if not _ventana_abierta(conv):
            raise HTTPException(409, "Pasaron más de 24 horas desde el último mensaje del cliente: "
                                     "WhatsApp ya no permite texto libre.")
        if proveedor is None:
            raise HTTPException(503, "WhatsApp no está configurado")
        # Primero se pausa, para que la IA no conteste encima de la persona
        await pausar_ia(telefono, True, usuario.email)
        if not await proveedor.enviar_mensaje(telefono, texto, None):
            raise HTTPException(502, "Meta rechazó el envío. El mensaje NO salió.")
        await guardar_mensaje(telefono, "assistant", texto, autor=usuario.email)
        # Si contesta quien tiene el lead asignado, queda atendido (evita reasignarlo)
        await _marcar_respondidos(sus_leads)
        return {"ok": True}

    @api.post("/chats/{telefono}/pedir-autorizacion")
    async def pedir_autorizacion(telefono: str, usuario: Usuario = Depends(usuario_actual)):
        """El ejecutivo manda el texto de consentimiento con botones antes de pedir datos personales."""
        conv, sus_leads = await _conversacion_permitida(usuario, telefono)
        aviso, _ = aviso_privacidad()
        if not aviso:
            raise HTTPException(503, "Falta el texto del aviso")
        if (await _autorizacion(telefono))["estado"] == "aceptada":
            raise HTTPException(409, "El cliente ya autorizó")
        if not _ventana_abierta(conv):
            raise HTTPException(409, "Pasaron más de 24 horas desde el último mensaje del cliente: "
                                     "espera a que escriba para pedir la autorización.")
        if proveedor is None:
            raise HTTPException(503, "WhatsApp no está configurado")
        await pausar_ia(telefono, True, usuario.email)
        saludo, corto = textos_de_saludo()
        if not await privacidad.saludado(telefono, corto):  # nunca recibio el aviso corto
            presentacion = f"{saludo}\n\n{corto}"
            if not await proveedor.enviar_mensaje(telefono, presentacion, None):
                raise HTTPException(502, "Meta rechazó el envío. El mensaje NO salió.")
            await guardar_mensaje(telefono, "assistant", presentacion, autor=usuario.email)
        if not await proveedor.enviar_botones(telefono, aviso, privacidad.BOTONES, None):
            raise HTTPException(502, "Meta rechazó el envío. El mensaje NO salió.")
        await guardar_mensaje(telefono, "assistant", aviso, autor=usuario.email)
        await _marcar_respondidos(sus_leads)
        return {"ok": True}

    @api.post("/chats/{telefono}/retomar")
    async def retomar(telefono: str, usuario: Usuario = Depends(usuario_actual)):
        """Fuera de las 24 horas solo se puede escribir con una plantilla aprobada por Meta."""
        conv, sus_leads = await _conversacion_permitida(usuario, telefono)
        nombre_plantilla = _plantilla_retomar()
        if not nombre_plantilla or proveedor is None:
            raise HTTPException(409, "Todavía no hay una plantilla aprobada para retomar conversaciones")
        if _ventana_abierta(conv):
            raise HTTPException(409, "La conversación sigue abierta: escribe el mensaje normal")
        cliente = ((sus_leads[0].nombre if sus_leads else "") or conv.nombre or "").split()
        quien = (usuario.nombre or "").split()
        parametros = [cliente[0] if cliente else "de nuevo", quien[0] if quien else "tu asesor"]
        await pausar_ia(telefono, True, usuario.email)
        idioma = os.getenv("META_TEMPLATE_LANG") or "es_MX"
        if not await proveedor.enviar_plantilla(telefono, nombre_plantilla, idioma, parametros):
            raise HTTPException(502, "Meta rechazó la plantilla. El mensaje NO salió.")
        await guardar_mensaje(telefono, "assistant", TEXTO_RETOMAR.format(*parametros), autor=usuario.email)
        await _marcar_respondidos(sus_leads)
        return {"ok": True}

    @api.post("/chats/{telefono}/enlace-documentos")
    async def enlace_documentos(telefono: str, request: Request, usuario: Usuario = Depends(usuario_actual)):
        """Crea el enlace personal; el ejecutivo revisa el mensaje y lo envia."""
        conv, sus_leads = await _conversacion_permitida(usuario, telefono)
        if not drive.configurado():
            raise HTTPException(409, "La carga de documentos todavía no está conectada a Drive")
        nombre = (sus_leads[0].nombre if sus_leads else "") or conv.nombre
        token = await enlaces.crear(telefono, nombre, usuario.email)
        base = (os.getenv("PANEL_URL") or (f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN')}"
                if os.getenv("RAILWAY_PUBLIC_DOMAIN") else str(request.base_url))).rstrip("/")
        return {"texto": f"Para enviarnos tus documentos de forma segura usa este enlace personal "
                         f"(vence en {enlaces.HORAS_VIGENCIA} horas): {base}/documentos#{token}"}

    @api.get("/adjuntos/{mensaje_id}")
    async def adjunto(mensaje_id: int, usuario: Usuario = Depends(usuario_actual)):
        async with async_session() as session:
            mensaje = await session.get(Mensaje, mensaje_id)
        if mensaje is None or not mensaje.media_id or not hasattr(proveedor, "descargar_media"):
            raise HTTPException(404, "Archivo no disponible")
        await _conversacion_permitida(usuario, mensaje.telefono)
        archivo = await proveedor.descargar_media(mensaje.media_id)
        if archivo is None:
            raise HTTPException(404, "Meta ya no tiene el archivo o no se pudo descargar")
        contenido, mime = archivo
        base = mime.split(";")[0].strip().lower()
        en_linea = base in MIME_EN_LINEA
        return Response(contenido, media_type=base if en_linea else "application/octet-stream", headers={
            "Content-Disposition": ("inline" if en_linea else "attachment") + f'; filename="adjunto-{mensaje_id}"'
        })

    @api.get("/leads")
    async def lista_leads(usuario: Usuario = Depends(usuario_actual)):
        nombres = _nombres_ejecutivos()
        consulta = select(Lead).order_by(Lead.id.desc()).limit(500)
        if usuario.rol != "admin":
            consulta = consulta.where(Lead.ejecutivo_id == (usuario.ejecutivo_id or ""))
        async with async_session() as session:
            return [_lead_publico(l, nombres) for l in (await session.scalars(consulta)).all()]

    @api.post("/leads/{lead_id}/atendido")
    async def atendido(lead_id: int, usuario: Usuario = Depends(usuario_actual)):
        lead = await leads.obtener_lead(lead_id)
        propio = bool(usuario.ejecutivo_id) and lead is not None and lead["ejecutivo_id"] == usuario.ejecutivo_id
        if lead is None or not (usuario.rol == "admin" or propio):
            raise HTTPException(404, "Lead no encontrado")
        await leads.marcar_atendido(lead_id)
        return {"ok": True}

    # ── Respaldo (solo administrador) ────────────────────────────────────

    @api.post("/respaldo")
    async def descargar_respaldo(admin: Usuario = Depends(solo_admin)):
        contenido = json.dumps(await respaldo.exportar(), ensure_ascii=False)
        logger.info(f"Panel: {admin.email} descargó un respaldo")
        nombre = f"respaldo-crecimiento-plus-{ahora():%Y-%m-%d-%H%M}.json"
        return Response(contenido, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}"'})

    # ── Accesos (solo administrador) ─────────────────────────────────────

    @api.get("/usuarios")
    async def usuarios(_: Usuario = Depends(solo_admin)):
        async with async_session() as session:
            lista = (await session.scalars(select(Usuario).order_by(Usuario.email))).all()
        return {
            "usuarios": [
                {"email": u.email, "nombre": u.nombre, "rol": u.rol, "ejecutivo_id": u.ejecutivo_id,
                 "activo": u.activo, "activado": bool(u.clave_hash)}
                for u in lista
            ],
            "ejecutivos": [{"id": e["id"], "nombre": e["nombre"]} for e in routing.cargar_ejecutivos()],
        }

    @api.post("/usuarios")
    async def alta(datos: NuevoUsuario, admin: Usuario = Depends(solo_admin)):
        """Da de alta o actualiza un correo y devuelve un token de activacion nuevo."""
        email = auth.normalizar_email(datos.email)
        if not auth.email_valido(email):
            raise HTTPException(400, "Correo no válido")
        if datos.rol not in ("admin", "ejecutivo"):
            raise HTTPException(400, "Rol no válido")
        if email == admin.email:
            raise HTTPException(400, "No puedes modificar tu propio acceso")
        async with async_session() as session:
            u = await session.get(Usuario, email)
            if u is None:
                u = Usuario(email=email)
                session.add(u)
            u.nombre, u.rol, u.activo = datos.nombre.strip(), datos.rol, True
            u.ejecutivo_id = datos.ejecutivo_id or None
            await session.commit()
        logger.info(f"Panel: {admin.email} dio de alta a {email} ({datos.rol})")
        return {"token": await auth.invitar(email)}

    @api.patch("/usuarios/{email}")
    async def cambiar(email: str, datos: CambioUsuario, admin: Usuario = Depends(solo_admin)):
        email = auth.normalizar_email(email)
        if email == admin.email:
            raise HTTPException(400, "No puedes modificar tu propio acceso")
        async with async_session() as session:
            u = await session.get(Usuario, email)
            if u is None:
                raise HTTPException(404, "No existe")
            u.activo = datos.activo
            u.invitacion_hash = u.invitacion_expira = None
            await session.commit()
        if not datos.activo:
            await auth.cerrar_sesiones_de(email)
        logger.info(f"Panel: {admin.email} {'activó' if datos.activo else 'desactivó'} a {email}")
        return {"ok": True}

    return api


def configurar_panel(app: FastAPI, proveedor) -> None:
    """Registra las rutas del panel en la app."""
    app.include_router(crear_router(proveedor))

    @app.middleware("http")
    async def cabeceras_del_panel(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/panel"):
            response.headers.update(CABECERAS)
        return response

    @app.get("/panel")
    async def pagina():
        return FileResponse(ESTATICOS / "index.html")

    @app.get("/panel/app.js")
    async def script():
        return FileResponse(ESTATICOS / "app.js", media_type="text/javascript")

    @app.get("/panel/app.css")
    async def estilos():
        return FileResponse(ESTATICOS / "app.css", media_type="text/css")
