from types import SimpleNamespace

from app.config import Settings
from app.services.llm import AIClient, _content_to_text


def test_content_to_text_handles_langchain_block_list():
    content = [{"type": "text", "text": '{"origin": "Ha Noi"}'}]

    assert _content_to_text(content) == '{"origin": "Ha Noi"}'


def test_content_to_text_handles_plain_string():
    assert _content_to_text("hello") == "hello"


def test_gemini_demo_routes_json_without_using_claude():
    config = Settings(llm_provider="gemini_api", google_api_key="test-key", gemini_llm_model="demo-model")
    client = AIClient(config)
    calls = []

    class FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text='{"origin":"Ha Noi"}')

    client.text_client._client = SimpleNamespace(models=FakeModels())
    assert client.invoke_json("Trip request") == {"origin": "Ha Noi"}
    assert calls == [{"model": "demo-model", "contents": "Trip request"}]
    assert client.last_json_source == "gemini_api_json"


def test_gemini_demo_without_key_reports_fallback():
    config = Settings(llm_provider="gemini_api", google_api_key=None)
    client = AIClient(config)
    assert client.invoke_json("Trip request") is None
    assert client.last_json_source == "fallback_no_key"


def test_claude_remains_default_provider():
    client = AIClient(Settings(llm_provider="claude_cli"))
    assert client.text_client is client.cli
