from __future__ import annotations

"""Optional Gemini API text client for a local demo.

The Claude CLI client remains the default provider. This client only handles
text/JSON reasoning; live data providers keep their existing integrations.
"""

import logging
from typing import Optional

from app.config import Settings, settings

logger = logging.getLogger(__name__)


class GeminiAPIClient:
    def __init__(self, config: Settings = settings) -> None:
        self.config = config
        self.last_source = "not_called"
        self.last_error: str | None = None
        self._client = None

    @property
    def available(self) -> bool:
        return bool(self.config.google_api_key)

    def invoke_text(self, prompt: str, *, web: bool = False) -> Optional[str]:
        if not self.available:
            self.last_source = "fallback_no_key"
            self.last_error = "GOOGLE_API_KEY is required for the Gemini API provider."
            return None
        if web:
            self.last_source = "fallback_unsupported_web"
            self.last_error = "Gemini local demo does not enable web grounding."
            return None
        try:
            if self._client is None:
                from google import genai

                self._client = genai.Client(api_key=self.config.google_api_key)
            # The existing live-data providers still own web retrieval.
            response = self._client.models.generate_content(
                model=self.config.gemini_llm_model,
                contents=prompt,
            )
            text = (response.text or "").strip()
        except Exception as exc:
            self.last_source = "fallback_error"
            self.last_error = str(exc)
            logger.warning("Gemini API text call failed; falling back to local rules: %s", exc)
            return None
        if not text:
            self.last_source = "fallback_empty"
            self.last_error = "Gemini API returned no text."
            return None
        self.last_source = "gemini_api"
        self.last_error = None
        return text
