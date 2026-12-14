"""Tareas programadas. Uso: python -m app.cron <trabajo>"""
import sys

from .db import init_db
from .runner import create_task, run_task

JOBS: dict[str, tuple[str, str, str]] = {
    "resumen_diario": (
        "jefe", "Resumen del día",
        "Dame el resumen del día: qué necesita mi OK (en orden de prioridad), qué está "
        "atascado y las 3 prioridades de hoy. Propón como máximo 3 tareas nuevas para el equipo.",
    ),
    "contenido_semanal": (
        "contenido", "Contenido de la semana",
        "Prepara el contenido de esta semana: 3 posts de LinkedIn y 2 guiones de TikTok/Reels "
        "(30–45 s). Varía los temas entre los servicios. Indica qué día publicar cada uno.",
    ),
    "prospeccion_semanal": (
        "prospeccion", "Prospección de la semana",
        "Elige un nicho de mi público objetivo para esta semana, explica por qué, lista 5 "
        "problemas típicos que puedo resolverles y redacta 3 mensajes de primer contacto "
        "(LinkedIn, WhatsApp y correo) con campos [NOMBRE] y [NEGOCIO] para personalizar.",
    ),
    "plan_estudio": (
        "mentor", "Plan de estudio semanal",
        "Arma mi plan de estudio de esta semana con un mini proyecto que pueda mostrar en "
        "mi portafolio y convertir en contenido.",
    ),
}


def run_job(name: str) -> int:
    agent, title, instructions = JOBS[name]
    task = create_task(agent, instructions, title=title, source="cron")
    run_task(task.id)
    return task.id


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in JOBS:
        sys.exit(f"Uso: python -m app.cron [{'|'.join(JOBS)}]")
    init_db()
    print(f"Tarea #{run_job(sys.argv[1])} creada")
