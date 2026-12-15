"""Ejecuta una tarea: la reclama, llama al agente y deja el borrador esperando tu OK."""
from datetime import timedelta

from sqlalchemy import select, update

from .agents import AGENTS, build_system
from .db import SessionLocal, Task, now
from .llm import complete, complete_with_tools


def team_snapshot(session) -> str:
    """Resumen del estado del equipo para la jefa de gabinete."""
    abiertas = session.scalars(
        select(Task).where(Task.status.not_in(["aprobado", "rechazado"])).order_by(Task.created_at)
    ).all()
    recientes = session.scalars(
        select(Task).where(Task.status == "aprobado", Task.updated_at >= now() - timedelta(days=7))
    ).all()
    lineas = ["Tareas abiertas:"]
    for t in abiertas:
        if t.agent == "jefe":
            continue
        a = AGENTS.get(t.agent)
        quien = f"{a.nombre} ({a.rol})" if a else t.agent
        lineas.append(f"- #{t.id} [{t.status}] {quien}: {t.title} (creada {t.created_at:%d/%m %H:%M})")
    if len(lineas) == 1:
        lineas.append("- (ninguna)")
    lineas.append(f"\nAprobadas en los últimos 7 días: {len(recientes)}")
    for t in recientes[:15]:
        lineas.append(f"- #{t.id} {t.agent}: {t.title}")
    from .meetings import agenda_text
    lineas.append("\nSala de juntas:\n" + agenda_text(session))
    return "\n".join(lineas)


def run_task(task_id: int) -> None:
    with SessionLocal() as s:
        # Reclamo atómico: si otro proceso ya la tomó, no hacemos nada.
        claimed = s.execute(
            update(Task)
            .where(Task.id == task_id, Task.status == "pendiente")
            .values(status="trabajando", updated_at=now())
        ).rowcount
        s.commit()
        if claimed != 1:
            return

        task = s.get(Task, task_id)
        agent = AGENTS.get(task.agent)
        if agent is None:
            task.status, task.error = "error", f"Agente desconocido: {task.agent}"
            s.commit()
            return

        prompt = task.instructions
        if task.agent == "jefe":
            from .meetings import lima_now
            prompt += f"\n\nAhora es {lima_now()}.\nEstado actual del equipo:\n" + team_snapshot(s)

        messages = [{"role": "user", "content": prompt}]
        if task.output and task.feedback:  # revisión pedida desde el dashboard
            messages += [
                {"role": "assistant", "content": task.output},
                {"role": "user", "content": f"Corrige el borrador con este feedback:\n{task.feedback}"},
            ]

        try:
            import json

            from . import google
            from .config import load_brand
            from .meetings import SOFIA_TOOLS, handle_sofia_tool

            system, tools, handlers, proposals = build_system(agent), [], {}, []
            if task.agent == "jefe":  # Sofía puede ver y reservar la sala de juntas
                tools += SOFIA_TOOLS
                handlers.update({t["name"]: handle_sofia_tool for t in SOFIA_TOOLS})
            gtools = google.AGENT_TOOLS.get(task.agent, [])
            if gtools and google.connected():  # Gmail / Calendar
                tools += gtools
                gh = google.make_handler(proposals)
                handlers.update({t["name"]: gh for t in gtools})
                system += google.PROMPT_EXTRA.format(jefe=load_brand().get("jefe", "tu jefe"))
            from .config import WEB_ACCESS
            from .llm import WEB_PROMPT, WEB_TOOLS
            if WEB_ACCESS:  # salida a internet (la ejecuta la API de Claude)
                tools += WEB_TOOLS
                system += WEB_PROMPT
            if tools:
                task.output = complete_with_tools(system, messages, tools, lambda n, d: handlers[n](n, d))
            else:
                task.output = complete(system, messages)
            task.proposals = json.dumps(proposals, ensure_ascii=False) if proposals else None
            task.results = None
            task.status, task.error = "necesita_ok", None
        except Exception as e:  # noqa: BLE001
            task.status, task.error = "error", str(e)[:2000]
        s.commit()


def create_task(agent: str, instructions: str, title: str | None = None, source: str = "manual") -> Task:
    with SessionLocal() as s:
        task = Task(
            agent=agent,
            title=(title or instructions.strip().splitlines()[0])[:200],
            instructions=instructions,
            source=source,
        )
        s.add(task)
        s.commit()
        s.refresh(task)
        return task
