"""The Materials Project MCP server.

Five tools reach all of the MP API, and MP's own docs server is mounted beside them:

  list_endpoints     every REST endpoint, from the live OpenAPI spec
  describe_endpoint  one endpoint's parameters and returned fields, with descriptions, short for a long list unless search narrows it
  query              run one endpoint with filters, chosen fields and a row limit
  list_objects       the mp-api get_* methods for band structures, DOS, phonons, phase diagrams...
  get_object         call one, as a readable summary with a plot, as full pymatgen JSON, or as cif/poscar
  docs_search        search MP's documentation, through the docs site's own MCP server
  docs_page          read one documentation page
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import unicodedata
from pathlib import PureWindowsPath
from typing import Annotated, Any, Literal

import anyio
import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request
from fastmcp.utilities.types import Image
from mcp.types import TextContent, ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from mp_mcp import objects, spec
from mp_mcp.keys import MissingKey, api_key, hosted, user_agent

log = logging.getLogger("mp_mcp")

MAX_ROWS = int(os.environ.get("MP_MCP_MAX_ROWS", "500"))
MAX_CHARS = int(os.environ.get("MP_MCP_MAX_CHARS", "1_500"))  # characters of rows shown in a query reply. Every returned row goes to the file.
PASSAGE_CHARS = 750  # text kept of each docs_search result (one page), so ten results stay under 10,000 characters
TIMEOUT = float(os.environ.get("MP_MCP_TIMEOUT", "55"))  # under the 60 s most clients wait, so our message arrives first
ID_FORMAT = os.environ.get("MP_MCP_ID_FORMAT", "")  # empty: ids as MP stores them (AlphaIDs); "legacy" asks for mp-149 form on queries and get_object summaries
DOCS_MCP = os.environ.get("MP_MCP_DOCS_URL", "https://docs.materialsproject.org/~gitbook/mcp")
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
# Every tool asks Claude Code to load it up front rather than behind its tool-search step:
# with the definitions deferred, a model that also has a shell tends to write an mp-api
# script instead of searching for the tool. Seven small tools cost little.
TOOL = {"annotations": READ_ONLY, "meta": {"anthropic/alwaysLoad": True}}
OutputFile = Annotated[str, Field(description="Optional file for the result, e.g. 'data/gan.json'. A local server writes it there, inside the folder it runs in. A hosted server gives a download link to save under this name. A name ending in / is a folder. An existing file is not replaced. Empty: a generated name, in a cache folder on a local server. A folder the user set for output wins over both.")]

# The query tool's own arguments, and the query-string names an endpoint may declare for them.
# An argument is sent only under a name the endpoint's spec lists; the first match wins.
CONTROL = {"fields": ("_fields",), "limit": ("_limit", "limit"), "sort": ("_sort_fields",), "id_format": ("id_format",)}


def _t(text: str) -> TextContent:
    return TextContent(type="text", text=text)

INSTRUCTIONS = """\
Live access to the Materials Project (MP): computed structures and properties of inorganic \
materials and molecules. Use these tools for any question about a material's stability, band \
gap, band structure, elastic, dielectric, magnetic, phonon, electrode or surface properties, \
synthesis or similar materials, and use them instead of writing mp-api or REST code: what \
would be a script with an environment, a key file and an install step is one query call here. \
Work in this order: list_endpoints (search finds which endpoints have a field), describe_endpoint with \
search for the one you need, then query. Query each filter once with every field you will need, always \
including formula_pretty beside material_id so results carry a readable name. Several formulas or \
material_ids go in one call, comma-separated. /materials/summary/ holds \
most properties of a material in one document (energy_above_hull, band_gap, is_stable, bulk_modulus, \
ordering, ...); /materials/thermo/ returns one document per functional (thermo_types). The \
first line of a query reply is the total count. query puts the rows it returns in a JSON file (or a download \
link) and shows the first few: to count, sort, or filter rows you already have, load the file in code \
instead of querying again. Use _skip to page past the per-call row cap, or to see more rows when you cannot open the file or link. \
For band structures, densities of states, phonons, phase diagrams and other objects, use \
list_objects and get_object. get_object gives json, and a structure with format='cif' or 'poscar', \
as a file or a download link. For how MP \
computes a value, answer from docs_search passages, and open docs_page only where a passage you need is \
cut. Do not repeat a search in other words. Values for a named material come from query or get_object. \
Cite material_ids. MP's identifiers are AlphaIDs \
(mp-aaaaaebl); queries accept the older mp-2741 form too, and when the user gave an id in that \
form or is matching a paper, pass id_format='legacy' in params to get results in it."""


LANDING = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Materials Project MCP server</title>
<style>body{{font-family:system-ui,sans-serif;max-width:44em;margin:3em auto;padding:0 1em;line-height:1.5}}code,pre{{background:#f3f3f3;padding:.1em .3em}}pre{{padding:.6em;overflow-x:auto}}h2{{margin-top:1.6em}}</style></head>
<body><h1>Materials Project MCP server</h1>
<p>Live <a href="https://materialsproject.org">Materials Project</a> data for AI assistants: {n} REST endpoints with every filter, {m} object methods (band structures, densities of states, phonons, phase diagrams, structures as CIF), and MP's documentation. Built by FORUM-AI. You need a <a href="https://next-gen.materialsproject.org/api">Materials Project API key</a>; every request runs under your own key and the server keeps none.</p>
<h2>Connect it</h2>
<p>In Claude Code, type <code>/plugin marketplace add forum-ai/mp-mcp</code>, then <code>/plugin install mp-mcp@forum-ai-mp-mcp</code>, and paste your key when asked. Steps for Codex, Gemini CLI, Antigravity, VS Code and Cursor, and how to remove it again, are in the <a href="https://github.com/forum-ai/mp-mcp#readme">README</a>.</p>
<p>Any other MCP client: connect to <code>{base}/mcp</code> (Streamable HTTP) with your key in an <code>X-API-KEY</code> header, or as <code>Authorization: Bearer</code>.</p>
<p><a href="{base}/health">health</a> · <a href="https://github.com/forum-ai/mp-mcp">source and full instructions</a></p></body></html>"""


def _coerce(v: Any) -> Any:
    """A filter value as the MP API wants it on the query string."""
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (list, tuple)):
        return ",".join(str(_coerce(x)) for x in v)
    return v


def _rows(payload: Any) -> tuple[list, Any]:
    """The documents and the total count from whatever JSON the API returned: normally
    {"data": [...], "meta": {"total_doc": n}}, but a bare list or a single document also work."""
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    rows = data if isinstance(data, list) else [data] if data else []
    total = (payload.get("meta") or {}).get("total_doc") if isinstance(payload, dict) else None
    return rows, total


def _fit(rows: list, budget: int) -> tuple[str, str]:
    """As many leading rows as fit in budget characters, as a JSON list, with a note when
    some were left out; a first row that alone exceeds the budget is cut."""
    parts = [json.dumps(r, default=str) for r in rows]
    shown, used = 0, 2
    while shown < len(parts) and used + len(parts[shown]) + (2 if shown else 0) <= budget:
        used += len(parts[shown]) + (2 if shown else 0)
        shown += 1
    if parts and shown == 0:
        return f"[{parts[0][:budget]}... [{len(parts[0]):,} characters]]", " Below, the first row, truncated."
    note = "" if shown == len(parts) else f" Below, the first {shown}."
    return "[" + ", ".join(parts[:shown]) + "]", note


def _say(description: str, brief: bool, range_filter: bool = False) -> str:
    """A description for describe_endpoint. The short form keeps the first sentence, which usually holds the
    unit or format. It drops MP's generic "Query for ..." text, which the filter's name already says, and the text of
    _min and _max filters, whose field has the unit."""
    if brief:
        first = re.split(r"(?<!e\.g\.)(?<=\.)\s", description.removeprefix("Optional. "), maxsplit=1)[0]
        description = "" if range_filter or description.startswith("Query for") else first
    return f": {description}" if description else ""


def _cut_passages(text: str) -> str:
    """Each search result's text cut to PASSAGE_CHARS characters, so ten results stay short. A result is one
    page, and its later sections go with the cut. Its first link is kept."""
    out = []
    for result in re.split(r"(?m)^(?=Title: )", text):
        head, sep, content = result.partition("\nContent: ")
        if sep and len(content) > PASSAGE_CHARS:
            content = content[:PASSAGE_CHARS].rstrip()
            if any(label.startswith(content.rpartition("\n")[2]) for label in ("Section:", "Link:", "Content:")):
                content = content.rpartition("\n")[0]  # the cut fell inside a label
            content = re.sub(r"(?:\n(?:Section|Link): [^\n]*)+\Z", "", content)  # never leave half a link
            content = content.rstrip() + " [cut, docs_page has the rest]\n"
        out.append(head + sep + content)
    return "".join(out)


def build_server(spec_url: str | None = None, mount_docs: bool = True, writes_files: bool = True) -> FastMCP:
    """writes_files: query and get_object write files (a stdio server), so they are not marked read-only."""
    api_spec, source = spec.load_spec(spec_url)
    eps = spec.endpoints(api_spec)
    methods = objects.discover()
    store = objects.Store()
    log.info("Loaded %d endpoints from %s and %d object methods from mp-api", len(eps), source, len(methods))

    mcp = FastMCP("materials-project", instructions=INSTRUCTIONS)
    files_tool = {**TOOL, "annotations": ToolAnnotations(readOnlyHint=not writes_files, destructiveHint=False,
                                                         openWorldHint=True)}

    def deliver(data: bytes, name: str, load: str, output_file: str) -> str:
        """Write data to a file (stdio: the user's own machine) or hand out a download link (http)."""
        if output_file.endswith("/"):  # a folder: keep the default name inside it
            output_file += name
        plain = unicodedata.normalize("NFKC", output_file)  # fullwidth dots and slashes become . and /
        given = PureWindowsPath(plain)  # splits on / and \, and sees C: and \\host, on any server
        if given.anchor or plain.startswith("~") or ":" in plain or not output_file.isprintable() or any(
                p.startswith(".") for p in given.parts):  # also what a hosted reply says to save as
            raise ToolError("output_file must be a relative path with no ~, :, hidden, or .. parts, e.g. 'data/gan.json'.")
        try:
            request = get_http_request()
        except RuntimeError:
            request = None
        if request is None:
            try:
                path = objects.local_file(data, name, output_file)
            except (ValueError, OSError) as exc:
                raise ToolError(str(exc)) from None
            return f"{len(data):,} bytes written to {path}. Load it with {load}."
        base = os.environ.get("MP_MCP_PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
        token = store.put(data, name)
        return (f"{len(data):,} bytes. Download soon (links last up to {objects.LINK_TTL // 60} minutes): {base}/objects/{token} "
                f"(save as {output_file or name}, then {load}).")

    def endpoint(path: str) -> spec.Endpoint:
        ep = eps.get(spec.normalize(path))
        if ep is None:
            raise ToolError(f"No endpoint {path!r}. Use a path from list_endpoints, e.g. /materials/summary/.")
        return ep

    def key() -> str:
        try:
            return api_key()
        except MissingKey as exc:
            raise ToolError(str(exc)) from None

    def control(ep: spec.Endpoint, arg: str) -> str | None:
        """The query-string name this endpoint declares for one of query's arguments, or None."""
        return next((n for n in CONTROL[arg] if ep.has_param(n)), None)

    def _norm(text: str) -> str:
        return text.replace("_", " ").strip().lower()

    def matching(ep: spec.Endpoint, search: str) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        """The filters and returned fields of ep whose name or description contains search
        (case-insensitive, treating underscores and spaces alike). All of them when search is empty."""
        s = _norm(search)

        def keep(name: str, info: dict[str, Any]) -> bool:
            return not s or s in _norm(name) or s in _norm(info.get("description", ""))

        params = [p for p in ep.params if not p["name"].startswith("_") and keep(p["name"], p)]
        return params, {n: f for n, f in ep.fields.items() if keep(n, f)}

    @mcp.tool(**TOOL)
    def list_endpoints(
        search: Annotated[str, Field(description="Optional text to keep only endpoints with a matching filter or returned field, e.g. 'alloy_pair'")] = "",
    ):
        """List every Materials Project REST endpoint with a one-line summary.
        With search, list only the endpoints that have a filter or returned field whose name or
        description contains it, and name those matches. Each path can be passed to describe_endpoint and query."""
        if not _norm(search):
            lines = [f"{ep.method} {ep.path}  {ep.summary}" for ep in eps.values()]
            return f"{len(lines)} endpoints (MP API, {source}):\n" + "\n".join(lines)
        lines = []
        for ep in eps.values():
            params, fields = matching(ep, search)
            if names := sorted({p["name"] for p in params} | set(fields)):
                lines.append(f"{ep.method} {ep.path}  {ep.summary}\n  matches: {', '.join(names)}")
        if not lines:
            return f"No endpoint has a filter or returned field matching {search!r}. Try a shorter word."
        return f"Endpoints with a filter or returned field matching {search!r} ({len(lines)}, MP API, {source}):\n" + "\n".join(lines)

    @mcp.tool(**TOOL)
    def describe_endpoint(
        path: Annotated[str, Field(description="Endpoint path from list_endpoints, e.g. /materials/summary/")],
        search: Annotated[str, Field(description="One word to keep only matching parameters and fields, with their descriptions, e.g. 'gap'. Without it every filter and field is listed, a long list with short descriptions.")] = "",
    ):
        """Describe one endpoint: its query parameters (filters) and the fields its documents
        return, each with type and description, all read from the MP API's own spec. Parameters
        starting with _ control paging and projection; query sets _fields and _limit for you."""
        ep = endpoint(path)
        params, fields = matching(ep, search)
        # short form for long lists only, so a small endpoint keeps every usage hint
        brief = not _norm(search) and sum(len(x["description"]) for x in [*params, *fields.values()]) > 1_500
        out = [f"{ep.method} {ep.path}  {ep.summary}"]
        if brief:
            out += ["Short descriptions. Pass search (e.g. 'gap') for the full descriptions of matching names."]
        out += ["", f"Filters ({len(params)}):"]
        out += [f"  {p['name']} ({p['type']})" + _say(p["description"], brief, p["name"].endswith(("_min", "_max")))
                for p in params]
        if ep.body:
            out += ["", f"Request body: {ep.body.get('description') or ep.body.get('title') or 'JSON object'}"]
        out += ["", "Sorting: " + ("pass sort='-field' to query, or sort='field' for ascending order. An ascending sort "
                                   "lists documents without the field first." if control(ep, "sort")
                                   else "not supported by this endpoint; sort the rows yourself.")]
        if not ep.fields:
            out += ["", "Returned fields: not described in MP's spec. Read one row with limit=1, then pass only the top-level keys you need as fields."]
        else:
            out += ["", f"Returned fields ({len(fields)}), for the fields argument of query:"]
            out += [f"  {n} ({f['type']})" + ("" if brief and f["parts"] else _say(f["description"], brief))
                    + (f" (parts: {', '.join(f['parts'])})" if f["parts"] else "")
                    for n, f in fields.items()]
        return "\n".join(out)

    @mcp.tool(**files_tool)
    async def query(
        path: Annotated[str, Field(description="Endpoint path from list_endpoints")],
        fields: Annotated[list[str] | None, Field(description="Returned fields to include (see describe_endpoint). Ask in one call for every field you will need. On most endpoints a dotted name such as symmetry.symbol returns one part of a field. Left empty, most endpoints return only a few default fields.")] = None,
        params: Annotated[dict[str, Any] | None, Field(description="Filters from describe_endpoint, e.g. {'elements': 'Sr,S', 'nelements_max': 3, 'is_stable': True, 'band_gap_min': 1, 'band_gap_max': 2}. Lists become comma-separated. _skip=N skips the first N rows.")] = None,
        limit: Annotated[int, Field(description=f"Maximum rows to return. One call returns at most {MAX_ROWS}, and a larger limit makes the reply name the next _skip. The total count is on the first line whatever the limit.", ge=1)] = 20,
        sort: Annotated[str, Field(description="Optional single field to sort by, e.g. '-band_gap'. Prefix - for descending. Only some endpoints support it (describe_endpoint says).")] = "",
        body: Annotated[dict[str, Any] | None, Field(description="JSON body, only for POST endpoints such as /materials/core/find_structure/ (a pymatgen Structure as_dict)")] = None,
        output_file: OutputFile = "",
    ):
        """Run one Materials Project endpoint. The rows it returns, up to limit, go to a JSON file
        (or a download link). The reply gives the total number of matches and the first rows.
        Filters, fields and paths are exactly those of the MP API (describe_endpoint lists them)."""
        ep = endpoint(path)
        q: dict[str, Any] = {k: _coerce(v) for k, v in (params or {}).items() if v is not None}
        if fields and (name := control(ep, "fields")):
            q[name] = ",".join(fields)
        if name := control(ep, "limit"):
            q[name] = min(limit, MAX_ROWS)
        if sort:
            if not (name := control(ep, "sort")):
                raise ToolError(f"{ep.path} does not support sorting. Fetch the rows and sort them yourself, "
                                "or sort on /materials/summary/, which carries most properties and supports sort.")
            q[name] = sort
        if ID_FORMAT and (name := control(ep, "id_format")):
            q.setdefault(name, ID_FORMAT)
        headers = {"x-api-key": key(), "user-agent": user_agent()}
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            try:
                r = await client.request(ep.method, f"{spec.API_ROOT}{ep.path}", params=q, headers=headers,
                                         json=body if ep.method != "GET" else None)
            except httpx.TimeoutException:
                raise ToolError(f"MP took longer than {TIMEOUT:.0f} s. Add filters or lower the limit.") from None
            except httpx.HTTPError as exc:
                raise ToolError(f"Could not reach the MP API ({type(exc).__name__}: {exc}). Try again shortly.") from None
        if r.status_code >= 400:
            raise ToolError(f"MP API returned {r.status_code}: {r.text[:500]}")
        try:
            rows, total = _rows(r.json())
        except ValueError:
            raise ToolError(f"MP API returned something that is not JSON (status {r.status_code}): {r.text[:300]}") from None
        missing = ""
        if fields and not control(ep, "fields"):  # MP sends whole documents here, so keep the asked keys ourselves
            keys = {f.split(".")[0] for f in fields}
            have = {k for d in rows if isinstance(d, dict) for k in d}
            rows = [{k: v for k, v in d.items() if k in keys} if isinstance(d, dict) else d for d in rows]
            if rows and keys - have:
                missing = f" No row has {', '.join(sorted(keys - have))}. The rows have {', '.join(sorted(have))}."
        text, note = _fit(rows, MAX_CHARS)
        if rows or output_file:
            name = objects.file_name("query_" + ep.path.strip("/").replace("/", "_"), {"params": q, "fields": fields, "body": body}, "json")
            try:
                data = objects.to_json(rows)
            except objects.TooLarge as exc:
                raise ToolError(f"{exc} Ask for fewer fields or rows.") from None
            note = " Returned rows: " + deliver(data, name, "json.load", output_file) + note
        nxt = int(q.get("_skip", 0)) + len(rows)
        if (limit > MAX_ROWS and isinstance(total, int) and nxt < total and ep.has_param("_skip")
                and not ("_page" in q and ep.has_param("_page"))):  # _page overrides _skip
            note += f" At most {MAX_ROWS} rows per call. The next page starts at _skip={nxt}."
        note += missing
        if rows and control(ep, "fields") and not {"_fields", "_all_fields"} & q.keys() and len(rows[0]) < len(ep.fields):
            note += " Only MP's default fields came back. Pass fields to choose others (describe_endpoint lists them)."
        return f"{total if total is not None else '?'} matches; {len(rows)} returned.{note}\n{text}"

    @mcp.tool(**TOOL)
    def list_objects(
        search: Annotated[str, Field(description="Optional text to filter by, e.g. 'bandstructure', 'phonon', 'phase_diagram', 'pourbaix'. Without it the list is long.")] = "",
    ):
        """List the mp-api methods that return whole objects rather than query rows: band
        structures, densities of states, phonon band structures and DOS, phase diagrams,
        entries, Pourbaix entries, Wulff shapes, structures. Each line is a method name and
        its signature, for get_object."""
        return objects.describe(methods, search)

    @mcp.tool(**files_tool)
    async def get_object(
        method: Annotated[str, Field(description="Method name from list_objects, e.g. get_bandstructure_by_material_id or materials.thermo.get_phase_diagram_from_chemsys")],
        args: Annotated[dict[str, Any] | None, Field(description="Keyword arguments for the method, e.g. {'material_id': 'mp-2741'} or {'material_id': 'mp-2741', 'conventional_unit_cell': True}")] = None,
        format: Annotated[Literal["summary", "json", "cif", "poscar"], Field(description="summary: readable text plus a plot. json: the full pymatgen object (as_dict). cif or poscar: one structure in that format. json, cif, and poscar come as a file path or a download link. Only these take output_file.")] = "summary",
        output_file: OutputFile = "",
    ) -> list:
        """Call one mp-api object method and return its result: a short readable summary with
        a plot, the complete pymatgen object in JSON, or (for structures) a CIF or POSCAR."""
        if method not in methods:
            raise ToolError(f"No method {method!r}. Use a name from list_objects.")
        if format == "summary" and output_file:
            raise ToolError("output_file needs format json, cif, or poscar.")
        k = key()
        obj: Any = None
        with anyio.move_on_after(TIMEOUT) as scope:
            try:
                obj = await anyio.to_thread.run_sync(objects.call, k, method, args or {}, abandon_on_cancel=True)
            except TypeError as exc:
                raise ToolError(f"Bad arguments for {method}: {exc}") from None
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"{method} failed: {type(exc).__name__}" + (f": {exc}" if str(exc) else "")) from None
        if scope.cancelled_caught:
            raise ToolError(f"{method} took longer than {TIMEOUT:.0f} s. Narrow the request (a smaller chemical system, "
                            "one material) or fetch it with mp-api directly.")
        if format == "summary":
            text, png = await anyio.to_thread.run_sync(objects.summarize, obj, ID_FORMAT)
            return [_t(text), Image(data=png, format="png")] if png else [_t(text)]
        if format in objects.STRUCTURE_FORMATS:
            try:
                data = objects.structure_text(obj, format).encode()
            except TypeError as exc:
                raise ToolError(str(exc)) from None
            ext, load = objects.STRUCTURE_FORMATS[format], "pymatgen.core.Structure.from_file"
        else:
            try:
                data = await anyio.to_thread.run_sync(objects.to_json, obj)
            except objects.TooLarge as exc:
                raise ToolError(f"{exc} Fetch this object with mp-api directly, or ask for the summary.") from None
            except (TypeError, ValueError) as exc:
                raise ToolError(f"{method} returned something that cannot be written as JSON ({exc}). Ask for the summary.") from None
            ext, load = "json", "monty.serialization.loadfn"
        return [_t(deliver(data, objects.file_name(method, args or {}, ext), load, output_file))]

    @mcp.custom_route("/objects/{token}", methods=["GET"])
    async def download(request: Request) -> Response:
        item = store.get(request.path_params["token"])
        if item is None:
            return JSONResponse({"error": "expired or unknown link"}, status_code=404)
        data, name = item
        return Response(data, media_type="application/json" if name.endswith(".json") else "text/plain",
                        headers={"content-disposition": f'attachment; filename="{name}"'})

    @mcp.custom_route("/", methods=["GET"])
    async def home(request: Request) -> Response:
        base = os.environ.get("MP_MCP_PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
        return HTMLResponse(LANDING.format(base=base, n=len(eps), m=len(methods)))

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok", "endpoints": len(eps), "object_methods": len(methods), "spec": source})

    if mount_docs and DOCS_MCP:
        # MP's documentation site runs its own MCP server (GitBook); these two tools call it,
        # so its search and pages arrive over this one connection.
        async def docs_call(tool: str, args: dict[str, Any]) -> str:
            from fastmcp import Client

            try:
                async with Client(DOCS_MCP, timeout=TIMEOUT) as c:
                    r = await c.call_tool(tool, args)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"MP docs server unavailable ({exc}). Try https://docs.materialsproject.org/llms.txt") from None
            return "\n".join(getattr(b, "text", "") for b in r.content)

        @mcp.tool(**TOOL)
        async def docs_search(
            query: Annotated[str, Field(description="What to look up, e.g. 'charge density' or 'alloy pairs'")],
        ):
            """Search the Materials Project documentation (methodology, data definitions, API
            usage) and return matching passages with links to their pages. Long passages are cut.
            docs_page reads the whole page."""
            return _cut_passages(await docs_call("searchDocumentation", {"query": query}))

        @mcp.tool(**TOOL)
        async def docs_page(
            url: Annotated[str, Field(description="A docs.materialsproject.org page URL, e.g. one returned by docs_search")],
        ):
            """Read one Materials Project documentation page in full, as markdown."""
            return await docs_call("getPage", {"url": url})
    return mcp


def main() -> None:
    ap = argparse.ArgumentParser(description="Materials Project MCP server")
    ap.add_argument("--transport", choices=["stdio", "http"], default=os.environ.get("MP_MCP_TRANSPORT", "stdio"))
    ap.add_argument("--host", default=os.environ.get("HOST"),
                    help="HTTP listen address. Default: 0.0.0.0 when MP_MCP_HOSTED=1, else 127.0.0.1 (the server's own key must not be reachable from other machines)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    server = build_server(writes_files=a.transport == "stdio")
    if a.transport == "http":
        host = a.host or ("0.0.0.0" if hosted() else "127.0.0.1")
        if not hosted():
            log.warning("Serving over HTTP without MP_MCP_HOSTED=1: callers without a key use this server's key. "
                        "Listening on %s only.", host)
        # Outlast the AWS load balancer's 60 s idle timeout (uvicorn default: 5 s).
        server.run(transport="http", host=host, port=a.port, path="/mcp", stateless_http=True,
                   uvicorn_config={"timeout_keep_alive": 75})
    else:
        server.run()


if __name__ == "__main__":
    main()
