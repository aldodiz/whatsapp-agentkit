"""Solo lectura: estado del numero y que cuentas/apps se ven. No imprime secretos."""
import os
import sys

import httpx

G = f"https://graph.facebook.com/{os.getenv('META_API_VERSION') or 'v25.0'}"
H = {"Authorization": f"Bearer {os.environ['META_ACCESS_TOKEN']}"}
PID, waba = os.environ["META_PHONE_NUMBER_ID"], sys.argv[1]
for ruta, campo in [(PID, "is_on_biz_app"), (PID, "status"), (PID, "platform_type"), (PID, "code_verification_status"),
                    (PID, "account_mode"), (PID, "health_status"), (waba, "primary_funding_id"), (waba, "currency")]:
    try:
        d = httpx.get(f"{G}/{ruta}?fields={campo}", headers=H, timeout=45).json()
    except Exception as e:  # solo el tipo
        d = {"error": {"message": type(e).__name__}}
    if "error" in d:
        print(campo, "-> error:", d["error"].get("message", "")[:110])
    elif campo == "health_status":
        for x in d.get(campo, {}).get("entities", []):
            print("salud:", x.get("entity_type"), x.get("can_send_message"),
                  [e.get("error_description") for e in x.get("errors", [])], x.get("additional_info"))
    else:
        print(campo, "=", d.get(campo))
