"""Ejecuta las acciones propuestas cuando Aldair aprueba un borrador."""
from . import google, pages


def execute(p: dict, mode: str = "draft") -> str:
    if p.get("tipo") == "proyecto":
        return create_project(p)
    if p.get("tipo") == "pr":
        from . import github
        return github.close(p["repo"], p["number"]) if mode == "close" else github.merge(p["repo"], p["number"])
    if p.get("tipo") == "redeploy":
        from .infra import render_redeploy
        return render_redeploy(p["service_id"])
    if p.get("tipo") == "pagina":
        if mode == "skip":
            return "No se publicó"
        return pages.publish(p["page_id"])
    return google.execute(p, "send" if mode == "send" else "draft")


def create_project(p: dict) -> str:
    from . import github, infra
    repo = github.create_repo(p["nombre"], p.get("descripcion", ""), p.get("privado", True), p.get("archivos", []))
    msg = f"Repo creado: {repo['url']}"
    try:
        svc = infra.render_create(p["nombre"], f"https://github.com/{repo['full_name']}", repo["branch"], p.get("stack", "python"),
                                  p.get("build_command", ""), p.get("start_command", ""), p.get("publish_path", "."), p.get("region", "virginia"))
        msg += f" · Servicio gratis en Render: {svc['url'] or svc['dashboard'] or svc['id']} (el primer despliegue tarda unos minutos)"
    except Exception as e:  # noqa: BLE001
        msg += (f" · ⚠ No se pudo crear el servicio en Render: {e}. Revisa que la clave de Render permita crear servicios "
                "y que la app de Render en GitHub tenga acceso a todos tus repos; o pídeme crearlo.")
    return msg
