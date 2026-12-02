"""MCP server for Supa-Crawl-Chat: lets Claude Code, Claude Desktop or any MCP client
search your crawled sites, read pages, ask grounded questions and start crawls.

It is a thin client of the REST API, so it works from any machine that can reach the API
and respects the API's auth.

    SCC_API_URL   API base URL (default http://localhost:8001)
    SCC_API_KEY   Bearer token, when the API runs with SUPA_API_AUTH=true

Local (stdio), e.g. for Claude Code:
    claude mcp add supa-crawl -- /path/to/.venv/bin/python /path/to/mcp_server.py

Remote (Streamable HTTP on :8765, endpoint /mcp):
    MCP_AUTH_TOKEN=... python mcp_server.py --http [--host 0.0.0.0] [--allow-host mcp.example.com]

    Clients must send "Authorization: Bearer <MCP_AUTH_TOKEN>". The token is required whenever
    the server listens on a non-loopback address; tool calls run with this server's API identity.
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import os
import sys
from typing import Any, Dict, List, Optional

import requests
from mcp.server import MCPServer

API_URL = (os.getenv("SCC_API_URL") or "http://localhost:8001").rstrip("/")
API_KEY = (os.getenv("SCC_API_KEY") or "").strip()
TIMEOUT = float(os.getenv("SCC_API_TIMEOUT", "180"))

mcp = MCPServer(
    "supa-crawl-chat",
    instructions=(
        "Search and read websites the user has crawled into their Supa-Crawl-Chat knowledge base. "
        "Prefer search_crawled for lookups and get_page to read a result in full; use ask for a "
        "synthesized, cited answer. Call list_sites to see what has been crawled."
    ),
)


def _headers() -> Dict[str, str]:
    h = {"Accept": "application/json"}
    if API_KEY:
        h["Authorization"] = f"Bearer {API_KEY}"
    return h


def _call(method: str, path: str, *, params: Optional[Dict[str, Any]] = None, json: Any = None) -> Any:
    response = requests.request(
        method,
        f"{API_URL}/api{path}",
        params={k: v for k, v in (params or {}).items() if v is not None},
        json=json,
        headers=_headers(),
        timeout=TIMEOUT,
    )
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:300]
        raise RuntimeError(f"Supa-Crawl-Chat API {method} {path} -> {response.status_code}: {detail}")
    return response.json() if response.content else None


@mcp.tool()
def list_sites() -> List[Dict[str, Any]]:
    """List every crawled site with its id, URL, description and page count."""
    data = _call("GET", "/sites")
    return [
        {
            "id": s.get("id"),
            "name": s.get("name"),
            "url": s.get("url"),
            "description": s.get("description"),
            "page_count": s.get("page_count"),
            "last_crawled": s.get("last_crawled_at") or s.get("updated_at"),
        }
        for s in (data or {}).get("sites", [])
    ]


@mcp.tool()
def search_crawled(
    query: str,
    site_name: Optional[str] = None,
    site_id: Optional[int] = None,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """Hybrid (semantic + keyword) search across crawled pages.

    Args:
        query: What to look for, in natural language or keywords.
        site_name: Optional substring of a site name or URL to restrict results.
        site_id: Optional exact site id (from list_sites).
        limit: Maximum results (1-25).
    """
    data = _call(
        "GET",
        "/search",
        params={
            "query": query,
            "site_name": site_name,
            "site_id": site_id,
            "limit": max(1, min(int(limit), 25)),
            "preview_chars": 400,
        },
    )
    results = []
    for r in (data or {}).get("results", []):
        results.append(
            {
                "page_id": r.get("parent_id") or r.get("id"),
                "title": r.get("title"),
                "url": (r.get("url") or "").split("#chunk-")[0],
                "site": r.get("site_name"),
                "score": round(float(r.get("similarity") or 0.0), 4),
                "snippet": r.get("summary") or r.get("content_preview") or "",
            }
        )
    return results


@mcp.tool()
def get_page(page_id: int, max_chars: int = 20000) -> Dict[str, Any]:
    """Read a crawled page's markdown content by page_id (from search_crawled)."""
    page = _call("GET", f"/pages/{int(page_id)}", params={"content_chars": max(1000, min(int(max_chars), 200000))})
    if not page:
        raise RuntimeError(f"Page {page_id} not found")
    return {
        "page_id": page.get("id"),
        "title": page.get("title"),
        "url": page.get("url"),
        "summary": page.get("summary"),
        "content": page.get("content"),
    }


@mcp.tool()
def ask(question: str, session_id: Optional[str] = None, use_web: bool = False) -> Dict[str, Any]:
    """Ask the Supa-Crawl-Chat assistant; it answers from crawled pages and cites them.

    Args:
        question: The question.
        session_id: Reuse to keep conversational context across calls.
        use_web: Also allow Brave web context (when the server has it configured).
    """
    data = _call(
        "POST",
        "/chat",
        params={"context_mode": "auto" if use_web else "indexed"},
        json={"message": question, "session_id": session_id, "profile": "default"},
    )
    return {
        "answer": data.get("response"),
        "sources": [
            {"n": s.get("n"), "title": s.get("title"), "url": s.get("url"), "page_id": s.get("page_id")}
            for s in (data.get("sources") or [])
        ],
        "session_id": data.get("session_id"),
    }


@mcp.tool()
def crawl_site(
    url: str,
    name: Optional[str] = None,
    max_urls: Optional[int] = None,
    is_sitemap: Optional[bool] = None,
) -> Dict[str, Any]:
    """Start crawling a website (or sitemap) into the knowledge base. Runs in the background.

    Args:
        url: Site URL or sitemap.xml URL.
        name: Optional display name for the site.
        max_urls: Optional cap on pages to crawl.
        is_sitemap: Force sitemap mode (auto-detected from the URL otherwise).
    """
    payload: Dict[str, Any] = {"url": url}
    if name:
        payload["site_name"] = name
    if max_urls:
        payload["max_urls"] = int(max_urls)
    if is_sitemap is not None:
        payload["is_sitemap"] = bool(is_sitemap)
    data = _call("POST", "/crawl", json=payload)
    return {k: data.get(k) for k in ("site_id", "site_name", "url", "status", "job_id", "message")}


@mcp.tool()
def crawl_status(site_id: int) -> Dict[str, Any]:
    """Progress of the latest crawl for a site (status, pages found/crawled, errors)."""
    return _call("GET", f"/crawl/status/{int(site_id)}")


class BearerAuthMiddleware:
    """Reject HTTP requests without "Authorization: Bearer <token>" (constant-time compare)."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"text/plain"), (b"www-authenticate", b"Bearer")],
                })
                await send({"type": "http.response.body", "body": b"Unauthorized"})
                return
        await self.app(scope, receive, send)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Supa-Crawl-Chat MCP server")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default=os.getenv("MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8765")))
    parser.add_argument(
        "--allow-host",
        action="append",
        default=[h for h in (os.getenv("MCP_ALLOWED_HOSTS") or "").split(",") if h.strip()],
        help="extra Host header to accept in HTTP mode (repeatable); localhost is always allowed",
    )
    args = parser.parse_args()

    if not args.http:
        mcp.run()  # stdio
        return

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    token = (os.getenv("MCP_AUTH_TOKEN") or "").strip()
    if not token and not _is_loopback(args.host):
        sys.exit(
            f"Refusing to serve MCP on {args.host}:{args.port} without MCP_AUTH_TOKEN: "
            "anyone who can reach the port would act with this server's API access. "
            "Set MCP_AUTH_TOKEN (e.g. `openssl rand -hex 32`) or bind to 127.0.0.1."
        )

    hosts = ["localhost", "127.0.0.1", "[::1]"] + [h.strip() for h in args.allow_host]
    security = TransportSecuritySettings(
        allowed_hosts=[h for host in hosts for h in (host, f"{host}:*")],
        allowed_origins=[],
    )
    app = mcp.streamable_http_app(transport_security=security)
    if token:
        app = BearerAuthMiddleware(app, token)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
