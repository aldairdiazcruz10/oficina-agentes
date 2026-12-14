# 🏢 Oficina de agentes

Un equipo de agentes de IA para tu marca como independiente. Cada agente prepara borradores
(contenido, propuestas, mensajes, planes) y **nada sale sin tu OK**.

**Stack:** FastAPI · SQLAlchemy · Postgres (Neon) · API de Claude · HTML/JS sin build · Render.

## El equipo

| id | Agente | Rol |
|---|---|---|
| `jefe` | Sofía | Jefa de gabinete: resumen diario y prioridades |
| `contenido` | Mateo | Posts de LinkedIn, guiones de TikTok/Reels |
| `portafolio` | Lucía | Casos de estudio y textos de tu web |
| `prospeccion` | Diego | Cliente ideal y mensajes de primer contacto |
| `propuestas` | Valeria | Propuestas y cotizaciones |
| `mentor` | Andrés | Plan de estudio semanal con mini proyecto |
| `admin` | Carla | Seguimientos, cobros, checklists |

Los nombres, roles y prompts están en `app/agents.py`. Tu marca (servicios, público, tono,
reglas) está en `config/marca.yaml`, que todos los agentes leen. **Empieza editando ese archivo.**

## Correr en local

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env        # pon tu ANTHROPIC_API_KEY (o MOCK_LLM=1 para probar gratis)
uvicorn app.main:app --reload --env-file .env
```

Abre http://localhost:8000. Sin `DATABASE_URL` usa SQLite local (`agencia.db`).

Las rutinas también se pueden correr a mano:

```bash
python -m app.cron resumen_diario      # contenido_semanal | prospeccion_semanal | plan_estudio
pytest -q                              # pruebas (usan MOCK_LLM, no gastan API)
```

## Flujo de una tarea

```
pendiente → trabajando → necesita_ok → aprobado
                              │  ↘ rechazado
                              └→ "Pedir cambios" (feedback) → pendiente → …
error → Reintentar
```

## API

| Método | Ruta | Para qué |
|---|---|---|
| GET | `/api/agents` | Equipo y conteo de tareas por estado |
| GET | `/api/tasks?status=necesita_ok&agent=contenido` | Listar tareas |
| POST | `/api/tasks` `{agent, instructions, title?}` | Asignar tarea |
| POST | `/api/tasks/{id}/approve` `{output?}` | Aprobar (opcionalmente con texto editado) |
| POST | `/api/tasks/{id}/revise` `{feedback}` | Pedir cambios |
| POST | `/api/tasks/{id}/reject` | Rechazar |
| POST | `/api/tasks/{id}/retry` | Reintentar si hubo error |
| POST | `/api/jobs/{job}` | Lanzar una rutina a mano |

Docs interactivas: `/docs`.

## Desplegar (Neon + Render)

1. **Neon:** crea un proyecto y copia la connection string (`postgresql://…?sslmode=require`).
   Las tablas se crean solas al arrancar.
2. **GitHub:** sube este repo (el `.gitignore` ya excluye `.env` y la base local).
3. **Render → New → Blueprint** y elige el repo: `render.yaml` crea el web service y 3 cron jobs.
   Rellena `DATABASE_URL`, `ANTHROPIC_API_KEY` y `DASHBOARD_PASSWORD`.
   - Los cron jobs necesitan Postgres: SQLite no se comparte entre servicios.
   - Los horarios están en UTC (Lima = UTC-5); ajústalos en `render.yaml`.
4. Entra a la URL de Render; el navegador te pedirá la contraseña (cualquier usuario + `DASHBOARD_PASSWORD`).

Si las tareas se vuelven pesadas, pon `RUN_INLINE=0` y agrega un Background Worker con
`python -m app.worker`.

## Siguientes pasos sugeridos

- **Herramientas por agente:** que Diego busque en la web o lea tu CRM, que Carla lea tu
  Gmail (tool use de la API de Claude).
- **"Enviar al aprobar":** publicar o enviar por correo automáticamente cuando apruebas.
- **Chat con Sofía** que cree tareas para los demás agentes a partir de una sola instrucción.
- **Tabla `leads`** y vista de calendario de contenido.
- **La oficina isométrica** del video (Three.js o PixiJS) sobre esta misma API.
- **Login real** (OAuth) en lugar de HTTP Basic si algún día compartes el panel.
