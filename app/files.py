"""Adjuntos: se guardan en la base de datos y se le pasan a Claude como imagen, PDF o texto."""
import base64
import io

from sqlalchemy import select

from .db import Attachment, SessionLocal

MAX_BYTES = 10 * 1024 * 1024
IMAGE_MAX = 5 * 1024 * 1024  # límite de la API por imagen
IMAGES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
TEXT_EXT = (".txt", ".md", ".csv", ".json", ".html", ".htm", ".xml", ".py", ".js", ".sql", ".yaml", ".yml")
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Rejected(Exception):
    pass


def _extract(name: str, mime: str, data: bytes) -> str | None:
    low = name.lower()
    if mime == DOCX or low.endswith(".docx"):
        import docx
        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            parts += [" | ".join(c.text.strip() for c in row.cells) for row in t.rows]
        return "\n".join(parts)
    if mime == XLSX or low.endswith(".xlsx"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets[:5]:
            out.append(f"## Hoja: {ws.title}")
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 300:
                    out.append("… (más filas)")
                    break
                if any(v is not None for v in row):
                    out.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(out)
    if mime.startswith("text/") or low.endswith(TEXT_EXT):
        return data.decode("utf-8", "replace")
    return None


def save_upload(filename: str, mime: str, data: bytes) -> Attachment:
    name = (filename or "archivo").replace("/", "_")[-200:]
    mime = (mime or "application/octet-stream").lower()
    if not data:
        raise Rejected("El archivo está vacío.")
    if len(data) > MAX_BYTES:
        raise Rejected("El archivo pesa más de 10 MB.")
    if name.lower().endswith(".pdf"):
        mime = "application/pdf"
    text = None
    if mime in IMAGES:
        if len(data) > IMAGE_MAX:
            raise Rejected("Las imágenes pueden pesar hasta 5 MB.")
    elif mime != "application/pdf":
        text = _extract(name, mime, data)
        if text is None:
            raise Rejected("Formato no soportado. Usa PDF, imágenes, Word (.docx), Excel (.xlsx) o texto.")
    with SessionLocal() as s:
        a = Attachment(filename=name, mime=mime, size=len(data), data=data, text=(text or None) and text[:200000])
        s.add(a)
        s.commit()
        s.refresh(a)
        return a


def link(ids: list[int] | None, task_id: int | None = None, message_id: int | None = None) -> None:
    if not ids:
        return
    with SessionLocal() as s:
        for a in s.scalars(select(Attachment).where(Attachment.id.in_(ids))):
            if a.task_id is None and a.message_id is None:  # solo adjuntos sueltos
                a.task_id, a.message_id = task_id, message_id
        s.commit()


def for_task(session, task_id: int) -> list[Attachment]:
    return list(session.scalars(select(Attachment).where(Attachment.task_id == task_id).order_by(Attachment.id)))


def for_messages(session, ids: list[int]) -> dict[int, list[Attachment]]:
    out: dict[int, list[Attachment]] = {}
    if ids:
        for a in session.scalars(select(Attachment).where(Attachment.message_id.in_(ids)).order_by(Attachment.id)):
            out.setdefault(a.message_id, []).append(a)
    return out


def blocks(atts: list[Attachment]) -> list[dict]:
    """Bloques de contenido para la API de Claude."""
    out = []
    for a in atts:
        if a.mime in IMAGES:
            out.append({"type": "image", "source": {"type": "base64", "media_type": a.mime, "data": base64.b64encode(a.data).decode()}})
        elif a.mime == "application/pdf":
            out.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                        "data": base64.b64encode(a.data).decode()}, "title": a.filename})
        else:
            out.append({"type": "text", "text": f"<archivo nombre=\"{a.filename}\">\n{(a.text or '')[:60000]}\n</archivo>"})
    return out


def with_files(text: str, atts: list[Attachment]):
    if not atts:
        return text
    names = ", ".join(a.filename for a in atts)
    return blocks(atts) + [{"type": "text", "text": f"{text}\n\n(Adjuntos: {names})"}]
