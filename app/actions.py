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
    env, db_note = {}, ""
    if p.get("base_de_datos") and p.get("stack") != "static":
        try:
            db = infra.neon_create(p["nombre"], p.get("region", "virginia"))
            env["DATABASE_URL"] = db["uri"]  # pasa directo de Neon a Render: nadie la ve
            msg += f" · Base de datos Postgres creada en Neon (proyecto {db['id']})"
        except Exception as e:  # noqa: BLE001
            db_note = f" · ⚠ No se pudo crear la base en Neon: {e}. La app usará SQLite temporal hasta que conectes una."
    args = (p["nombre"], f"https://github.com/{repo['full_name']}", repo["branch"], p.get("stack", "python"),
            p.get("build_command", ""), p.get("start_command", ""), p.get("publish_path", "."), p.get("region", "virginia"))
    try:
        try:
            svc = infra.render_create(*args, env=env or None)
        except RuntimeError as e:
            if not env or "403" not in str(e):
                raise
            svc = infra.render_create(*args)  # la clave no permite variables: se crea sin ellas
            db_note += (" · ⚠ El servicio se creó sin DATABASE_URL porque tu clave de Render no permite variables. "
                        "Copia la cadena desde Neon Console (proyecto del mismo nombre) y pégala en Render → Environment.")
        msg += f" · Servicio gratis en Render: {svc['url'] or svc['dashboard'] or svc['id']} (el primer despliegue tarda unos minutos)"
        if env:
            msg += " · DATABASE_URL conectada automáticamente" if "sin DATABASE_URL" not in db_note else ""
    except Exception as e:  # noqa: BLE001
        msg += (f" · ⚠ No se pudo crear el servicio en Render: {e}. Revisa que la clave de Render permita crear servicios "
                "y que la app de Render en GitHub tenga acceso a todos tus repos; o pídeme crearlo.")
    return msg + db_note
