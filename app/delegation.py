"""Delegación en Sofía: revisa borradores y aprueba lo interno mientras Aldair no está.

Regla fija: lo que tiene efectos hacia afuera (correos, eventos, páginas públicas, clientes) NO lo aprueba
Sofía; solo deja una nota recomendando. Eso siempre espera el OK de Aldair.
"""
import json
import threading

from .agents import AGENTS, build_system
from .config import load_brand
from .db import SessionLocal, Task, get_setting, now

MAX_SOFIA_REVIEWS = 1  # rondas de corrección que Sofía puede pedir por tarea


def enabled() -> bool:
    return get_setting("delegar_sofia") == "1"


def _external(t: Task) -> bool:
    return bool(t.proposals and json.loads(t.proposals)) or t.source == "cliente"


def view_draft(task_id: int) -> str:
    with SessionLocal() as s:
        t = s.get(Task, int(task_id))
        if t is None:
            return "No existe esa tarea."
        a = AGENTS.get(t.agent)
        props = json.loads(t.proposals) if t.proposals else []
        extra = ("\nAcciones externas propuestas (requieren OK de Aldair): "
                 + "; ".join(f"{p.get('tipo')}: {p.get('para') or p.get('titulo') or p.get('slug')}" for p in props)) if props else ""
        return (f"#{t.id} · {a.nombre if a else t.agent} · estado: {t.status}\nEncargo: {t.instructions[:1500]}\n"
                f"Borrador:\n{(t.output or '(vacío)')[:6000]}{extra}")


def approve(task_id: int, reason: str) -> str:
    with SessionLocal() as s:
        t = s.get(Task, int(task_id))
        if t is None or t.status != "necesita_ok":
            return "Esa tarea no está esperando aprobación."
        if t.agent == "jefe":
            return "No puedes aprobar tus propios borradores: quedan para Aldair."
        if _external(t):
            t.decision_note = f"Sofía revisó y recomienda aprobar: {reason}"
            s.commit()
            return "Tiene acciones externas (correo/evento/página/cliente): dejé tu nota y queda para Aldair."
        t.status, t.decided_by, t.decision_note, t.updated_at = "aprobado", "sofia", reason[:1000], now()
        s.commit()
        return f"Aprobada la #{t.id}."


def request_changes(task_id: int, feedback: str) -> str:
    from .runner import run_task
    with SessionLocal() as s:
        t = s.get(Task, int(task_id))
        if t is None or t.status != "necesita_ok":
            return "Esa tarea no está esperando aprobación."
        if (t.sofia_reviews or 0) >= MAX_SOFIA_REVIEWS:
            t.decision_note = f"Sofía sugiere más cambios: {feedback}"
            s.commit()
            return "Ya pediste una corrección: dejé tu sugerencia como nota para Aldair."
        t.feedback, t.status, t.sofia_reviews = f"(Sofía) {feedback}", "pendiente", (t.sofia_reviews or 0) + 1
        t.decision_note = f"Sofía pidió cambios: {feedback}"
        s.commit()
    threading.Thread(target=run_task, args=(int(task_id),), daemon=True).start()
    return "Devuelta al agente con tus comentarios."


def leave_note(task_id: int, note: str) -> str:
    with SessionLocal() as s:
        t = s.get(Task, int(task_id))
        if t is None:
            return "No existe esa tarea."
        t.decision_note = f"Nota de Sofía: {note}"[:1000]
        s.commit()
    return "Nota guardada para Aldair."


TOOLS_READ = [{"name": "ver_borrador", "description": "Lee el borrador que entregó un agente (por id de tarea).",
               "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}]
TOOLS_DECIDE = [
    {"name": "aprobar_borrador", "description": "Aprueba un borrador interno en nombre de tu jefe. Explica el motivo en una línea.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}, "motivo": {"type": "string"}}, "required": ["id", "motivo"]}},
    {"name": "pedir_cambios", "description": "Devuelve el borrador al agente con correcciones concretas.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}, "feedback": {"type": "string"}}, "required": ["id", "feedback"]}},
    {"name": "dejar_para_aldair", "description": "No decides: dejas una nota para que tu jefe lo vea al volver.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}, "nota": {"type": "string"}}, "required": ["id", "nota"]}},
]


def handle(name: str, d: dict) -> str:
    try:
        if name == "ver_borrador":
            return view_draft(d["id"])
        if not enabled():
            return "La delegación está apagada: solo Aldair puede decidir."
        if name == "aprobar_borrador":
            return approve(d["id"], d.get("motivo", ""))
        if name == "pedir_cambios":
            return request_changes(d["id"], d.get("feedback", ""))
        if name == "dejar_para_aldair":
            return leave_note(d["id"], d.get("nota", ""))
        return f"Herramienta desconocida: {name}"
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


def tools_for_sofia() -> list[dict]:
    return TOOLS_READ + (TOOLS_DECIDE if enabled() else [])


PROMPT = """
{jefe} te delegó decidir sobre los borradores del equipo mientras no está. Reglas de {jefe}:
{reglas}

Cómo decides:
- Aprueba si cumple el encargo, no inventa datos, respeta la marca y está listo para usarse.
- Pide cambios (concretos, en 1-3 puntos) si le falta algo importante. Solo puedes pedir una ronda.
- Si dudas, o la decisión es de negocio/dinero, déjalo para {jefe} con una nota.
- Lo que sale hacia afuera (correos, eventos, páginas públicas, clientes) siempre queda para {jefe}."""


def auto_review(task_id: int) -> None:
    """Sofía revisa una tarea que acaba de terminar (si la delegación está activa)."""
    from .llm import complete_with_tools
    if not enabled():
        return
    with SessionLocal() as s:
        t = s.get(Task, task_id)
        if t is None or t.status != "necesita_ok" or t.agent == "jefe":
            return
    jefe = load_brand().get("jefe", "tu jefe")
    reglas = get_setting("reglas_sofia").strip() or "- Sin reglas extra: usa tu criterio."
    system = build_system(AGENTS["jefe"]) + PROMPT.format(jefe=jefe, reglas=reglas)
    msg = f"Revisa y decide sobre esta tarea:\n\n{view_draft(task_id)}"
    try:
        complete_with_tools(system, [{"role": "user", "content": msg}], TOOLS_DECIDE, handle, max_rounds=4)
    except Exception as e:  # noqa: BLE001
        leave_note(task_id, f"no pude revisarla ({e})")
