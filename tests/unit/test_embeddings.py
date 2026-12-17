from types import SimpleNamespace

import pytest

from backend.app.services.embeddings import (
    EMBEDDING_DIMENSIONS,
    GeminiEmbedder,
    to_pgvector,
)


class _FakeModels:
    def __init__(self) -> None:
        self.kwargs = None

    def embed_content(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            embeddings=[
                SimpleNamespace(values=[0.25] * EMBEDDING_DIMENSIONS)
                for _ in kwargs["contents"]
            ]
        )


def test_gemini_embedder_requests_768_dimensions_without_live_api() -> None:
    models = _FakeModels()
    embedder = GeminiEmbedder(
        client=SimpleNamespace(models=models),
        model="gemini-embedding-001",
    )

    vectors = embedder.embed(["invoice search text", "query"])

    assert len(vectors) == 2
    assert len(vectors[0]) == EMBEDDING_DIMENSIONS
    assert models.kwargs["model"] == "gemini-embedding-001"
    assert models.kwargs["config"].output_dimensionality == 768


def test_pgvector_serialization_checks_dimension_and_finite_values() -> None:
    vector = [0.125] * EMBEDDING_DIMENSIONS
    literal = to_pgvector(vector)

    assert literal is not None
    assert literal.startswith("[0.125,0.125,")
    assert literal.endswith("]")
    with pytest.raises(ValueError, match="exactly 768"):
        to_pgvector([0.1])
    with pytest.raises(ValueError, match="finite"):
        to_pgvector([float("nan")] * EMBEDDING_DIMENSIONS)
