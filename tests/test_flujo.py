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
        assert t["status"] == "necesita_ok" and t["output"].startswith("[MOCK]")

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
