from mp_mcp import spec


def test_every_endpoint_comes_from_the_spec():
    api, source = spec.load_spec("bundled")
    eps = spec.endpoints(api)
    assert source == "bundled snapshot"
    assert len(eps) == sum(len(ops) for ops in api["paths"].values())
    summary = eps["/materials/summary/"]
    params = {p["name"]: p for p in summary.params}
    assert "band_gap_min" in params and params["band_gap_min"]["description"]
    assert "band_gap" in summary.fields and summary.fields["band_gap"]["description"]


def test_post_endpoint_keeps_its_body():
    eps = spec.endpoints(spec.load_spec("bundled")[0])
    assert eps["/materials/core/find_structure/"].method == "POST"
    assert eps["/materials/core/find_structure/"].body is not None


def test_normalize():
    assert spec.normalize("materials/summary") == "/materials/summary/"
    assert spec.normalize("/materials/summary/") == "/materials/summary/"


def test_load_spec_sends_user_agent(monkeypatch):
    import httpx

    seen = {}

    def fake_get(url, **kw):
        seen["headers"] = kw.get("headers", {})
        return httpx.Response(200, json={"paths": {"/materials/summary/": {}}}, request=httpx.Request("GET", url))

    monkeypatch.setattr(spec.httpx, "get", fake_get)
    data, source = spec.load_spec("https://api.materialsproject.org/openapi.json")
    assert source == "https://api.materialsproject.org/openapi.json" and "/materials/summary/" in data["paths"]
    ua = seen["headers"]["user-agent"]
    assert ua.startswith("mp-mcp/") and "mp-api/" in ua


def test_load_spec_falls_back_to_bundled_snapshot_on_error(monkeypatch):
    def boom(url, **kw):
        raise RuntimeError("offline")

    monkeypatch.setattr(spec.httpx, "get", boom)
    data, source = spec.load_spec("https://api.materialsproject.org/openapi.json")
    assert source == "bundled snapshot" and "/materials/summary/" in data["paths"]


def test_load_spec_rejects_non_openapi_json_and_endpoints_skips_non_methods(monkeypatch):
    import httpx

    def fake_get(url, **kw):
        return httpx.Response(200, json={"hello": "world"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(spec.httpx, "get", fake_get)
    data, source = spec.load_spec("https://api.materialsproject.org/openapi.json")
    assert source == "bundled snapshot" and "/materials/summary/" in data["paths"]

    raw = {
        "paths": {
            "/x/": {
                "summary": "path level metadata",
                "parameters": [{"name": "shared_q", "in": "query", "schema": {"type": "string"}}],
                "get": {"summary": "get x", "parameters": []},
            }
        }
    }
    eps = spec.endpoints(raw)
    assert list(eps) == ["/x/"]
    assert eps["/x/"].method == "GET" and eps["/x/"].has_param("shared_q")
