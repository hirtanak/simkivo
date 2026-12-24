"""Pictures returned by tools reach every provider in its own format."""

import base64

from simkivo_llm import Image, Message, ToolCall
from simkivo_llm.claude import to_anthropic
from simkivo_llm.ollama import _with_pictures as ollama_messages
from simkivo_llm.openai import to_openai
from simkivo_llm.openai_compat import _with_pictures as compat_messages

PNG = b"\x89PNG fake"
B64 = base64.b64encode(PNG).decode()


def _history():
    call = [ToolCall("c1", "view_run_image", {"run_id": "r"}), ToolCall("c2", "get_run", {"run_id": "r"})]
    return [Message(role="user", content="look"),
            Message(role="assistant", tool_calls=call),
            Message(role="tool", content='{"path": "mesh.png"}', tool_call_id="c1", name="view_run_image",
                    images=[Image("image/png", PNG)]),
            Message(role="tool", content='{"state": "COMPLETED"}', tool_call_id="c2", name="get_run"),
            Message(role="assistant", content="the wake is coarse")]


def test_claude_puts_the_picture_inside_the_tool_result():
    turns = to_anthropic(_history())
    results = turns[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["c1", "c2"]  # still one user turn
    assert results[0]["content"][1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                    "data": B64}}
    assert results[1]["content"] == '{"state": "COMPLETED"}'


def test_openai_sends_the_picture_after_the_outputs_of_the_turn():
    items = to_openai(_history())
    kinds = [i.get("type") or i["role"] for i in items]
    assert kinds == ["user", "function_call", "function_call", "function_call_output",
                     "function_call_output", "user", "assistant"]
    assert items[5]["content"][1] == {"type": "input_image", "image_url": f"data:image/png;base64,{B64}"}


def test_chat_completions_and_ollama_add_a_user_message_with_the_picture():
    msgs = compat_messages(_history())
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "tool", "user", "assistant"]
    assert msgs[4]["content"][1]["image_url"]["url"] == f"data:image/png;base64,{B64}"
    msgs = ollama_messages(_history())
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "tool", "user", "assistant"]
    assert msgs[4]["images"] == [B64] and "view_run_image" in msgs[4]["content"]
    # without pictures nothing is added
    plain = list(_history())
    plain[2] = Message(role="tool", content="{}", tool_call_id="c1", name="view_run_image")
    assert len(ollama_messages(plain)) == 5 and len(compat_messages(plain)) == 5
