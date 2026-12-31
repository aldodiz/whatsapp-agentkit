# agent/panel/auth.py — Acceso al panel: correos autorizados, contrasenas y sesiones
"""
Sin servicios externos. Un administrador da de alta correos y entrega a cada persona un
enlace de activacion de un solo uso; con el, la persona define su contrasena.

El primer administrador se activa con PANEL_ADMIN_EMAIL y PANEL_ADMIN_KEY (variables de
entorno). La llave sirve una sola vez; cambiarla permite recuperar el acceso.
"""

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import timedelta, timezone

from sqlalchemy import delete, select

from agent.memory import Sesion, Usuario, ahora, async_session

HORAS_SESION = 12
HORAS_INVITACION = 48
MIN_CLAVE = 10
MAX_INTENTOS = 5
VENTANA_INTENTOS = 15 * 60
_intentos: dict[str, list[float]] = {}


class ErrorAcceso(Exception):
    """Mensaje que se puede mostrar al usuario."""


def normalizar_email(email: str) -> str:
    return (email or "").strip().lower()[:200]


def email_valido(email: str) -> bool:
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hash_clave(clave: str, sal: bytes | None = None) -> str:
    sal = sal or secrets.token_bytes(16)
    derivada = hashlib.scrypt(clave.encode("utf-8"), salt=sal, n=2**14, r=8, p=1)
    return f"{sal.hex()}${derivada.hex()}"


def _clave_correcta(clave: str, guardada: str) -> bool:
    sal = bytes.fromhex(guardada.split("$", 1)[0])
    return hmac.compare_digest(_hash_clave(clave, sal), guardada)


_HASH_SENUELO = _hash_clave("senuelo")  # para tardar lo mismo si el correo no existe


def _frenar(llave: str):
    """Bloquea tras varios intentos fallidos (en memoria: una sola instancia)."""
    limite = time.monotonic() - VENTANA_INTENTOS
    recientes = [t for t in _intentos.get(llave, []) if t > limite]
    _intentos[llave] = recientes
    if len(recientes) >= MAX_INTENTOS:
        raise ErrorAcceso("Demasiados intentos. Espera 15 minutos.")


def _fallo(llave: str):
    _intentos.setdefault(llave, []).append(time.monotonic())


async def asegurar_admin() -> None:
    """Da de alta (sin contrasena) al administrador de PANEL_ADMIN_EMAIL."""
    email = normalizar_email(os.getenv("PANEL_ADMIN_EMAIL", ""))
    if not email_valido(email):
        return
    async with async_session() as session:
        usuario = await session.get(Usuario, email)
        if usuario is None:
            session.add(Usuario(email=email, nombre="Administrador", rol="admin", activo=True))
        else:
            usuario.rol, usuario.activo = "admin", True
        await session.commit()


async def crear_sesion(email: str) -> str:
    token = secrets.token_urlsafe(32)
    async with async_session() as session:
        await session.execute(delete(Sesion).where(Sesion.expira < ahora()))
        session.add(Sesion(token_hash=_hash_token(token), email=email,
                           expira=ahora() + timedelta(hours=HORAS_SESION)))
        await session.commit()
    return token


async def cerrar_sesion(token: str):
    async with async_session() as session:
        await session.execute(delete(Sesion).where(Sesion.token_hash == _hash_token(token)))
        await session.commit()


async def cerrar_sesiones_de(email: str):
    async with async_session() as session:
        await session.execute(delete(Sesion).where(Sesion.email == email))
        await session.commit()


async def usuario_de_sesion(token: str) -> Usuario | None:
    if not token:
        return None
    async with async_session() as session:
        sesion = await session.get(Sesion, _hash_token(token))
        if sesion is None:
            return None
        expira = sesion.expira if sesion.expira.tzinfo else sesion.expira.replace(tzinfo=timezone.utc)
        if expira < ahora():
            return None
        usuario = await session.get(Usuario, sesion.email)
        return usuario if usuario and usuario.activo else None


async def entrar(email: str, clave: str, ip: str = "") -> str:
    email = normalizar_email(email)
    _frenar(email)
    _frenar("ip:" + ip)
    async with async_session() as session:
        usuario = await session.get(Usuario, email)
    guardada = usuario.clave_hash if usuario and usuario.activo else None
    correcta = await asyncio.to_thread(_clave_correcta, clave[:200], guardada or _HASH_SENUELO)
    if not (guardada and correcta):
        _fallo(email)
        _fallo("ip:" + ip)
        raise ErrorAcceso("Correo o contraseña incorrectos.")
    _intentos.pop(email, None)
    return await crear_sesion(email)


async def invitar(email: str) -> str:
    """Genera un token de activacion nuevo para ese usuario."""
    token = secrets.token_urlsafe(32)
    async with async_session() as session:
        usuario = await session.get(Usuario, email)
        if usuario is None:
            raise ErrorAcceso("Ese correo no está dado de alta.")
        usuario.invitacion_hash = _hash_token(token)
        usuario.invitacion_expira = ahora() + timedelta(hours=HORAS_INVITACION)
        await session.commit()
    return token


async def activar(token: str, clave: str, ip: str = "") -> str:
    """Define la contrasena con un enlace de invitacion o con la llave del administrador."""
    _frenar("ip:" + ip)
    if len(clave) < MIN_CLAVE:
        raise ErrorAcceso(f"La contraseña debe tener al menos {MIN_CLAVE} caracteres.")
    clave_hash = await asyncio.to_thread(_hash_clave, clave[:200])
    llave = os.getenv("PANEL_ADMIN_KEY", "").strip()
    token = token.strip()  # al pegar suelen colarse espacios
    async with async_session() as session:
        usuario = None
        if len(llave) >= 20 and hmac.compare_digest(token.encode("utf-8"), llave.encode("utf-8")):
            admin = await session.get(Usuario, normalizar_email(os.getenv("PANEL_ADMIN_EMAIL", "")))
            if admin and admin.llave_admin_usada != _hash_token(llave):
                usuario = admin
                usuario.llave_admin_usada = _hash_token(llave)
            elif admin:  # solo lo ve quien tiene la llave correcta
                raise ErrorAcceso(
                    "Esta llave ya se usó. Entra con tu correo y contraseña. Si la olvidaste, "
                    "cambia PANEL_ADMIN_KEY en Railway y usa la nueva."
                )
        elif token:
            usuario = await session.scalar(
                select(Usuario).where(Usuario.invitacion_hash == _hash_token(token))
            )
            if usuario:
                expira = usuario.invitacion_expira
                if expira and not expira.tzinfo:
                    expira = expira.replace(tzinfo=timezone.utc)
                if not expira or expira < ahora():
                    usuario = None
        if usuario is None or not usuario.activo:
            _fallo("ip:" + ip)
            raise ErrorAcceso("El enlace no es válido o ya venció. Pide uno nuevo.")
        usuario.clave_hash = clave_hash
        usuario.invitacion_hash = usuario.invitacion_expira = None
        email = usuario.email
        await session.commit()
    await cerrar_sesiones_de(email)
    return await crear_sesion(email)
