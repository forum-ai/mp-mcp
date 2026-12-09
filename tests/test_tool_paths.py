import json

import httpx
import pytest
from fastmcp.exceptions import ToolError

from mp_mcp import objects
from mp_mcp import server as srv
from tests.conftest import call, payload, text


async def test_describe_endpoint_lists_post_request_body_and_zero_match_search(mcp):
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/core/find_structure/"}))
    assert "POST /materials/core/find_structure/" in desc
    assert "Request body:" in desc

    zero = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "no_such_field"}))
    assert "Filters (0):" in zero
    assert "Returned fields (0), for the fields argument of query:" in zero
    assert "not described in MP's spec" not in zero


async def test_query_passes_sort(mcp, mp_api):
    await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "sort": "-band_gap"})
    assert mp_api["params"]["_sort_fields"] == "-band_gap"


async def test_query_sends_post_body(mcp, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": ["mp-149"]})

    real = httpx.AsyncClient
    monkeypatch.setattr(srv.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = await call(mcp, "query", {"path": "/materials/core/find_structure/", "body": {"@class": "Structure"}})
    assert seen["method"] == "POST"
    assert seen["body"] == {"@class": "Structure"}
    assert payload(out) == ["mp-149"]


@pytest.mark.parametrize("body, expected", [
    ({"data": [], "meta": {"total_doc": 0}}, "0 matches; 0 returned.\n[]"),
    ({"data": None}, "? matches; 0 returned.\n[]"),
])
async def test_query_handles_empty_results(mcp, monkeypatch, body, expected):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        srv.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)), **kw),
    )
    out = await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert text(out) == expected and payload(out) == []


@pytest.mark.parametrize("outcome, expected", [
    (httpx.ReadTimeout("timed out"), "longer than"),
    (httpx.ConnectError("connection refused"), "Could not reach the MP API.*ConnectError"),
    (httpx.Response(401, text="invalid api key"), "MP API returned 401: invalid api key"),
    (httpx.Response(503, text="backend unavailable"), "MP API returned 503: backend unavailable"),
])
async def test_query_reports_timeout_network_and_http_errors(mcp, monkeypatch, outcome, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    real = httpx.AsyncClient
    monkeypatch.setattr(srv.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(ToolError, match=expected):
        await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"]})


async def test_list_objects_filters_and_reports_no_match(mcp):
    all_methods = text(await call(mcp, "list_objects", {}))
    assert "get_structure_by_material_id" in all_methods
    phonon = text(await call(mcp, "list_objects", {"search": "phonon"}))
    assert "phonon" in phonon and "get_structure_by_material_id" not in phonon
    none = text(await call(mcp, "list_objects", {"search": "definitely_no_such_method"}))
    assert none == "No methods match 'definitely_no_such_method'."


async def test_get_object_bad_args_unserializable_json_and_summary_image(mcp, monkeypatch):
    from pymatgen.phonon.dos import PhononDos

    def bad_args(key, method, args):
        raise TypeError("unexpected keyword argument 'bad'")

    monkeypatch.setattr(objects, "call", bad_args)
    with pytest.raises(ToolError, match="Bad arguments for get_structure_by_material_id"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"bad": 1}})

    monkeypatch.setattr(objects, "call", lambda key, method, args: object())
    with pytest.raises(ToolError, match="cannot be written as JSON"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"})

    monkeypatch.setattr(objects, "call", lambda key, method, args: PhononDos([0.0, 1.0, 2.0], [0.0, 1.0, 0.0]))
    content = await call(mcp, "get_object", {"method": "get_phonon_dos_by_material_id", "args": {"material_id": "mp-149"}})
    assert len(content) == 2
    assert content[0].text.startswith("Phonon DOS")
    assert content[1].type == "image" and content[1].mime_type == "image/png" and content[1].data
