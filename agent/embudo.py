# agent/embudo.py — Embudo hipotecario: lectura de respuestas y clasificacion
# Generado por AgentKit

"""
Funciones puras (sin base de datos ni red) del embudo hipotecario:
  - normalizar texto y reconocer opciones,
  - leer rangos de dinero ("Menos de $800,000", "$1.5 M a $3 M", "menos_de_$15,000"),
  - clasificar al prospecto. La temperatura la decide ESTE codigo, no el modelo.

Lo que no se reconoce devuelve None: nunca se adivina.
"""

import logging
import os
import re
import unicodedata
from dataclasses import dataclass

import yaml

logger = logging.getLogger("agentkit")

RUTA_EMBUDO = os.getenv("EMBUDO_PATH") or "config/embudo.yaml"

# Estados de un lead hipotecario que NO tiene asesor (se puede volver a evaluar)
ESTADOS_SIN_ASESOR = ("nutricion", "no_calificado")

INCONSISTENCIA = "formulario: propiedad vista; chat: solo investigando"


def cargar_config() -> dict:
    try:
        with open(RUTA_EMBUDO, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error(f"No se encontro {RUTA_EMBUDO}")
        return {}


def umbral(nombre: str, defecto: int) -> float:
    return (cargar_config().get("umbrales") or {}).get(nombre, defecto)


def normalizar(texto) -> str:
    """Minusculas, sin acentos ni signos; guiones bajos cuentan como espacios."""
    t = unicodedata.normalize("NFD", str(texto or ""))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn").lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def reconocer_opcion(campo: str, texto) -> str | None:
    """La clave canonica de una opcion (config/embudo.yaml), o None si no se reconoce."""
    objetivo = normalizar(texto)
    if not objetivo:
        return None
    for clave, variantes in ((cargar_config().get("opciones") or {}).get(campo) or {}).items():
        if objetivo == normalizar(clave) or objetivo in (normalizar(v) for v in variantes):
            return clave
    return None


def es_saludo_formulario(texto: str) -> bool:
    frase = normalizar(cargar_config().get("saludo_formulario") or "")
    return bool(frase) and frase in normalizar(texto)


# ── Dinero ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Rango:
    minimo: float
    maximo: float
    min_abierto: bool = False  # "mas de X": X no esta incluido
    max_abierto: bool = False  # "menos de X": X no esta incluido

    def menor_que(self, t: float) -> bool:
        """Todo el rango queda por debajo de t."""
        return self.maximo < t or (self.maximo == t and self.max_abierto)

    def desde(self, t: float) -> bool:
        """Todo el rango es t o mas."""
        return self.minimo >= t

    def mayor_que(self, t: float) -> bool:
        """
        El rango esta por encima de t. Un rango que EMPIEZA en t ("$150,000 a $300,000")
        cuenta; una cifra exacta igual a t, no.
        """
        return self.minimo > t or (self.minimo == t and (self.min_abierto or self.maximo > t))


_UNIDADES = {"mil": 1_000, "k": 1_000, "m": 1_000_000, "mdp": 1_000_000, "millon": 1_000_000, "millones": 1_000_000}
_RELLENO = {"a", "y", "de", "entre", "desde", "pesos", "mxn", "mn", "aprox", "aproximadamente",
            "al", "mes", "mensual", "mensuales", "como", "unos", "el", "un"}


def parsear_dinero(valor) -> Rango | None:
    """Cifra o rango de dinero. None si hay algo que no se entiende."""
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, (int, float)):
        # "20" puede ser 20 mil o 20 millones: no se adivina
        return Rango(valor, valor) if valor == 0 or valor >= 1000 else None

    t = unicodedata.normalize("NFD", str(valor))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn").lower()
    # variantes tipo slug: "800_000" son miles; "1_5_m" es 1.5 millones
    t = re.sub(r"(?<=\d)_(?=\d{3}(?!\d))", "", t)
    t = re.sub(r"(?<=\d)_(?=\d{1,2}_?(?:m|mdp|mill))", ".", t)
    t = re.sub(r"[_$\-–]+", " ", t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)           # 800,000
    t = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", t)         # 1,5
    t = re.sub(r"(?<![\d.])(\d{1,3}(?:\.\d{3})+)(?![\d.])(?!\s*(?:m\b|mill|mdp))",
               lambda m: m.group(1).replace(".", ""), t)     # 800.000

    piezas = re.findall(r"\d+(?:\.\d+)?|[a-z]+|\S", t)
    numeros: list[list] = []  # [cifra, multiplicador | None]
    palabras: list[str] = []
    for p in piezas:
        if p[0].isdigit():
            numeros.append([float(p), None])
        elif p in _UNIDADES and numeros and numeros[-1][1] is None:
            numeros[-1][1] = _UNIDADES[p]
        elif p not in (".", "+"):
            palabras.append(p)
        elif p == "+":
            palabras += ["o", "mas"]

    frase = " ".join(palabras)
    tipo = None
    for patron, nombre in (
        (r"\bmenos de\b", "menos"), (r"\bmas de\b", "mas"), (r"\bhasta\b", "hasta"),
        (r"\bo mas\b|\ben adelante\b", "o_mas"),
    ):
        if re.search(patron, frase):
            if tipo:
                return None
            tipo = nombre
            frase = re.sub(patron, " ", frase)
    if any(p not in _RELLENO for p in frase.split()) or not 1 <= len(numeros) <= 2:
        return None

    # "1.5 a 3 M" o "30 a 60 mil": la unidad del final aplica tambien al primero
    if len(numeros) == 2 and numeros[0][1] is None and numeros[1][1] and numeros[0][0] < 1000:
        numeros[0][1] = numeros[1][1]
    cifras = []
    for cifra, mult in numeros:
        if mult is None and 0 < cifra < 1000:
            return None
        cifras.append(cifra * (mult or 1))

    if len(cifras) == 2:
        return Rango(cifras[0], cifras[1]) if tipo is None and cifras[0] <= cifras[1] else None
    x = cifras[0]
    if tipo == "menos":
        return Rango(0, x, max_abierto=True)
    if tipo == "hasta":
        return Rango(0, x)
    if tipo == "mas":
        return Rango(x, float("inf"), min_abierto=True)
    if tipo == "o_mas":
        return Rango(x, float("inf"))
    return Rango(x, x)


# ── Clasificacion ────────────────────────────────────────────────────────

def clasificar(datos: dict) -> tuple[str, bool]:
    """
    Retorna (temperatura, inconsistente). Temperatura: no_viable | frio | tibio | caliente.

    datos: "situacion" (lo dicho en el chat), "propiedad_vista" (formulario),
    "valor_inmueble", "ingreso", "enganche", "plazo". Lo que falte nunca produce caliente.
    """
    datos = datos or {}
    situacion = reconocer_opcion("situacion", datos.get("situacion"))
    vista_form = reconocer_opcion("propiedad_vista", datos.get("propiedad_vista"))
    plazo = reconocer_opcion("plazo", datos.get("plazo"))
    ingreso = parsear_dinero(datos.get("ingreso"))
    valor = parsear_dinero(datos.get("valor_inmueble"))
    enganche = parsear_dinero(datos.get("enganche"))

    inconsistente = vista_form == "si" and situacion == "investigando"
    investigando = situacion == "investigando" and not inconsistente
    if situacion == "con_propiedad":
        vista = True
    elif situacion == "buscando":
        vista = False
    else:
        vista = vista_form == "si"

    ingreso_bajo = ingreso is not None and ingreso.menor_que(umbral("ingreso_minimo", 15000))

    if ingreso_bajo and valor is not None and valor.desde(umbral("valor_no_viable", 800000)):
        temp = "no_viable"
    elif investigando or ingreso_bajo or plazo == "mas_adelante":
        temp = "frio"
    elif (
        vista
        and enganche is not None
        and enganche.mayor_que(umbral("enganche_caliente", 150000))
        and plazo in ("este_mes", "meses_1_3")
    ):
        temp = "caliente"
    else:
        temp = "tibio"

    # Inconsistencia: baja un nivel (sin convertir un frio en "no viable")
    if inconsistente:
        temp = {"caliente": "tibio", "tibio": "frio"}.get(temp, temp)
    return temp, inconsistente
