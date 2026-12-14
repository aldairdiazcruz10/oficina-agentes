"""Worker opcional: úsalo si pones RUN_INLINE=0 (Render Background Worker)."""
import time

from sqlalchemy import select

from .db import SessionLocal, Task, init_db
from .runner import run_task


def main() -> None:
    init_db()
    print("Worker escuchando tareas pendientes…", flush=True)
    while True:
        with SessionLocal() as s:
            ids = s.scalars(
                select(Task.id).where(Task.status == "pendiente").order_by(Task.created_at).limit(5)
            ).all()
        for task_id in ids:
            run_task(task_id)
        if not ids:
            time.sleep(5)


if __name__ == "__main__":
    main()
