# Carga de documentos: enlaces, validaciones y subida (Drive simulado)
import httpx
import pytest
from fastapi import FastAPI

from agent.documentos import configurar_documentos, drive, enlaces, rutas

PDF = b"%PDF-1.7 prueba"


@pytest.fixture
def subidas(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"):
        monkeypatch.setenv(v, "x")
    hechas = []

    async def carpeta(telefono, nombre):
        return "carpeta-1"

    async def subir(carpeta_id, nombre, mime, contenido):
        hechas.append((carpeta_id, nombre, mime, contenido))
        return "archivo-1"

    monkeypatch.setattr(drive, "carpeta_de_cliente", carpeta)
    monkeypatch.setattr(drive, "subir", subir)
    return hechas


def cliente():
    app = FastAPI()
    configurar_documentos(app)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def cab(token, **extra):
    return {"X-Enlace": token, "X-Tipo": "ine", "X-Autorizo": "1", "X-Nombre": "../mi%20ine.exe", **extra}


async def test_sube_y_anota(subidas):
    token = await enlaces.crear("525500000000", "Rosa Diaz", "a@x.mx")
    async with cliente() as c:
        estado = await c.get("/documentos/api/estado", headers={"X-Enlace": token})
        r = await c.post("/documentos/api/subir", headers=cab(token), content=PDF)
    assert estado.json()["nombre"] == "Rosa" and estado.headers["cache-control"] == "no-store"
    assert r.status_code == 200
    carpeta, nombre, mime, contenido = subidas[0]
    assert mime == "application/pdf" and nombre.endswith(".pdf") and "/" not in nombre and contenido == PDF
    assert await enlaces.carpeta_de("525500000000") == ("carpeta-1", 1)


async def test_rechazos(subidas, monkeypatch):
    token = await enlaces.crear("525500000000", "Rosa", "a@x.mx")
    monkeypatch.setattr(rutas, "MAX_BYTES", 100)
    async with cliente() as c:
        async def subir(cabeceras, cuerpo=PDF):
            return (await c.post("/documentos/api/subir", headers=cabeceras, content=cuerpo)).status_code

        assert await subir(cab("otro")) == 404
        assert await subir(cab(token, **{"X-Autorizo": "0"})) == 400
        assert await subir(cab(token, **{"X-Tipo": "zzz"})) == 400
        assert await subir(cab(token), b"MZ ejecutable") == 415
        assert await subir(cab(token), PDF + b"0" * 200) == 413
    assert subidas == []


async def test_enlace_nuevo_anula_el_anterior_y_vence(subidas, monkeypatch):
    viejo = await enlaces.crear("525500000000", "Rosa", "a@x.mx")
    nuevo = await enlaces.crear("525500000000", "Rosa", "a@x.mx")
    assert await enlaces.vigente(viejo) is None and await enlaces.vigente(nuevo)
    monkeypatch.setattr(enlaces, "HORAS_VIGENCIA", -1)
    assert await enlaces.vigente(await enlaces.crear("525500000001", "", "a@x.mx")) is None


async def test_tope_y_fallo_de_drive(subidas, monkeypatch):
    token = await enlaces.crear("525500000000", "Rosa", "a@x.mx")
    monkeypatch.setattr(enlaces, "MAX_ARCHIVOS", 1)

    async def falla(*_):
        raise drive.ErrorDrive("sin permiso")

    bueno = drive.subir
    async with cliente() as c:
        monkeypatch.setattr(drive, "subir", falla)
        assert (await c.post("/documentos/api/subir", headers=cab(token), content=PDF)).status_code == 502
        monkeypatch.setattr(drive, "subir", bueno)
        assert (await c.post("/documentos/api/subir", headers=cab(token), content=PDF)).status_code == 200
        assert (await c.post("/documentos/api/subir", headers=cab(token), content=PDF)).status_code == 429


async def test_llamadas_a_drive(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN"):
        monkeypatch.setenv(v, "x")
    vistas = []

    def responder(req: httpx.Request):
        vistas.append((req.method, req.url.path))
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        if req.method == "GET":
            return httpx.Response(200, json={"files": []})
        if req.url.path.startswith("/upload") and req.method == "POST":
            return httpx.Response(200, headers={"location": "https://www.googleapis.com/upload/sesion"})
        return httpx.Response(200, json={"id": "id1"})

    monkeypatch.setattr(drive, "_token", ("", 0.0))
    monkeypatch.setattr(drive, "cliente_http",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(responder)))
    carpeta = await drive.carpeta_de_cliente("525500000000", "Rosa")
    assert await drive.subir(carpeta, "a.pdf", "application/pdf", PDF) == "id1"
    assert vistas[-1] == ("PUT", "/upload/sesion")


async def test_borrado_a_12_meses_vacia_la_carpeta(subidas, monkeypatch):
    from datetime import timedelta

    from agent import privacidad
    from agent.memory import Conversacion, EnlaceDocumentos, ahora, async_session, registrar_entrante
    from sqlalchemy import select

    async def enlaces_guardados():
        async with async_session() as s:
            return list((await s.scalars(select(EnlaceDocumentos))).all())

    async def envejecer(telefono):
        await registrar_entrante(telefono, "Rosa")
        async with async_session() as s:
            (await s.get(Conversacion, telefono)).actualizado_en = ahora() - timedelta(days=400)
            await s.commit()

    borradas = []

    async def falla(carpeta):
        raise drive.ErrorDrive("sin red")

    async def borra(carpeta):
        borradas.append(carpeta)

    token = await enlaces.crear("525500000000", "Rosa", "a@x.mx")
    async with cliente() as c:
        await c.post("/documentos/api/subir", headers=cab(token), content=PDF)
    await enlaces.crear("525500000001", "Sin archivos", "a@x.mx")
    await envejecer("525500000000")
    await envejecer("525500000001")

    monkeypatch.setattr(drive, "a_la_papelera", falla)
    assert await privacidad.borrar_vencidos() == 2
    pendiente = await enlaces_guardados()
    assert [(e.telefono, e.por_borrar, e.nombre) for e in pendiente] == [("525500000000", True, "")]
    assert await enlaces.vigente(token) is None

    monkeypatch.setattr(drive, "a_la_papelera", borra)
    await privacidad.borrar_vencidos()  # reintento sin chats nuevos vencidos
    assert borradas == ["carpeta-1"] and await enlaces_guardados() == []
