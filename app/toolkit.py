"""Arma las herramientas e instrucciones extra de cada agente (para encargos y chats)."""
from sqlalchemy import select

from .db import Task, get_setting


def recent_work(session, agent_id: str, exclude: int | None = None) -> str:
    """Los últimos encargos de este agente, para que sepa de qué le hablan ('¿cómo vas con lo que te encargué?')."""
    rows = session.scalars(select(Task).where(Task.agent == agent_id, Task.id != (exclude or 0))
                           .order_by(Task.created_at.desc()).limit(6)).all()
    if not rows:
        return ""
    est = {"pendiente": "en cola", "trabajando": "trabajando", "necesita_ok": "esperando OK de tu jefe", "aprobado": "aprobado",
           "rechazado": "rechazado", "error": "con error"}
    out = "\n\nTus encargos recientes (del más nuevo al más antiguo):"
    for t in rows:
        out += (f"\n- #{t.id} [{est.get(t.status, t.status)}] {t.created_at:%d/%m %H:%M} · Encargo: {t.instructions[:300]}"
                f"\n  Tu entrega: {(t.output or '(sin entrega aún)')[:400]}")
    return out + ("\nSi te preguntan por 'lo que te encargué', usa esta lista. Si una entrega quedó incompleta, "
                  "dilo con honestidad y continúa el trabajo.")


def assigned_work(session, lead: str) -> str:
    """Encargos que este jefe de área asignó a su equipo, para que pueda dar seguimiento."""
    from .agents import AGENTS
    mark = f"(Encargo asignado por {AGENTS[lead].nombre}.)"
    rows = session.scalars(select(Task).where(Task.source == "delegado", Task.instructions.contains(mark))
                           .order_by(Task.created_at.desc()).limit(6)).all()
    if not rows:
        return ""
    out = "\n\nEncargos que TÚ asignaste a tu equipo (del más nuevo al más antiguo):"
    for t in rows:
        quien = AGENTS[t.agent].nombre if t.agent in AGENTS else t.agent
        out += f"\n- #{t.id} → {quien} [{t.status}] Entrega: {(t.output or '(aún trabajando)')[:300]}"
    return out + "\nSi una entrega salió vacía o cortada, reasígnala con instrucciones más acotadas."


def build(agent_id: str, proposals: list, session=None, can_delegate: bool = True, exclude_task: int | None = None) -> tuple[str, list, dict]:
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
        # Martín propone redespliegues y despliegues; Elena lee (logs) y puede proponer desplegar sus proyectos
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

    from . import images
    if agent_id in images.AGENTS_WITH_IMAGES and images.configured():  # imágenes con IA (Google Gemini)
        tools.append(images.T_IMAGEN)
        handlers["generar_imagen"] = images.make_handler()
        u = images.usage()
        extra += images.PROMPT.format(jefe=jefe, usadas=u["usadas"], tope=u["tope"])

    if session is not None:
        extra += recent_work(session, agent_id, exclude_task)

    team = LEADS.get(agent_id)
    if team and session is not None:
        extra += assigned_work(session, agent_id)
    if team and can_delegate:  # jefes de área: asignan encargos a su equipo
        tools.append(T_ASIGNAR)
        handlers["asignar_tarea"] = make_assigner(agent_id, team)
        from .agents import AGENTS as _A
        extra += ("\nEres jefe/a de área: puedes asignar encargos a tu equipo con asignar_tarea ("
                  + ", ".join(f"{i}={_A[i].nombre}" for i in team if i in _A)
                  + "). Escribe instrucciones claras y completas. Las entregas van a la bandeja de tu jefe para su OK.")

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


# Jefes de área → a quién pueden asignar
LEADS = {
    "jefe": ["contenido", "portafolio", "prospeccion", "propuestas", "mentor", "admin", "marketing", "web", "soporte", "dev", "devops"],
    "marketing": ["web", "contenido"],
    "devops": ["soporte", "dev"],
}
T_ASIGNAR = {"name": "asignar_tarea", "description": "Asigna un encargo a alguien de tu equipo. Empieza a trabajar de inmediato y su entrega "
             "llega a la bandeja de tu jefe para su OK.",
             "input_schema": {"type": "object", "properties": {
                 "agente": {"type": "string", "description": "id del agente"}, "titulo": {"type": "string"},
                 "instrucciones": {"type": "string", "description": "encargo completo: contexto, qué entregar y criterios"}},
                 "required": ["agente", "instrucciones"]}}
MAX_ASSIGN = 5


def make_assigner(lead: str, team: list[str]):
    count = {"n": 0}

    def handle(_name: str, d: dict) -> str:
        import threading

        from .agents import AGENTS
        from .runner import create_task, run_task
        who = d.get("agente", "")
        if who not in team:
            return f"No puedes asignar a '{who}'. Tu equipo: {', '.join(team)}"
        if count["n"] >= MAX_ASSIGN:
            return f"Ya asignaste {MAX_ASSIGN} encargos en esta respuesta; espera a que terminen."
        count["n"] += 1
        quien = AGENTS[lead].nombre
        t = create_task(who, f"{d['instrucciones']}\n\n(Encargo asignado por {quien}.)", title=d.get("titulo"), source="delegado")
        threading.Thread(target=run_task, args=(t.id,), daemon=True).start()
        return f"Asignado a {AGENTS[who].nombre} (#{t.id}). Ya está trabajando."
    return handle
