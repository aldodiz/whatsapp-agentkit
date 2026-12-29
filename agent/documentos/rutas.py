# agent/documentos/rutas.py — Pagina publica para que el cliente suba sus documentos
"""
El secreto viaja en la parte "#" de la direccion (no llega a los registros del servidor)
y despues en una cabecera. El archivo se envia como cuerpo crudo y se corta al pasar el tope.
"""

import asyncio
import logging
import re
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from agent.documentos import drive, enlaces
from agent.memory import ahora

logger = logging.getLogger("agentkit")

ESTATICOS = Path(__file__).parent / "static"
MAX_BYTES = 10 * 1024 * 1024
TIPOS = {
    "ine": "Identificacion", "domicilio": "Comprobante de domicilio", "ingresos": "Comprobante de ingresos",
    "estado_cuenta": "Estado de cuenta", "otro": "Otro",
}
CABECERAS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
# Pocas subidas a la vez: cada archivo vive en memoria mientras se envia a Drive
_turnos = asyncio.Semaphore(4)


def tipo_real(contenido: bytes) -> tuple[str, str] | None:
    """(mime, extension) segun los primeros bytes; no se confia en el nombre ni en el navegador."""
    if contenido.startswith(b"%PDF-"):
        return "application/pdf", "pdf"
    if contenido.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if contenido.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if contenido[4:8] == b"ftyp" and contenido[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
        return "image/heic", "heic"
    return None


async def _enlace(request: Request):
    enlace = await enlaces.vigente(request.headers.get("x-enlace", ""))
    if enlace is None:
        raise HTTPException(404, "Este enlace ya no sirve. Pide uno nuevo a tu asesor por WhatsApp.")
    return enlace


async def _leer(request: Request) -> bytes:
    partes, total = [], 0
    async for trozo in request.stream():
        total += len(trozo)
        if total > MAX_BYTES:
            raise HTTPException(413, "El archivo pesa más de 10 MB.")
        partes.append(trozo)
    return b"".join(partes)


def configurar_documentos(app: FastAPI) -> None:
    @app.middleware("http")
    async def cabeceras(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/documentos"):
            response.headers.update(CABECERAS)
        return response

    @app.get("/documentos")
    async def pagina():
        return FileResponse(ESTATICOS / "index.html")

    @app.get("/documentos/app.js")
    async def script():
        return FileResponse(ESTATICOS / "app.js", media_type="text/javascript")

    @app.get("/documentos/app.css")
    async def estilos():
        return FileResponse(ESTATICOS / "app.css", media_type="text/css")

    @app.get("/documentos/api/estado")
    async def estado(request: Request):
        enlace = await _enlace(request)
        partes = (enlace.nombre or "").split()
        return {"nombre": partes[0] if partes else "", "tipos": TIPOS,
                "restantes": max(0, enlaces.MAX_ARCHIVOS - enlace.archivos)}

    @app.post("/documentos/api/subir")
    async def subir(request: Request):
        enlace = await _enlace(request)
        if not drive.configurado():
            raise HTTPException(503, "La carga no está disponible en este momento.")
        if request.headers.get("x-autorizo") != "1":
            raise HTTPException(400, "Necesitamos tu autorización para recibir tus documentos.")
        tipo = request.headers.get("x-tipo", "")
        if tipo not in TIPOS:
            raise HTTPException(400, "Elige qué documento es.")
        async with _turnos:
            contenido = await _leer(request)
            real = tipo_real(contenido)
            if real is None:
                raise HTTPException(415, "Solo se aceptan PDF, JPG, PNG o HEIC.")
            if not await enlaces.reservar_lugar(enlace.token_hash):
                raise HTTPException(429, "Ya se recibieron todos los archivos permitidos en este enlace.")
            mime, extension = real
            original = unquote(request.headers.get("x-nombre", ""))
            base = re.sub(r"[^\w .()-]", "_", original.rsplit(".", 1)[0]).strip()[:60] or "archivo"
            nombre = f"{ahora():%Y-%m-%d %H%M%S} {TIPOS[tipo]} - {base}.{extension}"
            try:
                carpeta = await drive.carpeta_de_cliente(enlace.telefono, enlace.nombre)
                await drive.subir(carpeta, nombre, mime, contenido)
            except Exception as e:  # noqa: BLE001 — Drive o la red
                await enlaces.liberar_lugar(enlace.token_hash)
                logger.error(f"Documentos: no se pudo guardar en Drive ({type(e).__name__}: {e})"
                             if isinstance(e, drive.ErrorDrive) else
                             f"Documentos: no se pudo guardar en Drive ({type(e).__name__})")
                raise HTTPException(502, "No se pudo guardar el archivo. Inténtalo de nuevo en unos minutos.")
            await enlaces.anotar_subida(enlace.token_hash, carpeta)
        logger.info(f"Documentos: archivo recibido ({tipo}, {len(contenido) // 1024} KB)")
        return {"ok": True}
