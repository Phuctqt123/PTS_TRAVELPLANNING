from app.services.llm import _content_to_text


def test_content_to_text_handles_langchain_block_list():
    content = [{"type": "text", "text": '{"origin": "Ha Noi"}'}]

    assert _content_to_text(content) == '{"origin": "Ha Noi"}'


def test_content_to_text_handles_plain_string():
    assert _content_to_text("hello") == "hello"
