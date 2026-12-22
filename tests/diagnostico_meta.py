"""
Diagnostico de la conexion con Meta. Solo lectura: no envia mensajes ni cambia nada.
Nunca imprime tokens ni secretos. Se corre dentro del contenedor.
"""
import json
import os
import sys

import httpx

E = os.environ.get
TOKEN = E("META_ACCESS_TOKEN", "")
PID = E("META_PHONE_NUMBER_ID", "")
G = f"https://graph.facebook.com/{E('META_API_VERSION') or 'v25.0'}"

for v in ("META_ACCESS_TOKEN", "META_PHONE_NUMBER_ID", "META_VERIFY_TOKEN", "META_APP_SECRET"):
    print(v, "definida" if E(v, "").strip() else "FALTA")
for v in ("EJECUTIVO_JUDITH_TELEFONO", "EJECUTIVO_EDUARDO_TELEFONO"):
    t = E(v, "")
    print(v, f"definida ({len(t)} caracteres, solo digitos={t.isdigit()}, empieza 52={t.startswith('52')})" if t else "FALTA")

local = f"http://127.0.0.1:{E('PORT') or '8000'}/webhook"
q = {"hub.mode": "subscribe", "hub.challenge": "12345"}
r = httpx.get(local, params={**q, "hub.verify_token": E("META_VERIFY_TOKEN", "")})
print("verificacion con token correcto:", r.status_code, "challenge ok" if r.text == "12345" else "challenge MAL")
r = httpx.get(local, params={**q, "hub.verify_token": "incorrecto"})
print("verificacion con token incorrecto:", r.status_code)
r = httpx.post(local, json={"object": "whatsapp_business_account", "entry": []})
print("POST sin firma:", r.status_code)
r = httpx.post(local, json={"entry": []}, headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
print("POST con firma falsa:", r.status_code)


def get(ruta, **params):
    try:
        r = httpx.get(f"{G}/{ruta}", params=params, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=20)
        d = r.json()
    except Exception as e:  # el mensaje podria traer la URL con el token: solo el tipo
        print(ruta.split("/")[-1], "error", type(e).__name__)
        return {}
    if "error" in d:
        print(ruta.split("/")[-1], "error de Meta:", d["error"].get("message", "")[:160])
        return {}
    return d


n = get(PID, fields="display_phone_number,verified_name,name_status,platform_type,webhook_configuration")
for k in ("verified_name", "name_status", "platform_type"):
    print(k, n.get(k))
print("webhook_configuration:", json.dumps(n.get("webhook_configuration")))

info = get("debug_token", input_token=TOKEN).get("data", {})
print("token valido:", info.get("is_valid"), "| expira:", info.get("expires_at"), "| app:", info.get("application"))
print("permisos:", info.get("scopes"))
wabas = {i for s in info.get("granular_scopes", []) if s.get("scope", "").startswith("whatsapp_business") for i in s.get("target_ids", [])}
# Opcional: el identificador de la WABA (no es secreto) como argumento
wabas |= set(sys.argv[1:])
if not wabas:
    # El token de usuario del sistema no lista la WABA en debug_token: se busca por otras vias
    wabas |= {x["id"] for x in get("me/assigned_whatsapp_business_accounts").get("data", [])}
if not wabas:
    for b in get("me/businesses").get("data", []):
        for via in ("owned_whatsapp_business_accounts", "client_whatsapp_business_accounts"):
            wabas |= {x["id"] for x in get(f"{b['id']}/{via}").get("data", [])}
if not wabas:
    w = get(PID, fields="whatsapp_business_account").get("whatsapp_business_account", {})
    wabas |= {w["id"]} if w.get("id") else set()
print("cuentas de WhatsApp encontradas:", len(wabas))
for w in sorted(wabas):
    nums = get(f"{w}/phone_numbers", fields="id").get("data", [])
    mio = any(x.get("id") == PID for x in nums)
    print(f"WABA ...{w[-4:]} contiene el 4062: {mio}")
    if not mio:
        continue
    for t in get(f"{w}/message_templates", fields="name,status,category,language", limit=100).get("data", []):
        print("plantilla:", t.get("name"), t.get("status"), t.get("category"), t.get("language"))
    for a in get(f"{w}/subscribed_apps").get("data", []):
        d = a.get("whatsapp_business_api_data", {})
        print("app suscrita:", d.get("name"), "| override:", bool(a.get("override_callback_uri")))
