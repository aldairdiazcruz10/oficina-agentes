import base64
import json
from datetime import datetime
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, select

from .agents import AGENTS
from .config import DASHBOARD_PASSWORD, RUN_INLINE
from .cron import JOBS
from .db import Meeting, SessionLocal, Task, init_db, now
from .meetings import Conflict, create_meeting, run_meeting, start_due
from .runner import create_task, run_task

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Agencia de agentes", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Protege todo con una contraseña (HTTP Basic) si DASHBOARD_PASSWORD está definida."""
    if DASHBOARD_PASSWORD and request.url.path != "/health":
        ok = False
        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                _, pwd = base64.b64decode(header[6:]).decode().split(":", 1)
                ok = secrets.compare_digest(pwd, DASHBOARD_PASSWORD)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="agencia"'})
    return await call_next(request)


# ---------- Esquemas ----------
class NewTask(BaseModel):
    agent: str
    instructions: str
    title: str | None = None


class Approve(BaseModel):
    output: str | None = None  # por si editaste el texto antes de aprobar


class Revise(BaseModel):
    feedback: str


class NewMeeting(BaseModel):
    title: str
    objective: str | None = None
    start: datetime | None = None  # None = ahora
    participants: list[str] | None = None  # None o ["todos"] = todo el equipo


class MeetingActions(BaseModel):
    indices: list[int] | None = None  # None = todas


# ---------- Helpers ----------
def _get(s, task_id: int) -> Task:
    task = s.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "Tarea no encontrada")
    return task


def _queue(bg: BackgroundTasks, task_id: int) -> None:
    if RUN_INLINE:
        bg.add_task(run_task, task_id)


# ---------- Rutas ----------
@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/agents")
def list_agents():
    with SessionLocal() as s:
        rows = s.execute(select(Task.agent, Task.status, func.count()).group_by(Task.agent, Task.status)).all()
    counts: dict[str, dict[str, int]] = {}
    for agent, status, n in rows:
        counts.setdefault(agent, {})[status] = n
    return [
        {"id": a.id, "nombre": a.nombre, "rol": a.rol, "emoji": a.emoji, "counts": counts.get(a.id, {})}
        for a in AGENTS.values()
    ]


@app.get("/api/jobs")
def list_jobs():
    return [{"id": k, "agent": v[0], "title": v[1]} for k, v in JOBS.items()]


@app.get("/api/tasks")
def list_tasks(status: str | None = None, agent: str | None = None, limit: int = 100):
    with SessionLocal() as s:
        q = select(Task).order_by(Task.created_at.desc()).limit(min(limit, 500))
        if status:
            q = q.where(Task.status.in_(status.split(",")))
        if agent:
            q = q.where(Task.agent == agent)
        return [t.to_dict() for t in s.scalars(q)]


@app.get("/api/tasks/{task_id}")
def get_task(task_id: int):
    with SessionLocal() as s:
        return _get(s, task_id).to_dict()


@app.post("/api/tasks", status_code=201)
def new_task(body: NewTask, bg: BackgroundTasks):
    if body.agent not in AGENTS:
        raise HTTPException(400, f"Agente desconocido: {body.agent}")
    if not body.instructions.strip():
        raise HTTPException(400, "Las instrucciones están vacías")
    task = create_task(body.agent, body.instructions, body.title)
    _queue(bg, task.id)
    return task.to_dict()


@app.post("/api/tasks/{task_id}/approve")
def approve(task_id: int, body: Approve | None = None):
    with SessionLocal() as s:
        task = _get(s, task_id)
        if task.status != "necesita_ok":
            raise HTTPException(409, f"La tarea está en estado '{task.status}'")
        if body and body.output:
            task.output = body.output
        task.status, task.updated_at = "aprobado", now()
        s.commit()
        return task.to_dict()


@app.post("/api/tasks/{task_id}/revise")
def revise(task_id: int, body: Revise, bg: BackgroundTasks):
    with SessionLocal() as s:
        task = _get(s, task_id)
        if task.status != "necesita_ok":
            raise HTTPException(409, f"La tarea está en estado '{task.status}'")
        task.feedback, task.status, task.updated_at = body.feedback, "pendiente", now()
        s.commit()
    _queue(bg, task_id)
    with SessionLocal() as s:
        return _get(s, task_id).to_dict()


@app.post("/api/tasks/{task_id}/reject")
def reject(task_id: int):
    with SessionLocal() as s:
        task = _get(s, task_id)
        task.status, task.updated_at = "rechazado", now()
        s.commit()
        return task.to_dict()


@app.post("/api/tasks/{task_id}/retry")
def retry(task_id: int, bg: BackgroundTasks):
    with SessionLocal() as s:
        task = _get(s, task_id)
        if task.status != "error":
            raise HTTPException(409, "Solo se reintentan tareas con error")
        task.status, task.error = "pendiente", None
        s.commit()
    _queue(bg, task_id)
    return {"ok": True}


@app.post("/api/jobs/{job}", status_code=201)
def trigger_job(job: str, bg: BackgroundTasks):
    """Lanza a mano un trabajo programado (útil para probar)."""
    if job not in JOBS:
        raise HTTPException(404, "Trabajo no encontrado")
    agent, title, instructions = JOBS[job]
    task = create_task(agent, instructions, title=title, source="cron")
    _queue(bg, task.id)
    return task.to_dict()


# ---------- Sala de juntas ----------
def _kick_due(bg: BackgroundTasks) -> None:
    for mid in start_due():
        bg.add_task(run_meeting, mid)


@app.get("/api/meetings")
def list_meetings(bg: BackgroundTasks, limit: int = 30):
    _kick_due(bg)
    with SessionLocal() as s:
        rows = s.scalars(select(Meeting).where(Meeting.status != "cancelada")
                         .order_by(Meeting.scheduled_at.desc()).limit(min(limit, 100)))
        return [m.to_dict() for m in rows]


@app.get("/api/meetings/{meeting_id}")
def get_meeting(meeting_id: int):
    with SessionLocal() as s:
        m = s.get(Meeting, meeting_id)
        if m is None:
            raise HTTPException(404, "Reunión no encontrada")
        return m.to_dict()


@app.post("/api/meetings", status_code=201)
def new_meeting(body: NewMeeting, bg: BackgroundTasks):
    try:
        m = create_meeting(body.title, body.objective, body.start, body.participants)
    except Conflict as e:
        raise HTTPException(409, str(e)) from e
    _kick_due(bg)
    return get_meeting(m.id)


@app.post("/api/meetings/{meeting_id}/cancel")
def cancel_meeting(meeting_id: int):
    with SessionLocal() as s:
        m = s.get(Meeting, meeting_id)
        if m is None or m.status != "programada":
            raise HTTPException(409, "Solo se cancelan reuniones programadas")
        m.status = "cancelada"
        s.commit()
        return m.to_dict()


@app.post("/api/meetings/{meeting_id}/actions", status_code=201)
def meeting_actions(meeting_id: int, body: MeetingActions, bg: BackgroundTasks):
    """Convierte las acciones del acta en tareas (con tu OK)."""
    with SessionLocal() as s:
        m = s.get(Meeting, meeting_id)
        if m is None or m.status != "terminada":
            raise HTTPException(409, "La reunión aún no termina")
        if m.actions_done:
            raise HTTPException(409, "Las tareas de esta reunión ya se crearon")
        actions = json.loads(m.actions or "[]")
        chosen = [a for i, a in enumerate(actions) if body.indices is None or i in body.indices]
        m.actions_done = True
        s.commit()
    created = []
    for a in chosen:
        t = create_task(a["agente"], f"{a['tarea']}\n\n(Acordado en la reunión «{m.title}».)", title=a["tarea"][:200], source="reunion")
        _queue(bg, t.id)
        created.append(t.to_dict())
    return created
