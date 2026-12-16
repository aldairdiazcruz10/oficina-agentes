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
        assert len(c.get("/api/agents").json()) == 12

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
        assert len(m["participants"]) == 12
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
        def stream(self, **kw):
            enviados.append(list(kw["messages"]))
            r = respuestas.pop(0)

            class Ctx:
                def __enter__(self_):
                    return NS(get_final_message=lambda: r)

                def __exit__(self_, *a):
                    return False
            return Ctx()

    monkeypatch.setattr(llm, "MOCK_LLM", False)
    monkeypatch.setattr(llm, "_get_client", lambda: NS(messages=FakeMessages()))
    out = llm.complete_with_tools("sys", [{"role": "user", "content": "contacto claro"}], llm.WEB_TOOLS,
                                  lambda n, d: "agenda libre")
    assert "canal oficial" in out and "[Contáctanos | Claro Perú](https://www.claro.com.pe/contacto)" in out
    assert enviados[1][-1]["role"] == "assistant"            # pause_turn: se reenvía el turno pausado
    assert enviados[2][-1]["content"][0]["type"] == "tool_result"


def test_chats_interno_y_publico():
    with TestClient(app) as c:
        # tarifas y marca desde el panel
        c.put("/api/settings", json={"marca": "Bubitec", "tarifas": "Web básica desde S/ 1,500", "chat_publico": "0"})
        from app.config import load_brand
        assert load_brand()["nombre"] == "Bubitec" and "1,500" in load_brand()["tarifas"]

        # chat interno con Valeria: conversa y luego entrega el borrador
        ch = c.post("/api/chats", json={"agent": "propuestas", "content": "Hola Valeria, cotiza una web"}).json()
        ch = c.get(f"/api/chats/{ch['id']}").json()
        assert [m["role"] for m in ch["messages"]] == ["user", "assistant"] and not ch["busy"]
        ch = c.post(f"/api/chats/{ch['id']}/messages", json={"content": "Perfecto #entregar"}).json()
        ch = c.get(f"/api/chats/{ch['id']}").json()
        t = c.get(f"/api/tasks/{ch['task_id']}").json()
        assert t["status"] == "necesita_ok" and t["source"] == "chat" and "Cotización" in t["output"]

        # chat público apagado -> 403; encendido -> funciona y deja la cotización para aprobar
        assert c.post("/api/public/chats", json={"name": "Ana", "contact": "ana@x.com", "content": "Quiero una web"}).status_code == 403
        c.put("/api/settings", json={"chat_publico": "1"})
        assert c.get("/api/public/info").json() == {"enabled": True, "marca": "Bubitec", "jefe": "Aldair"}
        tok = c.post("/api/public/chats", json={"name": "Ana", "contact": "ana@x.com", "content": "Quiero una web"}).json()["token"]
        v = c.post(f"/api/public/chats/{tok}/messages", json={"content": "Tengo una clínica #registrar"}).json()
        v = c.get(f"/api/public/chats/{tok}").json()
        assert v["messages"][-1]["role"] == "assistant" and "Aldair revisará" in v["messages"][-1]["content"]
        cliente = c.get("/api/chats?kind=cliente").json()[0]
        t = c.get(f"/api/tasks/{cliente['task_id']}").json()
        assert t["source"] == "cliente" and t["proposals"][0]["para"] == "cliente@ejemplo.com"

        # el chat público no necesita contraseña, el panel sí
        import app.main as m
        m.DASHBOARD_PASSWORD = "secreta"
        try:
            assert c.get("/api/public/info").status_code == 200
            assert c.get("/api/chats").status_code == 401
        finally:
            m.DASHBOARD_PASSWORD = ""
        c.put("/api/settings", json={"chat_publico": "0", "marca": "", "tarifas": ""})


def test_delegacion_sofia():
    import json

    from app import delegation
    from app.db import SessionLocal, Task

    with TestClient(app) as c:
        c.put("/api/settings", json={"delegar_sofia": "0"})
        t = c.post("/api/tasks", json={"agent": "contenido", "instructions": "post de LinkedIn"}).json()
        assert "apagada" in delegation.handle("aprobar_borrador", {"id": t["id"], "motivo": "ok"})
        assert "Borrador" in delegation.handle("ver_borrador", {"id": t["id"]})

        c.put("/api/settings", json={"delegar_sofia": "1", "reglas_sofia": "Aprueba posts si no inventan datos"})
        assert "Aprobada" in delegation.handle("aprobar_borrador", {"id": t["id"], "motivo": "Cumple el encargo"})
        t = c.get(f"/api/tasks/{t['id']}").json()
        assert t["status"] == "aprobado" and t["decided_by"] == "sofia" and t["decision_note"] == "Cumple el encargo"

        # con acción externa (correo) no aprueba: deja nota
        t2 = c.post("/api/tasks", json={"agent": "propuestas", "instructions": "cotiza"}).json()
        with SessionLocal() as s:
            s.get(Task, t2["id"]).proposals = json.dumps([{"tipo": "correo", "para": "a@b.com", "asunto": "x", "cuerpo": "y"}])
            s.commit()
        assert "queda para Aldair" in delegation.handle("aprobar_borrador", {"id": t2["id"], "motivo": "bien"})
        t2 = c.get(f"/api/tasks/{t2['id']}").json()
        assert t2["status"] == "necesita_ok" and "recomienda" in t2["decision_note"]

        # Sofía no se aprueba a sí misma
        t3 = c.post("/api/tasks", json={"agent": "jefe", "instructions": "resumen"}).json()
        assert "propios" in delegation.handle("aprobar_borrador", {"id": t3["id"], "motivo": "ok"})
        c.put("/api/settings", json={"delegar_sofia": "0", "reglas_sofia": ""})


def test_paginas_bruno():
    with TestClient(app) as c:
        ch = c.post("/api/chats", json={"agent": "web", "content": "Arma mi portafolio #pagina"}).json()
        ch = c.get(f"/api/chats/{ch['id']}").json()
        assert ch["task_id"]
        t = c.get(f"/api/tasks/{ch['task_id']}").json()
        assert t["proposals"][0]["tipo"] == "pagina"
        assert c.get("/p/portafolio").status_code == 404           # aún no publicada
        prev = c.get("/preview/portafolio")
        assert prev.status_code == 200 and "sandbox" in prev.headers["content-security-policy"]
        c.post(f"/api/tasks/{t['id']}/approve", json={"execute": [{"index": 0, "mode": "publish"}]})
        pub = c.get("/p/portafolio")
        assert pub.status_code == 200 and "Portafolio" in pub.text and "script-src" not in pub.headers["content-security-policy"]
        assert c.get("/api/pages").json()[0]["published"] is True

        import app.main as m
        m.DASHBOARD_PASSWORD = "secreta"
        try:
            assert c.get("/p/portafolio").status_code == 200        # pública
            assert c.get("/preview/portafolio").status_code == 401  # vista previa: solo Aldair
        finally:
            m.DASHBOARD_PASSWORD = ""


def test_adjuntos():
    import io

    import docx

    from app.chats import history
    from app.db import SessionLocal
    from app.files import for_task, with_files

    d = docx.Document(); d.add_paragraph("Requisitos: web con reservas y pagos")
    buf = io.BytesIO(); d.save(buf)
    with TestClient(app) as c:
        w = c.post("/api/uploads", files={"file": ("requisitos.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}).json()
        img = c.post("/api/uploads", files={"file": ("captura.png", b"\x89PNG\r\n\x1a\nfake", "image/png")}).json()
        pdf = c.post("/api/uploads", files={"file": ("brief.pdf", b"%PDF-1.4 fake", "application/octet-stream")}).json()
        assert (w["kind"], img["kind"], pdf["kind"]) == ("texto", "imagen", "pdf")
        assert c.post("/api/uploads", files={"file": ("virus.exe", b"MZ", "application/x-msdownload")}).status_code == 400

        t = c.post("/api/tasks", json={"agent": "propuestas", "instructions": "cotiza esto", "attachments": [w["id"], img["id"], pdf["id"]]}).json()
        t = c.get(f"/api/tasks/{t['id']}").json()
        assert [a["filename"] for a in t["attachments"]] == ["requisitos.docx", "captura.png", "brief.pdf"]
        with SessionLocal() as s:
            blocks = with_files("cotiza esto", for_task(s, t["id"]))
        assert [b["type"] for b in blocks] == ["text", "image", "document", "text"] and "reservas y pagos" in blocks[0]["text"]
        assert c.get(f"/api/uploads/{img['id']}").content.startswith(b"\x89PNG")

        x = c.post("/api/uploads", files={"file": ("notas.txt", "Presupuesto: S/ 3,000".encode(), "text/plain")}).json()
        ch = c.post("/api/chats", json={"agent": "propuestas", "content": "mira mis notas", "attachments": [x["id"]]}).json()
        ch = c.get(f"/api/chats/{ch['id']}").json()
        assert ch["messages"][0]["attachments"][0]["filename"] == "notas.txt"
        with SessionLocal() as s:
            h = history(s, ch["id"])
        assert isinstance(h[0]["content"], list) and "S/ 3,000" in h[0]["content"][0]["text"]


def test_ti_memoria_e_infra(monkeypatch):
    import json

    from app import infra, memory
    from app.agents import AGENTS, build_system
    from app.db import SessionLocal, Task

    with TestClient(app) as c:
        # conocimiento + memoria llegan a todos los agentes
        c.put("/api/settings", json={"conocimiento": "Stack: Python + FastAPI. Router MikroTik.", "memoria": ""})
        h = memory.make_handler("Rodrigo")
        assert "Guardado" in h("recordar", {"dato": "Usa Windows 11 en su laptop"})
        assert "No guardo" in h("recordar", {"dato": "La contraseña del WiFi es 1234"})
        assert "Ya estaba" in h("recordar", {"dato": "usa windows 11 en su laptop"})
        sp = build_system(AGENTS["soporte"])
        assert "MikroTik" in sp and "Windows 11" in sp

        # Martín: salud de la oficina sin claves, Render con respuestas simuladas
        assert "Tareas:" in infra.office_status() and "Render ✗" in infra.office_status()
        calls = []

        def fake_render(method, path, **kw):
            calls.append((method, path, kw))
            if path == "/services":
                return [{"cursor": "x", "service": {"id": "srv-1", "name": "oficina-agentes", "type": "web_service", "suspended": "not_suspended",
                                                    "serviceDetails": {"url": "https://x.onrender.com"}}}]
            if path.endswith("/deploys") and method == "GET":
                return [{"cursor": "y", "deploy": {"id": "dep-1", "status": "live", "createdAt": "2026-12-15T10:00:00Z", "commit": {"message": "fix"}}}]
            if path == "/services/srv-1":
                return {"id": "srv-1", "ownerId": "tea-1"}
            if path == "/logs":
                return {"logs": [{"timestamp": "2026-12-15T10:00:05Z", "message": "ERROR boom"}], "hasMore": False}
            return {"id": "dep-2"}
        monkeypatch.setattr(infra, "_render", fake_render)
        assert "oficina-agentes" in infra.render_services() and "live" in infra.render_deploys("srv-1")
        assert "ERROR boom" in infra.render_logs("srv-1", 30, None, True)
        assert ("ownerId", "tea-1") in calls[-1][2]["params"] and ("level", "error") in calls[-1][2]["params"]

        # redespliegue: solo propuesta, se ejecuta al aprobar
        props = []
        assert "solo si Aldair" in infra.make_handler(props)("proponer_redespliegue", {"service_id": "srv-1", "motivo": "se cayó"})
        t = c.post("/api/tasks", json={"agent": "devops", "instructions": "revisa por qué se cayó"}).json()
        with SessionLocal() as s:
            s.get(Task, t["id"]).proposals = json.dumps(props)
            s.commit()
        t = c.post(f"/api/tasks/{t['id']}/approve", json={"execute": [{"index": 0, "mode": "run"}]}).json()
        assert t["results"][0]["ok"] and "Despliegue iniciado" in t["results"][0]["msg"]
        assert calls[-1][0] == "POST" and calls[-1][1] == "/services/srv-1/deploys"
        c.put("/api/settings", json={"conocimiento": "", "memoria": ""})


def test_elena_solo_lectura():
    from app.toolkit import build
    names = lambda a: {t.get("name") for t in build(a, [])[1]}  # noqa: E731
    assert {"render_logs", "render_despliegues", "estado_oficina"} <= names("dev")
    assert "proponer_redespliegue" not in names("dev") and "proponer_redespliegue" in names("devops")
    assert "render_logs" not in names("web")


def test_github_pr(monkeypatch):
    import base64
    import json

    from app import github
    from app.db import SessionLocal, Task

    monkeypatch.setenv("GITHUB_TOKEN", "x")
    calls = []

    def fake(method, path, **kw):
        calls.append((method, path, kw.get("json")))
        if path == "/repos/yo/web":
            return {"default_branch": "main"}
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "abc"}}
        if "/contents/" in path and method == "GET":
            if "templates/base.html" in path:
                return {"sha": "s1", "size": 10, "content": base64.b64encode(b"<html>base</html>").decode()}
            raise RuntimeError("404")
        if path == "/repos/yo/web/pulls" and method == "POST":
            return {"number": 7, "html_url": "https://github.com/yo/web/pull/7"}
        if path == "/repos/yo/web/pulls/7" and method == "GET":
            return {"head": {"ref": "agentes/x"}}
        return {}
    monkeypatch.setattr(github, "_gh", fake)

    assert github.read_file("yo/web", "templates/base.html") == "<html>base</html>"
    props = []
    h = github.make_handler(props)
    out = h("github_proponer_cambios", {"repo": "yo/web", "titulo": "Página de contacto", "descripcion": "Agrega /contacto",
                                        "archivos": [{"ruta": "templates/contacto.html", "contenido": "<h1>Contacto</h1>"},
                                                     {"ruta": "templates/base.html", "contenido": "<html>nuevo</html>"}]})
    assert "PR #7" in out and props[0]["tipo"] == "pr" and props[0]["branch"].startswith("agentes/")
    puts = [c for c in calls if c[0] == "PUT"]
    assert all(c[2]["branch"].startswith("agentes/") for c in puts)          # nunca en main
    assert "sha" in puts[1][2] and "sha" not in puts[0][2]                  # nuevo vs existente
    assert "No se permite" in h("github_proponer_cambios", {"repo": "yo/web", "titulo": "x", "descripcion": "y",
                                                            "archivos": [{"ruta": ".env", "contenido": "SECRET=1"}]})
    monkeypatch.setenv("GITHUB_REPOS", "yo/otro")
    assert "no está permitido" in h("github_leer", {"repo": "yo/web", "ruta": "a"})
    monkeypatch.delenv("GITHUB_REPOS")

    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent": "dev", "instructions": "agrega contacto"}).json()
        with SessionLocal() as s:
            s.get(Task, t["id"]).proposals = json.dumps(props)
            s.commit()
        t = c.post(f"/api/tasks/{t['id']}/approve", json={"execute": [{"index": 0, "mode": "merge"}]}).json()
        assert t["results"][0]["ok"] and "fusionado" in t["results"][0]["msg"]
        assert ("PUT", "/repos/yo/web/pulls/7/merge", {"merge_method": "squash"}) in calls


def test_nuevo_proyecto(monkeypatch):
    import json

    from app import github, infra
    from app.db import SessionLocal, Task

    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_BLOCKED", "nexus-cowork")
    gh_calls, rd_calls = [], []

    def fake_gh(method, path, **kw):
        gh_calls.append((method, path, kw.get("json")))
        if path == "/user/repos":
            return {"full_name": "yo/citas", "html_url": "https://github.com/yo/citas", "default_branch": "main"}
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "c0"}}
        if "/git/commits/c0" in path:
            return {"tree": {"sha": "t0"}}
        if path.endswith("/git/trees"):
            return {"sha": "t1"}
        if path.endswith("/git/commits"):
            return {"sha": "c1"}
        return {}

    def fake_render(method, path, **kw):
        rd_calls.append((method, path, kw.get("json")))
        if path == "/owners":
            return [{"owner": {"id": "tea-1"}}]
        return {"service": {"id": "srv-new", "serviceDetails": {"url": "https://citas.onrender.com"}}}
    monkeypatch.setattr(github, "_gh", fake_gh)
    monkeypatch.setattr(infra, "_render", fake_render)

    props = []
    h = github.make_handler(props)
    assert "bloqueado" in h("github_leer", {"repo": "yo/nexus-cowork", "ruta": "a"})
    assert "bloqueado" in h("github_leer", {"repo": "yo/oficina-agentes", "ruta": "a"})
    out = h("proponer_proyecto", {"nombre": "Citas Clínica", "descripcion": "Sistema de citas", "tipo": "python",
                                  "archivos": [{"ruta": "app.py", "contenido": "print(1)"}, {"ruta": "requirements.txt", "contenido": "flask"}],
                                  "start_command": "gunicorn app:app"})
    assert "guardada" in out and props[0]["nombre"] == "citas-clinica" and not gh_calls  # nada se crea antes del OK

    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent": "dev", "instructions": "proyecto"}).json()
        with SessionLocal() as s:
            s.get(Task, t["id"]).proposals = json.dumps(props)
            s.commit()
        t = c.post(f"/api/tasks/{t['id']}/approve", json={"execute": [{"index": 0, "mode": "create"}]}).json()
        msg = t["results"][0]["msg"]
        assert t["results"][0]["ok"] and "github.com/yo/citas" in msg and "citas.onrender.com" in msg
    body = [c for c in gh_calls if c[1] == "/user/repos"][0][2]
    assert body["private"] is True and body["auto_init"] is True
    svc = [c for c in rd_calls if c[1] == "/services"][0][2]
    assert svc["serviceDetails"]["plan"] == "free" and svc["autoDeployTrigger"] == "commit" and svc["ownerId"] == "tea-1"


def test_proyecto_con_base_de_datos(monkeypatch):
    from app import actions, github, infra

    monkeypatch.setattr(github, "create_repo", lambda *a, **k: {"full_name": "yo/citas", "url": "https://github.com/yo/citas", "branch": "main"})
    monkeypatch.setattr(infra, "neon_create", lambda name, region: {"id": "proj-1", "uri": "postgresql://u:SECRETO@h/db"})
    seen = []

    def fake_create(*a, env=None):
        seen.append(env)
        if env:
            raise RuntimeError("Render respondió 403: forbidden")
        return {"id": "srv-1", "url": "https://citas.onrender.com", "dashboard": ""}
    monkeypatch.setattr(infra, "render_create", fake_create)
    p = {"tipo": "proyecto", "nombre": "citas", "stack": "python", "archivos": [], "base_de_datos": True, "region": "virginia"}
    msg = actions.create_project(p)
    assert seen[0] == {"DATABASE_URL": "postgresql://u:SECRETO@h/db"} and seen[1] is None   # reintento sin variables
    assert "Base de datos Postgres creada" in msg and "sin DATABASE_URL" in msg and "SECRETO" not in msg

    monkeypatch.setattr(infra, "render_create", lambda *a, env=None: {"id": "srv-1", "url": "https://citas.onrender.com", "dashboard": ""})
    msg = actions.create_project(p)
    assert "DATABASE_URL conectada automáticamente" in msg and "SECRETO" not in msg



def test_memoria_de_encargos_corte_y_asignar(monkeypatch):
    import time
    from types import SimpleNamespace as NS

    import app.llm as llm
    from app.db import SessionLocal
    from app.toolkit import build, recent_work

    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent": "dev", "instructions": "Software de inventario para una tienda"}).json()
        with SessionLocal() as s:
            assert "Software de inventario" in recent_work(s, "dev")
            assert "Software de inventario" not in recent_work(s, "dev", exclude=t["id"])

        # jefes de área pueden asignar a su equipo, y nada más
        names = lambda a, **k: {x.get("name") for x in build(a, [], **k)[1]}  # noqa: E731
        assert "asignar_tarea" in names("marketing") and "asignar_tarea" in names("jefe") and "asignar_tarea" not in names("web")
        assert "asignar_tarea" not in names("marketing", can_delegate=False)
        h = build("marketing", [])[2]["asignar_tarea"]
        assert "No puedes" in h("asignar_tarea", {"agente": "dev", "instrucciones": "x"})
        out = h("asignar_tarea", {"agente": "web", "titulo": "Landing", "instrucciones": "Haz una landing"})
        assert "Asignado a Bruno" in out
        time.sleep(0.5)
        last = c.get("/api/tasks?agent=web").json()[0]
        assert last["source"] == "delegado" and "asignado por Camila" in last["instructions"]

    # si la respuesta se corta por largo, se avisa en vez de perderse en silencio
    cut = NS(stop_reason="max_tokens", content=[NS(type="text", text="Te armo una primera versión", citations=None),
                                                NS(type="tool_use", id="t", name="x", input={})])
    monkeypatch.setattr(llm, "MOCK_LLM", False)
    monkeypatch.setattr(llm, "_call", lambda **kw: cut)
    out = llm.complete_with_tools("s", [{"role": "user", "content": "hola"}], [], lambda n, d: "")
    assert "primera versión" in out and "se cortó" in out


def test_continua_si_se_corta(monkeypatch):
    from types import SimpleNamespace as NS

    import app.llm as llm
    seq = [NS(stop_reason="max_tokens", content=[]),
           NS(stop_reason="max_tokens", content=[NS(type="text", text="Nombres: 1) Krafto", citations=None)]),
           NS(stop_reason="end_turn", content=[NS(type="text", text=" 2) Nodo Sur", citations=None)])]
    monkeypatch.setattr(llm, "MOCK_LLM", False)
    monkeypatch.setattr(llm, "_call", lambda **kw: seq.pop(0))
    out = llm.complete_with_tools("s", [{"role": "user", "content": "nombres"}], [], lambda n, d: "")
    assert "Krafto" in out and "Nodo Sur" in out and "se cortó" not in out


def test_proponer_y_ejecutar_despliegue(monkeypatch):
    import app.actions as actions
    import app.infra as infra
    from app.toolkit import build

    assert "proponer_despliegue" in {t["name"] for t in build("dev", [])[1]}
    props = []
    h = infra.make_handler(props)
    monkeypatch.setattr(infra, "_render", lambda *a, **k: [{"service": {"name": "ya-existe", "id": "srv-1"}}])
    assert "bloqueado" in h("proponer_despliegue", {"repo": "aldair/oficina-agentes", "nombre": "x", "stack": "python", "motivo": "m"})
    assert "Ya existe" in h("proponer_despliegue", {"repo": "a/b", "nombre": "ya-existe", "stack": "python", "start_command": "x", "motivo": "m"})
    out = h("proponer_despliegue", {"repo": "https://github.com/aldair/mi-bodega", "nombre": "Mi Bodega", "stack": "python",
                                    "build_command": "pip install -r requirements.txt", "start_command": "gunicorn app:app", "motivo": "falló Render"})
    assert "guardada" in out and props[0]["repo"] == "aldair/mi-bodega" and props[0]["nombre"] == "mi-bodega"

    calls = {}
    monkeypatch.setattr(infra, "render_create", lambda *a, env=None: calls.update(args=a) or {"url": "https://mi-bodega.onrender.com", "dashboard": "", "id": "s"})
    msg = actions.execute(props[0], "run")
    assert "mi-bodega.onrender.com" in msg and calls["args"][1] == "https://github.com/aldair/mi-bodega"


def test_imagenes_con_tope_y_enlace_publico(monkeypatch):
    import app.images as images
    from app.toolkit import build

    assert "generar_imagen" not in {t["name"] for t in build("marketing", [])[1]}  # sin clave, no aparece
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    png = b"\x89PNG\r\n\x1a\nfake"
    monkeypatch.setattr(images, "_call_api", lambda prompt, ratio, ref: (png, "image/png"))
    with TestClient(app) as c:
        c.put("/api/settings", json={"tope_imagenes_mes": "2"})
        names = {t["name"] for t in build("marketing", [])[1]}
        assert "generar_imagen" in names and "generar_imagen" not in {t["name"] for t in build("dev", [])[1]}
        h = build("marketing", [])[2]["generar_imagen"]
        out = h("generar_imagen", {"descripcion": "Post de lanzamiento", "formato": "4:5", "nombre": "Post Lanzamiento"})
        assert out[0]["text"].startswith("Imagen generada") and out[1]["type"] == "image"
        aid = int(out[0]["text"].split("id=")[1].split(")")[0])
        link = [l for l in out[0]["text"].splitlines() if l.startswith("Enlace público")][0].split(": ")[1]
        assert c.get(link).content == png                       # público con firma
        assert c.get(f"/media/{aid}-malafirma").status_code == 404
        assert c.get(f"/api/uploads/{aid}").status_code == 200
        h("generar_imagen", {"descripcion": "otra"})
        assert "tope" in h("generar_imagen", {"descripcion": "tercera"})  # tope de 2 alcanzado
        assert c.get("/api/integrations").json()["imagenes"]["usadas"] == 2
