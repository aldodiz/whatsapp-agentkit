# agent/horario.py — Horario de atencion de los ejecutivos
# Generado por AgentKit

"""
Lee el horario de config/business.yaml y calcula:
  - si un momento esta dentro de horario,
  - cuantos MINUTOS HABILES hay entre dos momentos.

Aproximacion documentada: los minutos habiles se cuentan sumando, dia por dia, la
interseccion entre el intervalo [inicio, fin] y los rangos de atencion de ese dia
(en la zona horaria del negocio). No hay calendario de dias festivos.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from agent import routing

DIAS = ["lun", "mar", "mie", "jue", "vie", "sab", "dom"]  # weekday(): lunes=0

HORARIO_POR_DEFECTO = {
    "zona_horaria": "America/Mexico_City",
    "dias": {
        "lun": "09:00-19:00", "mar": "09:00-19:00", "mie": "09:00-19:00",
        "jue": "09:00-19:00", "vie": "09:00-19:00", "sab": "10:00-14:00",
    },
}


def cargar_horario() -> dict:
    h = routing.cargar_negocio().get("horario") or {}
    return {
        "zona_horaria": h.get("zona_horaria") or HORARIO_POR_DEFECTO["zona_horaria"],
        "dias": h.get("dias") or HORARIO_POR_DEFECTO["dias"],
    }


def _parsear_rango(texto: str) -> tuple[time, time] | None:
    try:
        a, b = str(texto).split("-")
        ha, ma = (int(x) for x in a.strip().split(":"))
        hb, mb = (int(x) for x in b.strip().split(":"))
        return time(ha, ma), time(hb, mb)
    except (ValueError, AttributeError):
        return None


def _rango_del_dia(dia, horario: dict):
    """Rango (inicio, fin) como datetimes locales de ese dia, o None si esta cerrado."""
    rango = _parsear_rango(horario["dias"].get(DIAS[dia.weekday()], ""))
    if rango is None:
        return None
    tz = ZoneInfo(horario["zona_horaria"])
    return (
        datetime.combine(dia, rango[0], tzinfo=tz),
        datetime.combine(dia, rango[1], tzinfo=tz),
    )


def dentro_de_horario(momento: datetime, horario: dict | None = None) -> bool:
    horario = horario or cargar_horario()
    local = momento.astimezone(ZoneInfo(horario["zona_horaria"]))
    rango = _rango_del_dia(local.date(), horario)
    return rango is not None and rango[0] <= local < rango[1]


def minutos_habiles(inicio: datetime, fin: datetime, horario: dict | None = None) -> float:
    """Minutos de atencion transcurridos entre inicio y fin."""
    horario = horario or cargar_horario()
    if fin <= inicio:
        return 0.0
    tz = ZoneInfo(horario["zona_horaria"])
    a, b = inicio.astimezone(tz), fin.astimezone(tz)
    total = 0.0
    dia = a.date()
    while dia <= b.date():
        rango = _rango_del_dia(dia, horario)
        if rango:
            ini, fi = max(rango[0], a), min(rango[1], b)
            if fi > ini:
                total += (fi - ini).total_seconds() / 60
        dia += timedelta(days=1)
    return total
