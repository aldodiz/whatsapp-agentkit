# agent/routing.py — Reglas deterministas: temperatura, zona y reparto de leads
# Generado por AgentKit

"""
Aqui decide el CODIGO, no el modelo:
  - la temperatura del lead (el modelo solo sugiere; las reglas validan),
  - si el lead esta fuera de zona,
  - a que ejecutivo le toca (round-robin entre activos, con el turno guardado en la base).
"""

import asyncio
import logging
import os
import re
import unicodedata
from pathlib import Path

import yaml
from sqlalchemy import select

from agent import embudo
from agent.memory import EstadoReparto, async_session

logger = logging.getLogger("agentkit")

RUTA_EJECUTIVOS = os.getenv("EJECUTIVOS_PATH") or "config/ejecutivos.yaml"
RUTA_NEGOCIO = os.getenv("BUSINESS_PATH") or "config/business.yaml"

PRODUCTOS = ("hipotecario", "sustitucion", "pyme", "liquidez", "portafolio360")
TEMPERATURAS = ("frio", "tibio", "caliente")  # de menor a mayor

# Datos clave por producto: si falta alguno, la temperatura maxima es "tibio".
# hipotecario no esta aqui: tiene sus propias reglas en embudo.py.
CAMPOS_CLAVE = {
    "sustitucion": ["banco_actual", "saldo", "mensualidad", "anos_restantes", "al_corriente"],
    "pyme": ["giro", "antiguedad", "destino", "monto"],
    "liquidez": ["inmueble_a_su_nombre", "libre_de_gravamen", "valor_inmueble", "destino"],
    "portafolio360": [],
}

# Un candado por proceso para que dos leads simultaneos no lean el mismo turno.
# (Con una sola instancia del servicio, que es lo previsto, esto basta.)
_candado_reparto = asyncio.Lock()


# ── Configuracion ────────────────────────────────────────────────────────

def cargar_negocio() -> dict:
    try:
        with open(RUTA_NEGOCIO, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error(f"No se encontro {RUTA_NEGOCIO}")
        return {}


def cargar_ejecutivos(ruta: str | None = None) -> list[dict]:
    """Lee los ejecutivos del YAML. Se lee en cada uso: editar el archivo no exige reiniciar."""
    ruta = ruta or RUTA_EJECUTIVOS
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            datos = yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error(f"No se encontro {ruta}")
        return []

    ejecutivos = []
    for e in datos.get("ejecutivos") or []:
        if not e or not e.get("id"):
            continue
        ejecutivos.append(
            {
                "id": str(e["id"]),
                "nombre": str(e.get("nombre") or e["id"]),
                "telefono": re.sub(r"\D", "", str(e.get("telefono") or "")),
                "activo": bool(e.get("activo", True)),
                "productos": [str(p) for p in (e.get("productos") or [])],
            }
        )
    return ejecutivos


def primer_nombre(nombre: str) -> str:
    return (nombre or "").split()[0] if (nombre or "").strip() else ""


def normalizar_telefono(telefono: str) -> str:
    """Ultimos 10 digitos: 521555... y 52555... (y 555...) se reconocen como el mismo numero."""
    digitos = re.sub(r"\D", "", telefono or "")
    return digitos[-10:]


def buscar_ejecutivo_por_telefono(telefono: str, ejecutivos: list[dict] | None = None) -> dict | None:
    objetivo = normalizar_telefono(telefono)
    if len(objetivo) < 10:
        return None
    for e in ejecutivos if ejecutivos is not None else cargar_ejecutivos():
        if normalizar_telefono(e["telefono"]) == objetivo:
            return e
    return None


def buscar_ejecutivo_por_id(ejecutivo_id: str | None, ejecutivos: list[dict] | None = None) -> dict | None:
    for e in ejecutivos if ejecutivos is not None else cargar_ejecutivos():
        if e["id"] == ejecutivo_id:
            return e
    return None


# ── Temperatura y zona ───────────────────────────────────────────────────

def _sin_acentos(texto: str) -> str:
    t = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower().strip()


def esta_fuera_de_zona(ciudad: str, zonas: list[str] | None = None) -> bool:
    """True solo si el cliente dijo una ciudad/estado y no coincide con ninguna zona de cobertura."""
    ciudad_n = _sin_acentos(ciudad)
    if not ciudad_n:
        return False  # sin dato no se marca
    if zonas is None:
        zonas = (cargar_negocio().get("zonas_cobertura")) or []
    for zona in zonas:
        z = _sin_acentos(zona)
        if z and re.search(rf"(?<!\w){re.escape(z)}(?!\w)", ciudad_n):
            return False
    return True


def _falta(datos: dict, clave: str) -> bool:
    valor = datos.get(clave)
    return valor is None or (isinstance(valor, str) and not valor.strip())


def _es_no(valor) -> bool:
    return valor is False or _sin_acentos(valor) in ("no", "false", "falso", "no tengo")


def _tope(actual: str, maximo: str) -> str:
    return TEMPERATURAS[min(TEMPERATURAS.index(actual), TEMPERATURAS.index(maximo))]


def calcular_temperatura(
    producto: str, datos: dict, sugerida: str, fuera_de_zona: bool = False
) -> str:
    """
    hipotecario: la decide embudo.clasificar() (la sugerencia del modelo se ignora); fuera de
    zona o sin comprobar ingresos, "tibio" como maximo. Puede devolver "no_viable".

    Demas productos: el modelo sugiere; el codigo solo puede BAJAR la temperatura, nunca subirla.
      - sugerencia invalida -> tibio
      - faltan datos clave del producto -> tibio como maximo
      - fuera de zona -> tibio como maximo
      - no comprueba ingresos / no va al corriente / inmueble no es suyo -> tibio como maximo
        (si ademas es liquidez y el inmueble no es suyo: frio)
    """
    datos = datos or {}
    if producto == "hipotecario":
        temp, _ = embudo.clasificar(datos)
        if temp == "caliente" and (fuera_de_zona or _es_no(datos.get("comprueba_ingresos"))):
            temp = "tibio"
        return temp

    temp = sugerida if sugerida in TEMPERATURAS else "tibio"

    if any(_falta(datos, c) for c in CAMPOS_CLAVE.get(producto, [])):
        temp = _tope(temp, "tibio")
    if fuera_de_zona:
        temp = _tope(temp, "tibio")
    if producto == "sustitucion" and _es_no(datos.get("al_corriente")):
        temp = _tope(temp, "tibio")
    if producto == "liquidez" and _es_no(datos.get("inmueble_a_su_nombre")):
        temp = _tope(temp, "frio")
    return temp


# ── Reparto round-robin ──────────────────────────────────────────────────

def candidatos_para(producto: str, ejecutivos: list[dict]) -> list[dict]:
    """
    Activos que atienden ese producto. Si el producto no lo atiende ninguno
    (o ningun ejecutivo declara productos), se reparte entre todos los activos.
    """
    activos = []
    for e in ejecutivos:
        if not e["activo"]:
            continue
        if len(normalizar_telefono(e["telefono"])) < 10:
            logger.error(f"Ejecutivo {e['id']} con telefono invalido (menos de 10 digitos): no recibe leads")
            continue
        activos.append(e)
    por_producto = [e for e in activos if e["productos"] and producto in e["productos"]]
    if por_producto:
        return por_producto
    # activos sin lista de productos atienden todo; si no hay, cualquier activo
    sin_filtro = [e for e in activos if not e["productos"]]
    return sin_filtro or activos


def elegir_siguiente(
    candidatos: list[dict], ultimo_id: str | None, excluir_id: str | None = None
) -> dict | None:
    """El que sigue despues de ultimo_id (en orden circular), saltando a excluir_id."""
    if not candidatos:
        return None
    ids = [c["id"] for c in candidatos]
    inicio = ids.index(ultimo_id) + 1 if ultimo_id in ids else 0
    for i in range(len(candidatos)):
        c = candidatos[(inicio + i) % len(candidatos)]
        if c["id"] != excluir_id:
            return c
    return None


async def asignar_ejecutivo(
    producto: str, excluir_id: str | None = None, ejecutivos: list[dict] | None = None
) -> dict | None:
    """Elige al siguiente ejecutivo y guarda el turno en la base. None si no hay ninguno."""
    ejecutivos = ejecutivos if ejecutivos is not None else cargar_ejecutivos()
    candidatos = candidatos_para(producto, ejecutivos)
    if not candidatos or (excluir_id and all(c["id"] == excluir_id for c in candidatos)):
        return None

    # Un turno por conjunto de candidatos: asi cada filtro de producto rota por su cuenta.
    clave = "rr:" + ",".join(sorted(c["id"] for c in candidatos))

    async with _candado_reparto:
        async with async_session() as session:
            estado = await session.scalar(select(EstadoReparto).where(EstadoReparto.clave == clave))
            elegido = elegir_siguiente(candidatos, estado.ultimo_ejecutivo_id if estado else None, excluir_id)
            if elegido is None:
                return None
            if estado:
                estado.ultimo_ejecutivo_id = elegido["id"]
            else:
                session.add(EstadoReparto(clave=clave, ultimo_ejecutivo_id=elegido["id"]))
            await session.commit()
    return elegido
