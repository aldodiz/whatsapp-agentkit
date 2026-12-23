"""Solo lectura: variable activa, datos de la app, apps suscritas y cuentas. No imprime secretos."""
import os
import sys
import time

import httpx

G = f"https://graph.facebook.com/{os.getenv('META_API_VERSION') or 'v25.0'}"
TOKEN = os.environ["META_ACCESS_TOKEN"]
waba = sys.argv[1]


def get(ruta, token=TOKEN):
    try:
        d = httpx.get(f"{G}/{ruta}", headers={"Authorization": f"Bearer {token}"}, timeout=60).json()
    except Exception as e:  # solo el tipo
        d = {"error": {"message": type(e).__name__}}
    return d


def ver(d, campo=None):
    if "error" in d:
        return "error: " + d["error"].get("message", "")[:140]
    return d.get(campo) if campo else d


print("META_MESSAGING_ACCOUNT_ID activa:", os.getenv("META_MESSAGING_ACCOUNT_ID") or "NO",
      "| servicio arrancado (UTC):", time.strftime("%H:%M:%S", time.gmtime(os.stat("/proc/1").st_mtime)))
app_id = get(f"debug_token?input_token={TOKEN}")["data"]["app_id"]
app = f"{app_id}|{os.getenv('META_APP_SECRET', '')}"
print("app:", app_id, ver(get(f"{app_id}?fields=name", app), "name"))
for campo in ("business", "owner_business", "privacy_policy_url", "app_type"):
    print("app", campo, "=", ver(get(f"{app_id}?fields={campo}", app), campo))
d = get(f"{waba}/subscribed_apps?limit=10")
print("apps suscritas:", ver(d) if "error" in d else [a.get("whatsapp_business_api_data", {}).get("name") for a in d.get("data", [])])
for via in ("owned_whatsapp_business_accounts", "client_whatsapp_business_accounts"):
    d = get(f"690606096922353/{via}?fields=id,name,currency")
    print(via, ver(d) if "error" in d else d.get("data"))
