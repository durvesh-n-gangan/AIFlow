"""Step 4: provider adapters — request shape, usage normalisation, error mapping."""
import json

import pytest
import requests
import responses

from connectors.providers.anthropic import API_URL, AnthropicProvider
from connectors.providers.base import Provider, ProviderError
from connectors.providers.gemini import BASE, CustomAPIProvider, GeminiProvider
from connectors.providers.openai import OpenAICompatibleProvider, OpenAIProvider
from connectors.registry import get_provider, providers_meta

IMG = [{"type": "text", "text": "what is this"}, {"type": "image", "media_type": "image/jpeg", "data": "QUJD"}]


def body(call):
    return json.loads(call.request.body)


@responses.activate
def test_openai_chat_request_and_usage():
    responses.add(responses.POST, "https://api.openai.com/v1/chat/completions", json={
        "model": "gpt-4o-2024", "choices": [{"message": {"content": "hi"}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4}})
    out = OpenAIProvider().chat("sk-1", {"organization": "org-1"}, "gpt-4o",
                                [{"role": "system", "content": "s"}, {"role": "user", "content": IMG}],
                                {"temperature": 0.2, "max_tokens": 50, "top_p": 0.9, "stop": ["x"],
                                 "json_mode": True})
    assert out == {"text": "hi", "usage": {"prompt_tokens": 11, "completion_tokens": 4}, "model": "gpt-4o-2024"}
    req = responses.calls[0].request
    assert req.headers["Authorization"] == "Bearer sk-1" and req.headers["OpenAI-Organization"] == "org-1"
    b = body(responses.calls[0])
    assert b["response_format"] == {"type": "json_object"} and b["max_tokens"] == 50 and b["stop"] == ["x"]
    assert b["messages"][1]["content"][1] == {"type": "image_url",
                                              "image_url": {"url": "data:image/jpeg;base64,QUJD"}}


@responses.activate
def test_openai_errors_and_shapes():
    url = "https://api.openai.com/v1/chat/completions"
    responses.add(responses.POST, url, json={"choices": []})
    with pytest.raises(ProviderError, match="unexpected response"):
        OpenAIProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})
    responses.replace(responses.POST, url, json={"error": {"message": "bad key"}}, status=401)
    with pytest.raises(ProviderError, match=r"\(401\): bad key") as exc:
        OpenAIProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})
    assert exc.value.status == 401
    responses.replace(responses.POST, url, body="<html>oops", status=502)
    with pytest.raises(ProviderError, match="oops"):
        OpenAIProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})
    responses.replace(responses.POST, url, body="not json", status=200)
    with pytest.raises(ProviderError, match="non-JSON"):
        OpenAIProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})
    responses.replace(responses.POST, url, body=requests.ConnectionError("down"))
    with pytest.raises(ProviderError, match="network error"):
        OpenAIProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})


@responses.activate
def test_openai_embed_image_ping():
    responses.add(responses.POST, "https://api.openai.com/v1/embeddings", json={
        "data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}],
        "usage": {"prompt_tokens": 2}})
    out = OpenAIProvider().embed("k", {}, "text-embedding-3-small", ["a", "b"])
    assert out["vectors"] == [[1, 0], [0, 1]] and out["usage"]["prompt_tokens"] == 2
    with pytest.raises(ProviderError, match="count mismatch"):
        OpenAIProvider().embed("k", {}, "m", ["only one"] * 3)
    responses.add(responses.POST, "https://api.openai.com/v1/images/generations", json={"data": [{"b64_json": "QQ=="}]})
    assert OpenAIProvider().generate_image("k", {}, "dall-e-3", "cat", {})["b64"] == "QQ=="
    assert body(responses.calls[-1])["response_format"] == "b64_json"
    responses.replace(responses.POST, "https://api.openai.com/v1/images/generations", json={"data": [{"url": "u"}]})
    with pytest.raises(ProviderError, match="missing b64"):
        OpenAIProvider().generate_image("k", {}, "gpt-image-1", "cat", {"size": "1024x1536"})
    responses.replace(responses.POST, "https://api.openai.com/v1/images/generations", json={})
    with pytest.raises(ProviderError, match="unexpected image"):
        OpenAIProvider().generate_image("k", {}, "gpt-image-1", "cat", {})
    responses.add(responses.GET, "https://api.openai.com/v1/models", json={"data": []})
    assert OpenAIProvider().ping("k", {}) is True


@responses.activate
def test_openai_compatible_needs_base_url_and_presets_use_their_base():
    with pytest.raises(ProviderError, match="base_url is required"):
        OpenAICompatibleProvider().chat("k", {}, "m", [{"role": "user", "content": "x"}], {})
    responses.add(responses.POST, "http://llm.example.test/v1/chat/completions",
                  json={"choices": [{"message": {"content": "ok"}}]})
    out = OpenAICompatibleProvider().chat("none", {"base_url": "http://llm.example.test/v1/"}, "m",
                                          [{"role": "user", "content": "x"}], {})
    assert out["text"] == "ok" and out["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}
    groq = get_provider("groq")
    assert groq.default_base_url.startswith("https://api.groq.com") and "chat" in groq.capabilities


@responses.activate
def test_anthropic_chat_and_ping():
    responses.add(responses.POST, API_URL, json={"model": "claude-x", "content": [
        {"type": "text", "text": "Hel"}, {"type": "tool_use"}, {"type": "text", "text": "lo"}],
        "usage": {"input_tokens": 9, "output_tokens": 3}})
    out = AnthropicProvider().chat("ak", {}, "claude-x", [
        {"role": "system", "content": "s1"}, {"role": "system", "content": [{"type": "text", "text": "s2"}]},
        {"role": "user", "content": IMG}], {"temperature": 0, "top_p": 1, "stop": "END"})
    assert out == {"text": "Hello", "usage": {"prompt_tokens": 9, "completion_tokens": 3}, "model": "claude-x"}
    req = responses.calls[0].request
    assert req.headers["x-api-key"] == "ak" and req.headers["anthropic-version"]
    b = body(responses.calls[0])
    assert b["system"] == "s1\n\ns2" and b["stop_sequences"] == ["END"] and b["max_tokens"] == 1024
    assert b["messages"][0]["content"][1]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}
    AnthropicProvider().chat("ak", {}, "m", [{"role": "system", "content": "only"}], {})
    assert body(responses.calls[-1])["messages"] == [{"role": "user", "content": " "}]

    responses.replace(responses.POST, API_URL, json={"error": {"message": "model"}}, status=404)
    assert AnthropicProvider().ping("ak", {}) is True
    for status in (401, 500, 429):
        responses.replace(responses.POST, API_URL, json={"error": "x"}, status=status)
        with pytest.raises(ProviderError):
            AnthropicProvider().ping("ak", {})
    responses.replace(responses.POST, API_URL, json={"content": []})
    assert AnthropicProvider().ping("ak", {}) is True


@responses.activate
def test_gemini_chat_embed_and_block_reason():
    url = f"{BASE}/models/gemini-2.5-flash:generateContent"
    responses.add(responses.POST, url, json={"candidates": [{"content": {"parts": [{"text": "a"}, {"text": "b"}]}}],
                                             "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2}})
    out = GeminiProvider().chat("gk", {}, "gemini-2.5-flash", [
        {"role": "system", "content": "sys"}, {"role": "user", "content": IMG},
        {"role": "assistant", "content": "prev"}], {"temperature": 0.5, "max_tokens": 9, "top_p": 1,
                                                    "json_mode": True})
    assert out["text"] == "ab" and out["usage"] == {"prompt_tokens": 5, "completion_tokens": 2}
    b = body(responses.calls[0])
    assert b["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert b["contents"][0]["parts"][1] == {"inline_data": {"mime_type": "image/jpeg", "data": "QUJD"}}
    assert b["contents"][1]["role"] == "model"
    assert b["generationConfig"] == {"temperature": 0.5, "maxOutputTokens": 9, "topP": 1.0,
                                     "responseMimeType": "application/json"}
    assert responses.calls[0].request.headers["x-goog-api-key"] == "gk"
    responses.replace(responses.POST, url, json={"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(ProviderError, match="blockReason=SAFETY"):
        GeminiProvider().chat("gk", {}, "gemini-2.5-flash", [{"role": "user", "content": "x"}], {})

    eurl = f"{BASE}/models/text-embedding-004:batchEmbedContents"
    responses.add(responses.POST, eurl, json={"embeddings": [{"values": [1, 2]}]})
    assert GeminiProvider().embed("gk", {}, "text-embedding-004", ["t"])["vectors"] == [[1, 2]]
    with pytest.raises(ProviderError, match="count mismatch"):
        GeminiProvider().embed("gk", {}, "text-embedding-004", ["t", "u"])
    responses.add(responses.GET, f"{BASE}/models", json={})
    assert GeminiProvider().ping("gk", {}) is True


@pytest.mark.parametrize("config, header, param", [
    ({}, ("Authorization", "Bearer s3"), None),
    ({"auth_type": "header", "header_name": "X-Token"}, ("X-Token", "s3"), None),
    ({"auth_type": "header"}, ("X-API-Key", "s3"), None),
    ({"auth_type": "query", "header_name": "key"}, None, ("key", "s3")),
    ({"auth_type": "basic", "basic_user": "u"}, ("Authorization", "Basic dTpzMw=="), None),
])
def test_custom_api_auth(config, header, param):
    headers, params = CustomAPIProvider().apply_auth("s3", config, {}, {})
    if header:
        assert headers[header[0]] == header[1]
    if param:
        assert params[param[0]] == param[1]
    assert CustomAPIProvider().ping("s3", {}) is True


@responses.activate
def test_ollama_without_a_key_sends_no_authorization_header(settings):
    settings.AIFLOW = {**settings.AIFLOW, "ALLOW_PRIVATE_NETWORK": True}
    url = "http://localhost:11434/v1/chat/completions"
    responses.add(responses.POST, url, json={"choices": [{"message": {"content": "hi"}}], "usage": {}})
    ollama = get_provider("ollama")
    for secret in ("", "k"):  # some people put a proxy with a key in front of it
        assert ollama.chat(secret, {}, "m", [{"role": "user", "content": "x"}], {})["text"] == "hi"
    assert "Authorization" not in responses.calls[0].request.headers
    assert responses.calls[1].request.headers["Authorization"] == "Bearer k"
    assert "optional" in ollama.meta()["credential_fields"][0]["label"]


def test_base_provider_defaults_and_registry():
    p = Provider()
    for call in (lambda: p.chat("k", {}, "m", [], {}), lambda: p.embed("k", {}, "m", []),
                 lambda: p.generate_image("k", {}, "m", "p", {}), lambda: p.ping("k", {})):
        with pytest.raises(ProviderError):
            call()
    with pytest.raises(ProviderError, match="Unknown provider"):
        get_provider("nope")
    meta = {m["id"]: m for m in providers_meta()}
    assert {"openai", "anthropic", "gemini", "custom_api", "ollama"} <= set(meta)
    assert meta["openai"]["capabilities"] == sorted(OpenAIProvider.capabilities)
