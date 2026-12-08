"""Whose MP API key a request runs under.

The caller sends the key as an X-API-KEY header or as "Authorization: Bearer <key>", the form
clients with a token field (Codex, the OpenAI and Claude APIs) send; X-API-KEY wins if both come.
Hosted (MP_MCP_HOSTED=1): only the caller's own header, never the server's environment, so one
user can never borrow another's key or the operator's.
Local: the caller's header if there is one, else MP_API_KEY, else pymatgen's PMG_MAPI_KEY.

Every query, spec fetch, and MPRester session call to the MP API carries user_agent(), so MP
can tell this server's traffic, hosted or local, from direct mp-api use (MPRester's cached
/heartbeat checks use bare requests.get inside mp-api).
"""
from __future__ import annotations

import os
from contextlib import suppress
from functools import cache
from importlib.metadata import PackageNotFoundError, version

from fastmcp.server.dependencies import get_http_headers


class MissingKey(Exception):
    pass


def hosted() -> bool:
    return os.environ.get("MP_MCP_HOSTED", "").lower() in ("1", "true", "yes")


@cache
def _version(package: str) -> str:
    try:
        return version(package)
    except PackageNotFoundError:
        return "unknown"


def user_agent() -> str:
    """e.g. 'mp-mcp/0.4.0 (hosted; mp-api/0.47.0)'."""
    return f"mp-mcp/{_version('mp-mcp')} ({'hosted' if hosted() else 'local'}; mp-api/{_version('mp-api')})"


def _header_key() -> str:
    headers = {k.lower(): v for k, v in get_http_headers(include={"x-api-key", "authorization"}).items()}
    if key := headers.get("x-api-key", "").strip():
        return key
    scheme, _, token = headers.get("authorization", "").strip().partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def api_key() -> str:
    if key := _header_key():
        return key
    if hosted():
        raise MissingKey(
            "This server needs your Materials Project API key, in an X-API-KEY header or as "
            "'Authorization: Bearer <key>'. Get one at https://next-gen.materialsproject.org/api "
            "and add it to your MCP client's config."
        )
    if key := os.environ.get("MP_API_KEY", "").strip():
        return key
    with suppress(Exception):
        from pymatgen.core import SETTINGS

        if key := (SETTINGS.get("PMG_MAPI_KEY") or "").strip():
            return key
    raise MissingKey(
        "No Materials Project API key found. Set MP_API_KEY, or PMG_MAPI_KEY in ~/.config/.pmgrc.yaml. "
        "Get a key at https://next-gen.materialsproject.org/api"
    )
