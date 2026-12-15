"""Memoria compartida del equipo: datos estables que Aldair cuenta (editable en ⚙️ Conocimiento)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from .db import get_setting, set_setting

T_RECORDAR = {"name": "recordar", "description": "Guarda en la memoria del equipo un dato ESTABLE que tu jefe te contó sobre él, su negocio, "
              "sus sistemas o sus preferencias (ej. 'Su router es un MikroTik hEX', 'Prefiere cotizar en soles'). "
              "No guardes datos temporales, contraseñas ni información sensible de terceros.",
              "input_schema": {"type": "object", "properties": {"dato": {"type": "string"}}, "required": ["dato"]}}


def make_handler(agent_name: str):
    def handle(_name: str, d: dict) -> str:
        dato = " ".join(str(d.get("dato", "")).split())[:300]
        low = dato.lower()
        if not dato:
            return "Nada que guardar."
        if any(w in low for w in ("contraseña", "password", "clave:", "token", "api key", "pin ")):
            return "No guardo contraseñas ni claves. Sugiérele a tu jefe un gestor de contraseñas."
        mem = get_setting("memoria")
        if dato.lower() in mem.lower():
            return "Ya estaba en la memoria."
        fecha = datetime.now(ZoneInfo("America/Lima")).strftime("%d/%m/%Y")
        set_setting("memoria", (mem + f"\n- {dato} ({agent_name}, {fecha})").strip())
        return "Guardado en la memoria del equipo."
    return handle
