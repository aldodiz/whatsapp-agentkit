"""Solo lectura: a que cuentas y negocio esta ligado el token. No imprime secretos."""
import os

import httpx

G = f"https://graph.facebook.com/{os.getenv('META_API_VERSION') or 'v25.0'}"
TOKEN = os.environ["META_ACCESS_TOKEN"]


def get(ruta, token=TOKEN):
    try:
        d = httpx.get(f"{G}/{ruta}", headers={"Authorization": f"Bearer {token}"}, timeout=45).json()
    except Exception as e:  # solo el tipo
        d = {"error": {"message": type(e).__name__}}
    return d


def error(d):
    return d.get("error", {}).get("message", "")[:120]


t = get(f"debug_token?input_token={TOKEN}").get("data", {})
print("token emitido:", t.get("issued_at"), "| tipo:", t.get("type"), "| valido:", t.get("is_valid"))
for s in t.get("granular_scopes", []):
    print("alcance:", s.get("scope"), "cuentas:", s.get("target_ids", "sin restriccion indicada"))
d = get("me/assigned_whatsapp_business_accounts?fields=id,name")
print("cuentas asignadas al usuario del token:", error(d) or [(x["id"], x.get("name")) for x in d.get("data", [])])
d = get("me?fields=id,name,business")
print("negocio del usuario:", error(d) or d.get("business"))
app = f"{t.get('app_id')}|{os.getenv('META_APP_SECRET', '')}"
d = get(f"{t.get('app_id')}?fields=name,owner_business", app)
print("negocio dueño de la app:", error(d) or d.get("owner_business"))
