from __future__ import annotations

import hashlib
import logging
import math
from abc import ABC, abstractmethod

from paperflow.config import Settings

logger = logging.getLogger(__name__)


class BaseEmbedder(ABC):
    @abstractmethod
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        ...

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        ...


class LocalFastEmbedder(BaseEmbedder):
    """Offline ONNX embedder via fastembed (no API key, fast on CPU/GPU)."""

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self._model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [vec.tolist() for vec in self._model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        vecs = list(self._model.query_embed([text]))
        return vecs[0].tolist()


class GeminiAPIEmbedder(BaseEmbedder):
    """Official Google GenAI embedding model (`gemini-embedding-001`)."""

    def __init__(self, api_key: str, model_name: str = "gemini-embedding-001") -> None:
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model_name = model_name

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        out: list[list[float]] = []
        batch_size = 32
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            resp = self.client.models.embed_content(
                model=self.model_name,
                contents=batch,
            )
            for emb in resp.embeddings:
                out.append(list(emb.values))
        return out

    def embed_query(self, text: str) -> list[float]:
        resp = self.client.models.embed_content(
            model=self.model_name,
            contents=text,
        )
        return list(resp.embeddings[0].values)


class HashFallbackEmbedder(BaseEmbedder):
    """Deterministic zero-dependency fallback embedder if ONNX/API unavailable."""

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _encode(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in text.lower().split():
            h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
            vec[h % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode(text)


def build_embedder(settings: Settings) -> BaseEmbedder:
    provider = settings.env.paperflow_embedding_provider.lower().strip()
    if provider == "gemini_api" and settings.env.gemini_api_key:
        try:
            return GeminiAPIEmbedder(
                api_key=settings.env.gemini_api_key,
                model_name=settings.config.llm.embedding_model,
            )
        except Exception as exc:
            logger.warning("Gemini embedder init failed, falling back to local: %s", exc)

    try:
        return LocalFastEmbedder(model_name=settings.config.llm.local_embedding_model)
    except Exception as exc:
        logger.warning("LocalFastEmbedder unavailable (%s); using hash fallback.", exc)
        return HashFallbackEmbedder()
