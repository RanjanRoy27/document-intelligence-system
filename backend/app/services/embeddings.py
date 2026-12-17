"""Gemini text embeddings and pgvector serialization."""

from __future__ import annotations

import math
from typing import Any, Protocol

from google import genai
from google.genai import types

from backend.app.config import settings

EMBEDDING_DIMENSIONS = 768


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class GeminiEmbedder:
    def __init__(
        self,
        client: Any | None = None,
        model: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.model = model or settings.gemini_embedding_model
        if client is not None:
            self.client = client
        elif api_key:
            self.client = genai.Client(api_key=api_key)
        else:
            self.client = genai.Client()

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not text.strip() for text in texts):
            raise ValueError("embedding input text must not be blank")

        response = self.client.models.embed_content(
            model=self.model,
            contents=texts,
            config=types.EmbedContentConfig(output_dimensionality=EMBEDDING_DIMENSIONS),
        )
        embeddings = response.embeddings
        if embeddings is None or len(embeddings) != len(texts):
            raise RuntimeError("Gemini returned an unexpected number of embeddings")
        return [validate_embedding(embedding.values) for embedding in embeddings]


def validate_embedding(values: Any) -> list[float]:
    try:
        vector = [float(value) for value in values]
    except (TypeError, ValueError) as exc:
        raise ValueError("embedding values must be numeric") from exc
    if len(vector) != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"embedding must contain exactly {EMBEDDING_DIMENSIONS} dimensions"
        )
    if not all(math.isfinite(value) for value in vector):
        raise ValueError("embedding values must be finite")
    return vector


def to_pgvector(values: list[float] | None) -> str | None:
    if values is None:
        return None
    vector = validate_embedding(values)
    return "[" + ",".join(repr(value) for value in vector) + "]"
