"""Ejecuta las acciones propuestas cuando Aldair aprueba un borrador."""
from . import google, pages


def execute(p: dict, mode: str = "draft") -> str:
    if p.get("tipo") == "redeploy":
        from .infra import render_redeploy
        return render_redeploy(p["service_id"])
    if p.get("tipo") == "pagina":
        if mode == "skip":
            return "No se publicó"
        return pages.publish(p["page_id"])
    return google.execute(p, "send" if mode == "send" else "draft")
