"""Shared embedding factory: a single :class:`langchain_huggingface.HuggingFaceEmbeddings` singleton."""

from langchain_huggingface import HuggingFaceEmbeddings

from app.core.config import get_settings

settings = get_settings()

_embeddings = None


def get_embeddings():
    """Return the shared embedding model instance, creating it on first use."""
    global _embeddings
    if _embeddings is None:
        if not settings.embedding_model:
            raise RuntimeError("EMBEDDING_MODEL is missing")
        _embeddings = HuggingFaceEmbeddings(
            model_name=settings.embedding_model,
            encode_kwargs={"normalize_embeddings": True},
        )
    return _embeddings
