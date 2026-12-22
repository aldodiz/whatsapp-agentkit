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

from agent import cola, embudo, formularios, leads, nutricion, routing, tools
from agent.brain import generar_respuesta, obtener_mensaje_error
from agent.comandos import manejar_mensaje_ejecutivo
from agent.contexto import construir_contexto
from agent.reasignacion import bucle_reasignacion
from agent.memory import (
    inicializar_db,
    liberar_evento,
    limpiar_eventos_viejos,
    obtener_historial,
)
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

# Referencias a las tareas que se retoman al arrancar (sin ellas asyncio podria descartarlas)
_tareas_retomadas: set[asyncio.Task] = set()

AVISO_SOLO_TEXTO = (
    "Por ahora solo puedo leer mensajes de texto. ¿Me lo escribes, por favor?"
)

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
    await inicializar_db()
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

    tools.configurar_proveedor(proveedor)
    await retomar_pendientes()
    tareas_fondo = [
        asyncio.create_task(bucle_reasignacion(proveedor)),
        asyncio.create_task(formularios.bucle_embudo(proveedor)),
    ]

    yield

    for tarea in tareas_fondo:
        tarea.cancel()
    await asyncio.gather(*tareas_fondo, return_exceptions=True)


async def retomar_pendientes() -> int:
    """Vuelve a procesar lo que quedo sin contestar antes de un reinicio."""
    if proveedor is None:
        return 0
    mensajes = await cola.pendientes()
    for msg in mensajes:
        tarea = asyncio.create_task(procesar_mensaje(msg))
        _tareas_retomadas.add(tarea)
        tarea.add_done_callback(_tareas_retomadas.discard)
    if mensajes:
        logger.info(f"Se retoman {len(mensajes)} mensajes sin contestar")
    return len(mensajes)


app = FastAPI(title="AgentKit — WhatsApp AI Agent", version="2.0.0", lifespan=lifespan)


@app.get("/")
async def health_check():
    """Endpoint de salud para Railway y monitoreo."""
    if error_configuracion:
        return {"status": "error", "service": "agentkit", "detalle": error_configuracion}

    # Se responde 200 aunque las credenciales esten mal, para que Railway no marque el
    # deploy como caido y puedas leer el diagnostico. El detalle esta en el cuerpo.
    return {
        "status": "ok" if estado_proveedor["ok"] else "degradado",
        "service": "agentkit",
        "proveedor": proveedor.__class__.__name__ if proveedor else None,
        "conexion": estado_proveedor,
    }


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

    # La pagina de Facebook (Lead Ads) y WhatsApp llegan a la misma URL
    try:
        cuerpo = await request.json()
        es_pagina = cuerpo.get("object") == "page"
        ids = formularios.extraer_leadgen_ids(cuerpo) if es_pagina else []
    except Exception as e:  # noqa: BLE001
        logger.error(f"No se pudo leer el webhook: {e}")
        return {"status": "ignorado"}
    if es_pagina:
        nuevos = 0
        for leadgen_id in ids:
            if await formularios.encolar(leadgen_id):
                tareas.add_task(formularios.procesar, leadgen_id)
                nuevos += 1
        return {"status": "ok", "encolados": nuevos}

    try:
        mensajes = await proveedor.parsear_webhook(request)
    except Exception as e:  # noqa: BLE001
        # Un payload raro no debe hacer que el proveedor reintente para siempre
        logger.error(f"No se pudo leer el webhook: {e}")
        return {"status": "ignorado"}

    encolados = 0
    for msg in mensajes:
        if msg.es_propio or not (msg.texto.strip() or msg.contexto.get("no_texto")):
            continue

        # La entrega es "al menos una vez": el mismo evento puede llegar dos veces.
        # Se guarda ANTES de contestar 200 para poder retomarlo tras un reinicio.
        if not await cola.encolar(msg):
            logger.info(f"Evento repetido, se ignora: {cola.evento_de(msg)}")
            continue

        logger.info(f"Mensaje de {msg.telefono}: {msg.texto}")
        tareas.add_task(procesar_mensaje, msg)
        encolados += 1

    return {"status": "ok", "encolados": encolados}


async def procesar_mensaje(msg: MensajeEntrante):
    """
    Genera la respuesta y la manda de vuelta. Corre fuera del ciclo del webhook.

    Se toma un candado por telefono: dos mensajes seguidos del mismo cliente se
    atienden en orden, no en paralelo, para que el historial no se mezcle.
    """
    evento_id = cola.evento_de(msg)

    async with _candados[msg.telefono]:
        try:
            # El historial se lee ANTES de guardar el mensaje actual: brain.py agrega
            # el mensaje nuevo al final, y asi no queda duplicado.
            texto_usuario = msg.texto
            ejecutivo = routing.buscar_ejecutivo_por_telefono(msg.telefono)
            if ejecutivo is not None:
                # Un ejecutivo escribiendo: se interpreta como comando, NO va a Claude.
                respuesta = await manejar_mensaje_ejecutivo(ejecutivo, msg.texto)
                es_respuesta_real = False
            elif msg.contexto.get("no_texto"):
                # Se pide texto una sola vez: si ya fue lo ultimo que dijimos, no se repite
                historial = await obtener_historial(msg.telefono)
                if historial and historial[-1]["content"] == AVISO_SOLO_TEXTO:
                    await cola.marcar(evento_id, "respondido")
                    return
                respuesta, es_respuesta_real = AVISO_SOLO_TEXTO, True
                texto_usuario = "[envio un mensaje que no es de texto]"
            elif nutricion.es_baja(msg.texto):
                await nutricion.dar_de_baja(msg.telefono)
                respuesta, es_respuesta_real = nutricion.MENSAJE_BAJA, True
            else:
                await registrar_si_ya_califica(msg)
                historial = await obtener_historial(msg.telefono)
                contexto = await construir_contexto(msg.telefono)
                respuesta, es_respuesta_real = await generar_respuesta(
                    msg.texto, historial, telefono=msg.telefono, contexto_extra=contexto
                )

            await cola.marcar(evento_id, "enviando")
            enviado = await proveedor.enviar_mensaje(msg.telefono, respuesta, msg.contexto)

            if not enviado:
                # El evento se marco como procesado ANTES de llegar hasta aca, para que dos
                # entregas simultaneas no se dupliquen. Si el envio fallo, hay que soltarlo:
                # si no, el reintento del proveedor se descartaria por duplicado y el cliente
                # se quedaria sin respuesta para siempre.
                logger.error(f"No se pudo enviar la respuesta a {msg.telefono}; se libera el evento")
                await cola.marcar(evento_id, "pendiente", sumar_intento=True)
                await liberar_evento(evento_id)
                return

            # Solo se guarda en el historial lo que de verdad es conversacion. Los avisos
            # tecnicos ("estoy teniendo problemas") no son un turno del agente: guardarlos
            # los deja contaminando el contexto de todos los mensajes que vengan despues.
            turnos = [("user", texto_usuario), ("assistant", respuesta)] if es_respuesta_real else []
            await cola.completar(evento_id, msg.telefono, turnos)

            logger.info(f"Respuesta enviada a {msg.telefono}: {respuesta}")

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error procesando el mensaje de {msg.telefono}: {e}")
            await cola.marcar(evento_id, "fallido")
            await liberar_evento(evento_id)
            try:
                await proveedor.enviar_mensaje(msg.telefono, obtener_mensaje_error(), msg.contexto)
            except Exception:  # noqa: BLE001
                logger.error("Tampoco se pudo avisarle al cliente del error")


async def registrar_si_ya_califica(msg: MensajeEntrante) -> None:
    """
    Si llega el saludo del formulario y sus respuestas ya lo hacen caliente, se registra de
    inmediato, sin depender de que el modelo llame a la herramienta.
    """
    if not embudo.es_saludo_formulario(msg.texto) or "investigando" in embudo.normalizar(msg.texto):
        return
    formulario = await formularios.formulario_reciente(msg.telefono)
    if not formulario or embudo.clasificar(formulario["respuestas"])[0] != "caliente":
        return
    if any(
        l["producto"] == "hipotecario" and l["estado"] not in embudo.ESTADOS_SIN_ASESOR
        for l in await leads.leads_recientes(msg.telefono)
    ):
        return
    resultado = await tools.registrar_lead(
        msg.telefono,
        {
            "producto": "hipotecario",
            "nombre": formulario["nombre"],
            "resumen": "Registrado con las respuestas del formulario de Meta.",
        },
    )
    logger.info(f"Lead caliente registrado desde el formulario: {resultado}")
