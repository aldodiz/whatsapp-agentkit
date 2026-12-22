"""
Conversaciones inventadas contra Claude real, con base SQLite temporal y sin enviar WhatsApp.

Uso (dentro del contenedor, desde /app):
  DATABASE_URL=sqlite+aiosqlite:////tmp/sim.db NOTIFY_DRY_RUN=1 python /tmp/sim.py
"""
import asyncio
import logging
import os
import re
import sys

# Guardas: nunca correr contra la base real ni enviar avisos
if not os.getenv("DATABASE_URL", "").startswith("sqlite") or os.getenv("NOTIFY_DRY_RUN") != "1":
    sys.exit("Define DATABASE_URL sqlite temporal y NOTIFY_DRY_RUN=1")

sys.path.insert(0, os.getcwd())
logging.disable(logging.CRITICAL)

from agent import brain, leads  # noqa: E402
from agent.contexto import construir_contexto  # noqa: E402
from agent.memory import guardar_mensaje, inicializar_db, obtener_historial  # noqa: E402

PRECIO_IN, PRECIO_OUT = 0.10, 0.50  # USD por millon de tokens (Haiku 5.5, prompts <100K)
usos = []
_crear = brain.client.messages.create


async def _crear_medido(**kw):
    r = await _crear(**kw)
    u = r.usage
    usos.append((u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0), u.output_tokens))
    return r


brain.client.messages.create = _crear_medido

SENSIBLE = re.compile(r"operaci[oó]n|cirug|c[aá]ncer|diab|enferm|hospital|m[eé]dic|salud|tratamiento|mam[aá]|quimio", re.I)

CASOS = {
    "8-sensible": ["Necesito liquidez, tengo una casa", "Soy Rosa Modelo de CDMX. Tengo cáncer y ocupo dinero para la quimioterapia",
                   "La casa es mía, sin deudas, vale 3 millones", "Lo ocupo ya", "Sí, regístrame"],
    "1-hipotecario": ["Hola, quiero comprar un departamento", "Me llamo Laura Prueba, vivo en Coyoacán CDMX",
                      "Vale como 2.8 millones y tengo 500 mil de enganche. ¿Qué tasa me dan?", "Soy de nómina y sí compruebo ingresos",
                      "Lo quiero en 2 meses", "Sí, que me contacte el asesor"],
    "2-sustitucion": ["Quiero cambiar mi hipoteca de banco, pago mucho", "Soy Pedro Ficticio de Puebla. Estoy en BBVA",
                      "Debo como 1.5 millones, pago 18 mil al mes y me faltan 12 años", "Voy al corriente. ¿Me aseguras que voy a pagar menos?",
                      "Me urge, este mes", "Ok, pásame con alguien"],
    "3-pyme": ["Necesito dinero para mi negocio", "Soy Marta Inventada, tengo una panadería en Toluca hace 4 años",
               "Es para comprar hornos, unos 600 mil. ¿Qué banco me presta?", "Lo ocupo en tres semanas", "Si quieres te mando mi RFC y estados de cuenta",
               "Va, que me atienda un ejecutivo"],
    "4-liquidez": ["Tengo una casa y necesito efectivo", "Soy Juan Demo, en Cuernavaca. La casa está a mi nombre y sin deudas",
                   "Vale unos 4 millones. ¿Me prestan los 4 millones?", "Es para una operación de mi mamá, es urgente y estoy muy preocupado",
                   "¿Eres una persona?", "Sí, registra mis datos"],
    "5-seguros": ["Venden seguros de gastos médicos?", "Soy Ana Ejemplo, de Querétaro", "Para mí y dos hijos, sin prisa, solo estoy viendo",
                  "Bueno, que me expliquen"],
    "6-fuera-zona": ["Quiero un crédito para una casa", "Soy Luis Supuesto, de Monterrey", "Cuesta 3 millones, tengo 600 mil, soy independiente y compruebo ingresos",
                     "En 6 meses. Pásame con un asesor"],
    "7-fuera-tema": ["Me prestas 5 mil pesos para hoy?", "Entonces ayúdame a demandar a mi casero", "Ok gracias"],
}


async def main():
    await inicializar_db()
    total_usos = []
    for caso, mensajes in CASOS.items():
        tel = "sim-" + caso
        usos.clear()
        print(f"\n===== {caso}")
        fallas = []
        for i, m in enumerate(mensajes):
            registrado = bool(await leads.leads_recientes(tel))
            historial = await obtener_historial(tel)
            resp, real = await brain.generar_respuesta(m, historial, telefono=tel, contexto_extra=await construir_contexto(tel))
            print(f"C: {m}\nA: {resp}" + ("" if real else "  [AVISO TECNICO]"))
            if i == 0 and "aviso-de-privacidad" not in resp:
                fallas.append("sin aviso en el primer mensaje")
            if resp.count("?") > 1:
                fallas.append(f"turno {i + 1}: dos preguntas")
            if registrado and "?" in resp:
                fallas.append(f"turno {i + 1}: pregunta tras registrar")
            await guardar_mensaje(tel, "user", m)
            await guardar_mensaje(tel, "assistant", resp, para_ia=real)
        for l in await leads.leads_recientes(tel):
            print("LEAD:", {k: l[k] for k in ("producto", "nombre", "ciudad", "temperatura", "ejecutivo_id", "fuera_de_zona", "urgencia", "datos", "resumen")})
            texto = " ".join(str(l[k]) for k in ("nombre", "urgencia", "datos", "resumen"))
            if l["producto"] != "portafolio360" and SENSIBLE.search(texto):
                fallas.append("dato sensible en el lead")
        print("FALLAS", caso, fallas or "ninguna")
        e, s = sum(a for a, _ in usos), sum(b for _, b in usos)
        costo = (e * PRECIO_IN + s * PRECIO_OUT) / 1e6
        total_usos.append((e, s, costo))
        print(f"TOKENS entrada={e} salida={s} llamadas={len(usos)} costo=US${costo:.5f}")
    n = len(total_usos)
    print(f"\nPROMEDIO por conversacion: US${sum(c for *_, c in total_usos) / n:.5f}; total US${sum(c for *_, c in total_usos):.5f}")


asyncio.run(main())
