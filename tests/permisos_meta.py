"""Solo lectura: que permisos tiene el usuario del token sobre la cuenta de WhatsApp."""
import os
import sys

import httpx

G = f"https://graph.facebook.com/{os.getenv('META_API_VERSION') or 'v25.0'}"
H = {"Authorization": f"Bearer {os.environ['META_ACCESS_TOKEN']}"}
waba = sys.argv[1]


def get(ruta):
    try:
        d = httpx.get(f"{G}/{ruta}", headers=H, timeout=45).json()
    except Exception as e:  # solo el tipo
        d = {"error": {"message": type(e).__name__}}
    if "error" in d:
        print(ruta.split("?")[0].split("/")[-1], "->", d["error"].get("message", "")[:150])
        return {}
    return d


yo = get("me?fields=id,name")
print("usuario del token:", yo.get("name"))
w = get(f"{waba}?fields=name,account_review_status,business_verification_status,ownership_type,owner_business_info,on_behalf_of_business_info,health_status")
for k in ("name", "account_review_status", "business_verification_status", "ownership_type", "on_behalf_of_business_info"):
    print(k, "=", w.get(k))
print("dueño:", w.get("owner_business_info"))
for e in w.get("health_status", {}).get("entities", []):
    print("salud:", e.get("entity_type"), e.get("can_send_message"), [x.get("error_description") for x in e.get("errors", [])])
negocio = (w.get("owner_business_info") or {}).get("id")
for u in get(f"{waba}/assigned_users?business={negocio}").get("data", []):
    print("asignado:", u.get("name"), u.get("tasks"), "<- token" if u.get("id") == yo.get("id") else "")
