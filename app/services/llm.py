from __future__ import annotations

import json
import logging
from typing import Any, Optional

from app.config import Settings, settings
from app.services.cli_llm import ClaudeCLIClient
from app.services.gemini_api_llm import GeminiAPIClient
from app.utils.ssl import configure_ssl_certificates

logger = logging.getLogger(__name__)


class AIClient:
    """Client AI lai: LLM chạy qua CLI (Claude Code), embedding vẫn dùng Gemini.

    - Suy luận văn bản/JSON (translator, preference, comparison) => ``claude -p``
      qua :class:`ClaudeCLIClient`. Không cần API key.
    - Embedding cho re-rank => Gemini nếu có ``GOOGLE_API_KEY``, ngược lại rơi về
      TF-IDF/hash ở tầng ``VectorStore``.

    Giữ nguyên bề mặt API cũ (``invoke_text``/``invoke_json``/``embed_*`` và các
    thuộc tính ``last_*``) để mọi module tiêu thụ không phải sửa.
    """

    def __init__(self, config: Settings = settings) -> None:
        configure_ssl_certificates()
        self.config = config
        self.cli = ClaudeCLIClient(config)
        if config.llm_provider not in ("claude_cli", "gemini_api"):
            raise ValueError(f"Unsupported LLM_PROVIDER: {config.llm_provider}")
        self.text_client = GeminiAPIClient(config) if config.llm_provider == "gemini_api" else self.cli
        self._embedding: Optional[Any] = None
        self.last_text_source = "not_called"
        self.last_json_source = "not_called"
        self.last_embedding_documents_source = "not_called"
        self.last_embedding_query_source = "not_called"
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    # LLM qua CLI
    # ------------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.text_client.available

    def invoke_text(self, prompt: str, *, web: bool = False) -> Optional[str]:
        text = self.text_client.invoke_text(prompt, web=web)
        self.last_text_source = self.text_client.last_source
        self.last_error = self.text_client.last_error
        return text

    def invoke_json(self, prompt: str, *, web: bool = False) -> Optional[dict[str, Any]]:
        text = self.invoke_text(prompt, web=web)
        if not text:
            self.last_json_source = self.last_text_source
            return None
        data = _extract_json_object(text)
        if data is None:
            self.last_json_source = "fallback_no_json"
            return None
        self.last_json_source = f"{self.last_text_source}_json"
        return data

    # ------------------------------------------------------------------
    # Embedding qua Gemini (giữ nguyên, có fallback ở VectorStore)
    # ------------------------------------------------------------------
    @property
    def embedding_model(self) -> Optional[Any]:
        if not self.config.has_google_api_key:
            return None
        if self._embedding is None:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            self._embedding = GoogleGenerativeAIEmbeddings(
                model=self.config.embedding_model,
                google_api_key=self.config.google_api_key,
            )
        return self._embedding

    def embed_documents(self, texts: list[str]) -> Optional[list[list[float]]]:
        if self.embedding_model is None:
            self.last_embedding_documents_source = "fallback_no_key"
            return None
        try:
            embeddings = self.embedding_model.embed_documents(texts)
            self.last_embedding_documents_source = "gemini_embedding"
            self.last_error = None
            return embeddings
        except Exception as exc:
            self.last_embedding_documents_source = "fallback_error"
            self.last_error = str(exc)
            logger.warning("Gemini embedding documents call failed; falling back to local vectorizer: %s", exc)
            return None

    def embed_query(self, text: str) -> Optional[list[float]]:
        if self.embedding_model is None:
            self.last_embedding_query_source = "fallback_no_key"
            return None
        try:
            embedding = self.embedding_model.embed_query(text)
            self.last_embedding_query_source = "gemini_embedding"
            self.last_error = None
            return embedding
        except Exception as exc:
            self.last_embedding_query_source = "fallback_error"
            self.last_error = str(exc)
            logger.warning("Gemini embedding query call failed; falling back to local vectorizer: %s", exc)
            return None


# Tương thích ngược: nhiều module import tên GeminiClient.
GeminiClient = AIClient


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    import re

    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S | re.I)
    candidate = fence.group(1) if fence else text
    match = re.search(r"\{.*\}", candidate, flags=re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, bytes):
        return content.decode("utf-8", errors="replace")
    if isinstance(content, list):
        parts = [_content_to_text(item) for item in content]
        return "\n".join(part for part in parts if part)
    if isinstance(content, dict):
        if "text" in content:
            return _content_to_text(content["text"])
        if "content" in content:
            return _content_to_text(content["content"])
        return json.dumps(content, ensure_ascii=False)
    text_attr = getattr(content, "text", None)
    if text_attr is not None:
        return _content_to_text(text_attr)
    return str(content)
