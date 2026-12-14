from .config import ANTHROPIC_MODEL, MAX_TOKENS, MOCK_LLM

_client = None


def complete(system: str, messages: list[dict]) -> str:
    if MOCK_LLM:
        import os
        import time
        time.sleep(float(os.getenv("MOCK_DELAY", "0")))
        return (f"## Borrador de prueba\n\n**Encargo:** {messages[-1]['content'][:300]}\n\n"
                "1. **Hook 1:** ¿Sigues anotando pedidos a mano?\n2. **Hook 2:** Tu restaurante pierde 2 horas al día en esto\n"
                "3. **Hook 3:** Automaticé el cierre de caja de un restaurante\n\n> [MOCK] Respuesta simulada, sin llamar a la API.")

    global _client
    if _client is None:
        import os
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise RuntimeError(
                "Falta ANTHROPIC_API_KEY. Agrégala en Render → Environment "
                "(o en tu .env en local) y luego pulsa Reintentar."
            )
        import anthropic
        _client = anthropic.Anthropic()  # lee ANTHROPIC_API_KEY del entorno

    resp = _client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=MAX_TOKENS,
        system=system,
        messages=messages,
    )
    return "".join(b.text for b in resp.content if b.type == "text")
