"""GitHub: Elena y Bruno leen tus repos y proponen cambios como Pull Request.

- Leer: lista de repos, árbol de archivos, contenido.
- Proponer: crean una rama 'agentes/...' y abren un PR. Nunca tocan la rama principal.
- Fusionar: solo cuando Aldair aprueba el borrador ("Fusionar y desplegar"). Render despliega solo si el
  servicio tiene auto-deploy en esa rama.
Token: GITHUB_TOKEN (fine-grained, solo los repos que elijas, Contents + Pull requests: lectura y escritura).
Opcional: GITHUB_REPOS=owner/repo1,owner/repo2 para limitar aún más.
"""
import base64
import os
import re
import time

import httpx

API = "https://api.github.com"
MAX_FILE = 300_000
MAX_FILES = 20
BLOCKED = re.compile(r"(^|/)(\.env(\..*)?|.*\.pem|.*\.key|id_rsa.*)$|^\.github/workflows/", re.I)


def configured() -> bool:
    return bool(os.getenv("GITHUB_TOKEN"))


def _gh(method: str, path: str, **kw):
    tok = os.getenv("GITHUB_TOKEN")
    if not tok:
        raise RuntimeError("Falta GITHUB_TOKEN en Render → Environment (ver 🔌 Conexiones → GitHub).")
    r = httpx.request(method, API + path, timeout=30, headers={
        "Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"GitHub respondió {r.status_code}: {r.text[:300]}")
    return r.json() if r.content else {}


def _check_repo(repo: str) -> str:
    repo = repo.strip().strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise RuntimeError("Usa el formato dueño/repo, por ejemplo aldairdiazcruz10/nexus-cowork")
    allowed = [r.strip().lower() for r in os.getenv("GITHUB_REPOS", "").split(",") if r.strip()]
    if allowed and repo.lower() not in allowed:
        raise RuntimeError(f"Ese repo no está permitido. Repos habilitados: {', '.join(allowed)}")
    return repo


def list_repos() -> str:
    repos = _gh("GET", "/user/repos", params={"per_page": 100, "sort": "updated"})
    allowed = [r.strip().lower() for r in os.getenv("GITHUB_REPOS", "").split(",") if r.strip()]
    rows = [r for r in repos if not allowed or r["full_name"].lower() in allowed]
    return "\n".join(f"- {r['full_name']} · rama {r.get('default_branch')} · {'privado' if r.get('private') else 'público'} · "
                     f"{'puedes escribir' if (r.get('permissions') or {}).get('push') else 'solo lectura'}" for r in rows) or "Sin repos accesibles."


def tree(repo: str, prefix: str = "", ref: str | None = None) -> str:
    repo = _check_repo(repo)
    ref = ref or _gh("GET", f"/repos/{repo}")["default_branch"]
    items = _gh("GET", f"/repos/{repo}/git/trees/{ref}", params={"recursive": "1"}).get("tree", [])
    paths = [i["path"] + ("/" if i["type"] == "tree" else "") for i in items
             if i["path"].startswith(prefix) and not re.search(r"(^|/)(node_modules|\.git|__pycache__|venv|\.venv)(/|$)", i["path"])]
    more = f"\n… y {len(paths) - 400} más (usa prefijo)" if len(paths) > 400 else ""
    return f"Repo {repo} (rama {ref}):\n" + "\n".join(paths[:400]) + more


def read_file(repo: str, path: str, ref: str | None = None) -> str:
    repo = _check_repo(repo)
    d = _gh("GET", f"/repos/{repo}/contents/{path.lstrip('/')}", params={"ref": ref} if ref else None)
    if isinstance(d, list):
        return "Es una carpeta: " + ", ".join(x["name"] for x in d)
    if d.get("size", 0) > MAX_FILE:
        return "Archivo demasiado grande para leerlo completo."
    return base64.b64decode(d.get("content", "")).decode("utf-8", "replace")


def propose(repo: str, title: str, description: str, files: list[dict], deletes: list[str] | None = None) -> dict:
    """Crea rama + commits + PR. Devuelve {number, url, branch, base}."""
    repo = _check_repo(repo)
    files, deletes = files or [], deletes or []
    if not files and not deletes:
        raise RuntimeError("No hay cambios.")
    if len(files) + len(deletes) > MAX_FILES:
        raise RuntimeError(f"Demasiados archivos en un solo PR (máx. {MAX_FILES}). Divide el cambio.")
    for f in files:
        if BLOCKED.search(f["path"]):
            raise RuntimeError(f"No se permite modificar {f['path']} (secretos o workflows).")
        if len(f.get("content", "").encode()) > MAX_FILE:
            raise RuntimeError(f"{f['path']} es demasiado grande.")
    info = _gh("GET", f"/repos/{repo}")
    base = info["default_branch"]
    sha = _gh("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "cambios"
    branch = f"agentes/{slug}-{int(time.time())}"
    _gh("POST", f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha})
    for f in files:
        path = f["path"].lstrip("/")
        body = {"message": f"{title}: {path}", "branch": branch,
                "content": base64.b64encode(f["content"].encode()).decode()}
        try:
            body["sha"] = _gh("GET", f"/repos/{repo}/contents/{path}", params={"ref": branch})["sha"]
        except RuntimeError:
            pass  # archivo nuevo
        _gh("PUT", f"/repos/{repo}/contents/{path}", json=body)
    for path in deletes:
        cur = _gh("GET", f"/repos/{repo}/contents/{path.lstrip('/')}", params={"ref": branch})
        _gh("DELETE", f"/repos/{repo}/contents/{path.lstrip('/')}", json={"message": f"{title}: borrar {path}", "branch": branch, "sha": cur["sha"]})
    pr = _gh("POST", f"/repos/{repo}/pulls", json={
        "title": title, "head": branch, "base": base,
        "body": f"{description}\n\n---\n🤖 Propuesto por tu equipo de agentes. Se fusiona solo si Aldair lo aprueba."})
    return {"number": pr["number"], "url": pr["html_url"], "branch": branch, "base": base}


def merge(repo: str, number: int) -> str:
    repo = _check_repo(repo)
    _gh("PUT", f"/repos/{repo}/pulls/{number}/merge", json={"merge_method": "squash"})
    pr = _gh("GET", f"/repos/{repo}/pulls/{number}")
    try:
        _gh("DELETE", f"/repos/{repo}/git/refs/heads/{pr['head']['ref']}")
    except RuntimeError:
        pass
    return f"PR #{number} fusionado en {repo}. Si el servicio de Render tiene auto-deploy, ya se está desplegando."


def close(repo: str, number: int) -> str:
    _gh("PATCH", f"/repos/{_check_repo(repo)}/pulls/{number}", json={"state": "closed"})
    return f"PR #{number} cerrado sin fusionar."


# ---------- Herramientas ----------
T = [
    {"name": "github_repos", "description": "Lista los repos de GitHub a los que tienes acceso.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "github_archivos", "description": "Árbol de archivos de un repo (opcional: prefijo de carpeta).",
     "input_schema": {"type": "object", "properties": {"repo": {"type": "string"}, "prefijo": {"type": "string"}}, "required": ["repo"]}},
    {"name": "github_leer", "description": "Lee el contenido de un archivo del repo.",
     "input_schema": {"type": "object", "properties": {"repo": {"type": "string"}, "ruta": {"type": "string"}}, "required": ["repo", "ruta"]}},
    {"name": "github_proponer_cambios",
     "description": "Crea una rama y abre un Pull Request con los cambios. Para cada archivo envía el CONTENIDO COMPLETO nuevo. "
                    "No se fusiona ni se despliega hasta que Aldair lo apruebe.",
     "input_schema": {"type": "object", "properties": {
         "repo": {"type": "string"}, "titulo": {"type": "string"}, "descripcion": {"type": "string", "description": "qué cambia, por qué y cómo probarlo"},
         "archivos": {"type": "array", "items": {"type": "object", "properties": {"ruta": {"type": "string"}, "contenido": {"type": "string"}},
                                                 "required": ["ruta", "contenido"]}},
         "borrar": {"type": "array", "items": {"type": "string"}}},
         "required": ["repo", "titulo", "descripcion", "archivos"]}},
]

PROMPT = """
Puedes trabajar en los repos de GitHub de {jefe}:
1. Explora con github_archivos y lee los archivos relevantes antes de cambiar nada (rutas, plantillas, estilos, dependencias).
2. Haz cambios mínimos y coherentes con el código existente (mismo framework, estilo y estructura). No agregues dependencias si no hace falta.
3. Usa github_proponer_cambios con el contenido COMPLETO de cada archivo. Nunca incluyas secretos ni claves.
4. En tu respuesta resume qué cambiaste, qué archivos y cómo probarlo. El PR se fusiona y despliega solo si {jefe} lo aprueba.
- Si el repo pertenece a la empresa de {jefe} (como Nexus), recuérdale confirmar que tiene permiso antes de fusionar."""


def make_handler(proposals: list):
    def handle(name: str, d: dict) -> str:
        try:
            if name == "github_repos":
                return list_repos()
            if name == "github_archivos":
                return tree(d["repo"], d.get("prefijo") or "")
            if name == "github_leer":
                return read_file(d["repo"], d["ruta"])[:60000]
            if name == "github_proponer_cambios":
                files = [{"path": f["ruta"], "content": f["contenido"]} for f in d.get("archivos", [])]
                pr = propose(d["repo"], d["titulo"], d.get("descripcion", ""), files, d.get("borrar"))
                proposals.append({"tipo": "pr", "repo": _check_repo(d["repo"]), "titulo": d["titulo"], **pr,
                                  "archivos": [f["path"] for f in files] + [f"(borrar) {p}" for p in d.get("borrar") or []]})
                return f"PR #{pr['number']} abierto: {pr['url']} (rama {pr['branch']}). Espera el OK de Aldair para fusionar."
            return f"Herramienta desconocida: {name}"
        except Exception as e:  # noqa: BLE001
            return f"Error: {e}"
    return handle
