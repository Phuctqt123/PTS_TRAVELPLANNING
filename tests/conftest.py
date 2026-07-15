import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _deterministic_offline_ai(monkeypatch, tmp_path):
    """Giữ test tất định và không phụ thuộc mạng/CLI.

    Auto-detect có thể tìm thấy ``claude.exe`` trên máy dev, khiến pipeline gọi CLI
    thật (chậm, cần mạng) khi chạy test. Ta ép về nhánh fallback local: trỏ CLI tới
    lệnh không tồn tại, tắt live flights/transport, và cô lập cache sang thư mục tạm
    để test kiểm tra logic offline như thiết kế.
    """
    monkeypatch.setattr(settings, "ai_cli_cmd", "__no_such_ai_cli__")
    monkeypatch.setattr(settings, "use_live_flights", False)
    monkeypatch.setattr(settings, "use_live_transport", False)
    monkeypatch.setattr(settings, "use_live_attractions", False)
    monkeypatch.setattr(settings, "use_live_restaurants", False)
    monkeypatch.setattr(settings, "use_live_hotels", False)
    monkeypatch.setattr(settings, "use_osrm", False)
    monkeypatch.setattr(settings, "cache_dir", tmp_path / "cache")
    # Cô lập dữ liệu test sang thư mục tạm để không ghi đè data/generated thật.
    monkeypatch.setattr(settings, "generated_dir", tmp_path / "generated")
