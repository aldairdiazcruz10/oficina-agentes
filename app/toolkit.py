"""Arma las herramientas e instrucciones extra de cada agente (para encargos y chats)."""
from sqlalchemy import select

from .db import Task, get_setting


def build(agent_id: str, proposals: list, session=None) -> tuple[str, list, dict]:
    from . import delegation, google, pages
    from .config import WEB_ACCESS, load_brand
    from .llm import WEB_PROMPT, WEB_TOOLS
    from .meetings import SOFIA_TOOLS, handle_sofia_tool

    jefe = load_brand().get("jefe", "tu jefe")
    extra, tools, handlers = "", [], {}

    if agent_id == "jefe":  # sala de juntas + revisar/decidir borradores
        tools += SOFIA_TOOLS
        handlers.update({t["name"]: handle_sofia_tool for t in SOFIA_TOOLS})
        dtools = delegation.tools_for_sofia()
        tools += dtools
        handlers.update({t["name"]: delegation.handle for t in dtools})
        extra += ("\nPuedes leer los borradores del equipo con ver_borrador."
                  + ("\n" + delegation.PROMPT.format(jefe=jefe, reglas=get_setting("reglas_sofia") or "- usa tu criterio")
                     if delegation.enabled() else f"\nNo puedes aprobar: esa decisión es de {jefe} (la delegación está apagada)."))

    gtools = google.AGENT_TOOLS.get(agent_id, [])
    if gtools and google.connected():
        tools += gtools
        gh = google.make_handler(proposals)
        handlers.update({t["name"]: gh for t in gtools})
        extra += google.PROMPT_EXTRA.format(jefe=jefe)

    if agent_id in ("web", "marketing"):
        ptools = [pages.T_GUARDAR, pages.T_LISTAR, pages.T_LEER] if agent_id == "web" else [pages.T_LISTAR]
        tools += ptools
        ph = pages.make_handler(proposals)
        handlers.update({t["name"]: ph for t in ptools})
        if agent_id == "web":
            extra += pages.PROMPT_WEB
        if session is not None:  # trabajos aprobados del equipo como material
            done = session.scalars(select(Task).where(Task.status == "aprobado", Task.agent.in_(["portafolio", "contenido", "marketing", "web"]))
                                   .order_by(Task.updated_at.desc()).limit(6)).all()
            if done:
                extra += "\n\nMaterial aprobado por " + jefe + " (úsalo como fuente):\n" + "\n---\n".join(
                    f"[{t.agent}] {t.title}\n{(t.output or '')[:1500]}" for t in done)

    if agent_id in ("devops", "dev"):  # Render, Neon y salud de la oficina
        from . import infra
        # Martín puede proponer redespliegues; Elena solo lee (logs, despliegues) para depurar
        itools = infra.T if agent_id == "devops" else [t for t in infra.T if t["name"] != "proponer_redespliegue"]
        tools += itools
        ih = infra.make_handler(proposals)
        handlers.update({t["name"]: ih for t in itools})
        extra += infra.PROMPT.format(jefe=jefe)
        if agent_id == "dev":
            extra += ("\nTienes acceso de SOLO LECTURA a Render y Neon para depurar errores con los logs reales. "
                      "Si el problema es de infraestructura (caídas, memoria, despliegues), recomienda pasárselo a Martín.")

    if agent_id in ("dev", "web"):  # GitHub: leer repos y proponer cambios como PR
        from . import github
        if github.configured():
            gtools = github.T + [github.T_PROYECTO]
            tools += gtools
            gh = github.make_handler(proposals)
            handlers.update({t["name"]: gh for t in gtools})
            extra += github.PROMPT.format(jefe=jefe)

    from . import memory  # todos pueden guardar datos estables en la memoria compartida
    from .agents import AGENTS
    tools.append(memory.T_RECORDAR)
    handlers["recordar"] = memory.make_handler(AGENTS[agent_id].nombre if agent_id in AGENTS else agent_id)
    extra += ("\nSi tu jefe te cuenta un dato estable sobre él, su negocio o sus sistemas, guárdalo con recordar "
              "(sin contraseñas). Usa la base de conocimiento y la memoria antes de preguntar algo que ya sabes.")

    if WEB_ACCESS:
        tools += WEB_TOOLS
        extra += WEB_PROMPT
    return extra, tools, handlers
