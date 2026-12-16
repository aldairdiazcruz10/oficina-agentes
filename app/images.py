"""Generación de imágenes para el equipo de marketing (Camila, Mateo, Bruno) con la API de Google Gemini.

- La clave (GEMINI_API_KEY) solo vive en Render → Environment.
- Hay un tope de imágenes por mes (ajustable en ⚙️) para que el gasto nunca se pase.
- Las imágenes se guardan en la base de datos; Aldair las ve en la tarea y las puede descargar.
- Si una página publicada usa una imagen, se sirve por un enlace público firmado (/media/...).
"""
import base64
import hashlib
import hmac
import os
from datetime import datetime

import httpx

from .db import Attachment, SessionLocal, get_setting, set_setting

MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image")
COST = float(os.getenv("GEMINI_IMAGE_COST", "0.07"))  # USD aprox. por imagen (para mostrar el gasto estimado)
DEFAULT_CAP = 60
AGENTS_WITH_IMAGES = ("marketing", "contenido", "web")
RATIOS = ["1:1", "4:5", "9:16", "16:9", "3:2", "2:3", "4:3", "3:4", "21:9"]


def configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def _month() -> str:
    return datetime.now().strftime("%Y-%m")


def usage() -> dict:
    used = get_setting("imagenes_uso") or ""
    month, _, n = used.partition(":")
    count = int(n) if month == _month() and n.isdigit() else 0
    cap_s = get_setting("tope_imagenes_mes")
    cap = int(cap_s) if cap_s and cap_s.isdigit() else DEFAULT_CAP
    return {"usadas": count, "tope": cap, "gasto_estimado_usd": round(count * COST, 2), "costo_por_imagen_usd": COST,
            "conectado": configured(), "modelo": MODEL}


def _count_one() -> None:
    set_setting("imagenes_uso", f"{_month()}:{usage()['usadas'] + 1}")


def media_token(att_id: int) -> str:
    secret = (os.getenv("APP_SECRET") or os.getenv("DASHBOARD_PASSWORD") or "dev-secret").encode()
    return hmac.new(secret, f"media:{att_id}".encode(), hashlib.sha256).hexdigest()[:24]


def _call_api(prompt: str, ratio: str, ref: list[dict]) -> tuple[bytes, str]:
    parts = [{"text": prompt}] + [{"inlineData": {"mimeType": r["mime"], "data": r["data"]}} for r in ref]
    r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
                   headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=120,
                   json={"contents": [{"role": "user", "parts": parts}],
                         "generationConfig": {"responseModalities": ["IMAGE", "TEXT"], "imageConfig": {"aspectRatio": ratio}}})
    if r.status_code >= 400:
        msg = r.text[:300]
        if r.status_code == 429 or "quota" in msg.lower() or "billing" in msg.lower():
            raise RuntimeError("Google rechazó la imagen por cuota o facturación: revisa que tu proyecto de Google AI Studio "
                               f"tenga la facturación activa. Detalle: {msg}")
        raise RuntimeError(f"Google respondió {r.status_code}: {msg}")
    for cand in r.json().get("candidates") or []:
        for p in (cand.get("content") or {}).get("parts") or []:
            inline = p.get("inlineData") or p.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"]), inline.get("mimeType") or inline.get("mime_type") or "image/png"
    raise RuntimeError("Google no devolvió una imagen (puede haberla bloqueado por sus políticas). Prueba con otra descripción.")


def generate(prompt: str, ratio: str = "1:1", name: str = "imagen", ref_ids: list[int] | None = None) -> Attachment:
    if not configured():
        raise RuntimeError("Falta GEMINI_API_KEY en Render → Environment.")
    u = usage()
    if u["usadas"] >= u["tope"]:
        raise RuntimeError(f"Se alcanzó el tope de {u['tope']} imágenes este mes. Aldair puede subirlo en ⚙️ Perfil y tarifas.")
    ref = []
    with SessionLocal() as s:
        for i in (ref_ids or [])[:3]:
            a = s.get(Attachment, int(i))
            if a and a.mime.startswith("image/"):
                ref.append({"mime": a.mime, "data": base64.b64encode(a.data).decode()})
    data, mime = _call_api(prompt, ratio if ratio in RATIOS else "1:1", ref)
    _count_one()
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}.get(mime, "png")
    from .pages import slugify
    with SessionLocal() as s:
        a = Attachment(filename=f"{slugify(name)[:50]}.{ext}", mime=mime, size=len(data), data=data,
                       text=f"Imagen generada · {prompt[:500]}")
        s.add(a)
        s.commit()
        s.refresh(a)
        s.expunge(a)
        return a


T_IMAGEN = {"name": "generar_imagen", "description": (
    "Genera una imagen con IA (post para redes, banner, foto de portafolio, ilustración, boceto de logo). "
    "Cada imagen cuesta dinero a tu jefe y hay un tope mensual: genera solo las necesarias (normalmente 1 a 3) "
    "y con una descripción detallada en inglés o español: sujeto, estilo, colores de la marca, composición, luz y texto exacto si lleva."),
    "input_schema": {"type": "object", "properties": {
        "descripcion": {"type": "string", "description": "prompt detallado de la imagen"},
        "formato": {"type": "string", "enum": RATIOS, "description": "1:1 post, 4:5 Instagram vertical, 9:16 historias/reels, 16:9 banner o web, 4:1 no existe"},
        "nombre": {"type": "string", "description": "nombre corto del archivo, p. ej. post-lanzamiento"},
        "referencias": {"type": "array", "items": {"type": "integer"}, "description": "ids de imágenes ya existentes para editar o usar de referencia (máx. 3)"}},
        "required": ["descripcion"]}}

PROMPT = """
Puedes generar imágenes con generar_imagen (cuesta dinero: usa las justas; este mes van {usadas} de {tope}).
- Al generar, recibirás la imagen para revisarla: si el texto salió mal escrito o no se ve bien, dilo con honestidad y,
  si vale la pena, genera UNA nueva versión corregida.
- En tu respuesta incluye cada imagen con su línea markdown tal como te la devuelve la herramienta, para que {jefe} la vea.
- Para usarla en una página web publicada, usa el enlace público /media/... que te devuelve la herramienta.
- Los logos generados suelen tener detalles de texto imperfectos: preséntalos como propuesta o inspiración."""


def make_handler():
    def handle(_name: str, d: dict):
        try:
            a = generate(d["descripcion"], d.get("formato") or "1:1", d.get("nombre") or "imagen", d.get("referencias"))
        except Exception as e:  # noqa: BLE001
            return f"No se pudo generar: {e}"
        u = usage()
        info = (f"Imagen generada (id={a.id}). Inclúyela en tu respuesta así:\n![{a.filename}](/api/uploads/{a.id})\n"
                f"Enlace público para páginas web: /media/{a.id}-{media_token(a.id)}\n"
                f"Uso este mes: {u['usadas']}/{u['tope']} imágenes (~US$ {u['gasto_estimado_usd']}).")
        if a.size > 3_500_000:
            return info
        return [{"type": "text", "text": info},
                {"type": "image", "source": {"type": "base64", "media_type": a.mime, "data": base64.b64encode(a.data).decode()}}]
    return handle
