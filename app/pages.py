"""Páginas web que arma Bruno (portafolio, landing de servicios…).

Se guardan como borrador; se publican en /p/<slug> solo cuando Aldair aprueba.
Se sirven con una CSP 'sandbox' sin scripts: aunque una página trajera código, no puede
tocar el panel ni usar la sesión de Aldair.
"""
import re
import unicodedata

from sqlalchemy import select

from .db import Page, SessionLocal, now

CSP = ("sandbox allow-popups allow-popups-to-escape-sandbox allow-top-navigation-by-user-activation; "
       "default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
       "img-src 'self' https: data:; media-src https:; form-action 'none'; base-uri 'none'")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:60] or "pagina"


def save_draft(slug: str, title: str, html: str) -> Page:
    slug = slugify(slug)
    if "<html" not in html.lower():
        html = f"<!DOCTYPE html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>{title}</title></head><body>{html}</body></html>"
    with SessionLocal() as s:
        p = s.scalars(select(Page).where(Page.slug == slug)).first() or Page(slug=slug)
        p.title, p.html_draft, p.updated_at = title[:200], html, now()
        s.add(p)
        s.commit()
        s.refresh(p)
        return p


def publish(page_id: int) -> str:
    with SessionLocal() as s:
        p = s.get(Page, int(page_id))
        if p is None:
            raise RuntimeError("La página ya no existe")
        p.html_published, p.published_at = p.html_draft, now()
        s.commit()
        return f"Página publicada: /p/{p.slug}"


def unpublish(page_id: int) -> None:
    with SessionLocal() as s:
        p = s.get(Page, int(page_id))
        if p:
            p.html_published, p.published_at = None, None
            s.commit()


def list_pages() -> list[dict]:
    with SessionLocal() as s:
        return [p.to_dict() for p in s.scalars(select(Page).order_by(Page.updated_at.desc()))]


def get_by_slug(slug: str) -> Page | None:
    with SessionLocal() as s:
        return s.scalars(select(Page).where(Page.slug == slug)).first()


# ---------- Herramientas para Bruno (y Camila) ----------
T_GUARDAR = {"name": "guardar_pagina",
             "description": "Guarda la página web COMPLETA (un solo archivo HTML con el CSS dentro) como borrador. "
                            "Tu jefe la verá en vista previa y decidirá si se publica en /p/<slug>. Si el slug ya existe, la reemplaza.",
             "input_schema": {"type": "object", "properties": {
                 "slug": {"type": "string", "description": "ej. 'portafolio' o 'servicios'"},
                 "titulo": {"type": "string"}, "html": {"type": "string", "description": "documento HTML completo"}},
                 "required": ["slug", "titulo", "html"]}}
T_LISTAR = {"name": "ver_paginas", "description": "Lista las páginas web existentes (borradores y publicadas).",
            "input_schema": {"type": "object", "properties": {}}}
T_LEER = {"name": "leer_pagina", "description": "Devuelve el HTML del borrador de una página para editarla.",
          "input_schema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]}}

PROMPT_WEB = """
Construyes páginas web reales con guardar_pagina. Reglas técnicas:
- Un solo documento HTML completo, responsive (móvil primero), con <style> dentro. Puedes usar Google Fonts.
- SIN JavaScript (no se ejecuta): animaciones y menús solo con CSS. Imágenes solo por URL https o SVG inline.
- Diseño moderno y profesional, con buena jerarquía, contraste accesible y en español.
- Usa la info real de la marca, servicios y trabajos aprobados. No inventes clientes, testimonios, métricas ni logos:
  usa [COMPLETAR: ...] donde falte algo. Botón de contacto hacia /cotizar.
- Después de guardar, resume en el chat qué secciones tiene y qué falta completar."""


def make_handler(proposals: list):
    def handle(name: str, d: dict) -> str:
        try:
            if name == "guardar_pagina":
                p = save_draft(d["slug"], d.get("titulo", d["slug"]), d["html"])
                proposals[:] = [x for x in proposals if not (x.get("tipo") == "pagina" and x.get("page_id") == p.id)]
                proposals.append({"tipo": "pagina", "page_id": p.id, "slug": p.slug, "titulo": p.title})
                return f"Borrador guardado. Vista previa: /preview/{p.slug} · Se publicará en /p/{p.slug} si tu jefe lo aprueba."
            if name == "ver_paginas":
                ps = list_pages()
                return "\n".join(f"- {p['slug']}: {p['title']} ({'publicada' if p['published'] else 'borrador'})" for p in ps) or "No hay páginas aún."
            if name == "leer_pagina":
                p = get_by_slug(slugify(d["slug"]))
                return p.html_draft[:40000] if p else "No existe esa página."
            return f"Herramienta desconocida: {name}"
        except Exception as e:  # noqa: BLE001
            return f"Error: {e}"
    return handle
