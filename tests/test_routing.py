# Reglas de reparto, filtro por producto y temperatura
from agent import routing
from tests.conftest import DATOS_HIPOTECARIO, escribir_ejecutivos


async def test_round_robin_alterna_entre_activos():
    ids = [(await routing.asignar_ejecutivo("hipotecario"))["id"] for _ in range(5)]
    assert ids == ["ana", "beto", "ana", "beto", "ana"]  # carla esta inactiva


async def test_turno_persistido_en_base_de_datos():
    # El turno vive en la base, no en memoria: una "reinicio" no lo pierde.
    assert (await routing.asignar_ejecutivo("pyme"))["id"] == "ana"
    routing._candado_reparto = routing.asyncio.Lock()  # simula proceso nuevo
    assert (await routing.asignar_ejecutivo("pyme"))["id"] == "beto"


async def test_filtro_por_producto_primero():
    escribir_ejecutivos(
        """
ejecutivos:
  - {id: ana, nombre: "Ana", telefono: "5215511111111", activo: true, productos: [hipotecario]}
  - {id: beto, nombre: "Beto", telefono: "525522222222", activo: true, productos: [pyme]}
  - {id: dani, nombre: "Dani", telefono: "525544444444", activo: true, productos: [hipotecario, pyme]}
"""
    )
    hip = [(await routing.asignar_ejecutivo("hipotecario"))["id"] for _ in range(4)]
    assert set(hip) == {"ana", "dani"} and hip[0] != hip[1]
    pyme = [(await routing.asignar_ejecutivo("pyme"))["id"] for _ in range(4)]
    assert set(pyme) == {"beto", "dani"}


async def test_producto_sin_especialista_se_reparte_entre_todos_los_activos():
    escribir_ejecutivos(
        """
ejecutivos:
  - {id: ana, nombre: "Ana", telefono: "5215511111111", activo: true, productos: [hipotecario]}
  - {id: beto, nombre: "Beto", telefono: "525522222222", activo: true, productos: [pyme]}
"""
    )
    ids = {(await routing.asignar_ejecutivo("liquidez"))["id"] for _ in range(2)}
    assert ids == {"ana", "beto"}


async def test_sin_ejecutivos_activos_devuelve_none():
    escribir_ejecutivos("ejecutivos:\n  - {id: x, nombre: X, telefono: '5215500000000', activo: false}\n")
    assert await routing.asignar_ejecutivo("pyme") is None


async def test_excluir_ejecutivo_actual():
    assert (await routing.asignar_ejecutivo("pyme", excluir_id="ana"))["id"] == "beto"
    assert (await routing.asignar_ejecutivo("pyme", excluir_id="beto"))["id"] == "ana"


def test_elegir_siguiente_circular():
    c = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert routing.elegir_siguiente(c, None)["id"] == "a"
    assert routing.elegir_siguiente(c, "c")["id"] == "a"
    assert routing.elegir_siguiente(c, "a", excluir_id="b")["id"] == "c"
    assert routing.elegir_siguiente([{"id": "a"}], "a", excluir_id="a") is None


def test_telefono_se_reconoce_con_o_sin_el_1_de_mexico():
    e = routing.cargar_ejecutivos()
    assert routing.buscar_ejecutivo_por_telefono("525511111111", e)["id"] == "ana"
    assert routing.buscar_ejecutivo_por_telefono("5215522222222", e)["id"] == "beto"
    assert routing.buscar_ejecutivo_por_telefono("5215599999999", e) is None
    assert routing.buscar_ejecutivo_por_telefono("", e) is None


# ── Temperatura ──

def test_temperatura_completa_respeta_sugerencia():
    # hipotecario: decide el codigo, la sugerencia del modelo no cuenta
    completos = dict(DATOS_HIPOTECARIO, situacion="ya tengo propiedad vista", plazo="este mes")
    assert routing.calcular_temperatura("hipotecario", completos, "frio") == "caliente"
    pyme = {"giro": "x", "antiguedad": "1", "destino": "x", "monto": 1}
    assert routing.calcular_temperatura("pyme", pyme, "caliente") == "caliente"
    assert routing.calcular_temperatura("pyme", pyme, "frio") == "frio"


def test_temperatura_con_datos_faltantes_es_tibio_como_maximo():
    incompletos = {k: v for k, v in DATOS_HIPOTECARIO.items() if k != "enganche"}
    assert routing.calcular_temperatura("hipotecario", incompletos, "caliente") == "tibio"
    assert routing.calcular_temperatura("pyme", {"giro": "x"}, "caliente") == "tibio"
    assert routing.calcular_temperatura("pyme", {"giro": "x"}, "frio") == "frio"


def test_temperatura_sugerencia_invalida_es_tibio():
    assert routing.calcular_temperatura("hipotecario", DATOS_HIPOTECARIO, "hirviendo") == "tibio"


def test_temperatura_reglas_por_producto():
    d = dict(DATOS_HIPOTECARIO, comprueba_ingresos=False)
    assert routing.calcular_temperatura("hipotecario", d, "caliente") == "tibio"
    sust = dict(banco_actual="x", saldo=1, mensualidad=1, anos_restantes=5, al_corriente=False)
    assert routing.calcular_temperatura("sustitucion", sust, "caliente") == "tibio"
    liq = dict(inmueble_a_su_nombre=False, libre_de_gravamen=True, valor_inmueble=1, destino="x")
    assert routing.calcular_temperatura("liquidez", liq, "caliente") == "frio"
    assert routing.calcular_temperatura("portafolio360", {}, "caliente") == "caliente"


def test_temperatura_fuera_de_zona_es_tibio_como_maximo():
    assert routing.calcular_temperatura("hipotecario", DATOS_HIPOTECARIO, "caliente", fuera_de_zona=True) == "tibio"


def test_fuera_de_zona():
    zonas = ["cdmx", "estado de mexico", "puebla"]
    assert routing.esta_fuera_de_zona("Monterrey, Nuevo León", zonas) is True
    assert routing.esta_fuera_de_zona("CDMX", zonas) is False
    assert routing.esta_fuera_de_zona("Puebla", zonas) is False
    assert routing.esta_fuera_de_zona("Naucalpan, Estado de México", zonas) is False
    assert routing.esta_fuera_de_zona("", zonas) is False  # sin dato no se marca
    assert routing.esta_fuera_de_zona("Nuevo México", zonas) is True
