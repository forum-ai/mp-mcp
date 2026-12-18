import json
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from monty.serialization import loadfn
from starlette.testclient import TestClient

from mp_mcp import objects
from mp_mcp import server as srv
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


async def test_describe_endpoint_lists_the_parts_of_object_fields(mcp):
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "symmetry"}))
    assert ("  symmetry (SymmetryData): Symmetry data for this material. (parts: crystal_system, symbol, hall, number, "
            "point_group, symprec, angle_tolerance, version)") in desc.splitlines()
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "decomposes_to"}))
    assert ("  decomposes_to (list of DecompositionProduct): List of decomposition data for this material. "
            "Only valid for metastable or unstable material. (parts: material_id, formula, amount)") in desc.splitlines()
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "band_gap"}))
    assert "parts" not in desc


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


async def test_query_without_fields_says_only_defaults_came_back(mcp, mp_api):
    out = text(await call(mcp, "query", {"path": "/materials/summary/", "limit": 1}))
    assert "_fields" not in mp_api["params"] and "_all_fields" not in mp_api["params"]
    assert re.fullmatch(r"300 matches; 1 returned\. Returned rows: \d+ bytes written to \S+\.json\. Load it with "
                        r"json\.load\. Only MP's default fields came back\. Pass fields to choose "
                        r"others \(describe_endpoint lists them\)\.\n\[\{\"material_id\": \"mp-0\"\}\]", out), out
    for given in ({"fields": ["material_id"]}, {"params": {"_all_fields": True}}, {"params": {"_fields": "band_gap"}},
                  {"params": {"_skip": 300}}):
        assert "default fields" not in text(await call(mcp, "query", {"path": "/materials/summary/", **given}))
    for path in ("/materials/synthesis/", "/materials/core/find_structure/", "/doi/"):  # no _fields, or the defaults are every field
        assert "default fields" not in text(await call(mcp, "query", {"path": path}))
    async with Client(mcp) as c:
        tool = next(t for t in await c.list_tools() if t.name == "query")
    assert tool.input_schema["properties"]["fields"]["description"].endswith(
        "On most endpoints a dotted name such as symmetry.symbol returns one part of a field. "
        "Left empty, most endpoints return only a few default fields.")


async def test_query_caps_rows_and_characters(mcp, mp_api, monkeypatch):
    out = await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "limit": 10_000})
    assert mp_api["params"]["_limit"] == "500"
    assert "_skip" not in text(out)  # all 300 matches came back
    out = text(await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "limit": 20}))
    assert "Below" not in out and "mp-19" in out  # all 20 rows fit in MAX_CHARS, so all of them show
    out = text(await call(mcp, "query", {"path": "/materials/summary/", "limit": 300}))
    assert out.startswith("300 matches; 300 returned.") and "Below, the first 58." in out  # only MAX_CHARS of them
    assert "Only MP's default fields came back." in out and len(out) < 2_000
    path = re.search(r"bytes written to (\S+)\. Load", out).group(1)
    assert loadfn(path) == [{"material_id": f"mp-{i}"} for i in range(300)]  # every row, not only those shown
    monkeypatch.setattr(objects, "MAX_OBJECT_BYTES", 100)
    with pytest.raises(ToolError, match=r"^[\d,]+ bytes of JSON\. This server returns at most 100\. Ask for fewer fields or rows\.$"):
        await call(mcp, "query", {"path": "/materials/summary/", "limit": 100})


async def test_hosted_server_never_uses_its_own_key(monkeypatch, mp_api):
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


async def test_get_object_summary_and_json_file(mcp, monkeypatch, tmp_path):
    from pymatgen.core import Lattice, Structure

    si = Structure(Lattice.cubic(5.47), ["Si"] * 8, [[0, 0, 0], [0.25, 0.25, 0.25], [0, 0.5, 0.5], [0.25, 0.75, 0.75],
                                                    [0.5, 0, 0.5], [0.75, 0.25, 0.75], [0.5, 0.5, 0], [0.75, 0.75, 0.25]])
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}}))
    assert "Si, Fd-3m, 8 sites" in out
    monkeypatch.setenv("MP_MCP_OUTPUT_DIR", str(tmp_path))
    out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {}, "format": "json"}))
    m = re.fullmatch(r"[\d,]+ bytes written to (.+)\. Load it with monty\.serialization\.loadfn\.", out)
    assert m, out
    path = m.group(1)
    assert path.endswith(".json") and loadfn(path) == si
    out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json", "output_file": "si.json"}))
    assert f"written to {(tmp_path / 'si.json').resolve()}." in out and loadfn(tmp_path / "si.json") == si
    with pytest.raises(ToolError, match="output_file needs format json, cif, or poscar"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "output_file": "si2.json"})
    with pytest.raises(ToolError):
        await call(mcp, "get_object", {"method": "not_a_method"})


async def test_query_omits_fields_and_sort_safely(mcp, mp_api):
    out = await call(mcp, "query", {"path": "/materials/synthesis/", "params": {"target_formula": "LiFePO4", "skip_me": None}})
    assert "_fields" not in mp_api["params"] and "skip_me" not in mp_api["params"]
    assert "returned" in text(out)
    with pytest.raises(ToolError, match="does not support sorting"):
        await call(mcp, "query", {"path": "/materials/elasticity/", "fields": ["k_vrh"], "sort": "-k_vrh"})
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/synthesis/"}))
    assert "not described in MP's spec" in desc and "limit=1, then pass only the top-level keys" in desc
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "gap"}))
    assert "Sorting: pass sort" in desc


async def test_query_keeps_asked_keys_where_mp_takes_no_fields(mcp, mp_api, monkeypatch):
    for path in ("/materials/synthesis/", "/materials/tasks/entries/"):
        out = await call(mcp, "query", {"path": path, "fields": ["band_gap"], "limit": 2})
        assert "_fields" not in mp_api["params"] and payload(out) == [{"band_gap": 2.0}, {"band_gap": 2.01}]
        assert text(out).startswith("300 matches; 2 returned. Returned rows: ")
        other = await call(mcp, "query", {"path": path, "fields": ["material_id"], "limit": 2})
        assert re.search(r"written to (\S+)\.", text(other)).group(1) != re.search(r"written to (\S+)\.", text(out)).group(1)
    out = await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"], "limit": 1})
    assert payload(out) == [{"material_id": "mp-0", "band_gap": 2.0}]  # MP picks the fields here, so query keeps the row
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "fields": ["doi"], "params": {"_skip": 300}}))
    assert out == "300 matches; 0 returned.\n[]"
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "params": {"_skip": 300}, "output_file": "none.json"}))
    assert out.startswith("300 matches; 0 returned. Returned rows: 2 bytes written to ") and loadfn(re.search(r"written to (\S+)\.", out)[1]) == []
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "fields": ["doi", "material_id.x"], "limit": 1}))
    assert "No row has doi. The rows have band_gap, material_id." in out and '[{"material_id": "mp-0"}]' in out
    monkeypatch.setattr(srv, "MAX_ROWS", 50)
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "params": {"_skip": "10"}, "limit": 80}))
    assert out.startswith("300 matches; 50 returned.") and " At most 50 rows per call. The next page starts at _skip=60." in out
    out = text(await call(mcp, "query", {"path": "/materials/tasks/entries/", "limit": 80}))
    assert "next page starts at _skip=50." in out
    out = text(await call(mcp, "query", {"path": "/materials/tasks/entries/", "params": {"_page": 2}, "limit": 80}))
    assert "_skip" not in out
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "params": {"_page": 2}, "limit": 80}))
    assert "next page starts at _skip=50." in out  # synthesis takes no _page
    out = text(await call(mcp, "query", {"path": "/materials/similarity/match/", "limit": 80}))
    assert "_skip" not in out
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "limit": 50}))
    assert "_skip" not in out  # the limit, not the server, set the row count


async def test_query_survives_bad_upstream_payloads(mcp, monkeypatch):
    answers = iter([httpx.Response(200, text="<html>down</html>"), httpx.Response(200, json=[{"x": 1}]),
                    httpx.Response(200, json={"data": [{"blob": "x" * 60_000}], "meta": {"total_doc": 1}}),
                    httpx.Response(200, json=[{"x": 1, "y": 2}, "s"])])
    real = httpx.AsyncClient
    monkeypatch.setattr(srv.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda req: next(answers)), **kw))
    with pytest.raises(ToolError, match="not JSON"):
        await call(mcp, "query", {"path": "/materials/summary/", "fields": ["material_id"]})
    assert payload(await call(mcp, "query", {"path": "/materials/summary/", "fields": ["x"]})) == [{"x": 1}]
    out = text(await call(mcp, "query", {"path": "/materials/summary/", "fields": ["blob"]}))
    assert " Below, the first row, truncated.\n" in out and len(out) < srv.MAX_CHARS + 500
    out = text(await call(mcp, "query", {"path": "/materials/synthesis/", "fields": ["x", "z"]}))
    assert out.endswith('No row has z. The rows have x, y.\n[{"x": 1}, "s"]')


async def test_get_object_cif_and_size_guards(mcp, monkeypatch, tmp_path):
    from pymatgen.core import Lattice, Structure

    si = Structure(Lattice.cubic(5.47), ["Si"] * 2, [[0, 0, 0], [0.25, 0.25, 0.25]])
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    monkeypatch.setenv("MP_MCP_OUTPUT_DIR", str(tmp_path))
    for fmt, ext in (("cif", ".cif"), ("poscar", ".vasp")):
        out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}, "format": fmt}))
        m = re.fullmatch(r"[\d,]+ bytes written to (.+)\. Load it with pymatgen\.core\.Structure\.from_file\.", out)
        assert m, out
        path = m.group(1)
        assert path.endswith(ext) and Structure.from_file(path).matches(si)
        other = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-2741"}, "format": fmt}))
        assert path not in other  # another material gets another file
    monkeypatch.setattr(objects, "call", lambda key, method, args: {"not": "a structure"})
    with pytest.raises(ToolError, match="only for structures"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "cif"})
    monkeypatch.setattr(objects, "call", lambda key, method, args: si)
    monkeypatch.setattr(objects, "MAX_OBJECT_BYTES", 100)
    with pytest.raises(ToolError, match=r"at most 100\. Fetch this object with mp-api directly, or ask for the summary\.$"):
        await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"})


async def test_get_object_times_out(mcp, monkeypatch):
    import time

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

    entries = [ComputedEntry("Fe", -8.0, entry_id=EntryID.model_validate("mp-13-r2SCAN"))]
    monkeypatch.setattr(srv, "ID_FORMAT", "")
    monkeypatch.setattr(objects, "call", lambda key, method, args: entries)
    assert "mp-aaaaaaan, r2SCAN" in text(await call(mcp, "get_object", {"method": "get_entries_in_chemsys"}))
    monkeypatch.setattr(srv, "ID_FORMAT", "legacy")
    assert "mp-13, r2SCAN" in text(await call(mcp, "get_object", {"method": "get_entries_in_chemsys"}))


def test_landing_page_tells_a_person_how_to_connect(mcp):
    with TestClient(mcp.http_app()) as c:
        r = c.get("/")
    assert r.status_code == 200 and "/plugin install" in r.text and "#readme" in r.text and "/mcp" in r.text and "X-API-KEY" in r.text


async def test_every_tool_asks_to_load_upfront(mcp):
    async with Client(mcp) as c:
        tools = await c.list_tools()
    assert tools and all((t.meta or {}).get("anthropic/alwaysLoad") is True for t in tools)


def test_version_returns_unknown_for_missing_package():
    from mp_mcp import keys

    try:
        assert keys._version("mp-mcp-nonexistent-package-test") == "unknown"
    finally:
        keys._version.cache_clear()


async def test_describe_endpoint_lists_post_request_body_and_zero_match_search(mcp):
    desc = text(await call(mcp, "describe_endpoint", {"path": "/materials/core/find_structure/"}))
    assert "POST /materials/core/find_structure/" in desc
    assert "Request body:" in desc
    brief = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/"}))
    full = text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "band_gap"}))
    assert "Short descriptions." in brief and "Short descriptions." not in full and len(brief) < 10_100
    assert "\n  energy_above_hull (number): The energy above the hull in eV/Atom.\n" in brief  # units stay
    assert "\n  chemsys (string): A comma delimited string list of chemical systems.\n" in brief  # formats stay
    assert "\n  band_gap_min (number)\n" in brief  # MP's generic "Query for ..." text goes
    assert "\n  k_vrh_max (number)\n" in brief  # a range filter's unit is on its field
    assert "\n  band_gap_min (number): Query for minimum value of band_gap\n" in full
    assert "\n  symmetry (SymmetryData) (parts: crystal_system, symbol," in brief and "Sorting: pass sort='-field'" in brief
    assert text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": " _ "})) == brief
    bonds = text(await call(mcp, "describe_endpoint", {"path": "/materials/bonds/"}))
    assert "e.g. a Fe-O to a list of the lengths of Fe-O bonds in Angstrom.\n" in bonds  # "e.g." ends no sentence
    assert "\n  coordination_envs (string): Query by coordination environments" in bonds  # only "Query for" goes
    assert "\n  id_format (string): If set to 'legacy', MP identifier fields in the response are returned in the form " \
        "'mp-149'.\n" in bonds  # "Optional." is not the sentence kept
    assert "\n  equilibrium_reaction_energy_per_atom (number): The reaction energy of a stable entry from the neighboring " \
        "equilibrium stable materials in eV.\n" in brief  # a field keeps its first sentence only
    assert "Short descriptions." not in text(await call(mcp, "describe_endpoint", {"path": "/materials/summary/", "search": "material"}))
    for path, short in (("/materials/robocrys/", False), ("/materials/piezoelectric/", True), ("/materials/grain_boundaries/", True)):
        assert ("Short descriptions." in text(await call(mcp, "describe_endpoint", {"path": path}))) is short  # 1,416, 1,618, 1,621
    small = text(await call(mcp, "describe_endpoint", {"path": "/materials/robocrys/text_search/"}))
    assert "Short descriptions." not in small and "keywords (string): Comma delimited string keywords" in small  # kept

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


def test_health_route(mcp):
    with TestClient(mcp.http_app()) as c:
        r = c.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["spec"] == "bundled snapshot"
    assert body["endpoints"] > 0 and body["object_methods"] > 0


async def test_hosted_download_link_and_object_route(mcp, monkeypatch):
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
        assert re.search(r'filename="get_structure_by_material_id_[0-9a-f]{10}\.json"', r.headers["content-disposition"])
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

    from pymatgen.core import Lattice, Structure

    si1 = Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])
    monkeypatch.setattr(objects, "call", lambda key, method, args: si1)
    for fmt, ext in (("cif", "cif"), ("poscar", "vasp")):
        out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-149"}, "format": fmt}))
        name = re.search(r"\(save as (\S+), then pymatgen\.core\.Structure\.from_file\)\.$", out).group(1)
        with TestClient(mcp.http_app()) as c:
            r = c.get(re.search(r"/objects/\S+", out).group(0))
        assert r.headers["content-type"].startswith("text/plain") and Structure.from_str(r.text, fmt=fmt).matches(si1)
        assert re.fullmatch(rf"get_structure_by_material_id_[0-9a-f]{{10}}\.{ext}", name)
        assert f'filename="{name}"' in r.headers["content-disposition"]
        other = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "args": {"material_id": "mp-2741"}, "format": fmt}))
        assert name not in other  # another material gets another name

    monkeypatch.setenv("MP_MCP_PUBLIC_URL", "https://mp.example.org/")
    public_out = text(await call(mcp, "get_object", {"method": "get_structure_by_material_id", "format": "json"}))
    assert "https://mp.example.org/objects/" in public_out


async def test_query_rows_and_output_file(mcp, mp_api, monkeypatch, tmp_path):
    args = {"path": "/materials/summary/", "fields": ["material_id", "band_gap"], "limit": 200}
    monkeypatch.delenv("MP_MCP_OUTPUT_DIR")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))  # no output_file and no folder set: the cache folder
    out = text(await call(mcp, "query", args))
    assert f"written to {(tmp_path / 'cache/mp-mcp/objects').resolve()}/query_materials_summary_" in out
    out = text(await call(mcp, "query", {**args, "output_file": "data/gaps.json"}))
    assert f"written to {tmp_path.resolve() / 'data/gaps.json'}." in out and len(out) < srv.MAX_CHARS + 1_000
    assert len(loadfn(tmp_path / "data/gaps.json")) == 200
    with pytest.raises(ToolError, match="already exists"):
        await call(mcp, "query", {**args, "output_file": "data/gaps.json"})
    for outside in ("../gaps.json", "/tmp/gaps.json", "~/gaps.json"):
        with pytest.raises(ToolError, match="relative path with no ~, :, hidden"):
            await call(mcp, "query", {**args, "output_file": outside})
    for hidden in (".git/config", "data/.env"):
        with pytest.raises(ToolError, match="hidden"):
            await call(mcp, "query", {**args, "output_file": hidden})
    (tmp_path / ".git").mkdir()
    (tmp_path / "g").symlink_to(tmp_path / ".git")  # a link into a hidden folder is refused after resolving it
    with pytest.raises(ToolError, match="must not be or sit in a hidden file or folder"):
        await call(mcp, "query", {**args, "output_file": "g/config"})
    (tmp_path / "up").symlink_to(tmp_path.parent)  # a link out of the folder is refused after resolving it
    with pytest.raises(ToolError, match="must be inside"):
        await call(mcp, "query", {**args, "output_file": "up/gaps.json"})
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for folder in (tmp_path / "home", tmp_path, "/"):  # home, a folder above it, and root
        monkeypatch.chdir(folder)
        with pytest.raises(ToolError, match="must not be the root folder, the home folder or one above it"):
            await call(mcp, "query", {**args, "output_file": "new.json"})
    monkeypatch.setenv("MP_MCP_OUTPUT_DIR", str(tmp_path / "set"))  # the user's folder wins, under the agent's name
    out = text(await call(mcp, "query", {**args, "output_file": "elsewhere/gaps.json"}))
    assert f"written to {(tmp_path / 'set/gaps.json').resolve()}." in out
    with pytest.raises(ToolError, match="relative path with no ~, :, hidden"):  # the kept name is never hidden
        await call(mcp, "query", {**args, "output_file": "data/.env"})
    out = text(await call(mcp, "query", {**args, "output_file": "data/"}))  # a folder keeps the default name
    assert re.search(r"written to \S+/set/query_materials_summary_[0-9a-f]{10}\.json\.", out), out
    made = Path(re.search(r"written to (\S+\.json)\.", out)[1])
    (tmp_path / "victim.txt").write_text("keep")
    made.unlink()
    made.symlink_to(tmp_path / "victim.txt")  # a link left under the generated name is replaced, not written through
    await call(mcp, "query", args)  # same generated name, no output_file
    assert (tmp_path / "victim.txt").read_text() == "keep" and not made.is_symlink()

    monkeypatch.setattr(srv, "get_http_request", lambda: SimpleNamespace(base_url="http://testserver/"))
    out = text(await call(mcp, "query", {**args, "output_file": "data/gaps.json"}))
    assert "(save as data/gaps.json, then json.load)." in out and "Download soon (links last up to 60 minutes)" in out
    for unsafe in ("~/.ssh/authorized_keys", ".ssh/authorized_keys", "C:\\Users\\me\\x.json", "data\\.git\\hooks\\x",
                   "\\\\host\\share\\x.json", "notes.txt:x.json", "\u200c.git/x.json",
                   "\uff0e\uff0e/x.json", "data/\uff0eenv", "x\u2028y.json", "a\u00a0b/x.json",
                   "\uff5e/x.json", "data\uff1ax.json"):
        with pytest.raises(ToolError, match="relative path with no ~, :, hidden"):
            await call(mcp, "query", {**args, "output_file": unsafe})
    with TestClient(mcp.http_app()) as c:
        r = c.get(re.search(r"/objects/\S+", out).group(0))
        assert len(r.json()) == 200  # stored under the server's own name, not the agent's
        assert re.search(r'filename="query_materials_summary_[0-9a-f]{10}\.json"', r.headers["content-disposition"])


async def test_only_a_local_server_marks_query_and_get_object_as_writing():
    for writes_files, read_only in ((True, False), (False, True)):
        async with Client(srv.build_server(spec_url="bundled", mount_docs=False, writes_files=writes_files)) as c:
            tools = {t.name: t for t in await c.list_tools()}
        assert {n: t.annotations.readOnlyHint for n, t in tools.items() if n in ("query", "get_object")} == {
            "query": read_only, "get_object": read_only}
        assert tools["describe_endpoint"].annotations.readOnlyHint is True
        assert all(t.annotations.openWorldHint is True for t in tools.values())
        assert tools["query"].annotations.destructiveHint is False  # a file the user named is never replaced


async def test_docs_tools_forward_calls_and_report_unavailable(monkeypatch):
    fake_docs = FastMCP("fake-docs")

    @fake_docs.tool
    def searchDocumentation(query: str) -> str:
        return (f"Title: Energy\nLink: https://docs.materialsproject.org/methodology/energy\nContent: match for {query}. "
                + "x" * 700 + "\nLink: https://docs.materialsproject.org/methodology/energy#a\n" + "y" * 2_000 + "\nTitle: Hull\nSection: Stability\nLink: https://docs.materialsproject.org/hull\nContent: short")

    @fake_docs.tool
    def getPage(url: str) -> str:
        return f"# Page\ncontent for {url}"

    monkeypatch.setattr(srv, "DOCS_MCP", fake_docs)
    server = srv.build_server(spec_url="bundled", mount_docs=True)

    found = text(await call(server, "docs_search", {"query": "energy above hull"}))
    assert "match for energy above hull" in found and "yyy" not in found and "energy#" not in found  # no half link
    assert "x" * 700 + " [cut, docs_page has the rest]" in found
    assert "[cut, docs_page has the rest]\nTitle: Hull\nSection: Stability" in found and found.endswith("Content: short")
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

    built = []
    monkeypatch.setattr(srv, "build_server", lambda **kw: built.append(kw) or DummyServer())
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
    assert built == [{"writes_files": True}] + [{"writes_files": False}] * 4  # only stdio writes files


def test_cut_passages_cuts_each_content_to_750_characters():
    head = "Title: A\nSection: S\nLink: https://docs.materialsproject.org/a\nContent: "
    short = "Title: B\nLink: https://docs.materialsproject.org/b\nContent: short\n"
    long = "y" * 400 + " Title: not a result " + "y" * 600
    assert srv._cut_passages(head + long + "\n" + short) == head + long[:750] + " [cut, docs_page has the rest]\n" + short
    assert srv._cut_passages(head + "y" * 750) == head + "y" * 750  # exactly 750 is kept whole
    split = "y" * 740 + "\nLink: https://docs.materialsproject.org/a#b\n" + "z" * 100
    assert srv._cut_passages(head + split) == head + "y" * 740 + " [cut, docs_page has the rest]\n"  # no half link
    stub = "y" * 745 + "\nLink: https://docs.materialsproject.org/a#b"
    assert srv._cut_passages(head + stub) == head + "y" * 745 + " [cut, docs_page has the rest]\n"  # no label stub
    for stub in ("y" * 742 + "\nSection: Stability", "y" * 740 + "\nContent: more"):
        assert srv._cut_passages(head + stub + "z" * 100) == head + stub[:stub.index("\n")] + " [cut, docs_page has the rest]\n"
    assert srv._cut_passages("No results") == "No results"
    assert srv._cut_passages("Title: C\nLink: x\n" + "z" * 1_000) == "Title: C\nLink: x\n" + "z" * 1_000  # no Content line
