"""Pinecone index lifecycle, retriever, and document indexing.

Moved here from ``app/rag/vectorstore.py`` so the provider layer owns all
external-vector-store concerns. The duplicate ``get_llm()`` that previously
lived in this module is removed; the single LLM factory lives in
``app.providers.llm``.
"""

import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

import httpx
from pinecone import Pinecone
from langchain_pinecone import PineconeVectorStore

from app.core.config import get_settings
from app.providers.embeddings import get_embeddings

settings = get_settings()

EMBEDDING_DIMENSIONS = {
    "sentence-transformers/all-minilm-l6-v2": 384,
    "all-minilm-l6-v2": 384,
}

_vectorstore = None


def get_embedding_dimension(model_name: str | None = None) -> int:
    name = (model_name or settings.embedding_model or "").strip()
    if not name:
        raise RuntimeError("Embedding model is not configured")

    normalized = name.lower()
    if normalized in EMBEDDING_DIMENSIONS:
        return EMBEDDING_DIMENSIONS[normalized]
    if "all-minilm-l6-v2" in normalized:
        return 384

    raise ValueError(
        f"Unsupported embedding model '{name}' for Pinecone. "
        "Add the matching dimension to EMBEDDING_DIMENSIONS."
    )


@dataclass(frozen=True)
class IndexInfo:
    dimension: int
    host: str
    ready: bool


class PineconeControl:
    """SDK 7.3 limits polling but has no HTTP timeout on describe/create."""

    def __init__(self, api_key: str):
        self.headers = {"Api-Key": api_key, "X-Pinecone-Api-Version": "2025-04"}

    def describe_index(self, name: str, *, timeout: float) -> Optional[IndexInfo]:
        response = httpx.get(
            f"https://api.pinecone.io/indexes/{quote(name, safe='')}",
            headers=self.headers, timeout=timeout,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        info = response.json()
        if info["status"].get("state") == "InitializationFailed":
            raise RuntimeError("Pinecone index initialization failed")
        return IndexInfo(info["dimension"], info["host"], info["status"]["ready"])

    def create_index(self, name: str, dimension: int, *, timeout: float) -> None:
        response = httpx.post(
            "https://api.pinecone.io/indexes",
            headers=self.headers, timeout=timeout,
            json={
                "name": name,
                "dimension": dimension,
                "metric": "cosine",
                "spec": {"serverless": {"cloud": "aws", "region": "us-east-1"}},
            },
        )
        # A concurrent worker may already have created it. Recheck before use.
        if response.status_code != 409:
            response.raise_for_status()


def ensure_index(pc: Optional[PineconeControl] = None) -> Any:
    """Use one readiness budget and never replace an incompatible index."""
    if not settings.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is missing")

    pc = pc or PineconeControl(settings.pinecone_api_key)
    name = settings.pinecone_index_name
    dimension = get_embedding_dimension()
    deadline = time.monotonic() + settings.pinecone_timeout

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("Pinecone index readiness timed out")
        return seconds

    info = pc.describe_index(name, timeout=remaining())
    if info is None:
        pc.create_index(name, dimension, timeout=remaining())
        info = pc.describe_index(name, timeout=remaining())

    while True:
        if info is not None:
            if info.dimension != dimension:
                raise RuntimeError(
                    f"Pinecone index '{name}' has dimension {info.dimension}, but embedding model "
                    f"'{settings.embedding_model}' requires {dimension}. Create a new index and "
                    "migrate data before changing the configured index."
                )
            if info.ready:
                # Passing the host avoids an extra unbounded SDK describe call.
                return Pinecone(api_key=settings.pinecone_api_key).Index(host=info.host)
        time.sleep(min(1, remaining()))
        info = pc.describe_index(name, timeout=remaining())


class TimedIndex:
    """Forward the two LangChain data operations with SDK transport timeouts."""

    def __init__(self, index: Any, timeout: int):
        self._index = index
        self.config = index.config
        self._timeout = timeout

    def query(self, **kwargs):
        return self._index.query(_request_timeout=self._timeout, **kwargs)

    def upsert(self, **kwargs):
        return self._index.upsert(_request_timeout=self._timeout, **kwargs)


def get_vectorstore():
    global _vectorstore
    if _vectorstore is None:
        index = ensure_index()
        _vectorstore = PineconeVectorStore(
            index=TimedIndex(index, settings.pinecone_timeout),
            embedding=get_embeddings(),
            namespace=settings.pinecone_namespace,
        )
    return _vectorstore


def get_retriever():
    return get_vectorstore().as_retriever(search_kwargs={"k": settings.top_k})


def add_documents(chunks):
    store = get_vectorstore()
    return store.add_documents(chunks)
