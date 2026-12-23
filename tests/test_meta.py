# Parseo del webhook de Meta, firma y notificaciones
import hashlib
import hmac
import json

from agent import notify
from agent.providers.meta import ProveedorMeta


class FakeRequest:
    def __init__(self, cuerpo: dict, headers: dict | None = None, query: dict | None = None):
        self._raw = json.dumps(cuerpo).encode()
        self.headers = headers or {}
        self.query_params = query or {}

    async def json(self):
        return json.loads(self._raw)

    async def body(self):
        return self._raw


PAYLOAD = {
    "entry": [
        {
            "changes": [
                {
                    "value": {
                        "messages": [
                            {"from": "5215512345678", "id": "wamid.A", "type": "text", "text": {"body": "Hola"}},
                            {"from": "5215512345678", "id": "wamid.B", "type": "image"},
                        ]
                    }
                }
            ]
        }
    ]
}


async def test_parsea_texto_y_adjuntos():
    msgs = await ProveedorMeta().parsear_webhook(FakeRequest(PAYLOAD))
    assert [(m.tipo, m.texto) for m in msgs] == [("text", "Hola"), ("image", "[Imagen]")]
    m = msgs[0]
    assert (m.telefono, m.texto, m.mensaje_id, m.es_propio) == ("5215512345678", "Hola", "wamid.A", False)
    assert m.contexto["evento_id"] == "wamid.A"


async def test_webhook_de_estados_no_genera_mensajes():
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "read"}]}}]}]}
    assert await ProveedorMeta().parsear_webhook(FakeRequest(payload)) == []


async def test_firma_valida_e_invalida(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "secreto")
    p = ProveedorMeta()
    req = FakeRequest(PAYLOAD)
    buena = "sha256=" + hmac.new(b"secreto", req._raw, hashlib.sha256).hexdigest()
    assert await p.verificar_firma(FakeRequest(PAYLOAD, {"X-Hub-Signature-256": buena})) is True
    assert await p.verificar_firma(FakeRequest(PAYLOAD, {"X-Hub-Signature-256": "sha256=00"})) is False
    assert await p.verificar_firma(FakeRequest(PAYLOAD)) is False


async def test_verificacion_get_del_webhook(monkeypatch):
    monkeypatch.setenv("META_VERIFY_TOKEN", "tok")
    p = ProveedorMeta()
    ok = FakeRequest({}, query={"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "123"})
    mal = FakeRequest({}, query={"hub.mode": "subscribe", "hub.verify_token": "otro", "hub.challenge": "123"})
    assert await p.validar_webhook(ok) == "123"
    assert await p.validar_webhook(mal) is None


LEAD = {
    "id": 7, "telefono_cliente": "5215599990000", "producto": "pyme", "nombre": "Luis\nPerez",
    "temperatura": "caliente", "datos": {"giro": "taller", "monto": 500000}, "resumen": "Quiere\ncapital",
    "fuera_de_zona": True,
}


def test_parametros_de_plantilla_sin_saltos_de_linea():
    params = notify.parametros_plantilla(LEAD)
    assert len(params) == 6
    assert params[0] == "Luis Perez"
    assert "wa.me" not in params[4] and params[5] == "7"
    assert all("\n" not in p for p in params)
    assert "FUERA DE ZONA" in params[3] and "giro: taller" in params[3]


class ProveedorFalso:
    def __init__(self, plantilla_ok=True):
        self.plantilla_ok, self.llamadas = plantilla_ok, []

    async def enviar_plantilla(self, tel, nombre, idioma, params):
        self.llamadas.append(("plantilla", tel, nombre, idioma, params))
        return self.plantilla_ok

    async def enviar_mensaje(self, tel, texto, contexto=None):
        self.llamadas.append(("texto", tel, texto))
        return True


EJEC = {"id": "ana", "nombre": "Ana", "telefono": "5215511111111"}


async def test_notifica_con_plantilla_si_esta_configurada(monkeypatch):
    monkeypatch.setenv("NOTIFY_DRY_RUN", "0")
    monkeypatch.setenv("META_TEMPLATE_NUEVO_LEAD", "nuevo_lead")
    monkeypatch.delenv("META_TEMPLATE_LANG", raising=False)
    p = ProveedorFalso()
    assert await notify.notificar_ejecutivo(LEAD, EJEC, p) is True
    assert p.llamadas[0][:4] == ("plantilla", "5215511111111", "nuevo_lead", "es_MX")


async def test_sin_plantilla_cae_a_texto_libre(monkeypatch):
    monkeypatch.setenv("NOTIFY_DRY_RUN", "0")
    monkeypatch.delenv("META_TEMPLATE_NUEVO_LEAD", raising=False)
    p = ProveedorFalso()
    assert await notify.notificar_ejecutivo(LEAD, EJEC, p) is True
    assert p.llamadas[0][0] == "texto" and "#7" in p.llamadas[0][2]


async def test_plantilla_que_falla_cae_a_texto_libre(monkeypatch):
    monkeypatch.setenv("NOTIFY_DRY_RUN", "0")
    monkeypatch.setenv("META_TEMPLATE_NUEVO_LEAD", "nuevo_lead")
    p = ProveedorFalso(plantilla_ok=False)
    assert await notify.notificar_ejecutivo(LEAD, EJEC, p) is True
    assert [c[0] for c in p.llamadas] == ["plantilla", "texto"]


def test_cuenta_de_mensajeria_solo_si_esta_configurada(monkeypatch):
    p = ProveedorMeta()
    monkeypatch.setenv("META_MESSAGING_ACCOUNT_ID", "")
    assert "messaging_account_id" not in p._cuerpo({"to": "1"})
    monkeypatch.setenv("META_MESSAGING_ACCOUNT_ID", " 123 ")
    assert p._cuerpo({"to": "1"}) == {"messaging_product": "whatsapp", "to": "1", "messaging_account_id": "123"}
