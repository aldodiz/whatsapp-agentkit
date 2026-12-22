# Embudo hipotecario: lectura de rangos, clasificacion y formulario de Meta (sin red)
import pytest

from agent import embudo, formularios
from agent.embudo import Rango, clasificar, parsear_dinero

INF = float("inf")


@pytest.mark.parametrize(
    "texto,esperado",
    [
        ("Menos de $800,000", Rango(0, 800_000, max_abierto=True)),
        ("$800,000 a $1.5 M", Rango(800_000, 1_500_000)),
        ("$1.5 M a $3 M", Rango(1_500_000, 3_000_000)),
        ("Más de $3 M", Rango(3_000_000, INF, min_abierto=True)),
        ("Menos de $15,000", Rango(0, 15_000, max_abierto=True)),
        ("$15,000 a $30,000", Rango(15_000, 30_000)),
        ("$50,000 a $150,000", Rango(50_000, 150_000)),
        ("Más de $300,000", Rango(300_000, INF, min_abierto=True)),
        ("menos_de_$800,000", Rango(0, 800_000, max_abierto=True)),
        ("$800,000_a_$1.5_m", Rango(800_000, 1_500_000)),
        ("$1_5_m_a_$3_m", Rango(1_500_000, 3_000_000)),
        ("menos_de_800_000", Rango(0, 800_000, max_abierto=True)),
        ("más_de_$60,000", Rango(60_000, INF, min_abierto=True)),
        ("$150,000-$300,000", Rango(150_000, 300_000)),
        ("30 a 60 mil", Rango(30_000, 60_000)),
        ("2.5 millones", Rango(2_500_000, 2_500_000)),
        ("800.000", Rango(800_000, 800_000)),
        ("$300,000 o más", Rango(300_000, INF)),
        (2500000, Rango(2_500_000, 2_500_000)),
    ],
)
def test_parsea_rangos(texto, esperado):
    assert parsear_dinero(texto) == esperado


@pytest.mark.parametrize("texto", ["", "no sé", "lo normal", "20", 20, True, None, "mas o menos 2",
                                   "3 a 1 M", "menos de mucho", "15,000 dolares", "entre 1 y 2 o 3 M"])
def test_no_adivina_dinero(texto):
    assert parsear_dinero(texto) is None


CALIENTE = {"propiedad_vista": "Sí", "valor_inmueble": "$1.5 M a $3 M", "ingreso": "$30,000 a $60,000",
            "enganche": "$150,000 a $300,000", "plazo": "1 a 3 meses"}


def temp(**cambios):
    return clasificar({**CALIENTE, **cambios})[0]


def test_orden_de_las_reglas():
    assert temp() == "caliente"
    # no viable gana a frio y a caliente
    assert temp(ingreso="Menos de $15,000", plazo="Más adelante") == "no_viable"
    assert temp(ingreso="Menos de $15,000", valor_inmueble="Menos de $800,000") == "frio"
    # frio gana a caliente
    assert temp(plazo="Más adelante") == "frio"
    assert clasificar({"situacion": "solo estoy investigando"})[0] == "frio"
    assert temp(plazo="3 a 6 meses") == "tibio"
    assert temp(situacion="estoy buscando", plazo="3 a 6 meses") == "tibio"


def test_limites():
    # 15K: exactos y rangos
    assert temp(ingreso=15000) == "caliente"
    assert temp(ingreso=14999) == "no_viable"
    assert temp(ingreso="$15,000 a $30,000") == "caliente"
    # 800K
    bajo = {"ingreso": "Menos de $15,000"}
    assert temp(**bajo, valor_inmueble=800000) == "no_viable"
    assert temp(**bajo, valor_inmueble=799999) == "frio"
    assert temp(**bajo, valor_inmueble="$800,000 a $1.5 M") == "no_viable"
    # 150K: exacto no basta; el rango que empieza ahi si
    assert temp(enganche=150000) == "tibio"
    assert temp(enganche=150001) == "caliente"
    assert temp(enganche="$50,000 a $150,000") == "tibio"
    assert temp(enganche="Más de $300,000") == "caliente"


@pytest.mark.parametrize("falta", ["propiedad_vista", "enganche", "plazo"])
def test_datos_faltantes_o_ilegibles_nunca_dan_caliente(falta):
    assert clasificar({k: v for k, v in CALIENTE.items() if k != falta})[0] == "tibio"
    assert temp(**{falta: "quién sabe"}) == "tibio"


def test_inconsistencia_baja_un_nivel():
    assert clasificar({**CALIENTE, "situacion": "solo estoy investigando"}) == ("tibio", True)
    assert clasificar({**CALIENTE, "plazo": "3 a 6 meses", "situacion": "solo investigando"}) == ("frio", True)
    assert clasificar({**CALIENTE, "plazo": "Más adelante", "situacion": "solo investigando"}) == ("frio", True)


def test_saludo():
    assert embudo.es_saludo_formulario("¡Hola! Vengo del formulario de Crecimiento PLUS.")
    assert not embudo.es_saludo_formulario("Hola, quiero informes")


def test_interpreta_field_data_con_slugs_y_guarda_crudo_lo_raro(caplog):
    r = formularios.interpretar(
        [
            {"name": "¿ya_tienes_una_propiedad_vista?", "values": ["sí"]},
            {"name": "¿cuál_es_el_valor_aproximado_de_la_propiedad?", "values": ["$800,000_a_$1.5_m"]},
            {"name": "¿Cuál es tu ingreso mensual aproximado?", "values": ["Más de $60,000"]},
            {"name": "¿cuánto_tienes_disponible_para_enganche?", "values": ["muchísimo"]},
            {"name": "¿cuándo_te_gustaría_avanzar_con_la_compra?", "values": ["este_mes"]},
            {"name": "full_name", "values": ["Persona De Prueba"]},
            {"name": "phone_number", "values": ["+525500000001"]},
            {"name": "color_favorito", "values": ["azul"]},
        ]
    )
    assert r["telefono"] == "5500000001" and r["nombre"] == "Persona De Prueba"
    assert set(r["respuestas"]) == {"propiedad_vista", "valor_inmueble", "ingreso", "plazo"}
    assert r["crudo"] == {"¿cuánto_tienes_disponible_para_enganche?": "muchísimo", "color_favorito": "azul"}
    assert "color_favorito" in caplog.text and "azul" not in caplog.text
