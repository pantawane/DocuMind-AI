"""Shared LLM factory: a single :class:`langchain_groq.ChatGroq` singleton.

Replaces the duplicate initializations that previously lived in
``app/rag/workflow.py`` (``llm()``) and ``app/rag/vectorstore.py`` (``get_llm()``).
"""

from langchain_groq import ChatGroq

from app.core.config import get_settings

settings = get_settings()

_llm = None


def get_llm():
    """Return the shared ChatGroq instance, creating it on first use."""
    global _llm
    if _llm is None:
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is missing")
        _llm = ChatGroq(
            model=settings.groq_model,
            temperature=0,
            api_key=settings.groq_api_key,
            timeout=settings.groq_timeout,
        )
    return _llm
