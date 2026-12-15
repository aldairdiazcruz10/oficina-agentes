from datetime import datetime, timezone

from sqlalchemy import DateTime, LargeBinary, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import DATABASE_URL

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=_connect_args)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# Estados: pendiente -> trabajando -> necesita_ok -> aprobado | rechazado  (o error)
FINAL_STATES = {"aprobado", "rechazado"}


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(200))
    instructions: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pendiente", index=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual | cron
    proposals: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: acciones propuestas (correo, evento)
    results: Mapped[str | None] = mapped_column(Text, nullable=True)    # JSON: resultado al ejecutarlas
    decided_by: Mapped[str | None] = mapped_column(String(40), nullable=True)   # aldair | sofia
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)      # motivo / nota de Sofía
    sofia_reviews: Mapped[int | None] = mapped_column(nullable=True, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "agent": self.agent,
            "title": self.title,
            "instructions": self.instructions,
            "status": self.status,
            "output": self.output,
            "feedback": self.feedback,
            "error": self.error,
            "source": self.source,
            "proposals": __import__("json").loads(self.proposals) if self.proposals else [],
            "results": __import__("json").loads(self.results) if self.results else [],
            "decided_by": self.decided_by,
            "decision_note": self.decision_note,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


# Reuniones: programada -> en_curso -> terminada  (o cancelada / error)
class Meeting(Base):
    __tablename__ = "meetings"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    objective: Mapped[str] = mapped_column(Text, default="")
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    participants: Mapped[str] = mapped_column(String(300))  # ids separados por coma
    status: Mapped[str] = mapped_column(String(20), default="programada", index=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON [{agente, texto}]
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    actions: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON [{agente, tarea}]
    actions_done: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[str] = mapped_column(String(40), default="aldair")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    def to_dict(self) -> dict:
        import json

        def iso(dt):
            if dt is None:
                return None
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()

        return {
            "id": self.id,
            "title": self.title,
            "objective": self.objective,
            "scheduled_at": iso(self.scheduled_at),
            "participants": [p for p in self.participants.split(",") if p],
            "status": self.status,
            "transcript": json.loads(self.transcript) if self.transcript else [],
            "summary": self.summary,
            "actions": json.loads(self.actions) if self.actions else [],
            "actions_done": self.actions_done,
            "created_by": self.created_by,
            "error": self.error,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


class Integration(Base):
    """Cuentas externas conectadas (Google). El token va cifrado."""
    __tablename__ = "integrations"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    account: Mapped[str] = mapped_column(String(200), default="")
    token_enc: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text, default="")
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Page(Base):
    """Páginas web que arma Bruno. Se ven en vista previa y se publican con el OK de Aldair."""
    __tablename__ = "pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    html_draft: Mapped[str] = mapped_column(Text, default="")
    html_published: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    def to_dict(self) -> dict:
        def iso(dt):
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat() if dt else None
        return {"id": self.id, "slug": self.slug, "title": self.title, "published": self.html_published is not None,
                "pending_changes": self.html_published is not None and self.html_published != self.html_draft,
                "published_at": iso(self.published_at), "updated_at": iso(self.updated_at), "size": len(self.html_draft or "")}


class Setting(Base):
    """Ajustes editables desde el panel (marca, tarifas, chat público)."""
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Conversation(Base):
    """Chats: 'interno' (Aldair con un agente) o 'cliente' (chat público para cotizar)."""
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(20), default="interno", index=True)
    title: Mapped[str] = mapped_column(String(200), default="Chat")
    client_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    client_contact: Mapped[str | None] = mapped_column(String(200), nullable=True)
    token: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # para que el cliente retome su chat
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    busy: Mapped[bool] = mapped_column(default=False)
    task_id: Mapped[int | None] = mapped_column(nullable=True)  # última cotización/borrador entregado
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    def to_dict(self) -> dict:
        def iso(dt):
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat() if dt else None
        return {"id": self.id, "agent": self.agent, "kind": self.kind, "title": self.title,
                "client_name": self.client_name, "client_contact": self.client_contact, "busy": self.busy,
                "task_id": self.task_id, "created_at": iso(self.created_at), "updated_at": iso(self.updated_at)}


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(index=True)
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    def to_dict(self) -> dict:
        dt = self.created_at
        return {"id": self.id, "role": self.role, "content": self.content,
                "created_at": (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat() if dt else None}


class Attachment(Base):
    """Archivos que Aldair adjunta a un encargo o a un mensaje de chat."""
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int | None] = mapped_column(nullable=True, index=True)
    message_id: Mapped[int | None] = mapped_column(nullable=True, index=True)
    filename: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(120))
    size: Mapped[int] = mapped_column(default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)  # texto extraído (Word, Excel, txt…)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    def to_dict(self) -> dict:
        return {"id": self.id, "filename": self.filename, "mime": self.mime, "size": self.size,
                "kind": "imagen" if self.mime.startswith("image/") else "pdf" if self.mime == "application/pdf" else "texto"}


def get_setting(key: str, default: str = "") -> str:
    with SessionLocal() as s:
        row = s.get(Setting, key)
        return row.value if row and row.value is not None else default


def set_setting(key: str, value: str) -> None:
    with SessionLocal() as s:
        row = s.get(Setting, key) or Setting(key=key)
        row.value = value
        s.add(row)
        s.commit()


def migrate() -> None:
    """Agrega columnas nuevas a tablas existentes (create_all no lo hace)."""
    from sqlalchemy import inspect, text
    cols = {c["name"] for c in inspect(engine).get_columns("tasks")}
    with engine.begin() as conn:
        for name, typ in (("proposals", "TEXT"), ("results", "TEXT"), ("decided_by", "VARCHAR(40)"),
                          ("decision_note", "TEXT"), ("sofia_reviews", "INTEGER")):
            if name not in cols:
                conn.execute(text(f"ALTER TABLE tasks ADD COLUMN {name} {typ}"))


def init_db() -> None:
    Base.metadata.create_all(engine)
    migrate()
