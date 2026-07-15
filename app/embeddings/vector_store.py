from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.preprocessing import normalize
except ImportError:  # pragma: no cover - fallback keeps demo runnable before installing requirements
    TfidfVectorizer = None

    def normalize(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1
        return matrix / norms

from app.config import settings
from app.services.llm import GeminiClient


class VectorStore:
    def __init__(self, client: GeminiClient | None = None) -> None:
        self.client = client or GeminiClient()
        self.vectorizer: object | None = None
        self.matrix: np.ndarray | None = None
        self.texts: list[str] = []
        self.build_source = "not_called"
        self.query_source = "not_called"

    def build(self, texts: list[str]) -> None:
        self.texts = texts
        embeddings = self.client.embed_documents(texts)
        if embeddings:
            self.matrix = normalize(np.asarray(embeddings, dtype=np.float32))
            self.build_source = "gemini_embedding"
            return
        if TfidfVectorizer:
            self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), min_df=1)
            self.matrix = normalize(self.vectorizer.fit_transform(texts)).toarray()
            self.build_source = f"tfidf ({self.client.last_embedding_documents_source})"
            return
        self.vectorizer = _HashingVectorizer()
        self.matrix = normalize(self.vectorizer.fit_transform(texts))
        self.build_source = f"hash ({self.client.last_embedding_documents_source})"

    def query(self, text: str) -> np.ndarray:
        if self.matrix is None:
            raise ValueError("VectorStore.build must be called before query.")
        embedding = self.client.embed_query(text)
        if embedding:
            query_vec = normalize(np.asarray([embedding], dtype=np.float32))
            self.query_source = "gemini_embedding"
        else:
            if self.vectorizer is None:
                raise ValueError("Fallback vectorizer is unavailable.")
            transformed = self.vectorizer.transform([text])
            query_vec = normalize(transformed.toarray() if hasattr(transformed, "toarray") else transformed)
            self.query_source = f"{type(self.vectorizer).__name__} ({self.client.last_embedding_query_source})"
        return np.dot(self.matrix, query_vec.T).ravel()

    def save_scores(self, scores: np.ndarray, name: str) -> Path:
        settings.vectorstore_dir.mkdir(parents=True, exist_ok=True)
        path = settings.vectorstore_dir / f"{name}_scores.npy"
        np.save(path, scores)
        return path


class _HashingVectorizer:
    def __init__(self, dimensions: int = 512) -> None:
        self.dimensions = dimensions

    def fit_transform(self, texts: list[str]) -> np.ndarray:
        return self.transform(texts)

    def transform(self, texts: list[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dimensions), dtype=np.float32)
        for row, text in enumerate(texts):
            for token in text.lower().split():
                matrix[row, hash(token) % self.dimensions] += 1.0
        return matrix
