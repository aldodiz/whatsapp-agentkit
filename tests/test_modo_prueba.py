# Modo de prueba: solo se atiende a los numeros permitidos
from fastapi import BackgroundTasks

from agent import main, modo_prueba, notify
from agent.providers.base import MensajeEntrante


def test_apagado_atiende_a_todos(monkeypatch):
    for valor in ("", "0", "false", "no"):
        monkeypatch.setenv("MODO_PRUEBA", valor)
        assert not modo_prueba.debe_ignorar("5215599990000")


def test_activo_compara_los_ultimos_10(monkeypatch):
    monkeypatch.setenv("MODO_PRUEBA", "1")
    monkeypatch.setenv("NUMEROS_PRUEBA", "+52 55 9999 0000, 525588880000")
    assert not modo_prueba.debe_ignorar("5215599990000")
    assert not modo_prueba.debe_ignorar("5215588880000")
    assert modo_prueba.debe_ignorar("5215577770000")


def test_activo_sin_numero_valido_no_contesta_a_nadie(monkeypatch):
    monkeypatch.setenv("MODO_PRUEBA", "1")
    for valor in ("", " , ", "1234"):
        monkeypatch.setenv("NUMEROS_PRUEBA", valor)
        assert modo_prueba.debe_ignorar("5215599990000")
        assert modo_prueba.debe_ignorar("")


def test_activo_no_avisa_de_verdad_a_ejecutivos(monkeypatch):
    monkeypatch.setenv("NOTIFY_DRY_RUN", "0")
    monkeypatch.setenv("MODO_PRUEBA", "1")
    assert notify.dry_run()


async def test_webhook_solo_encola_al_permitido(monkeypatch):
    class Proveedor:
        async def verificar_firma(self, request):
            return True

        async def parsear_webhook(self, request):
            return [
                MensajeEntrante(telefono=t, texto="hola", mensaje_id=t, es_propio=False)
                for t in ("5215599990000", "5215577770000")
            ]

    monkeypatch.setattr(main, "proveedor", Proveedor())
    monkeypatch.setenv("MODO_PRUEBA", "1")
    monkeypatch.setenv("NUMEROS_PRUEBA", "5599990000")
    tareas = BackgroundTasks()
    assert (await main.webhook_handler(None, tareas))["encolados"] == 1
    assert tareas.tasks[0].args[0].telefono == "5215599990000"
