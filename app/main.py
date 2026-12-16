import base64
import json
from datetime import datetime
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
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


PUBLIC_PATHS = ("/health", "/cotizar", "/api/public/", "/static/vendor/", "/p/", "/media/")  # sin contraseña: chat público para clientes


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Protege todo con una contraseña (HTTP Basic) si DASHBOARD_PASSWORD está definida."""
    if DASHBOARD_PASSWORD and not request.url.path.startswith(PUBLIC_PATHS):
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
    attachments: list[int] | None = None


class ExecItem(BaseModel):
    index: int
    mode: str = "draft"  # correos: draft | send · páginas: publish


class Approve(BaseModel):
    output: str | None = None  # por si editaste el texto antes de aprobar
    execute: list[ExecItem] | None = None  # propuestas (correo / evento) que apruebas ejecutar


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
    from .files import for_task
    with SessionLocal() as s:
        return {**_get(s, task_id).to_dict(), "attachments": [a.to_dict() for a in for_task(s, task_id)]}


# ---------- Adjuntos ----------
@app.post("/api/uploads", status_code=201)
async def upload(file: UploadFile = File(...)):
    from .files import MAX_BYTES, Rejected, save_upload
    data = await file.read(MAX_BYTES + 1)
    try:
        return save_upload(file.filename, file.content_type, data).to_dict()
    except Rejected as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/uploads/{att_id}")
def download(att_id: int):
    from urllib.parse import quote

    from .db import Attachment
    with SessionLocal() as s:
        a = s.get(Attachment, att_id)
        if a is None:
            raise HTTPException(404, "Archivo no encontrado")
        return Response(a.data, media_type=a.mime, headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(a.filename)}",
            "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


@app.post("/api/tasks", status_code=201)
def new_task(body: NewTask, bg: BackgroundTasks):
    if body.agent not in AGENTS:
        raise HTTPException(400, f"Agente desconocido: {body.agent}")
    if not body.instructions.strip():
        raise HTTPException(400, "Las instrucciones están vacías")
    task = create_task(body.agent, body.instructions, body.title)
    from .files import link
    link(body.attachments, task_id=task.id)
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
        results = []
        if body and body.execute:
            from . import actions
            props = json.loads(task.proposals or "[]")
            for item in body.execute:
                if not 0 <= item.index < len(props):
                    continue
                try:
                    results.append({"index": item.index, "ok": True, "msg": actions.execute(props[item.index], item.mode)})
                except Exception as e:  # noqa: BLE001
                    results.append({"index": item.index, "ok": False, "msg": str(e)[:500]})
        task.results = json.dumps(results, ensure_ascii=False) if results else None
        task.status, task.updated_at, task.decided_by = "aprobado", now(), "aldair"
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


# ---------- Conexiones (Google) ----------
def _base_url(request: Request) -> str:
    import os
    url = os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if url:
        return url.rstrip("/")
    host = request.headers.get("host", "localhost:8000")
    return ("http://" if host.startswith(("localhost", "127.")) else "https://") + host


@app.get("/api/integrations")
def integrations():
    from . import google
    from .config import WEB_ACCESS
    import os
    return {"google": google.status(), "web": {"enabled": WEB_ACCESS},
            "render": {"configured": bool(os.getenv("RENDER_API_KEY"))}, "neon": {"configured": bool(os.getenv("NEON_API_KEY"))},
            "github": {"configured": bool(os.getenv("GITHUB_TOKEN")), "repos": os.getenv("GITHUB_REPOS", "")},
            "imagenes": __import__("app.images", fromlist=["usage"]).usage()}


@app.get("/media/{key}")
def media(key: str):
    """Imágenes generadas, públicas solo con su enlace firmado (para usarlas en páginas publicadas)."""
    import hmac as _h

    from .db import Attachment
    from .images import media_token
    aid, _, tok = key.partition("-")
    if not aid.isdigit() or not _h.compare_digest(tok, media_token(int(aid))):
        raise HTTPException(404, "No encontrado")
    with SessionLocal() as s:
        a = s.get(Attachment, int(aid))
        if a is None or not a.mime.startswith("image/"):
            raise HTTPException(404, "No encontrado")
        return Response(a.data, media_type=a.mime, headers={"Cache-Control": "public, max-age=86400",
                        "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


@app.get("/auth/google/start")
def google_start(request: Request):
    from . import google
    if not google.configured():
        return HTMLResponse("<p>Falta configurar GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en Render.</p><a href='/'>Volver</a>", 400)
    state = secrets.token_urlsafe(24)
    resp = RedirectResponse(google.auth_url(_base_url(request) + "/auth/google/callback", state))
    resp.set_cookie("g_state", state, max_age=600, httponly=True, samesite="lax", secure=_base_url(request).startswith("https"))
    return resp


@app.get("/auth/google/callback")
def google_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    from urllib.parse import quote

    from . import google
    if error or not code:
        return RedirectResponse(f"/?conectado=error&msg={quote(error or 'cancelado')}")
    if not state or not secrets.compare_digest(state, request.cookies.get("g_state", "")):
        return RedirectResponse("/?conectado=error&msg=" + quote("La sesión de conexión expiró, inténtalo de nuevo"))
    try:
        email = google.exchange_code(code, _base_url(request) + "/auth/google/callback")
    except Exception as e:  # noqa: BLE001
        return RedirectResponse("/?conectado=error&msg=" + quote(str(e)[:200]))
    resp = RedirectResponse("/?conectado=google&cuenta=" + quote(email))
    resp.delete_cookie("g_state")
    return resp


@app.post("/api/integrations/google/disconnect")
def google_disconnect():
    from . import google
    google.disconnect()
    return google.status()


# ---------- Perfil y tarifas ----------
SETTING_KEYS = ("marca", "servicios", "publico", "tarifas", "chat_publico", "mostrar_rangos", "delegar_sofia", "reglas_sofia", "conocimiento", "memoria", "tope_imagenes_mes")


@app.get("/api/settings")
def get_settings():
    from .db import get_setting
    return {k: get_setting(k) for k in SETTING_KEYS}


@app.put("/api/settings")
def put_settings(body: dict):
    from .db import set_setting
    for k, v in body.items():
        if k in SETTING_KEYS:
            set_setting(k, str(v)[:20000])
    return get_settings()


# ---------- Chats internos ----------
class NewChat(BaseModel):
    agent: str
    content: str
    attachments: list[int] | None = None


class ChatMsg(BaseModel):
    content: str
    attachments: list[int] | None = None


def _chat_dict(s, conv, with_messages=False):
    from .db import Message
    d = conv.to_dict()
    last = s.scalars(select(Message).where(Message.conversation_id == conv.id).order_by(Message.id.desc()).limit(1)).first()
    d["last"] = last.content[:140] if last else ""
    d["count"] = s.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == conv.id))
    if with_messages:
        from .files import for_messages
        ms = list(s.scalars(select(Message).where(Message.conversation_id == conv.id).order_by(Message.id)))
        atts = for_messages(s, [m.id for m in ms])
        d["messages"] = [{**m.to_dict(), "attachments": [a.to_dict() for a in atts.get(m.id, [])]} for m in ms]
    return d


@app.get("/api/chats")
def list_chats(kind: str | None = None):
    from .db import Conversation
    with SessionLocal() as s:
        q = select(Conversation).order_by(Conversation.updated_at.desc()).limit(60)
        if kind:
            q = q.where(Conversation.kind == kind)
        return [_chat_dict(s, c) for c in s.scalars(q)]


@app.get("/api/chats/{conv_id}")
def get_chat(conv_id: int):
    from .db import Conversation
    with SessionLocal() as s:
        c = s.get(Conversation, conv_id)
        if c is None:
            raise HTTPException(404, "Chat no encontrado")
        return _chat_dict(s, c, True)


@app.post("/api/chats", status_code=201)
def new_chat(body: NewChat, bg: BackgroundTasks):
    from .chats import add_user_message, run_chat
    from .db import Conversation
    if body.agent not in AGENTS or not body.content.strip():
        raise HTTPException(400, "Elige un agente y escribe un mensaje")
    with SessionLocal() as s:
        c = Conversation(agent=body.agent, kind="interno", title=body.content.strip().splitlines()[0][:80])
        s.add(c)
        s.commit()
        cid = c.id
    add_user_message(cid, body.content.strip()[:8000], body.attachments)
    bg.add_task(run_chat, cid)
    return get_chat(cid)


@app.post("/api/chats/{conv_id}/messages", status_code=201)
def chat_message(conv_id: int, body: ChatMsg, bg: BackgroundTasks):
    from .chats import add_user_message, run_chat
    if not body.content.strip():
        raise HTTPException(400, "Mensaje vacío")
    if not add_user_message(conv_id, body.content.strip()[:8000], body.attachments):
        raise HTTPException(409, "El agente todavía está respondiendo")
    bg.add_task(run_chat, conv_id)
    return get_chat(conv_id)


# ---------- Chat público para clientes (/cotizar) ----------
import hashlib  # noqa: E402
import os  # noqa: E402
from datetime import timedelta  # noqa: E402

PUBLIC_DAILY_LIMIT = int(os.getenv("PUBLIC_DAILY_LIMIT", "200"))  # respuestas por día en total
MAX_CHATS_PER_IP = 5
MAX_MSGS_PER_CHAT = 30


class PublicStart(BaseModel):
    name: str
    contact: str
    content: str


def _public_on() -> bool:
    from .db import get_setting
    return get_setting("chat_publico") == "1"


def _ip_hash(request: Request) -> str:
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
    return hashlib.sha256((ip + (DASHBOARD_PASSWORD or "sal")).encode()).hexdigest()


def _public_guard(s):
    from .db import Conversation, Message
    if not _public_on():
        raise HTTPException(403, "El chat no está disponible en este momento.")
    today = now() - timedelta(days=1)
    n = s.scalar(select(func.count()).select_from(Message).join(Conversation, Conversation.id == Message.conversation_id)
                 .where(Conversation.kind == "cliente", Message.role == "assistant", Message.created_at >= today))
    if n >= PUBLIC_DAILY_LIMIT:
        raise HTTPException(429, "Estamos recibiendo muchas consultas. Escríbenos más tarde, por favor.")


def _public_view(s, conv):
    from .db import Message
    msgs = s.scalars(select(Message).where(Message.conversation_id == conv.id, Message.role.in_(["user", "assistant"])).order_by(Message.id))
    return {"busy": conv.busy, "messages": [{"role": m.role, "content": m.content, "created_at": m.to_dict()["created_at"]} for m in msgs]}


@app.get("/cotizar")
def cotizar_page():
    return FileResponse(STATIC / "cotizar.html")


@app.get("/api/public/info")
def public_info():
    from .config import load_brand
    b = load_brand()
    return {"enabled": _public_on(), "marca": b.get("nombre", ""), "jefe": b.get("jefe", "")}


@app.post("/api/public/chats", status_code=201)
def public_start(body: PublicStart, request: Request, bg: BackgroundTasks):
    from .chats import add_user_message, run_chat
    from .db import Conversation
    name, contact, content = body.name.strip()[:120], body.contact.strip()[:200], body.content.strip()[:1500]
    if not (name and contact and content):
        raise HTTPException(400, "Completa tu nombre, tu contacto y tu consulta.")
    iph = _ip_hash(request)
    with SessionLocal() as s:
        _public_guard(s)
        recent = s.scalar(select(func.count()).select_from(Conversation).where(
            Conversation.ip_hash == iph, Conversation.created_at >= now() - timedelta(days=1)))
        if recent >= MAX_CHATS_PER_IP:
            raise HTTPException(429, "Ya iniciaste varias consultas hoy. Te responderemos pronto.")
        token = secrets.token_urlsafe(24)
        c = Conversation(agent="propuestas", kind="cliente", title=content.splitlines()[0][:80], client_name=name,
                         client_contact=contact, token=token, ip_hash=iph)
        s.add(c)
        s.commit()
        cid = c.id
    add_user_message(cid, f"Hola, soy {name} (contacto: {contact}). {content}")
    bg.add_task(run_chat, cid)
    return {"token": token}


def _by_token(s, token: str):
    from .db import Conversation
    c = s.scalars(select(Conversation).where(Conversation.token == token, Conversation.kind == "cliente")).first()
    if c is None:
        raise HTTPException(404, "Conversación no encontrada")
    return c


@app.get("/api/public/chats/{token}")
def public_get(token: str):
    with SessionLocal() as s:
        return _public_view(s, _by_token(s, token))


@app.post("/api/public/chats/{token}/messages", status_code=201)
def public_message(token: str, body: ChatMsg, bg: BackgroundTasks):
    from .chats import add_user_message, run_chat
    from .db import Message
    content = body.content.strip()[:1500]
    if not content:
        raise HTTPException(400, "Mensaje vacío")
    with SessionLocal() as s:
        _public_guard(s)
        c = _by_token(s, token)
        n = s.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == c.id, Message.role == "user"))
        if n >= MAX_MSGS_PER_CHAT:
            raise HTTPException(429, "Llegamos al límite de esta conversación. Aldair te contactará directamente.")
        cid = c.id
    if not add_user_message(cid, content):
        raise HTTPException(409, "Un momento, Valeria está respondiendo…")
    bg.add_task(run_chat, cid)
    with SessionLocal() as s:
        return _public_view(s, _by_token(s, token))


# ---------- Páginas web (área de marketing) ----------
def _page_response(html: str | None, status: int = 200):
    from .pages import CSP
    body = html or "<!DOCTYPE html><meta charset='utf-8'><title>No encontrada</title><p style='font-family:sans-serif;padding:40px'>Esta página no existe o aún no se publica.</p>"
    return HTMLResponse(body, status_code=status if html else 404,
                        headers={"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


@app.get("/p/{slug}")
def public_page(slug: str):
    from .pages import get_by_slug
    p = get_by_slug(slug)
    return _page_response(p.html_published if p else None)


@app.get("/preview/{slug}")
def preview_page(slug: str):
    from .pages import get_by_slug
    p = get_by_slug(slug)
    return _page_response(p.html_draft if p else None)


@app.get("/api/pages")
def api_pages():
    from .pages import list_pages
    return list_pages()


@app.post("/api/pages/{page_id}/publish")
def api_publish(page_id: int):
    from .pages import list_pages, publish
    publish(page_id)
    return list_pages()


@app.post("/api/pages/{page_id}/unpublish")
def api_unpublish(page_id: int):
    from .pages import list_pages, unpublish
    unpublish(page_id)
    return list_pages()
