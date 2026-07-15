from __future__ import annotations

"""Cầu nối LLM qua cơ chế CLI (Claude Code) thay cho API key.

Thay vì gọi HTTP tới nhà cung cấp bằng API key, module này chạy binary CLI
(`claude -p ...`) như một subprocess và đọc kết quả từ stdout. Ưu điểm:

- Không cần quản lý API key trong tiến trình / giao diện.
- Tận dụng phiên đăng nhập sẵn có của Claude Code CLI.
- Có thể bật web search/fetch cho các tác vụ cần dữ liệu thật (vd. chuyến bay).

Mọi lỗi (thiếu binary, timeout, exit != 0) đều được nuốt và trả về ``None`` để
pipeline rơi về fallback local — giữ nguyên hành vi "chạy được offline".
"""

import json
import logging
import re
import subprocess
import tempfile
from typing import Any, Optional

from app.config import Settings, settings

logger = logging.getLogger(__name__)


class ClaudeCLIClient:
    """Chạy một AI CLI (mặc định ``claude -p``) để sinh text/JSON."""

    def __init__(self, config: Settings = settings) -> None:
        self.config = config
        self.last_source = "not_called"
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.config.has_cli

    def invoke_text(self, prompt: str, *, web: bool = False) -> Optional[str]:
        """Gửi prompt vào CLI, trả về text trả lời. ``None`` nếu không dùng được."""
        cli_path = self.config.cli_path
        if not cli_path:
            self.last_source = "fallback_no_cli"
            self.last_error = f"Không tìm thấy CLI '{self.config.ai_cli_cmd}' trên hệ thống."
            return None

        extra_args = self.config.ai_cli_web_args if web else self.config.ai_cli_args
        timeout = self.config.ai_cli_web_timeout if web else self.config.ai_cli_timeout
        # Prompt truyền dạng tham số vị trí (giống spawn("claude.exe", ["-p", prompt, ...]));
        # stdin đóng (DEVNULL) để CLI không chờ 3s dữ liệu stdin.
        command = [cli_path, "-p", prompt, *extra_args]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                # Chạy ở thư mục trung tính để tránh vướng "workspace not trusted"
                # và không vô tình đọc file dự án.
                cwd=tempfile.gettempdir(),
            )
        except subprocess.TimeoutExpired:
            self.last_source = "fallback_timeout"
            self.last_error = f"CLI quá thời gian ({timeout}s)."
            logger.warning("Claude CLI timeout after %ss", timeout)
            return None
        except OSError as exc:  # binary hỏng, quyền chạy...
            self.last_source = "fallback_error"
            self.last_error = str(exc)
            logger.warning("Không chạy được Claude CLI: %s", exc)
            return None

        if completed.returncode != 0:
            self.last_source = "fallback_error"
            self.last_error = (completed.stderr or "").strip() or f"CLI exit code {completed.returncode}"
            logger.warning("Claude CLI trả về mã lỗi %s: %s", completed.returncode, self.last_error)
            return None

        text = _extract_result_text(completed.stdout)
        if not text:
            self.last_source = "fallback_empty"
            self.last_error = "CLI trả về rỗng."
            return None

        self.last_source = "claude_cli_web" if web else "claude_cli"
        self.last_error = None
        return text

    def invoke_json(self, prompt: str, *, web: bool = False) -> Optional[dict[str, Any]]:
        """Như :meth:`invoke_text` nhưng cố gắng bóc một object JSON từ trả lời."""
        text = self.invoke_text(prompt, web=web)
        if not text:
            return None
        data = _extract_json_object(text)
        if data is None:
            self.last_source = "fallback_no_json"
            return None
        return data

    def invoke_json_list(self, prompt: str, *, web: bool = False) -> Optional[list[Any]]:
        """Bóc một JSON array từ trả lời (dùng cho danh sách chuyến bay)."""
        text = self.invoke_text(prompt, web=web)
        if not text:
            return None
        data = _extract_json_array(text)
        if data is None:
            self.last_source = "fallback_no_json"
            return None
        return data


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _extract_result_text(stdout: str) -> str:
    """Chuẩn hóa stdout của CLI về text.

    Với ``--output-format text`` (mặc định) stdout chính là câu trả lời. Nếu
    người dùng cấu hình ``--output-format json``, CLI in một envelope có khóa
    ``result`` — ta bóc ra để tương thích cả hai chế độ.
    """
    stripped = (stdout or "").strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            return stripped
        if isinstance(payload, dict):
            for key in ("result", "text", "content", "response"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return stripped


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    match = re.search(r"\{.*\}", _strip_code_fences(text), flags=re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _extract_json_array(text: str) -> Optional[list[Any]]:
    match = re.search(r"\[.*\]", _strip_code_fences(text), flags=re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, list) else None


def _strip_code_fences(text: str) -> str:
    """Bỏ khối ```json ... ``` nếu model bọc JSON trong code fence."""
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S | re.I)
    return fence.group(1) if fence else text
