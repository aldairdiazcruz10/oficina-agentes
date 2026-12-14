import os
import time
from typing import Callable

from .config import ANTHROPIC_MODEL, MAX_TOKENS, MOCK_LLM

_client = None


def _get_client():
    global _client
    if _client is None:
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise RuntimeError(
                "Falta ANTHROPIC_API_KEY. Agrégala en Render → Environment "
                "(o en tu .env en local) y luego pulsa Reintentar."
            )
        import anthropic
        _client = anthropic.Anthropic()
    return _client


def _mock(messages: list[dict]) -> str:
    time.sleep(float(os.getenv("MOCK_DELAY", "0")))
    content = messages[-1]["content"]
    text = content if isinstance(content, str) else str(content)
    return (f"## Borrador de prueba\n\n**Encargo:** {text[:300]}\n\n"
            "1. **Hook 1:** ¿Sigues anotando pedidos a mano?\n2. **Hook 2:** Tu restaurante pierde 2 horas al día en esto\n"
            "3. **Hook 3:** Automaticé el cierre de caja de un restaurante\n\n> [MOCK] Respuesta simulada, sin llamar a la API.")


def complete(system: str, messages: list[dict]) -> str:
    if MOCK_LLM:
        return _mock(messages)
    resp = _get_client().messages.create(model=ANTHROPIC_MODEL, max_tokens=MAX_TOKENS, system=system, messages=messages)
    return "".join(b.text for b in resp.content if b.type == "text")


def complete_with_tools(system: str, messages: list[dict], tools: list[dict],
                        handle: Callable[[str, dict], str], max_rounds: int = 6) -> str:
    """Conversación con herramientas: ejecuta las que pida el modelo hasta que responda en texto."""
    if MOCK_LLM:
        return _mock(messages)
    client, msgs = _get_client(), list(messages)
    for _ in range(max_rounds):
        resp = client.messages.create(model=ANTHROPIC_MODEL, max_tokens=MAX_TOKENS, system=system,
                                      messages=msgs, tools=tools)
        if resp.stop_reason != "tool_use":
            return "".join(b.text for b in resp.content if b.type == "text")
        msgs.append({"role": "assistant", "content": resp.content})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": b.id, "content": handle(b.name, b.input)}
            for b in resp.content if b.type == "tool_use"]})
    return "No pude terminar: demasiados pasos con herramientas."
