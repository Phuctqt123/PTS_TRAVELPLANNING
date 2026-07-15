from app.modules.translator import Translator, _normalize_llm_query


def test_fallback_translator_extracts_core_fields():
    query = Translator().parse("Lập kế hoạch du lịch 3 ngày từ Hà Nội đến Đà Nẵng dưới $800. Tôi thích địa điểm lịch sử.")

    assert query.origin == "Hà Nội"
    assert query.destination == "Đà Nẵng"
    assert query.days == 3
    assert query.budget == 800
    assert "lịch sử" in query.preferences


def test_normalize_llm_query_handles_loose_gemini_json():
    normalized = _normalize_llm_query(
        {
            "origin": "TP Hồ Chí Minh",
            "destination": "Đà Nẵng",
            "days": "4 ngày",
            "budget": "1200 USD",
            "preferences": ["lịch sử"],
            "dislikes": None,
            "cuisine": ["hải sản"],
            "room_type": None,
            "occupancy": None,
        }
    )

    assert normalized["days"] == 4
    assert normalized["budget"] == 1200
    assert normalized["dislikes"] == []
    assert normalized["cuisine"] == "hải sản"
    assert normalized["occupancy"] == 1
