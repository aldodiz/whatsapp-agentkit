# Panel: acceso, permisos, pausa de la IA, ventana de 24 horas y adjuntos
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent import main, memory
from agent.panel import auth, configurar_panel
from agent.providers.base import MensajeEntrante

H = {"X-Panel": "1"}
LLAVE = "llave-de-prueba-suficientemente-larga"


class Falso:
    def __init__(self):
        self.enviados = []

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.enviados.append((tel, texto))
        return True


@pytest.fixture
async def entorno(monkeypatch):
    monkeypatch.setenv("PANEL_ADMIN_EMAIL", "jefe@example.com")
    monkeypatch.setenv("PANEL_ADMIN_KEY", LLAVE)
    auth._intentos.clear()
    await auth.asegurar_admin()
    proveedor = Falso()
    app = FastAPI()
    configurar_panel(app, proveedor)
    return app, proveedor


def admin_de(app):
    c = TestClient(app)
    r = c.post("/panel/api/activar", json={"token": LLAVE, "clave": "contrasena-larga"}, headers=H)
    assert r.status_code == 200
    return c


def ejecutivo_de(app, admin, email, ejecutivo_id):
    token = admin.post("/panel/api/usuarios", headers=H,
                       json={"email": email, "ejecutivo_id": ejecutivo_id}).json()["token"]
    c = TestClient(app)
    assert c.post("/panel/api/activar", json={"token": token, "clave": "otra-contrasena"}, headers=H).status_code == 200
    # el enlace solo sirve una vez
    assert c.post("/panel/api/activar", json={"token": token, "clave": "otra-contrasena"}, headers=H).status_code == 400
    return c


async def chat_con_lead(tel, ejecutivo_id):
    await memory.registrar_entrante(tel)
    await memory.guardar_mensaje(tel, "user", "hola")
    async with memory.async_session() as s:
        s.add(memory.Lead(telefono_cliente=tel, producto="pyme", ejecutivo_id=ejecutivo_id))
        await s.commit()


async def test_sin_sesion_o_sin_cabecera_no_hay_acceso(entorno):
    app, _ = entorno
    c = TestClient(app)
    assert c.get("/panel/api/chats").status_code == 401
    assert c.post("/panel/api/entrar", json={"email": "a@b.co", "clave": "x"}).status_code == 403
    assert c.get("/panel").headers["x-frame-options"] == "DENY"


async def test_llave_de_admin_de_un_solo_uso_y_bloqueo_por_intentos(entorno):
    app, _ = entorno
    admin_de(app)
    c = TestClient(app)
    assert c.post("/panel/api/activar", json={"token": LLAVE, "clave": "contrasena-nueva"}, headers=H).status_code == 400
    for _i in range(5):
        c.post("/panel/api/entrar", json={"email": "jefe@example.com", "clave": "mala"}, headers=H)
    r = c.post("/panel/api/entrar", json={"email": "jefe@example.com", "clave": "contrasena-larga"}, headers=H)
    assert r.status_code == 401 and "Demasiados" in r.json()["detail"]


async def test_ejecutivo_solo_ve_lo_suyo_y_al_desactivarlo_pierde_acceso(entorno):
    app, proveedor = entorno
    await chat_con_lead("525500000001", "ana")
    await chat_con_lead("525500000002", "beto")
    admin = admin_de(app)
    ana = ejecutivo_de(app, admin, "ana@example.com", "ana")
    assert [c["telefono"] for c in ana.get("/panel/api/chats").json()] == ["525500000001"]
    assert len(ana.get("/panel/api/leads").json()) == 1
    assert ana.get("/panel/api/chats/525500000002").status_code == 404
    assert ana.post("/panel/api/chats/525500000002/mensajes", json={"texto": "x"}, headers=H).status_code == 404
    assert ana.get("/panel/api/usuarios").status_code == 403
    assert len(admin.get("/panel/api/chats").json()) == 2
    admin.patch("/panel/api/usuarios/ana@example.com", json={"activo": False}, headers=H)
    assert ana.get("/panel/api/chats").status_code == 401
    assert proveedor.enviados == []


async def test_responder_pausa_la_ia_y_marca_atendido(entorno):
    app, proveedor = entorno
    await chat_con_lead("525500000001", "ana")
    ana = ejecutivo_de(app, admin_de(app), "ana@example.com", "ana")
    r = ana.post("/panel/api/chats/525500000001/mensajes", json={"texto": "Te ayudo"}, headers=H)
    assert r.status_code == 200
    assert proveedor.enviados == [("525500000001", "Te ayudo")]
    assert await memory.ia_pausada("525500000001")
    assert ana.get("/panel/api/leads").json()[0]["estado"] == "atendido"


async def test_no_envia_fuera_de_la_ventana_de_24_horas(entorno):
    app, proveedor = entorno
    await memory.registrar_entrante("525500000003", enviado_en=memory.ahora() - timedelta(hours=25))
    r = admin_de(app).post("/panel/api/chats/525500000003/mensajes", json={"texto": "hola"}, headers=H)
    assert r.status_code == 409 and proveedor.enviados == []


def mensaje(tel, wamid, texto, tipo="text"):
    return MensajeEntrante(tel, texto, wamid, False, {"evento_id": wamid}, tipo=tipo)


async def test_adjuntos_reciben_un_solo_aviso_sin_llamar_a_claude(monkeypatch):
    proveedor = Falso()
    monkeypatch.setattr(main, "proveedor", proveedor)

    async def no_debe_llamarse(*a, **k):
        raise AssertionError("no debe llamar a Claude")

    monkeypatch.setattr(main, "generar_respuesta", no_debe_llamarse)
    await main.procesar_mensaje(mensaje("525500000009", "w1", "[Imagen]", "image"))
    await main.procesar_mensaje(mensaje("525500000009", "w2", "[Imagen]", "image"))
    assert len(proveedor.enviados) == 1 and "archivo" in proveedor.enviados[0][1]


async def test_con_ia_pausada_se_guarda_y_no_se_contesta(monkeypatch):
    proveedor = Falso()
    monkeypatch.setattr(main, "proveedor", proveedor)
    await memory.pausar_ia("525500000008", True, "ana@example.com")
    await main.procesar_mensaje(mensaje("525500000008", "w3", "sigo aqui"))
    assert proveedor.enviados == []
    assert await memory.obtener_historial("525500000008") == [{"role": "user", "content": "sigo aqui"}]


async def test_aviso_enlaza_al_panel_y_no_a_whatsapp_personal(monkeypatch):
    from agent import notify

    monkeypatch.delenv("PANEL_URL", raising=False)
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "x.up.railway.app")
    assert notify.enlace_panel("52 55 0000 0001") == "https://x.up.railway.app/panel#chat=525500000001"


async def test_retomar_con_plantilla_solo_fuera_de_24_horas(entorno, monkeypatch):
    app, proveedor = entorno
    enviadas = []

    async def plantilla(tel, nombre, idioma, params):
        enviadas.append((tel, nombre, params))
        return True

    proveedor.enviar_plantilla = plantilla
    admin = admin_de(app)
    await memory.registrar_entrante("525500000004", "María Pérez", memory.ahora() - timedelta(hours=25))
    url = "/panel/api/chats/525500000004/retomar"
    assert admin.post(url, headers=H).status_code == 409  # sin plantilla configurada
    monkeypatch.setenv("META_TEMPLATE_RETOMAR", "retomar_conversacion")
    assert admin.post(url, headers=H).status_code == 200
    assert enviadas == [("525500000004", "retomar_conversacion", ["María", "Administrador"])]
    assert await memory.ia_pausada("525500000004")
    await memory.registrar_entrante("525500000004")
    assert admin.post(url, headers=H).status_code == 409


async def test_pedir_autorizacion_desde_el_panel(entorno, monkeypatch):
    app, proveedor = entorno
    botones = []

    async def enviar_botones(tel, texto, b, contexto=None):
        botones.append((tel, texto, [i for i, _ in b]))
        return True

    proveedor.enviar_botones = enviar_botones
    monkeypatch.setattr(main, "proveedor", proveedor)
    tel = "5215500000009"
    await chat_con_lead(tel, "ana")
    c = admin_de(app)
    ver = lambda: c.get(f"/panel/api/chats/{tel}").json()
    assert ver()["autorizacion"]["estado"] == "sin_pedir"
    assert c.post(f"/panel/api/chats/{tel}/pedir-autorizacion", headers=H).status_code == 200
    assert botones[0][2] == ["acepto", "asesor"] and "aviso-de-privacidad" in proveedor.enviados[0][1]
    d = ver()
    assert d["autorizacion"]["estado"] == "pendiente" and d["ia_pausada"]
    # el cliente pulsa el boton con la IA en pausa: queda registrado y nadie contesta
    antes = len(proveedor.enviados)
    await main.procesar_mensaje(MensajeEntrante(telefono=tel, texto="Acepto", mensaje_id="w9", es_propio=False,
                                                tipo="interactive", contexto={"boton": "acepto"}))
    assert ver()["autorizacion"]["estado"] == "aceptada" and len(proveedor.enviados) == antes
    assert c.post(f"/panel/api/chats/{tel}/pedir-autorizacion", headers=H).status_code == 409
    # fuera de las 24 horas no se puede
    await chat_con_lead("5215500000010", "ana")
    async with memory.async_session() as s:
        conv = await s.get(memory.Conversacion, "5215500000010")
        conv.ultimo_entrante_en = memory.ahora() - timedelta(hours=25)
        await s.commit()
    assert c.post("/panel/api/chats/5215500000010/pedir-autorizacion", headers=H).status_code == 409
