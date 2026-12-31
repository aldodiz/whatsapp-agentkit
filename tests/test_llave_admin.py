# La llave de administrador sirve una vez; el mensaje debe decirlo
import pytest

from agent.panel import auth

LLAVE = "llave-de-prueba-" + "x" * 20


async def test_llave_usada_y_cambiada(monkeypatch):
    monkeypatch.setenv("PANEL_ADMIN_EMAIL", "admin@prueba.test")
    monkeypatch.setenv("PANEL_ADMIN_KEY", LLAVE)
    auth._intentos.clear()
    await auth.asegurar_admin()
    assert await auth.activar(f"  {LLAVE} ", "primera-clave-123")  # con espacios al pegar
    with pytest.raises(auth.ErrorAcceso, match="ya se usó"):
        await auth.activar(LLAVE, "segunda-clave-123")
    await auth.asegurar_admin()  # reinicio del servidor: sigue usada
    with pytest.raises(auth.ErrorAcceso, match="ya se usó"):
        await auth.activar(LLAVE, "segunda-clave-123")
    assert await auth.entrar("admin@prueba.test", "primera-clave-123")
    with pytest.raises(auth.ErrorAcceso, match="no es válido"):
        await auth.activar("otra-cosa-" + "y" * 20, "segunda-clave-123")
    monkeypatch.setenv("PANEL_ADMIN_KEY", LLAVE + "-nueva")
    assert await auth.activar(LLAVE + "-nueva", "tercera-clave-123")
    assert await auth.entrar("admin@prueba.test", "tercera-clave-123")
