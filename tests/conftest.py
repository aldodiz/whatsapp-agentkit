# tests/conftest.py — Preparacion comun: base temporal y ejecutivos de prueba
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Debe ir ANTES de importar agent.*: memory.py lee DATABASE_URL al importarse.
_DIR = tempfile.mkdtemp(prefix="agentkit-tests-")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_DIR}/test.db"
os.environ["EJECUTIVOS_PATH"] = os.path.join(_DIR, "ejecutivos.yaml")
os.environ["NOTIFY_DRY_RUN"] = "1"
os.environ["PEDIR_CONSENTIMIENTO"] = "0"  # test_privacidad.py lo enciende
os.environ["ANTHROPIC_API_KEY"] = "test-key"
os.environ.pop("AGENT_NAME", None)

EJECUTIVOS_YAML = """
ejecutivos:
  - {id: ana, nombre: "Ana Lopez", telefono: "5215511111111", activo: true}
  - {id: beto, nombre: "Beto Ruiz", telefono: "525522222222", activo: true}
  - {id: carla, nombre: "Carla Mena", telefono: "525533333333", activo: false}
"""


def escribir_ejecutivos(texto: str = EJECUTIVOS_YAML):
    with open(os.environ["EJECUTIVOS_PATH"], "w", encoding="utf-8") as f:
        f.write(texto)


@pytest.fixture(autouse=True)
async def base_limpia():
    from agent import memory

    escribir_ejecutivos()
    async with memory.engine.begin() as conn:
        await conn.run_sync(memory.Base.metadata.drop_all)
        await conn.run_sync(memory.Base.metadata.create_all)
    yield


DATOS_HIPOTECARIO = {
    "uso": "departamento",
    "valor_inmueble": 2500000,
    "enganche": 500000,
    "tipo_ingreso": "nomina",
    "comprueba_ingresos": True,
}
