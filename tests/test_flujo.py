import os
import tempfile

os.environ["MOCK_LLM"] = "1"
os.environ["RUN_INLINE"] = "1"
os.environ["DASHBOARD_PASSWORD"] = ""
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def test_flujo_completo():
    with TestClient(app) as c:
        assert len(c.get("/api/agents").json()) == 7

        # crear tarea -> el agente la ejecuta -> espera mi OK
        t = c.post("/api/tasks", json={"agent": "contenido", "instructions": "3 hooks para restaurantes"}).json()
        t = c.get(f"/api/tasks/{t['id']}").json()
        assert t["status"] == "necesita_ok" and "[MOCK]" in t["output"]

        # pedir cambios -> vuelve a necesitar OK
        t = c.post(f"/api/tasks/{t['id']}/revise", json={"feedback": "más corto"}).json()
        assert c.get(f"/api/tasks/{t['id']}").json()["status"] == "necesita_ok"

        # aprobar con texto editado
        t = c.post(f"/api/tasks/{t['id']}/approve", json={"output": "versión final"}).json()
        assert t["status"] == "aprobado" and t["output"] == "versión final"

        # rutina de la jefa de gabinete ve el estado del equipo
        j = c.post("/api/jobs/resumen_diario").json()
        j = c.get(f"/api/tasks/{j['id']}").json()
        assert j["status"] == "necesita_ok" and "Estado actual del equipo" in j["output"]

        assert c.post("/api/tasks", json={"agent": "nadie", "instructions": "x"}).status_code == 400


def test_password():
    import app.main as m
    m.DASHBOARD_PASSWORD = "secreta"
    try:
        with TestClient(app) as c:
            assert c.get("/api/agents").status_code == 401
            assert c.get("/api/agents", auth=("yo", "secreta")).status_code == 200
            assert c.get("/health").status_code == 200
    finally:
        m.DASHBOARD_PASSWORD = ""


def test_reuniones():
    from datetime import datetime, timedelta, timezone

    from app.meetings import handle_sofia_tool

    with TestClient(app) as c:
        # reunión ahora con todos: empieza, se simula y deja acta + acciones
        m = c.post("/api/meetings", json={"title": "Reunión con todos", "participants": ["todos"]}).json()
        assert len(m["participants"]) == 7
        m = c.get(f"/api/meetings/{m['id']}").json()
        assert m["status"] == "terminada" and m["transcript"] and m["actions"]

        # la sala está ocupada en ese horario si la reunión siguiera programada
        futuro = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        r1 = c.post("/api/meetings", json={"title": "A", "start": futuro})
        r2 = c.post("/api/meetings", json={"title": "B", "start": futuro})
        assert r1.status_code == 201 and r2.status_code == 409

        # acciones -> tareas (una sola vez)
        tareas = c.post(f"/api/meetings/{m['id']}/actions", json={}).json()
        assert tareas and all(t["source"] == "reunion" for t in tareas)
        assert c.post(f"/api/meetings/{m['id']}/actions", json={}).status_code == 409

        # herramientas de Sofía
        assert "Reservada" in handle_sofia_tool("reservar_sala", {"titulo": "Plan semanal", "inicio": "2030-01-07T10:00:00-05:00", "participantes": ["contenido"]})
        assert "ocupada" in handle_sofia_tool("reservar_sala", {"titulo": "Choque", "inicio": "2030-01-07T10:15:00-05:00"})
        assert "Plan semanal" in handle_sofia_tool("ver_agenda_sala", {})
        cancel = c.post(f"/api/meetings/{r1.json()['id']}/cancel")
        assert cancel.json()["status"] == "cancelada"
