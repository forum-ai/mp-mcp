import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from mp_mcp import objects
from tests.conftest import call, payload, text


async def test_tool_listing_is_small(mcp):
    async with Client(mcp) as c:
        tools = await c.list_tools()
    names = {t.name for t in tools}
    assert names == {"list_endpoints", "describe_endpoint", "query", "list_objects", "get_object"}
    size = sum(len(json.dumps([t.name, t.description, t.input_schema, t.output_schema])) for t in tools)
    assert size < 6000
    for t in tools:  # every parameter tells the model what it is
        for name, prop in t.input_schema.get("properties", {}).items():
            assert prop.get("description"), f"{t.name}.{name} has no description"


async def test_list_and_describe(mcp):
    listing = text(await call(mcp, "list_endpoints", {}))
    assert "/materials/summary/" in listing and "/materials/phonon/" in listing
    desc = text(await call(mcp, "describe_endpoint", {"path": "materials/summary", "search": "gap"}))
    assert "band_gap_min" in desc and "band_gap (number)" in desc
    with pytest.raises(ToolError):
        await call(mcp, "describe_endpoint", {"path": "/no/such/"})


async def test_list_endpoints_search_finds_a_field_on_any_endpoint(mcp):
    found = text(await call(mcp, "list_endpoints", {"search": "thermal_conductivity"}))
    assert "(1, MP API" in found and "/materials/elasticity/" in found and "matches: thermal_conductivity" in found
    by_desc = text(await call(mcp, "list_endpoints", {"search": "Thermal Conductivity"}))
    assert "/materials/elasticity/" in by_desc and "matches: thermal_conductivity" in by_desc
    by_snake = text(await call(mcp, "list_endpoints", {"search": "dielectric_constant"}))
    assert "/materials/summary/" in by_snake and "e_total" in by_snake
    by_space = text(await call(mcp, "list_endpoints", {"search": "energy above hull"}))
    assert "/materials/summary/" in by_space and "energy_above_hull" in by_space
    by_filter = text(await call(mcp, "list_endpoints", {"search": "target_formula"}))
    assert "/materials/synthesis/" in by_filter and "matches: target_formula" in by_filter
    assert text(await call(mcp, "list_endpoints", {"search": "   "})) == text(await call(mcp, "list_endpoints", {}))
    assert "band_gap" in text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": " band_gap "}))
    none = text(await call(mcp, "list_endpoints", {"search": "no_such_field"}))
    assert none.startswith("No endpoint")


async def test_query_passes_filters_fields_and_key(mcp, mp_api):
    out = await call(mcp, "query", {
        "path": "/materials/summary/", "fields": ["material_id", "band_gap"], "limit": 5,
        "params": {"elements": ["Ba", "O"], "nelements_max": 3, "is_stable": True, "band_gap_min": 2},
    })
    assert mp_api["url"].startswith("https://api.materialsproject.org/materials/summary/")
    assert mp_api["params"]["elements"] == "Ba,O"
    assert mp_api["params"]["is_stable"] == "true"
    assert mp_api["params"]["_fields"] == "material_id,band_gap"
    assert mp_api["params"]["_limit"] == "5"
    assert mp_api["headers"]["x-api-key"] == "k" * 32
    assert mp_api["headers"]["user-agent"].startswith("mp-mcp/") and "mp-api/" in mp_api["headers"]["user-agent"]
    assert text(out).startswith("300 matches; 5 returned.")
    assert len(payload(out)) == 5


async def test_query_caps_rows_and_characters(mcp, mp_api, monkeypatch):
    out = await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "limit": 10_000})
    assert mp_api["params"]["_limit"] == "500"
    monkeypatch.setattr("mp_mcp.server.MAX_CHARS", 500)
    from mp_mcp import server as srv

    small = srv.build_server(spec_url="bundled", mount_docs=False)
    out = await call(small, "query", {"path": "/materials/summary/", "fields": ["material_id"], "limit": 100})
    assert "Cut to" in text(out) and len(text(out)) < 800


async def test_hosted_server_never_uses_its_own_key(monkeypatch, mp_api):
    from mp_mcp import server as srv

    monkeypatch.setenv("MP_API_KEY", "server-key")
    monkeypatch.setenv("MP_MCP_HOSTED", "1")
    hosted = srv.build_server(spec_url="bundled", mount_docs=False)
    with pytest.raises(ToolError, match="X-API-KEY"):
        await call(hosted, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert "url" not in mp_api


@pytest.mark.parametrize("headers, expected", [
    ({"x-api-key": "header-key"}, "header-key"),
    ({"authorization": "Bearer bearer-key"}, "bearer-key"),
    ({"authorization": "bearer  bearer-key "}, "bearer-key"),
    ({"x-api-key": "header-key", "authorization": "Bearer bearer-key"}, "header-key"),
])
def test_key_comes_from_either_header(monkeypatch, headers, expected):
    from mp_mcp import keys

    monkeypatch.setenv("MP_MCP_HOSTED", "1")
    monkeypatch.setattr(keys, "get_http_headers", lambda **kw: headers)
    assert keys.api_key() == expected


def test_user_agent_says_hosted_or_local(monkeypatch):
    from mp_mcp import keys

    monkeypatch.setenv("MP_MCP_HOSTED", "1")
    assert keys.user_agent().startswith("mp-mcp/") and "(hosted; mp-api/" in keys.user_agent()
    monkeypatch.delenv("MP_MCP_HOSTED")
    assert "(local; mp-api/" in keys.user_agent()


def test_object_calls_carry_our_user_agent_not_mp_apis():
    import requests

    with objects._offline(), objects._client("k" * 32) as rester:
        assert rester.session.headers["user-agent"].startswith("mp-mcp/")
        assert "mp-api/" in rester.session.headers["user-agent"]
        assert rester.materials.summary.session.headers["user-agent"].startswith("mp-mcp/")
        prep = rester.session.prepare_request(requests.Request("GET", "https://api.materialsproject.org/materials/summary/"))
        assert prep.headers["user-agent"].startswith("mp-mcp/")


def test_basic_auth_is_not_taken_as_a_key(monkeypatch):
    from mp_mcp import keys

    monkeypatch.setenv("MP_MCP_HOSTED", "1")
    monkeypatch.setattr(keys, "get_http_headers", lambda **kw: {"authorization": "Basic dXNlcjpwYXNz"})
    with pytest.raises(keys.MissingKey):
        keys.api_key()


def test_local_key_falls_back_to_pymatgen_settings(monkeypatch):
    from pymatgen.core import SETTINGS

    from mp_mcp import keys

    monkeypatch.delenv("MP_MCP_HOSTED", raising=False)
    monkeypatch.delenv("MP_API_KEY", raising=False)
    monkeypatch.setattr(keys, "get_http_headers", lambda **kw: {})
    monkeypatch.setitem(SETTINGS, "PMG_MAPI_KEY", "pmg-key")
    assert keys.api_key() == "pmg-key"
    for bad in ("", 123):
        monkeypatch.setitem(SETTINGS, "PMG_MAPI_KEY", bad)
        with pytest.raises(keys.MissingKey):
            keys.api_key()


async def test_get_object_summary_and_large_json(mcp, monkeypatch, tmp_path):
    from pymatgen.core import Lattice, Structure

    si = Structure(Lattice.cubic(5.47), ["Si"] * 8, [[0, 0, 0], [0.25, 0.25, 0.25], [0, 0.5, 0.5], [0.25, 0.75, 0.75],
                                                    [0.5, 0, 0.5], [0.75, 0.25, 0.75], [0.5, 0.5, 0], [0.75, 0.75, 0.25]])
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}}))
    assert "Si, Fd-3m, 8 sites" in out
    small = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {}, "format": "json"}))
    assert json.loads(small)["@class"] == "Structure"
    monkeypatch.setattr(objects, "INLINE_LIMIT", 100)
    monkeypatch.setenv("MP_MCP_OUTPUT_DIR", str(tmp_path))
    big = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {}, "format": "json"}))
    assert "written to" in big and list(tmp_path.glob("*.json"))
    with pytest.raises(ToolError):
        await call(mcp, "get_object", {"method": "not_a_method"})


async def test_query_omits_fields_and_sort_safely(mcp, mp_api):
    out = await call(mcp, "query", {"path": "/materials/synthesis/", "params": {"target_formula": "LiFePO4", "skip_me": None}})
    assert "_fields" not in mp_api["params"] and "skip_me" not in mp_api["params"]
    assert "returned" in text(out)
    with pytest.raises(ToolError, match="does not support sorting"):
        await call(mcp, "query", {"path": "/materials/elasticity/", "fields": ["k_vrh"], "sort": "-k_vrh"})
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/synthesis/"}))
    assert "not described in MP's spec" in desc
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "gap"}))
    assert "Sorting: pass sort" in desc


async def test_query_survives_bad_upstream_payloads(mcp, monkeypatch):
    import httpx

    from mp_mcp import server as srv

    answers = iter([httpx.Response(200, text="<html>down</html>"), httpx.Response(200, json=[{"x": 1}]),
                    httpx.Response(200, json={"data": [{"blob": "x" * 60_000}], "meta": {"total_doc": 1}})])
    real = httpx.AsyncClient
    monkeypatch.setattr(srv.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda req: next(answers)), **kw))
    with pytest.raises(ToolError, match="not JSON"):
        await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert payload(await call(mcp, "query", {"path": "/materials/summary/", "fields": ["x"]})) == [{"x": 1}]
    out = text(await call(mcp, "query", {"path": "/materials/summary/", "fields": ["blob"]}))
    assert "truncated" in out and len(out) < srv.MAX_CHARS + 500


async def test_get_object_cif_and_size_guards(mcp, monkeypatch, tmp_path):
    from pymatgen.core import Lattice, Structure

    si = Structure(Lattice.cubic(5.47), ["Si"] * 2, [[0, 0, 0], [0.25, 0.25, 0.25]])
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    cif = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}, "format": "cif"}))
    assert "_cell_length_a" in cif and "Si" in cif
    poscar = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "poscar"}))
    assert "Direct" in poscar or "direct" in poscar
    monkeypatch.setattr(objects, "call", lambda key, method, args: {"not": "a structure"})
    with pytest.raises(ToolError, match="only for structures"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "cif"})
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    monkeypatch.setattr(objects, "MAX_OBJECT_BYTES", 100)
    with pytest.raises(ToolError, match="at most 100"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"})


async def test_get_object_times_out(mcp, monkeypatch):
    import time

    from mp_mcp import server as srv

    monkeypatch.setattr(srv, "TIMEOUT", 0.2)
    monkeypatch.setattr(objects, "call", lambda key, method, args: time.sleep(2))
    slow = srv.build_server(spec_url="bundled", mount_docs=False)
    with pytest.raises(ToolError, match="longer than"):
        await call(slow, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}})


@pytest.mark.parametrize("exc, expected", [(TimeoutError(), "failed: TimeoutError$"),
                                            (KeyError("data"), "failed: KeyError: 'data'$")])
async def test_get_object_failure_names_the_exception(mcp, monkeypatch, exc, expected):
    def fail(key, method, args):
        raise exc

    monkeypatch.setattr(objects, "call", fail)
    with pytest.raises(ToolError, match=expected):
        await call(mcp, "get_object", {"method": "get_pourbaix_entries", "args": {"chemsys": "Zn"}})


async def test_query_leaves_ids_as_stored_unless_asked(mcp, mp_api, monkeypatch):
    from mp_mcp import server as srv

    await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert "id_format" not in mp_api["params"]
    await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "params": {"id_format": "legacy"}})
    assert mp_api["params"]["id_format"] == "legacy"
    monkeypatch.setattr(srv, "ID_FORMAT", "legacy")
    legacy = srv.build_server(spec_url="bundled", mount_docs=False)
    await call(legacy, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert mp_api["params"]["id_format"] == "legacy"
    await call(legacy, "query", {"path": "/materials/synthesis/"})
    assert "id_format" not in mp_api["params"]


async def test_get_object_summary_honors_id_format(mcp, monkeypatch):
    from emmet.core.types.pymatgen_types.computed_entries_adapter import EntryID
    from pymatgen.entries.computed_entries import ComputedEntry

    from mp_mcp import server as srv

    entries = [ComputedEntry("Fe", -8.0, entry_id=EntryID.model_validate("mp-13-r2SCAN"))]
    monkeypatch.setattr(srv, "ID_FORMAT", "")
    monkeypatch.setattr(objects, "call", lambda key, method, args: entries)
    assert "mp-aaaaaaan, r2SCAN" in text(await call(mcp, "get_object", {"method": "get_entries_in_chemsys"}))
    monkeypatch.setattr(srv, "ID_FORMAT", "legacy")
    assert "mp-13, r2SCAN" in text(await call(mcp, "get_object", {"method": "get_entries_in_chemsys"}))


def test_landing_page_tells_a_person_how_to_connect(mcp):
    from starlette.testclient import TestClient

    with TestClient(mcp.http_app()) as c:
        r = c.get("/")
    assert r.status_code == 200 and "/plugin install" in r.text and "#readme" in r.text and "/mcp" in r.text and "X-API-KEY" in r.text


async def test_every_tool_asks_to_load_upfront(mcp):
    async with Client(mcp) as c:
        tools = await c.list_tools()
    assert tools and all((t.meta or {}).get("anthropic/alwaysLoad") is True for t in tools)
