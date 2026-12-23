"""
Prueba un segundo token (META_ACCESS_TOKEN_DIAGNOSTICO) sin tocar el que usa el agente.
    python diag_token.py revisar          solo lectura
    python diag_token.py enviar           UN mensaje al primer numero de NUMEROS_PRUEBA
No imprime tokens, secretos ni numeros. "enviar" requiere autorizacion del dueño.
"""
import os
import re
import sys

import httpx

G = f"https://graph.facebook.com/{os.getenv('META_API_VERSION') or 'v25.0'}"
TOKEN = os.getenv("META_ACCESS_TOKEN_DIAGNOSTICO", "").strip()
PID = os.environ["META_PHONE_NUMBER_ID"]
WABA = "4496968803886687"


def pedir(metodo, ruta, cuerpo=None):
    try:
        r = httpx.request(metodo, f"{G}/{ruta}", json=cuerpo, timeout=60,
                          headers={"Authorization": f"Bearer {TOKEN}"})
        return r.status_code, r.json()
    except Exception as e:  # solo el tipo: el detalle podria traer la URL
        return 0, {"error": {"message": type(e).__name__}}


def error(d):
    e = d.get("error")
    return f"error {e.get('code')}/{e.get('error_subcode')}: {e.get('message', '')[:140]}" if e else ""


if not TOKEN:
    sys.exit("META_ACCESS_TOKEN_DIAGNOSTICO no esta en el servicio (falta agregarla o hacer Deploy)")
print("es el mismo que META_ACCESS_TOKEN:", TOKEN == os.getenv("META_ACCESS_TOKEN", "").strip())

if sys.argv[1] == "revisar":
    _, d = pedir("GET", f"debug_token?input_token={TOKEN}")
    t = d.get("data", {})
    print(error(d) or f"valido: {t.get('is_valid')} | tipo: {t.get('type')} | app: {t.get('app_id')} {t.get('application')}")
    print("permisos:", t.get("scopes"))
    for s in t.get("granular_scopes", []):
        print("alcance:", s.get("scope"), s.get("target_ids", "sin restriccion indicada"))
    _, d = pedir("GET", "me/assigned_whatsapp_business_accounts?fields=id,name")
    print("cuentas asignadas:", error(d) or [(x["id"], x.get("name")) for x in d.get("data", [])])
    _, d = pedir("GET", f"{WABA}/phone_numbers?fields=id")
    print("ve el numero en la cuenta:", error(d) or PID in {x["id"] for x in d.get("data", [])})
elif sys.argv[1] == "enviar":
    primero = re.sub(r"\D", "", re.split(r"[,;]", os.getenv("NUMEROS_PRUEBA", ""))[0])[-10:]
    if len(primero) != 10:
        sys.exit("NUMEROS_PRUEBA sin numero valido: no se envia")
    codigo, d = pedir("POST", f"{PID}/messages", {
        "messaging_product": "whatsapp", "to": "521" + primero, "type": "text",
        "text": {"body": "Prueba de diagnóstico de Capital Palh."}})
    print("envio:", codigo, error(d) or "aceptado por Meta")
