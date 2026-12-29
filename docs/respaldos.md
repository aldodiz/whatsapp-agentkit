# Respaldos de la base

## Descargar (a diario)
Panel > **Accesos** > **Descargar respaldo**. Solo lo ve el administrador.

El archivo contiene datos de clientes: guárdalo en una computadora con disco cifrado.
No lo subas a GitHub ni lo mandes por chat o correo.

## Qué incluye
Mensajes, chats, leads, usuarios del panel, turno de reparto, consumo de la IA y consentimientos.

Los archivos descargados no se borran solos: elimina los que tengan más de 12 meses.

No incluye contraseñas, sesiones ni las fotos o audios (solo su referencia en WhatsApp,
que Meta borra con el tiempo).

## Restaurar
Solo sobre una base **nueva y vacía**, y antes de que el agente reciba mensajes en ella.

1. En Railway crea un PostgreSQL nuevo. No borres el anterior.
2. En una computadora con Python 3.11 y este repositorio:

       pip install -r requirements.txt
       DATABASE_URL="<URL pública de la base nueva>" python -m agent.respaldo restaurar respaldo.json

   La URL es `DATABASE_PUBLIC_URL` del servicio Postgres. Lleva la contraseña: no la compartas.
3. Apunta `DATABASE_URL` del agente a la base nueva y despliega.
4. En el panel, el administrador entra con `PANEL_ADMIN_KEY` (Primer acceso) y crea
   enlaces nuevos para los ejecutivos.

Si la base ya tiene chats o leads, el comando se detiene sin cambiar nada.
