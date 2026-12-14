"""Sala de juntas: reservas, simulación de reuniones y herramientas de Sofía."""
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yaml
from sqlalchemy import select, update

from .agents import AGENTS
from .config import MOCK_LLM, load_brand
from .db import Meeting, SessionLocal, now

LIMA = ZoneInfo("America/Lima")
DURATION = timedelta(minutes=45)


class Conflict(Exception):
    pass


def as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # SQLite no guarda la zona


def fmt(dt: datetime) -> str:
    return as_utc(dt).astimezone(LIMA).strftime("%a %d/%m %H:%M")


def lima_now() -> str:
    return datetime.now(LIMA).strftime("%A %d/%m/%Y %H:%M (hora de Lima, UTC-5)")


def normalize_participants(ids: list[str] | None) -> list[str]:
    if not ids or "todos" in ids:
        return list(AGENTS)
    out = [i for i in dict.fromkeys(ids) if i in AGENTS]
    if "jefe" not in out:  # Sofía siempre modera
        out.insert(0, "jefe")
    return out


def find_conflict(session, start: datetime, exclude: int | None = None) -> Meeting | None:
    for m in session.scalars(select(Meeting).where(Meeting.status.in_(["programada", "en_curso"]))):
        if m.id != exclude and abs((as_utc(m.scheduled_at) - start).total_seconds()) < DURATION.total_seconds():
            return m
    return None


def create_meeting(title: str, objective: str | None, start: datetime | None,
                   participants: list[str] | None, created_by: str = "aldair") -> Meeting:
    start = as_utc(start).astimezone(timezone.utc) if start else now()
    if start < now() - timedelta(minutes=5):
        raise Conflict("Esa hora ya pasó. Elige una hora futura o «ahora».")
    with SessionLocal() as s:
        c = find_conflict(s, start)
        if c:
            raise Conflict(f"La sala está ocupada: «{c.title}» el {fmt(c.scheduled_at)} (las reuniones duran 45 min).")
        m = Meeting(title=(title or "Reunión de equipo")[:200], objective=objective or "", scheduled_at=start,
                    participants=",".join(normalize_participants(participants)), created_by=created_by)
        s.add(m)
        s.commit()
        s.refresh(m)
        return m


def start_due() -> list[int]:
    """Pasa a 'en_curso' las reuniones cuya hora llegó y devuelve sus ids."""
    started = []
    with SessionLocal() as s:
        due = s.scalars(select(Meeting.id).where(Meeting.status == "programada", Meeting.scheduled_at <= now())).all()
        for mid in due:
            n = s.execute(update(Meeting).where(Meeting.id == mid, Meeting.status == "programada")
                          .values(status="en_curso", updated_at=now())).rowcount
            if n == 1:
                started.append(mid)
        s.commit()
    return started


def agenda_text(session) -> str:
    rows = session.scalars(select(Meeting).where(Meeting.status.in_(["programada", "en_curso"]))
                           .order_by(Meeting.scheduled_at)).all()
    if not rows:
        return "La sala de juntas está libre: no hay reuniones programadas."
    return "\n".join(f"- #{m.id} {fmt(m.scheduled_at)} · {m.title} [{m.status}] · participantes: "
                     f"{', '.join(AGENTS[p].nombre for p in m.participants.split(',') if p in AGENTS)}" for m in rows)


# ---------- Simulación de la reunión ----------
MEETING_SYSTEM = """Simulas las reuniones del equipo de agentes de IA de {jefe} en su oficina virtual.
Participantes (id: nombre, rol):
{lista}

Perfil de la marca:
{marca}

Devuelve SOLO un JSON válido (sin texto antes ni después) con esta forma:
{{"dialogo": [{{"agente": "<id>", "texto": "..."}}],
  "resumen": "acta en markdown",
  "acciones": [{{"agente": "<id>", "tarea": "..."}}]}}

Reglas:
- Entre 8 y 14 intervenciones. Cada "texto" con máximo 200 caracteres, en español natural y cercano.
- Sofía (id "jefe") abre, modera y cierra. Cada agente habla desde su rol y aporta algo concreto.
- Basa lo que digan en el estado real del equipo que te paso. No inventes clientes, cifras ni resultados.
- {jefe} no está en la reunión: lo importante queda como propuesta para su OK.
- "resumen": acta breve en markdown con ### Objetivo, ### Puntos clave y ### Propuestas para {jefe}.
- "acciones": entre 2 y 6 tareas, solo para participantes. Cada "tarea" es una instrucción concreta,
  escrita como encargo listo para ese agente."""


def _extract_json(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < 0:
        raise ValueError("La respuesta no tiene JSON")
    return json.loads(text[a:b + 1])


def _mock_meeting(parts: list[str], title: str) -> dict:
    dialog = [{"agente": "jefe", "texto": f"¡Buen día equipo! Empezamos: {title}. Ronda rápida de avances."}]
    for p in parts:
        if p != "jefe":
            dialog.append({"agente": p, "texto": f"Desde {AGENTS[p].rol.lower()}: tengo avances y propongo un siguiente paso concreto."})
    dialog.append({"agente": "jefe", "texto": "Perfecto. Dejo el acta y las acciones para que Aldair las apruebe."})
    return {"dialogo": dialog,
            "resumen": f"### Objetivo\n{title}\n\n### Puntos clave\n- Ronda de avances del equipo\n\n### Propuestas para Aldair\n- Aprobar las acciones",
            "acciones": [{"agente": p, "tarea": f"Siguiente paso de {AGENTS[p].rol.lower()} acordado en la reunión «{title}»"}
                         for p in parts if p != "jefe"][:4]}


def run_meeting(meeting_id: int) -> None:
    from .llm import complete
    from .runner import team_snapshot

    with SessionLocal() as s:
        m = s.get(Meeting, meeting_id)
        if m is None or m.status != "en_curso":
            return
        parts = [p for p in m.participants.split(",") if p in AGENTS]
        brand = load_brand()
        jefe = brand.get("jefe", "tu jefe")
        try:
            if MOCK_LLM:
                import os
                import time
                time.sleep(float(os.getenv("MOCK_DELAY", "0")))
                data = _mock_meeting(parts, m.title)
            else:
                system = MEETING_SYSTEM.format(
                    jefe=jefe,
                    lista="\n".join(f"- {p}: {AGENTS[p].nombre}, {AGENTS[p].rol}" for p in parts),
                    marca=yaml.safe_dump(brand, allow_unicode=True, sort_keys=False))
                prompt = (f"Reunión: {m.title}\nObjetivo: {m.objective or 'ponerse al día y definir próximos pasos'}\n"
                          f"Fecha: {lima_now()}\n\nEstado actual del equipo:\n{team_snapshot(s)}")
                data = _extract_json(complete(system, [{"role": "user", "content": prompt}]))
            dialog = [{"agente": d["agente"], "texto": str(d["texto"])[:400]}
                      for d in data.get("dialogo", []) if d.get("agente") in parts and d.get("texto")]
            actions = [{"agente": a["agente"], "tarea": str(a["tarea"])}
                       for a in data.get("acciones", []) if a.get("agente") in AGENTS and a.get("tarea")]
            if not dialog:
                raise ValueError("La reunión vino vacía")
            m.transcript = json.dumps(dialog, ensure_ascii=False)
            m.summary = str(data.get("resumen", ""))
            m.actions = json.dumps(actions, ensure_ascii=False)
            m.status, m.error = "terminada", None
        except Exception as e:  # noqa: BLE001
            m.status, m.error = "error", str(e)[:2000]
        s.commit()


# ---------- Herramientas de Sofía (tool use) ----------
SOFIA_TOOLS = [
    {"name": "ver_agenda_sala",
     "description": "Muestra las reuniones programadas o en curso en la sala de juntas de la oficina.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "reservar_sala",
     "description": "Reserva la sala de juntas para una reunión del equipo (duración 45 min). "
                    "Falla si la sala está ocupada en ese horario. Llega la hora y la reunión empieza sola.",
     "input_schema": {"type": "object", "properties": {
         "titulo": {"type": "string"},
         "inicio": {"type": "string", "description": "ISO 8601 con zona de Lima, ej. 2026-12-15T10:00:00-05:00, o 'ahora'"},
         "participantes": {"type": "array", "items": {"type": "string", "enum": [*AGENTS, "todos"]}},
         "objetivo": {"type": "string"}},
         "required": ["titulo", "inicio"]}},
    {"name": "cancelar_reunion",
     "description": "Cancela una reunión programada por su id.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
]


def handle_sofia_tool(name: str, data: dict) -> str:
    try:
        if name == "ver_agenda_sala":
            with SessionLocal() as s:
                return agenda_text(s)
        if name == "reservar_sala":
            raw = str(data.get("inicio", "ahora")).strip()
            if raw.lower() == "ahora":
                start = None
            else:
                start = datetime.fromisoformat(re.sub(r"Z$", "+00:00", raw))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=LIMA)
            m = create_meeting(data.get("titulo", "Reunión"), data.get("objetivo"), start,
                               data.get("participantes"), created_by="jefe")
            return f"Reservada la reunión #{m.id} «{m.title}» para {fmt(m.scheduled_at)}."
        if name == "cancelar_reunion":
            with SessionLocal() as s:
                m = s.get(Meeting, int(data["id"]))
                if not m or m.status != "programada":
                    return "No encontré una reunión programada con ese id."
                m.status = "cancelada"
                s.commit()
                return f"Cancelada la reunión #{m.id}."
        return f"Herramienta desconocida: {name}"
    except Conflict as e:
        return f"No se pudo: {e}"
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"
