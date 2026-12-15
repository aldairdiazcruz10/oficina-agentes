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


def test_google_propuestas(monkeypatch):
    import json

    from app import google
    from app.db import SessionLocal, Task

    proposals = []
    h = google.make_handler(proposals)
    assert "Propuesta guardada" in h("proponer_correo", {"para": "cliente@x.com", "asunto": "Cotización", "cuerpo": "Hola"})
    assert "email válido" in h("proponer_correo", {"para": "sin-correo", "asunto": "x", "cuerpo": "y"})
    assert "evento" in h("proponer_evento", {"titulo": "Demo", "inicio": "2030-01-07T10:00:00-05:00"})
    assert len(proposals) == 2

    ejecutados = []
    monkeypatch.setattr(google, "execute", lambda p, mode="draft": ejecutados.append((p["tipo"], mode)) or f"ok {mode}")
    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent": "propuestas", "instructions": "cotiza"}).json()
        with SessionLocal() as s:
            s.get(Task, t["id"]).proposals = json.dumps(proposals)
            s.commit()
        t = c.get(f"/api/tasks/{t['id']}").json()
        assert len(t["proposals"]) == 2
        t = c.post(f"/api/tasks/{t['id']}/approve", json={"execute": [{"index": 0, "mode": "send"}]}).json()
        assert t["status"] == "aprobado" and t["results"][0]["ok"] and ejecutados == [("correo", "send")]

        assert c.get("/api/integrations").json()["google"]["configured"] is False
        assert c.get("/auth/google/start", follow_redirects=False).status_code == 400


def test_migracion_columnas(tmp_path):
    import sqlite3

    from sqlalchemy import create_engine, inspect

    import app.db as db
    path = tmp_path / "vieja.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, agent TEXT, title TEXT, instructions TEXT, status TEXT, output TEXT,"
                " feedback TEXT, error TEXT, source TEXT, created_at TEXT, updated_at TEXT)")
    con.commit(); con.close()
    old = db.engine
    db.engine = create_engine(f"sqlite:///{path}")
    try:
        db.init_db()
        cols = {c["name"] for c in inspect(db.engine).get_columns("tasks")}
        assert {"proposals", "results"} <= cols
    finally:
        db.engine = old


def test_google_gmail_parsing(monkeypatch):
    import base64

    from app import google

    enc = lambda t: base64.urlsafe_b64encode(t.encode()).decode().rstrip("=")
    calls = []

    def fake_api(method, url, **kw):
        calls.append((method, url, kw))
        if url.endswith("/messages") and method == "GET":
            return {"messages": [{"id": "m1"}]}
        if url.endswith("/messages/m1"):
            return {"labelIds": ["UNREAD"], "snippet": "Hola &amp; gracias", "threadId": "t1",
                    "payload": {"headers": [{"name": "From", "value": "Ana <ana@x.com>"}, {"name": "Subject", "value": "Cotización"},
                                            {"name": "Message-ID", "value": "<abc@x>"}],
                                "mimeType": "multipart/alternative",
                                "parts": [{"mimeType": "text/plain", "body": {"data": enc("¿Me envías el precio?")}}]}}
        return {"id": "ok", "summary": "Demo", "start": {"dateTime": "2030-01-07T10:00:00-05:00"}}

    monkeypatch.setattr(google, "_api", fake_api)
    assert "NO LEÍDO" in google.list_emails() and "Hola & gracias" in google.list_emails()
    assert "¿Me envías el precio?" in google.read_email("m1")
    assert "Borrador" in google.execute({"tipo": "correo", "para": "ana@x.com", "asunto": "Re: Cotización", "cuerpo": "Claro", "responder_a": "m1"})
    post = [c for c in calls if c[0] == "POST"][-1]
    assert post[1].endswith("/drafts") and post[2]["json"]["message"]["threadId"] == "t1"
    raw = base64.urlsafe_b64decode(post[2]["json"]["message"]["raw"]).decode()
    assert "In-Reply-To: <abc@x>" in raw and "To: ana@x.com" in raw
    assert "Evento creado" in google.execute({"tipo": "evento", "titulo": "Demo", "inicio": "2030-01-07T10:00:00"})


def test_web_pause_y_fuentes(monkeypatch):
    from types import SimpleNamespace as NS

    import app.llm as llm

    cit = NS(url="https://www.claro.com.pe/contacto", title="Contáctanos | Claro Perú")
    respuestas = [
        NS(stop_reason="pause_turn", content=[NS(type="server_tool_use"), NS(type="text", text="Busqué en la web. ", citations=None)]),
        NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t1", name="ver_agenda_sala", input={})]),
        NS(stop_reason="end_turn", content=[NS(type="text", text="El canal oficial es la web de Claro.", citations=[cit])]),
    ]
    enviados = []

    class FakeMessages:
        def create(self, **kw):
            enviados.append(list(kw["messages"]))
            return respuestas.pop(0)

    monkeypatch.setattr(llm, "MOCK_LLM", False)
    monkeypatch.setattr(llm, "_get_client", lambda: NS(messages=FakeMessages()))
    out = llm.complete_with_tools("sys", [{"role": "user", "content": "contacto claro"}], llm.WEB_TOOLS,
                                  lambda n, d: "agenda libre")
    assert "canal oficial" in out and "[Contáctanos | Claro Perú](https://www.claro.com.pe/contacto)" in out
    assert enviados[1][-1]["role"] == "assistant"            # pause_turn: se reenvía el turno pausado
    assert enviados[2][-1]["content"][0]["type"] == "tool_result"
