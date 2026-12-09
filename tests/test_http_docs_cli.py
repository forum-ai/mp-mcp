import logging
import re
import sys
from types import SimpleNamespace

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

from mp_mcp import objects
from mp_mcp import server as srv
from tests.conftest import call, text


def test_health_route(mcp):
    with TestClient(mcp.http_app()) as c:
        r = c.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["spec"] == "bundled snapshot"
    assert body["endpoints"] > 0 and body["object_methods"] > 0


async def test_hosted_download_link_and_object_route(mcp, monkeypatch):
    monkeypatch.setattr(objects, "INLINE_LIMIT", 10)
    monkeypatch.setattr(objects, "call", lambda key, method, args: {"material_id": "mp-149", "data": "x" * 40})
    monkeypatch.setattr(srv, "get_http_request", lambda: SimpleNamespace(base_url="http://testserver/"))
    monkeypatch.delenv("MP_MCP_PUBLIC_URL", raising=False)

    out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"}))
    match = re.search(r"http://testserver/objects/(\S+)", out)
    assert match, out
    token = match.group(1)

    with TestClient(mcp.http_app()) as c:
        r = c.get(f"/objects/{token}")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/json")
        assert 'filename="get_structure_by_material_id.json"' in r.headers["content-disposition"]
        assert r.json() == {"material_id": "mp-149", "data": "x" * 40}

        missing = c.get("/objects/not-a-real-token")
        assert missing.status_code == 404
        assert missing.json() == {"error": "expired or unknown link"}

        now = objects.time.time()
        with monkeypatch.context() as m:
            m.setattr(objects, "time", SimpleNamespace(time=lambda: now + objects.LINK_TTL + 10))
            expired = c.get(f"/objects/{token}")
        assert expired.status_code == 404
        assert expired.json() == {"error": "expired or unknown link"}

    monkeypatch.setenv("MP_MCP_PUBLIC_URL", "https://mp.example.org/")
    public_out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"}))
    assert "https://mp.example.org/objects/" in public_out


async def test_docs_tools_forward_calls_and_report_unavailable(monkeypatch):
    fake_docs = FastMCP("fake-docs")

    @fake_docs.tool
    def searchDocumentation(query: str) -> str:
        return f"match for {query}: https://docs.materialsproject.org/methodology/energy"

    @fake_docs.tool
    def getPage(url: str) -> str:
        return f"# Page\ncontent for {url}"

    monkeypatch.setattr(srv, "DOCS_MCP", fake_docs)
    server = srv.build_server(spec_url="bundled", mount_docs=True)

    found = text(await call(server, "docs_search", {"query": "energy above hull"}))
    assert "match for energy above hull" in found
    page = text(await call(server, "docs_page", {"url": "https://docs.materialsproject.org/methodology/energy"}))
    assert "# Page" in page and "methodology/energy" in page

    class BrokenClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            raise RuntimeError("docs server down")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr("fastmcp.Client", BrokenClient)
    with pytest.raises(ToolError, match=r"MP docs server unavailable \(docs server down\).*llms\.txt"):
        await call(server, "docs_search", {"query": "band gap"})


def test_main_runs_stdio_and_http_with_safe_host_defaults(monkeypatch, caplog):
    runs = []

    class DummyServer:
        def run(self, *args, **kwargs):
            runs.append((args, kwargs))

    monkeypatch.setattr(srv, "build_server", lambda: DummyServer())
    monkeypatch.delenv("MP_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("MP_MCP_HOSTED", raising=False)

    monkeypatch.setattr(sys, "argv", ["mp-mcp"])
    srv.main()
    assert runs[-1] == ((), {})

    monkeypatch.setattr(sys, "argv", ["mp-mcp", "--transport", "http", "--port", "9001"])
    with caplog.at_level(logging.WARNING, logger="mp_mcp"):
        srv.main()
    assert runs[-1] == ((), {
        "transport": "http",
        "host": "127.0.0.1",
        "port": 9001,
        "path": "/mcp",
        "stateless_http": True,
        "uvicorn_config": {"timeout_keep_alive": 75},
    })
    assert "MP_MCP_HOSTED=1" in caplog.text and "127.0.0.1" in caplog.text

    caplog.clear()
    monkeypatch.setenv("MP_MCP_HOSTED", "1")
    monkeypatch.setattr(sys, "argv", ["mp-mcp", "--transport", "http"])
    with caplog.at_level(logging.WARNING, logger="mp_mcp"):
        srv.main()
    assert runs[-1][1]["host"] == "0.0.0.0" and runs[-1][1]["port"] == 8000
    assert caplog.text == ""

    monkeypatch.setattr(sys, "argv", ["mp-mcp", "--transport", "http", "--host", "10.0.0.5"])
    srv.main()
    assert runs[-1][1]["host"] == "10.0.0.5"

    monkeypatch.setenv("MP_MCP_TRANSPORT", "http")
    monkeypatch.setenv("HOST", "127.0.0.2")
    monkeypatch.setenv("PORT", "9002")
    monkeypatch.setattr(sys, "argv", ["mp-mcp"])
    srv.main()
    assert runs[-1][1]["transport"] == "http"
    assert runs[-1][1]["host"] == "127.0.0.2" and runs[-1][1]["port"] == 9002
