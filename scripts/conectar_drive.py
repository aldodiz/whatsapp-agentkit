"""
Obtiene GOOGLE_REFRESH_TOKEN. Se corre UNA vez, en tu computadora (ver docs/documentos.md):
    python scripts/conectar_drive.py
"""

import getpass
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

PUERTO = 8765
REGRESO = f"http://127.0.0.1:{PUERTO}"


def main():
    cliente = input("Client ID: ").strip()
    secreto = getpass.getpass("Client secret: ").strip()
    estado = secrets.token_urlsafe(16)
    recibido = {}

    class Regreso(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if q.get("state") == [estado]:
                recibido["code"] = (q.get("code") or [""])[0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Listo. Puedes cerrar esta ventana.")

        def log_message(self, *_):
            pass

    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": cliente, "redirect_uri": REGRESO, "response_type": "code", "state": estado,
        "scope": "https://www.googleapis.com/auth/drive.file", "access_type": "offline", "prompt": "consent",
    })
    print("Abre esta direccion si no se abre sola:\n" + url)
    servidor = HTTPServer(("127.0.0.1", PUERTO), Regreso)
    webbrowser.open(url)
    while "code" not in recibido:
        servidor.handle_request()
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": cliente, "client_secret": secreto, "code": recibido["code"],
        "grant_type": "authorization_code", "redirect_uri": REGRESO,
    })
    token = r.json().get("refresh_token")
    if not token:
        raise SystemExit(f"Google no dio el permiso ({r.status_code}).")
    print("\nGuarda esto como GOOGLE_REFRESH_TOKEN en Railway (no lo compartas):\n" + token)


if __name__ == "__main__":
    main()
