"""
Conecta o desconecta el webhook de Meta para este agente. Se corre dentro del contenedor:
    python webhook_meta.py estado|conectar|desconectar <ID_DE_LA_WABA>
Solo afecta a nuestra app. No envia mensajes ni imprime tokens ni secretos.
"""
import json
import os
import re
import sys

import httpx

E = os.environ.get
accion, waba = sys.argv[1], sys.argv[2]
TOKEN, PID = E("META_ACCESS_TOKEN", ""), E("META_PHONE_NUMBER_ID", "")
G = f"https://graph.facebook.com/{E('META_API_VERSION') or 'v25.0'}"


def pedir(metodo, ruta, token=None, data=None):
    r = httpx.request(metodo, f"{G}/{ruta}", data=data, timeout=30,
                      headers={"Authorization": f"Bearer {token or TOKEN}"})
    d = r.json()
    if "error" in d:
        sys.exit(f"Meta rechazo {metodo} {ruta.split('/')[-1]}: {d['error'].get('message', '')[:200]}")
    return d


def salir_si(condicion, motivo):
    if condicion:
        sys.exit("NO SE CONECTA: " + motivo)


yo = pedir("GET", f"debug_token?input_token={TOKEN}")["data"]
app_id, app_token = yo["app_id"], f"{yo['app_id']}|{E('META_APP_SECRET', '')}"


def estado():
    for s in pedir("GET", f"{app_id}/subscriptions", app_token).get("data", []):
        print("webhook de la app:", s.get("object"), s.get("callback_url"), "activo:", s.get("active"),
              "campos:", [f.get("name") for f in s.get("fields", [])])
    for a in pedir("GET", f"{waba}/subscribed_apps").get("data", []):
        d = a.get("whatsapp_business_api_data", {})
        print("app suscrita a la cuenta:", d.get("name"), "| es la nuestra:", d.get("id") == app_id)


if accion == "conectar":
    url = f"https://{E('RAILWAY_PUBLIC_DOMAIN')}/webhook"
    salud = httpx.get(f"http://127.0.0.1:{E('PORT') or '8000'}/", timeout=10).json()
    salir_si(salud.get("status") != "ok", "el servidor no esta ok")
    salir_si(not salud.get("modo_prueba", {}).get("numeros_permitidos"), "modo de prueba sin numero valido")
    prueba = {re.sub(r"\D", "", n)[-10:] for n in re.split(r"[,;]", E("NUMEROS_PRUEBA", ""))}
    ejecutivos = {E(f"EJECUTIVO_{n}_TELEFONO", "")[-10:] for n in ("JUDITH", "EDUARDO")}
    salir_si(prueba & ejecutivos, "el numero de prueba es de un ejecutivo")
    salir_si(PID not in {n["id"] for n in pedir("GET", f"{waba}/phone_numbers?fields=id")["data"]},
             "esa cuenta no contiene el numero del agente")
    previos = [s for s in pedir("GET", f"{app_id}/subscriptions", app_token).get("data", [])
               if s.get("object") == "whatsapp_business_account" and s.get("callback_url") != url]
    salir_si(previos, "la app ya tiene otro webhook configurado")
    print("webhook de la app:", pedir("POST", f"{app_id}/subscriptions", app_token, {
        "object": "whatsapp_business_account", "callback_url": url,
        "verify_token": E("META_VERIFY_TOKEN", ""), "fields": "messages"}))
    print("suscripcion a la cuenta:", pedir("POST", f"{waba}/subscribed_apps"))
elif accion == "desconectar":
    print("desuscribir nuestra app:", pedir("DELETE", f"{waba}/subscribed_apps"))
estado()
