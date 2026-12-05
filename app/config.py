from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field


def _split_args(raw: str | None) -> list[str]:
    """Tách chuỗi tham số CLI (env) thành list, hỗ trợ dấu nháy đơn giản."""
    if not raw:
        return []
    import shlex

    try:
        return shlex.split(raw)
    except ValueError:
        return raw.split()


def _read_secret(filename: str) -> Optional[str]:
    """Đọc secret từ file gitignored data/cache/<filename> (không commit key vào code)."""
    path = Path(__file__).resolve().parents[1] / "data" / "cache" / filename
    try:
        value = path.read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


def _detect_claude_cli() -> str:
    """Tìm binary claude: ưu tiên env AI_CLI_CMD, rồi PATH, rồi các vị trí cài sẵn.

    Trên Windows, Claude Code CLI thường được đóng gói kèm app desktop / extension
    VS Code và KHÔNG nằm trên PATH, nên ta dò một số vị trí phổ biến để chạy được
    ngay mà người dùng không phải cấu hình.
    """
    env_cmd = os.getenv("AI_CLI_CMD")
    if env_cmd:
        return env_cmd

    on_path = shutil.which("claude")
    if on_path:
        return on_path

    home = Path.home()
    globbed: list[Path] = []
    # App desktop (Roaming + Packaged) và extension VS Code.
    globbed += sorted((home / "AppData" / "Roaming" / "Claude" / "claude-code").glob("*/claude.exe"), reverse=True)
    globbed += sorted(
        (home / "AppData" / "Local" / "Packages").glob(
            "Claude_*/LocalCache/Roaming/Claude/claude-code/*/claude.exe"
        ),
        reverse=True,
    )
    globbed += sorted(
        (home / ".vscode" / "extensions").glob("anthropic.claude-code-*/resources/native-binary/claude.exe"),
        reverse=True,
    )
    for candidate in globbed:
        if candidate.exists():
            return str(candidate)
    return "claude"  # để lộ lỗi rõ ràng nếu thật sự không có


class Settings(BaseModel):
    project_root: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[1])
    data_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[1] / "data")
    generated_dir: Path = Field(default_factory=lambda: Path(os.getenv("PTS_DATA_DIR") or Path(__file__).resolve().parents[1] / "data" / "generated").resolve())
    vectorstore_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[1] / "data" / "vectorstore")
    cache_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parents[1] / "data" / "cache")

    # ----- Embedding (vẫn dùng Gemini nếu có key, fallback TF-IDF/hash) -----
    google_api_key: Optional[str] = Field(default_factory=lambda: os.getenv("GOOGLE_API_KEY"))
    embedding_model: str = "gemini-embedding-001"

    # ----- LLM: chuyển từ API key sang cơ chế CLI (Claude Code) -----
    # Lệnh CLI dùng để suy luận LLM. Mặc định "claude"; có thể trỏ tới đường dẫn
    # binary tuyệt đối qua env AI_CLI_CMD nếu `claude` không nằm trên PATH.
    ai_cli_cmd: str = Field(default_factory=_detect_claude_cli)
    # Tham số thêm cho mỗi lần gọi text/JSON (không cần web tool).
    ai_cli_args: list[str] = Field(
        default_factory=lambda: _split_args(os.getenv("AI_CLI_ARGS")) or ["--output-format", "text"]
    )
    # Tham số cho lần gọi lấy dữ liệu chuyến bay thật (bật web search/fetch).
    ai_cli_web_args: list[str] = Field(
        default_factory=lambda: _split_args(os.getenv("AI_CLI_WEB_ARGS"))
        or ["--output-format", "text", "--allowedTools", "WebSearch,WebFetch"]
    )
    ai_cli_timeout: int = Field(default_factory=lambda: int(os.getenv("AI_CLI_TIMEOUT", "90")))
    ai_cli_web_timeout: int = Field(default_factory=lambda: int(os.getenv("AI_CLI_WEB_TIMEOUT", "180")))
    llm_provider: str = Field(default_factory=lambda: os.getenv("LLM_PROVIDER", "claude_cli"))
    gemini_llm_model: str = Field(default_factory=lambda: os.getenv("GEMINI_LLM_MODEL", "gemini-2.5-flash"))
    sandbox_mode: bool = Field(default_factory=lambda: os.getenv("PTS_SANDBOX_MODE", "0").strip().lower() in ("1", "true", "yes"))
    # Giữ lại để hiển thị/tương thích ngược; không còn dùng để gọi API trực tiếp.
    llm_model: str = "claude (CLI)"

    # ----- Dữ liệu chuyến bay thật qua web search -----
    use_live_flights: bool = Field(
        default_factory=lambda: os.getenv("USE_LIVE_FLIGHTS", "1").strip().lower() not in ("0", "false", "no", "")
    )
    flight_cache_ttl_hours: float = Field(default_factory=lambda: float(os.getenv("FLIGHT_CACHE_TTL_HOURS", "12")))
    # SerpApi Google Flights (giá/giờ đúng Google Flights). Đọc từ env hoặc file gitignored.
    serpapi_key: Optional[str] = Field(default_factory=lambda: os.getenv("SERPAPI_KEY") or _read_secret("serpapi_key.txt"))

    # ----- Chi phí đi lại (giá cước Grab/taxi thật qua web search) -----
    use_live_transport: bool = Field(
        default_factory=lambda: os.getenv("USE_LIVE_TRANSPORT", "1").strip().lower() not in ("0", "false", "no", "")
    )
    transport_cache_ttl_hours: float = Field(default_factory=lambda: float(os.getenv("TRANSPORT_CACHE_TTL_HOURS", "168")))

    # ----- Điểm tham quan thật + tọa độ thật (web search / Google Maps) -----
    use_live_attractions: bool = Field(
        default_factory=lambda: os.getenv("USE_LIVE_ATTRACTIONS", "1").strip().lower() not in ("0", "false", "no", "")
    )
    # POI ít đổi -> cache dài (30 ngày). Số POI tối thiểu để dùng data thật, dưới mức này thì fallback CSV.
    attraction_cache_ttl_hours: float = Field(default_factory=lambda: float(os.getenv("ATTRACTION_CACHE_TTL_HOURS", "720")))
    min_live_attractions: int = Field(default_factory=lambda: int(os.getenv("MIN_LIVE_ATTRACTIONS", "6")))

    # ----- Nhà hàng & khách sạn thật (web search / Google Maps / Booking) -----
    use_live_restaurants: bool = Field(
        default_factory=lambda: os.getenv("USE_LIVE_RESTAURANTS", "1").strip().lower() not in ("0", "false", "no", "")
    )
    use_live_hotels: bool = Field(
        default_factory=lambda: os.getenv("USE_LIVE_HOTELS", "1").strip().lower() not in ("0", "false", "no", "")
    )
    place_cache_ttl_hours: float = Field(default_factory=lambda: float(os.getenv("PLACE_CACHE_TTL_HOURS", "720")))
    min_live_restaurants: int = Field(default_factory=lambda: int(os.getenv("MIN_LIVE_RESTAURANTS", "8")))
    min_live_hotels: int = Field(default_factory=lambda: int(os.getenv("MIN_LIVE_HOTELS", "5")))

    # ----- Định tuyến đường bộ thật (OSRM) cho quãng đường & thời gian -----
    use_osrm: bool = Field(
        default_factory=lambda: os.getenv("USE_OSRM", "1").strip().lower() not in ("0", "false", "no", "")
    )
    osrm_base_url: str = Field(default_factory=lambda: os.getenv("OSRM_BASE_URL", "http://router.project-osrm.org"))
    osrm_timeout: int = Field(default_factory=lambda: int(os.getenv("OSRM_TIMEOUT", "15")))

    # ----- Tiền tệ: hiển thị VND, quy đổi từ USD (nội bộ tính bằng USD) -----
    currency: str = "VND"
    usd_to_vnd: float = Field(default_factory=lambda: float(os.getenv("USD_TO_VND", "25400")))

    random_seed: int = 42
    default_top_k: int = 30
    max_daily_attractions: int = 3
    min_daily_attractions: int = 1
    # ----- Tham số solver có thể tinh chỉnh (trước đây là hằng số rải rác) -----
    max_hours_per_day: float = 9.0          # trần giờ hoạt động/ngày (tham quan + đi lại)
    # Giới hạn giây mỗi lần giải CP-SAT (trước đây ghi cứng 5s trong solver).
    cpsat_time_limit_s: float = Field(default_factory=lambda: float(os.getenv("CPSAT_TIME_LIMIT_S", "5")))
    hotel_budget_ratio: float = 0.45        # chặn giá khách sạn ≤ tỉ lệ này × ngân sách/ngày
    cost_weight_saving: int = 20            # trọng số phạt giá khi chiến lược "tiết kiệm"
    cost_weight_default: int = 5            # trọng số phạt giá mặc định
    # Ước tính giá 1 bữa/người (USD) theo mức giá nhà hàng 1-5 (mặt bằng VN thực tế hơn).
    restaurant_meal_base_usd: float = 2.0
    restaurant_meal_per_level_usd: float = 4.0

    @property
    def has_google_api_key(self) -> bool:
        return bool(self.google_api_key)

    @property
    def cli_path(self) -> Optional[str]:
        """Đường dẫn thực thi CLI nếu tìm thấy trên hệ thống, ngược lại None."""
        cmd = self.ai_cli_cmd
        if os.path.isabs(cmd) or "/" in cmd or "\\" in cmd:
            return cmd if Path(cmd).exists() else None
        return shutil.which(cmd)

    @property
    def has_cli(self) -> bool:
        return self.cli_path is not None


settings = Settings()
