# Carga de documentos a Google Drive

El ejecutivo pulsa **Pedir documentos** en el chat del panel, revisa el mensaje y lo envía.
El cliente abre su enlace (vence en 72 h, máximo 20 archivos de 10 MB) y sube PDF o fotos.
Cada cliente queda en su carpeta dentro de "Documentos de clientes". El servidor no guarda copia.

## Activarlo (una sola vez)
1. Usa una cuenta de Google de la empresa, con verificación en dos pasos.
2. En console.cloud.google.com: crea un proyecto y activa **Google Drive API**.
3. Google Auth Platform: público **Externo**, permiso `drive.file`, y **publica la app
   ("En producción")**. En modo "Prueba" el permiso caduca cada 7 días.
4. Clientes → crea un cliente OAuth tipo **Aplicación web** con URI de redireccionamiento
   `https://developers.google.com/oauthplayground`.
5. En ese OAuth Playground: engrane → *Use your own OAuth credentials*; permiso
   `https://www.googleapis.com/auth/drive.file`; autoriza con la cuenta y canjea el código.
   (Alternativa sin Playground: cliente de escritorio y `python scripts/conectar_drive.py`.)
6. En Railway: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`.

Sin esas tres variables el botón no aparece.

La app solo ve las carpetas y archivos que ella crea. Puedes compartir la carpeta raíz con el equipo.
A los 12 meses del último contacto (`RETENCION_MESES`), la carpeta del cliente se manda a la papelera
de Drive, que la elimina a los 30 días. Incluye lo que el equipo haya metido en esa carpeta a mano.
No alcanza a copias o archivos que hayan movido a otro lado: esos se borran a mano.
