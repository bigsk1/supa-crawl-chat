import base64

import pytest

from crawl_client import _crawl4ai_request_headers, build_crawl_payload


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("CRAWL4AI_API_KEY", "CRAWL4AI_API_TOKEN", "CRAWL4AI_USER", "CRAWL4AI_HTTP_USER",
                "CRAWL4AI_PASSWORD", "CRAWL4AI_PASS", "CRAWL4AI_HTTP_PASSWORD", "CRAWL4AI_API_KEY_HEADER"):
        monkeypatch.delenv(var, raising=False)


def test_api_key_is_sent_as_bearer(monkeypatch):
    monkeypatch.setenv("CRAWL4AI_API_KEY", "k123")

    assert _crawl4ai_request_headers()["Authorization"] == "Bearer k123"


def test_basic_auth_moves_key_to_x_api_key(monkeypatch):
    monkeypatch.setenv("CRAWL4AI_API_KEY", "k123")
    monkeypatch.setenv("CRAWL4AI_USER", "admin")
    monkeypatch.setenv("CRAWL4AI_PASSWORD", "pw")

    headers = _crawl4ai_request_headers()

    assert headers["Authorization"] == "Basic " + base64.b64encode(b"admin:pw").decode()
    assert headers["x-api-key"] == "k123"


def test_header_override(monkeypatch):
    monkeypatch.setenv("CRAWL4AI_API_KEY", "k123")
    monkeypatch.setenv("CRAWL4AI_API_KEY_HEADER", "x-api-key")

    headers = _crawl4ai_request_headers()

    assert headers["x-api-key"] == "k123"
    assert "Authorization" not in headers


def test_no_credentials_is_allowed_for_local_crawl4ai():
    assert _crawl4ai_request_headers() == {"Content-Type": "application/json"}


def test_typed_payload_maps_options():
    payload = build_crawl_payload(
        "https://example.com",
        js_code=["window.scrollTo(0, 1e6)"],
        css_selector="main",
        wait_for="css:#content",
        headless=False,
        user_agent="UA",
        javascript_enabled=True,
        timeout=30000,
        wait_for_timeout=1500,
    )

    assert payload["urls"] == ["https://example.com"]
    assert payload["browser_config"] == {
        "type": "BrowserConfig",
        "params": {"headless": False, "user_agent": "UA", "java_script_enabled": True},
    }
    run = payload["crawler_config"]
    assert run["type"] == "CrawlerRunConfig"
    assert run["params"] == {
        "js_code": ["window.scrollTo(0, 1e6)"],
        "wait_for": "css:#content",
        "css_selector": "main",
        "page_timeout": 30000,
        "delay_before_return_html": 1.5,
    }


def test_default_payload_is_headless_with_empty_run_config():
    payload = build_crawl_payload(["https://a.example", "https://b.example"])

    assert payload["browser_config"]["params"] == {"headless": True}
    assert payload["crawler_config"]["params"] == {}
    assert "priority" not in payload and "extraction_config" not in payload
