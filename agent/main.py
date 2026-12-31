# agent/main.py — Servidor FastAPI + Webhook de WhatsApp
# Generado por AgentKit

"""
Servidor principal del agente.
Funciona con la capa de providers (hoy: Meta Cloud API).
"""

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from agent import adjuntos, consumo, modo_prueba, privacidad, routing, tools
from agent.brain import aviso_privacidad, generar_respuesta, obtener_mensaje_error, textos_de_saludo
from agent.comandos import manejar_mensaje_ejecutivo
from agent.documentos import configurar_documentos
from agent.contexto import construir_contexto
from agent.reasignacion import bucle_reasignacion
from agent.memory import (
    guardar_mensaje,
    ia_pausada,
    inicializar_db,
    liberar_evento,
    limpiar_eventos_viejos,
    marcar_evento_procesado,
    obtener_historial,
    pausar_ia,
    registrar_entrante,
)
from agent.notify import notificar_ejecutivo
from agent.panel import configurar_panel
from agent.panel.auth import asegurar_admin
from agent.registros import proteger_registros
from agent.providers import obtener_proveedor
from agent.providers.base import MensajeEntrante

load_dotenv()

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("agentkit")
# En desarrollo queremos el detalle de NUESTRO agente, no el de las librerias.
# Poner el nivel raiz en DEBUG llena la terminal de ruido de aiosqlite y httpx
# y hace imposible leer lo que hizo el agente.
logger.setLevel(logging.DEBUG if ENVIRONMENT == "development" else logging.INFO)

PORT = int(os.getenv("PORT", "8000"))

# Un candado por numero de telefono. En WhatsApp es normal que alguien mande "hola" y
# medio segundo despues la pregunta de verdad: sin esto los dos mensajes se procesarian
# en paralelo, los dos leerian el mismo historial y las escrituras quedarian intercaladas.
_candados: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

# Si la configuracion esta mal, guardamos el error y lo mostramos en el health check,
# en vez de reventar en el import y dejar a Railway reiniciando el contenedor a ciegas.
proveedor = None
error_configuracion: str | None = None
try:
    proveedor = obtener_proveedor()
except Exception as e:  # noqa: BLE001 — cualquier problema de configuracion
    error_configuracion = str(e)

# Resultado del chequeo de credenciales que se hace al arrancar. Se expone en el health
# check: que el servidor conteste no significa que el agente pueda responder por WhatsApp.
estado_proveedor: dict = {"ok": None, "detalle": "sin verificar"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Prepara la base de datos y chequea el proveedor al arrancar."""
    proteger_registros()
    await inicializar_db()
    await asegurar_admin()
    await limpiar_eventos_viejos()
    logger.info("Base de datos lista")
    logger.info(f"Servidor AgentKit escuchando en el puerto {PORT}")

    global estado_proveedor
    if proveedor is not None:
        logger.info(f"Proveedor de WhatsApp: {proveedor.__class__.__name__}")
        ok, detalle = await proveedor.verificar_conexion()
        estado_proveedor = {"ok": ok, "detalle": detalle}
        logger.info(f"Conexion con el proveedor: {'OK' if ok else 'ERROR'} — {detalle}")
    else:
        logger.error(f"Proveedor de WhatsApp NO configurado: {error_configuracion}")

    if modo_prueba.activo():
        logger.warning(
            f"MODO DE PRUEBA activo: solo se atiende a {len(modo_prueba.numeros_permitidos())} numero(s)"
        )

    tools.configurar_proveedor(proveedor)
    tarea_reasignacion = asyncio.create_task(bucle_reasignacion(proveedor))
    tarea_borrado = asyncio.create_task(privacidad.bucle_borrado())

    yield

    tarea_borrado.cancel()
    tarea_reasignacion.cancel()
    try:
        await tarea_reasignacion
    except asyncio.CancelledError:
        pass


app = FastAPI(title="AgentKit — WhatsApp AI Agent", version="2.0.0", lifespan=lifespan)
configurar_panel(app, proveedor)
configurar_documentos(app)


@app.get("/")
async def health_check():
    """Endpoint de salud para Railway y monitoreo."""
    if error_configuracion:
        return {"status": "error", "service": "agentkit", "detalle": error_configuracion}

    # Se responde 200 aunque las credenciales esten mal, para que Railway no marque el
    # deploy como caido y puedas leer el diagnostico. El detalle esta en el cuerpo.
    estado = {
        "status": "ok" if estado_proveedor["ok"] else "degradado",
        "service": "agentkit",
        "proveedor": proveedor.__class__.__name__ if proveedor else None,
        "conexion": estado_proveedor,
    }
    if modo_prueba.activo():
        # Solo la cantidad: esta pagina es publica
        estado["modo_prueba"] = {"numeros_permitidos": len(modo_prueba.numeros_permitidos())}
    return estado


@app.get("/webhook")
async def webhook_verificacion(request: Request):
    """Verificacion GET del webhook. La pide Meta la primera vez."""
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    respuesta = await proveedor.validar_webhook(request)
    if respuesta is not None:
        return PlainTextResponse(respuesta)

    # Meta pide un 403 cuando manda hub.mode=subscribe y el verify_token no coincide.
    # Devolverle 200 le hace creer que la URL quedo verificada cuando no es cierto.
    if request.query_params.get("hub.mode") == "subscribe":
        raise HTTPException(status_code=403, detail="Verify token incorrecto")

    return {"status": "ok"}


@app.post("/webhook")
async def webhook_handler(request: Request, tareas: BackgroundTasks):
    """
    Recibe los mensajes de WhatsApp.

    Contesta 200 de inmediato y procesa el mensaje en segundo plano.

    Esto NO es un detalle de estilo. Los proveedores esperan un 2xx en unos 5 segundos y,
    si no lo reciben, reintentan el mismo evento hasta 7 veces. Como llamar a Claude tarda
    mas que eso, procesar antes de contestar hace que el cliente reciba la misma respuesta
    repetida. Por eso: responder primero, trabajar despues.
    """
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    if not await proveedor.verificar_firma(request):
        raise HTTPException(status_code=401, detail="Firma del webhook invalida")

    try:
        mensajes = await proveedor.parsear_webhook(request)
    except Exception as e:  # noqa: BLE001
        # Un payload raro no debe hacer que el proveedor reintente para siempre
        logger.error(f"No se pudo leer el webhook: {e}")
        return {"status": "ignorado"}

    encolados = 0
    for msg in mensajes:
        if msg.es_propio or not msg.texto.strip():
            continue

        solo_guardar = modo_prueba.debe_ignorar(msg.telefono)
        if solo_guardar and routing.buscar_ejecutivo_por_telefono(msg.telefono) is not None:
            continue  # un ejecutivo fuera de la prueba no es un cliente: no se guarda

        # La entrega es "al menos una vez": el mismo evento puede llegar dos veces
        evento_id = msg.contexto.get("evento_id") or msg.mensaje_id
        if evento_id and not await marcar_evento_procesado(evento_id):
            logger.info(f"Evento repetido, se ignora: {evento_id}")
            continue

        if solo_guardar:
            # Sin numero ni texto en los registros: es de alguien fuera de la prueba
            logger.info("Modo de prueba: mensaje guardado en el panel sin responder")
            tareas.add_task(guardar_sin_responder, msg)
            continue

        logger.info(f"Mensaje de {msg.telefono} (tipo {msg.tipo})")
        tareas.add_task(procesar_mensaje, msg)
        encolados += 1

    return {"status": "ok", "encolados": encolados}


async def registrar_y_guardar(msg: MensajeEntrante):
    """Anota la conversacion y el mensaje del cliente para que se vean en el panel."""
    await registrar_entrante(msg.telefono, msg.nombre, msg.enviado_en)
    await guardar_mensaje(
        msg.telefono, "user", msg.texto, wamid=msg.mensaje_id or None,
        tipo=msg.tipo, media_id=msg.media_id or None,
    )


async def guardar_sin_responder(msg: MensajeEntrante):
    """Modo de prueba: el mensaje queda en el panel, sin IA, respuesta ni avisos."""
    async with _candados[msg.telefono]:
        try:
            await registrar_y_guardar(msg)
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo guardar un mensaje en modo de prueba")
            await liberar_evento(msg.contexto.get("evento_id") or msg.mensaje_id)


async def responder_fijo(
    msg: MensajeEntrante, texto: str, evento_id: str, para_ia: bool = True, botones: list | None = None
) -> bool:
    """Manda un texto del sistema (no de la IA) y lo deja en el panel."""
    if botones:
        enviado = await proveedor.enviar_botones(msg.telefono, texto, botones, msg.contexto)
    else:
        enviado = await proveedor.enviar_mensaje(msg.telefono, texto, msg.contexto)
    if not enviado:
        await liberar_evento(evento_id)
        return False
    await guardar_mensaje(msg.telefono, "assistant", texto, para_ia=para_ia)
    return True


async def pasar_a_persona(msg: MensajeEntrante, evento_id: str):
    """ASESOR: solicitud sin datos financieros, aviso al ejecutivo e IA en pausa."""
    lead, ejecutivo = await privacidad.pasar_a_asesor(msg.telefono, msg.nombre)
    if await responder_fijo(msg, privacidad.CONFIRMA_ASESOR, evento_id):
        await pausar_ia(msg.telefono, True)
    if ejecutivo is not None:
        await notificar_ejecutivo(lead, ejecutivo, proveedor)


async def pedir_autorizacion(msg: MensajeEntrante, evento_id: str):
    """Texto de consentimiento con botones, justo antes del primer dato financiero."""
    aviso, _ = aviso_privacidad()
    if not aviso:
        logger.error("Falta aviso_privacidad en config/prompts.yaml")
        return
    texto = privacidad.RECORDATORIO if await privacidad.aviso_enviado(msg.telefono, aviso) else aviso
    await responder_fijo(msg, texto, evento_id, botones=privacidad.BOTONES)


async def registrar_si_acepta(msg: MensajeEntrante) -> bool:
    """Guarda la autorizacion si responde "Acepto" y antes se le mostro el texto."""
    if not (msg.contexto.get("boton") == "acepto" or privacidad.es_aceptacion(msg.texto)):
        return False
    aviso, version = aviso_privacidad()
    if not await privacidad.aviso_enviado(msg.telefono, aviso):
        return False
    if msg.contexto.get("boton") == "acepto":
        version = f"{version} boton"
    await privacidad.registrar_aceptacion(msg.telefono, version)
    return True


async def atender_sin_consentimiento(msg: MensajeEntrante, evento_id: str) -> bool:
    """
    Primer contacto y autorizacion. Retorna True si la IA puede contestar este mensaje
    (sin permiso para datos financieros mientras no haya "Acepto").
    """
    aviso, _ = aviso_privacidad()
    saludo, corto = textos_de_saludo()
    if await registrar_si_acepta(msg):
        return True
    if privacidad.pide_asesor(msg.texto):
        if not await privacidad.saludado(msg.telefono, corto):  # el aviso va tambien si pide persona
            await responder_fijo(msg, f"{saludo}\n\n{corto}", evento_id)
        await pasar_a_persona(msg, evento_id)
        return False
    pendiente = await privacidad.ultimo_de_la_ia(msg.telefono) in (
        aviso, privacidad.RECORDATORIO, privacidad.FALTA_LA_PALABRA)
    if pendiente and privacidad.parece_un_si(msg.texto, msg.tipo):
        await responder_fijo(msg, privacidad.FALTA_LA_PALABRA, evento_id, botones=privacidad.BOTONES)
        return False
    nuevo = not await privacidad.saludado(msg.telefono, corto)
    financiero = privacidad.trae_dato_financiero(msg.texto)
    if nuevo:
        solo = privacidad.solo_saluda(msg.texto) or msg.tipo != "text"
        pregunta = " ¿En qué te ayudo?" if solo else ""
        if not await responder_fijo(msg, f"{saludo}{pregunta}\n\n{corto}", evento_id):
            return False
        if solo:
            return False
    if financiero:  # no se manda a la IA sin autorizacion
        await pedir_autorizacion(msg, evento_id)
        return False
    return True


async def procesar_mensaje(msg: MensajeEntrante):
    """
    Genera la respuesta y la manda de vuelta. Corre fuera del ciclo del webhook.

    Se toma un candado por telefono: dos mensajes seguidos del mismo cliente se
    atienden en orden, no en paralelo, para que el historial no se mezcle.
    """
    evento_id = msg.contexto.get("evento_id") or msg.mensaje_id

    async with _candados[msg.telefono]:
        try:
            ejecutivo = routing.buscar_ejecutivo_por_telefono(msg.telefono)
            if ejecutivo is not None:
                # Un ejecutivo escribiendo: se interpreta como comando, NO va a Claude.
                respuesta = await manejar_mensaje_ejecutivo(ejecutivo, msg.texto)
                if not await proveedor.enviar_mensaje(msg.telefono, respuesta, msg.contexto):
                    await liberar_evento(evento_id)
                return

            # Lo que escribe el cliente se guarda siempre: el panel debe mostrarlo
            # aunque la IA este pausada o falle.
            await registrar_y_guardar(msg)
            # La negativa se registra aunque una persona tenga el chat
            if privacidad.rechaza_publicidad(msg.texto):
                await privacidad.registrar_no_publicidad(msg.telefono)
            # El "Acepto" se registra aunque el chat lo tenga una persona (ella pudo pedirlo)
            if await ia_pausada(msg.telefono):
                await registrar_si_acepta(msg)
                return
            if privacidad.solo_rechaza_publicidad(msg.texto):
                await responder_fijo(msg, privacidad.CONFIRMA_NO_PUBLICIDAD, evento_id)
                return

            # El boton "Hablar con asesor" vale tambien despues de haber aceptado
            if msg.contexto.get("boton") == "asesor":
                await pasar_a_persona(msg, evento_id)
                return

            sin_permiso = privacidad.pide_consentimiento() and not await privacidad.ha_aceptado(msg.telefono)
            if sin_permiso:
                if not await atender_sin_consentimiento(msg, evento_id):
                    return
                sin_permiso = not await privacidad.ha_aceptado(msg.telefono)

            respuesta_fija = adjuntos.respuesta_para(msg.tipo)
            if respuesta_fija:
                if await adjuntos.ya_avisado(msg.telefono, respuesta_fija):
                    return  # varias fotos seguidas: un solo aviso
                respuesta, es_respuesta_real = respuesta_fija, True
            elif await consumo.limite_alcanzado(msg.telefono):
                # Tope de gasto: un solo aviso al dia y ninguna llamada a Claude
                respuesta, es_respuesta_real = consumo.AVISO_LIMITE, False
                if await adjuntos.ya_avisado(msg.telefono, respuesta, minutos=24 * 60):
                    return
                logger.warning("Tope de uso de IA alcanzado: se avisa y no se llama a Claude")
            else:
                # Se excluye el mensaje actual: brain.py lo agrega al final.
                historial = await obtener_historial(msg.telefono, excluir_wamid=msg.mensaje_id)
                contexto = await construir_contexto(msg.telefono)
                if sin_permiso:
                    historial = [
                        {**m, "content": privacidad.OMITIDO}
                        if m["role"] == "user" and privacidad.trae_dato_financiero(m["content"]) else m
                        for m in historial
                    ]
                    contexto = f"{contexto}\n{privacidad.SIN_AUTORIZACION}"
                respuesta, es_respuesta_real = await generar_respuesta(
                    msg.texto, historial, telefono=msg.telefono, contexto_extra=contexto
                )

            # Un ejecutivo pudo tomar el chat mientras la IA redactaba
            if await ia_pausada(msg.telefono):
                logger.info(f"Chat {msg.telefono} tomado por una persona: se descarta la respuesta de la IA")
                return

            if sin_permiso and es_respuesta_real and not respuesta_fija and (
                privacidad.MARCA in respuesta or privacidad.pregunta_financiera(respuesta)
            ):
                await pedir_autorizacion(msg, evento_id)
                return

            if not await proveedor.enviar_mensaje(msg.telefono, respuesta, msg.contexto):
                # El evento se marco como procesado ANTES de llegar hasta aca. Si el envio
                # fallo, hay que soltarlo para que un reintento no se descarte por duplicado.
                logger.error(f"No se pudo enviar la respuesta a {msg.telefono}; se libera el evento")
                await liberar_evento(evento_id)
                return

            # Los avisos tecnicos se muestran en el panel pero no entran al contexto de la IA
            await guardar_mensaje(msg.telefono, "assistant", respuesta, para_ia=es_respuesta_real)
            logger.info(f"Respuesta enviada a {msg.telefono}")

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error procesando el mensaje de {msg.telefono}: {e}")
            await liberar_evento(evento_id)
            try:
                if not await ia_pausada(msg.telefono):
                    await proveedor.enviar_mensaje(msg.telefono, obtener_mensaje_error(), msg.contexto)
            except Exception:  # noqa: BLE001
                logger.error("Tampoco se pudo avisarle al cliente del error")
