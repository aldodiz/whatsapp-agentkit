# agent/documentos/drive.py — Google Drive con permiso "drive.file" (solo ve lo que la app creo)
"""
Los archivos pasan por el servidor en memoria y se guardan en Drive: aqui no queda copia.
Variables: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN (ver docs/documentos.md).
"""

import hashlib
import json
import os
import time

import httpx

API = "https://www.googleapis.com/drive/v3/files"
SUBIDA = "https://www.googleapis.com/upload/drive/v3/files"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CARPETA = "application/vnd.google-apps.folder"
RAIZ_POR_DEFECTO = "Documentos de clientes"

_token: tuple[str, float] = ("", 0.0)


class ErrorDrive(Exception):
    pass


def configurado() -> bool:
    return all(os.getenv(v) for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"))


def cliente_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=60.0)


async def _autorizacion(http: httpx.AsyncClient) -> dict:
    global _token
    if time.monotonic() >= _token[1]:
        r = await http.post(TOKEN_URL, data={
            "client_id": os.getenv("GOOGLE_CLIENT_ID", ""),
            "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", ""),
            "refresh_token": os.getenv("GOOGLE_REFRESH_TOKEN", ""),
            "grant_type": "refresh_token",
        })
        if r.status_code != 200:
            raise ErrorDrive(f"Google no renovo el permiso ({r.status_code})")
        datos = r.json()
        _token = (datos["access_token"], time.monotonic() + int(datos.get("expires_in", 3600)) - 120)
    return {"Authorization": f"Bearer {_token[0]}"}


async def _buscar_o_crear(http, clave: str, valor: str, nombre: str, padre: str | None) -> str:
    consulta = f"appProperties has {{ key='{clave}' and value='{valor}' }} and mimeType='{CARPETA}' and trashed=false"
    r = await http.get(API, headers=await _autorizacion(http), params={"q": consulta, "fields": "files(id)"})
    if r.status_code != 200:
        raise ErrorDrive(f"No se pudo buscar la carpeta ({r.status_code})")
    if r.json().get("files"):
        return r.json()["files"][0]["id"]
    datos = {"name": nombre, "mimeType": CARPETA, "appProperties": {clave: valor}}
    if padre:
        datos["parents"] = [padre]
    r = await http.post(API, headers=await _autorizacion(http), json=datos, params={"fields": "id"})
    if r.status_code != 200:
        raise ErrorDrive(f"No se pudo crear la carpeta ({r.status_code})")
    return r.json()["id"]


async def carpeta_de_cliente(telefono: str, nombre: str) -> str:
    """Una carpeta por cliente, dentro de la carpeta raiz. Retorna su id."""
    raiz_nombre = os.getenv("DRIVE_CARPETA_RAIZ") or RAIZ_POR_DEFECTO
    # El telefono no se guarda en claro en las propiedades de la carpeta
    huella = hashlib.sha256(telefono.encode()).hexdigest()[:32]
    async with cliente_http() as http:
        raiz = await _buscar_o_crear(http, "rol", "raiz", raiz_nombre, None)
        titulo = f"{(nombre or 'Cliente').strip()[:80]} - {telefono[-4:]}"
        return await _buscar_o_crear(http, "cliente", huella, titulo, raiz)


async def subir(carpeta_id: str, nombre: str, mime: str, contenido: bytes) -> str:
    """Subida reanudable en un solo envio. Retorna el id del archivo."""
    async with cliente_http() as http:
        cabeceras = await _autorizacion(http)
        inicio = await http.post(
            SUBIDA, params={"uploadType": "resumable", "fields": "id"},
            headers={**cabeceras, "Content-Type": "application/json; charset=UTF-8",
                     "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(contenido))},
            content=json.dumps({"name": nombre, "parents": [carpeta_id]}),
        )
        destino = inicio.headers.get("location", "")
        if inicio.status_code != 200 or not destino.startswith("https://www.googleapis.com/"):
            raise ErrorDrive(f"Drive no acepto la subida ({inicio.status_code})")
        r = await http.put(destino, headers={**cabeceras, "Content-Type": mime}, content=contenido)
        if r.status_code not in (200, 201):
            raise ErrorDrive(f"Fallo la subida ({r.status_code})")
        return r.json()["id"]


async def a_la_papelera(carpeta_id: str):
    """Manda una carpeta de cliente a la papelera (Drive la conserva 30 dias). Si ya no existe, no pasa nada."""
    async with cliente_http() as http:
        r = await http.patch(f"{API}/{carpeta_id}", headers=await _autorizacion(http), json={"trashed": True})
        if r.status_code not in (200, 404):
            raise ErrorDrive(f"No se pudo mandar la carpeta a la papelera ({r.status_code})")
