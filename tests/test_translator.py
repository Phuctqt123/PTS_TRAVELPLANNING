from app.modules.translator import Translator, _normalize_llm_query


PDF_DEMO_PROMPT = (
    "Lập kế hoạch cho chuyến đi Tp.HCM tới Đà Nẵng trong 3 ngày 2 đêm "
    "cho cả nhóm 2 người, ngân sách 8000000 VND. Nhóm yêu thích ẩm thực "
    "địa phương và tìm hiểu các di tích lịch sử."
)


class _RecordedClient:
    last_json_source = "gemini_api_json"
    last_error = None

    def __init__(self, result):
        self.result = result

    def invoke_json(self, prompt):
        return self.result


def test_pdf_demo_prompt_extracts_route_party_and_cuisine_without_llm():
    query = Translator(_RecordedClient(None)).parse(PDF_DEMO_PROMPT)
    assert (query.origin, query.destination, query.occupancy) == ("TP Hồ Chí Minh", "Đà Nẵng", 2)
    assert query.cuisine is None
    assert query.budget_evidence["scope"] == "per_group"


def test_explicit_prompt_fields_correct_bad_llm_json():
    client = _RecordedClient({"origin": "Đà Nẵng", "destination": "Hà Nội", "days": 3,
                              "budget": 8000000, "occupancy": 1, "cuisine": "Ý"})
    query = Translator(client).parse(PDF_DEMO_PROMPT)
    assert (query.origin, query.destination, query.occupancy) == ("TP Hồ Chí Minh", "Đà Nẵng", 2)
    assert query.cuisine is None
    assert query.budget == 314.96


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
