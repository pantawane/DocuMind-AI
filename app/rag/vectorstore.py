"""Backward-compatible shim over :mod:`app.providers.vectorstore`.

The Pinecone implementation moved to ``app/providers/vectorstore.py`` (Step 3 of
the phase-2 plan). This module keeps the import path ``app.rag.vectorstore``
working for existing callers and tests.

Test compatibility notes:
- ``settings`` is the same cached :class:`app.core.config.Settings` instance,
  so ``patch.object(vectorstore.settings, ...)`` in the pilot tests takes
  effect for the provider code too.
- ``Pinecone`` is imported into this module's namespace, so
  ``patch("app.rag.vectorstore.Pinecone", ...)`` is honoured: the injected
  client is passed straight into ``ensure_index``.
"""

from app.providers.vectorstore import PineconeControl as Pinecone

from app.providers import vectorstore as _providers

settings = _providers.settings
EMBEDDING_DIMENSIONS = _providers.EMBEDDING_DIMENSIONS

get_embedding_dimension = _providers.get_embedding_dimension
get_embeddings = _providers.get_embeddings
get_vectorstore = _providers.get_vectorstore
get_retriever = _providers.get_retriever
add_documents = _providers.add_documents


def ensure_index():
    """Ensure the configured index exists, using this module's ``Pinecone``.

    Calling the module-global ``Pinecone`` here keeps
    ``patch("app.rag.vectorstore.Pinecone", return_value=...)`` effective for
    callers of ``app.rag.vectorstore.ensure_index``: the constructed client is
    passed straight into the provider implementation.
    """
    pc = Pinecone(api_key=settings.pinecone_api_key)
    return _providers.ensure_index(pc=pc)
