from .config import ANTHROPIC_MODEL, MAX_TOKENS, MOCK_LLM

_client = None


def complete(system: str, messages: list[dict]) -> str:
    if MOCK_LLM:
        return f"[MOCK] Borrador de prueba para:\n{messages[-1]['content'][:300]}"

    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()  # lee ANTHROPIC_API_KEY del entorno

    resp = _client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=MAX_TOKENS,
        system=system,
        messages=messages,
    )
    return "".join(b.text for b in resp.content if b.type == "text")
