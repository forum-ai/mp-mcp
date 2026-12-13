"""Objects the REST endpoints do not return directly: band structures, densities of states,
phonons, phase diagrams, entries, Wulff shapes and the rest. They come from the get_*
methods of the installed mp-api client, found by introspection, so they track mp-api.

Each result goes back in one of these forms:
  summary  a few lines a person can read, plus a plot where pymatgen has one
  json     the full pymatgen object as JSON (as_dict), for agents that load it with
           monty.serialization.loadfn
  cif, poscar  a Structure as a text file format (structures only)
json, cif, and poscar go to a file (stdio server) or a download link (http server).
"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import os
import secrets
import time
import warnings
from collections.abc import Callable
from contextlib import contextmanager
from functools import cache, partial
from pathlib import Path
from typing import Any
from unittest import mock

from monty.json import MontyEncoder

LINK_TTL = int(os.environ.get("MP_MCP_LINK_TTL", "3600"))
MAX_OBJECT_BYTES = int(os.environ.get("MP_MCP_MAX_OBJECT_BYTES", "50_000_000"))
STORE_BYTES = int(os.environ.get("MP_MCP_STORE_BYTES", "256_000_000"))
SKIP = {"get_data_by_id", "get_database_version", "get_emmet_version", "get_download_info"}
STRUCTURE_FORMATS = {"cif": "cif", "poscar": "vasp"}  # format: file extension pymatgen reads
LIST_ROWS = 50  # rows shown when summarizing a list of objects


class TooLarge(Exception):
    pass


# ---------------------------------------------------------------- the client and its methods
def _client(api_key: str):
    """An MPRester. Building it and its routes calls the API's /heartbeat (cached per process)."""
    from mp_api.client import MPRester

    from mp_mcp.keys import user_agent

    # include_user_agent=False, or mp-api replaces our user-agent with its own.
    kwargs = {"include_user_agent": False, "headers": {"user-agent": user_agent()}}
    return MPRester(api_key=api_key, mute_progress_bars=True, **kwargs)


@contextmanager
def _offline():
    """Skip mp-api's /heartbeat requests (get_emmet_version and _get_heartbeat_info), so the route
    tree can be walked with no network. MPRester and the routes inherit _get_heartbeat_info from _Rester."""
    from mp_api.client import MPRester
    from mp_api.client.core.client import _Rester

    with mock.patch.object(MPRester, "get_emmet_version", staticmethod(lambda endpoint: None)), \
         mock.patch.object(_Rester, "_get_heartbeat_info", staticmethod(lambda endpoint: (None, []))):
        yield


def _getters(obj: Any, prefix: str = "") -> dict[str, Callable]:
    """The public get_* methods of one object, bound, by (prefixed) name."""
    return {f"{prefix}{n}": getattr(obj, n) for n in dir(obj) if n.startswith("get_") and n not in SKIP}


def discover() -> dict[str, Callable]:
    """Every public get_* method on MPRester and on each route under it, by dotted name.
    Needs no network: the client is built offline, only to walk its route tree."""
    with warnings.catch_warnings(), _offline():  # mp-api's own deprecation and legacy-route notices while walking
        warnings.simplefilter("ignore")
        mpr = _client("x" * 32)
        found = _getters(mpr)
        for group in ("materials", "molecules"):
            g = getattr(mpr, group, None)
            for route in dir(g) if g is not None else []:
                try:
                    r = getattr(g, route)  # routes are built lazily here, and some warn
                except Exception:  # noqa: BLE001, S112
                    continue
                if not route.startswith("_") and hasattr(r, "search"):
                    found |= _getters(r, f"{group}.{route}.")
    return found


def _first_line(fn: Callable) -> str:
    doc = inspect.getdoc(fn) or ""
    return doc.strip().split("\n\n")[0].replace("\n", " ")


def describe(found: dict[str, Callable], search: str = "") -> str:
    s = search.lower()
    lines = []
    for name, fn in sorted(found.items()):
        try:
            sig = str(inspect.signature(fn))
        except (TypeError, ValueError):
            sig = "(...)"
        line = f"{name}{sig}  {_first_line(fn)}"
        if s in line.lower():
            lines.append(line)
    return "\n".join(lines) or f"No methods match {search!r}."


def call(api_key: str, method: str, args: dict[str, Any]) -> Any:
    with _client(api_key) as mpr:
        target: Any = mpr
        for part in method.split("."):
            target = getattr(target, part)
        return unwrap(target(**args))


def unwrap(obj: Any) -> Any:
    """mp-api returns some objects as emmet-core models (PhononBS, PhononDOS) that carry the
    pymatgen object under to_pmg (a cached property, or a method). Use the pymatgen one."""
    try:
        pmg = getattr(obj, "to_pmg", None)
        return obj if pmg is None else (pmg() if callable(pmg) else pmg)
    except Exception:  # noqa: BLE001
        return obj


# ---------------------------------------------------------------- summaries
def _png(plot: Callable[[], Any]) -> bytes | None:
    """Run a pymatgen plotter and return its figure as PNG, or None if it fails. Plotters
    return either an Axes (which has .figure) or a Figure."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        drawn = plot()
        fig = getattr(drawn, "figure", drawn)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
        plt.close(fig)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def _band_structure(bs) -> str:
    gap = bs.get_band_gap()
    what = f"Band structure of {bs.structure.composition.reduced_formula}" if bs.structure is not None else "Band structure"
    return (f"{what}\nband gap: {gap['energy']:.3f} eV, {'direct' if gap['direct'] else 'indirect'}, "
            f"transition {gap['transition']}\nmetal: {bs.is_metal()}; Fermi level {bs.efermi:.3f} eV")


def _dos_plot(dos):
    from pymatgen.electronic_structure.plotter import DosPlotter

    p = DosPlotter()
    p.add_dos("Total", dos)
    if hasattr(dos, "get_element_dos"):
        p.add_dos_dict({str(k): v for k, v in dos.get_element_dos().items()})
    return p.get_plot(xlim=(-8, 8))


def _phonon_dos(dos) -> str:
    rows = [f"T = {t} K: Cv {dos.cv(t):.3f} J/(K mol), S {dos.entropy(t):.3f} J/(K mol), "
            f"F {dos.helmholtz_free_energy(t) / 1000:.3f} kJ/mol" for t in (100, 300, 600, 1000)]
    return "Phonon DOS\n" + "\n".join(rows)


def _phonon_dos_plot(dos):
    from pymatgen.phonon.plotter import PhononDosPlotter

    p = PhononDosPlotter()
    p.add_dos("Total", dos)
    return p.get_plot()


def _entry_id(eid: Any, id_format: str = "", default: str = "no id") -> str:
    """Format an EntryID as '<material_id>, <functional>' using id_format, or return plain ids as strings and missing ids as default."""
    if not eid:
        return default
    identifier = getattr(eid, "identifier", None)
    suffix = getattr(eid, "suffix", None)
    if not identifier or not suffix:
        return str(eid)
    from emmet.core.mpid import AlphaID

    try:
        alpha = AlphaID(identifier, padlen=8)
        mid = alpha.string if id_format == "legacy" else str(alpha)
    except (ValueError, TypeError):
        mid = str(identifier)
    return f"{mid}, {getattr(suffix, 'value', suffix)}"


def _phase_diagram(pd, id_format: str = "") -> str:
    stable = sorted(pd.stable_entries, key=lambda e: e.composition.reduced_formula)
    lines = [f"Phase diagram of {'-'.join(sorted(map(str, pd.elements)))}: {len(stable)} stable phases"]
    lines += [f"  {e.composition.reduced_formula} ({_entry_id(getattr(e, 'entry_id', None), id_format)}): formation energy "
              f"{pd.get_form_energy_per_atom(e):.3f} eV/atom" for e in stable]
    return "\n".join(lines)


def _structure(s) -> str:
    a, b, c = s.lattice.abc
    return (f"{s.composition.reduced_formula}, {s.get_space_group_info()[0]}, {len(s)} sites; "
            f"a={a:.4f} b={b:.4f} c={c:.4f} Å; density {s.density:.3f} g/cm3. "
            "Ask for format cif, poscar or json for the full structure.")


def _volumetric(v) -> str:  # Chgcar and friends: never serialize the grid for a summary
    s = v.structure
    return (f"{type(v).__name__} for {s.composition.reduced_formula} ({len(s)} sites): grid {'x'.join(map(str, v.dim))}, "
            f"{len(v.data)} data set(s) ({', '.join(v.data)}). Ask for json to get the whole grid; it is large.")


def _wulff(w) -> str:  # WulffShape.structure is a one-atom placeholder, so no formula here
    facets = sorted(w.miller_energy_dict.items(), key=lambda kv: -w.area_fraction_dict.get(kv[0], 0))
    lines = [(f"Wulff shape: weighted surface energy {w.weighted_surface_energy:.3f} J/m2, "
              f"anisotropy {w.anisotropy:.3f}, shape factor {w.shape_factor:.3f}"),
             "  facet  surface energy (J/m2)  area fraction"]
    lines += [f"  {''.join(map(str, hkl)):>5}  {e:21.3f}  {w.area_fraction_dict.get(hkl, 0):13.3f}" for hkl, e in facets]
    return "\n".join(lines)


@cache
def _summaries() -> list[tuple[type, Callable[[Any], str], Callable[[Any], Any] | None]]:
    """(type, text, plot) for each object type with a hand-written summary, in match order.
    Imported once, on first use, since pymatgen is slow to import."""
    from pymatgen.analysis.phase_diagram import PDPlotter, PhaseDiagram
    from pymatgen.analysis.wulff import WulffShape
    from pymatgen.core import Structure
    from pymatgen.electronic_structure.bandstructure import BandStructure
    from pymatgen.electronic_structure.dos import Dos
    from pymatgen.electronic_structure.plotter import BSPlotter
    from pymatgen.io.common import VolumetricData
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine
    from pymatgen.phonon.dos import PhononDos
    from pymatgen.phonon.plotter import PhononBSPlotter

    return [
        (BandStructure, _band_structure, lambda o: BSPlotter(o).get_plot()),
        (Dos, lambda o: f"Density of states; gap {o.get_gap():.3f} eV; Fermi level {o.efermi:.3f} eV", _dos_plot),
        (PhononBandStructureSymmLine,
         lambda o: (f"Phonon band structure; lowest frequency {float(o.bands.min()):.3f} THz; "
                    f"imaginary modes: {o.has_imaginary_freq()}; highest {float(o.bands.max()):.2f} THz"),
         lambda o: PhononBSPlotter(o).get_plot()),
        (PhononDos, _phonon_dos, _phonon_dos_plot),
        (PhaseDiagram, _phase_diagram, lambda o: PDPlotter(o, backend="matplotlib").get_plot()),
        (Structure, _structure, None),
        (VolumetricData, _volumetric, None),
        (WulffShape, _wulff, lambda o: o.get_plot()),
    ]


@cache
def _rows() -> list[tuple[type, str, Callable[[Any, str], str]]]:
    """(type, what to call them, one-line row) for lists of objects."""
    from pymatgen.analysis.pourbaix_diagram import PourbaixEntry
    from pymatgen.entries.computed_entries import ComputedEntry

    return [
        (PourbaixEntry, ("Pourbaix entries (solids and aqueous ions; build the diagram with "
                         "pymatgen.analysis.pourbaix_diagram.PourbaixDiagram from the json)"),
         lambda e, fmt: (f"{_entry_id(e.entry_id, fmt, '-'):>20}  {e.name!s:>22}  E {float(e.energy):8.3f} eV  "
                         f"npH {float(e.npH):5.1f}  nPhi {float(e.nPhi):5.1f}  nH2O {float(e.nH2O):5.1f}")),
        (ComputedEntry, "entries",
         lambda e, fmt: f"{_entry_id(e.entry_id, fmt, '-')}  {e.composition.reduced_formula}  {e.energy_per_atom:.4f} eV/atom"),
    ]


def summarize(obj: Any, id_format: str = "") -> tuple[str, bytes | None]:
    """A few readable lines about the object, plus a PNG plot where pymatgen draws one.
    id_format selects entry id formatting ('legacy' or padded AlphaID)."""
    for cls, text, plot in _summaries():
        if isinstance(obj, cls):
            out = _phase_diagram(obj, id_format) if text is _phase_diagram else text(obj)
            return out, _png(partial(plot, obj)) if plot else None
    if isinstance(obj, list) and obj:
        for cls, what, row in _rows():
            if all(isinstance(e, cls) for e in obj):
                lines = [f"{len(obj)} {what}"] + [f"  {row(e, id_format)}" for e in obj[:LIST_ROWS]]
                if len(obj) > LIST_ROWS:
                    lines.append(f"  ... {len(obj) - LIST_ROWS} more; ask for json for all")
                return "\n".join(lines), None
    text = json.dumps(obj, cls=MontyEncoder, default=str)
    if len(text) > 4000:
        text = text[:4000] + f"... [{len(text):,} characters in all; ask for json]"
    return f"{type(obj).__name__}: {text}", None


def structure_text(obj: Any, fmt: str) -> str:
    """One Structure as cif or poscar text."""
    from pymatgen.core import Structure

    structures = obj if isinstance(obj, list) else [obj]
    if not structures or not all(isinstance(s, Structure) for s in structures):
        raise TypeError(f"format {fmt} is only for structures; this method returned a {type(obj).__name__}. Use summary or json.")
    if len(structures) > 1:  # one file per call, and Structure.from_file reads one structure
        raise TypeError(f"format {fmt} gives one structure, and this method returned {len(structures)} structures. "
                        "Use json, which loadfn reads as a list.")
    return structures[0].to(fmt=fmt)


# ---------------------------------------------------------------- files and download links
class Store:
    """Files an http server hands out as short-lived download links.
    Holds at most STORE_BYTES in memory; the oldest links go first when it is full."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[float, bytes, str]] = {}

    def put(self, data: bytes, name: str) -> str:
        now = time.time()
        self._items = {k: v for k, v in self._items.items() if v[0] > now}
        held = sum(len(v[1]) for v in self._items.values())
        for token in sorted(self._items, key=lambda k: self._items[k][0]):  # oldest first
            if held + len(data) <= STORE_BYTES:
                break
            held -= len(self._items.pop(token)[1])
        token = secrets.token_urlsafe(24)
        self._items[token] = (now + LINK_TTL, data, name)
        return token

    def get(self, token: str) -> tuple[bytes, str] | None:
        item = self._items.get(token)
        if item and item[0] > time.time():
            return item[1], item[2]
        return None


def _entries(obj: Any):
    """The entries in obj: one entry, a list of them, or those of a phase diagram."""
    if isinstance(obj, (list, tuple)):
        for o in obj:
            yield from _entries(o)
    elif hasattr(obj, "all_entries"):
        yield from _entries(obj.all_entries)
    elif isinstance(getattr(obj, "data", None), dict):
        yield obj


def _str_keys(v: Any) -> Any:
    """v with each dict key that JSON cannot write, such as a pymatgen Element, as its string."""
    if isinstance(v, dict):
        return {k if isinstance(k, (str, int, float, bool, type(None))) else str(k): _str_keys(x) for k, x in v.items()}
    return [_str_keys(x) for x in v] if isinstance(v, (list, tuple)) else v


def to_json(obj: Any) -> bytes:
    # MP entries hold data["oxidation_states"] with Element keys, and the as_dict of a pymatgen entry
    # raises on those, so entries and phase diagrams gave no JSON at all.
    for e in _entries(obj):
        e.data = _str_keys(e.data)
    data = json.dumps(obj, cls=MontyEncoder).encode()
    if len(data) > MAX_OBJECT_BYTES:
        raise TooLarge(f"{len(data):,} bytes of JSON. This server returns at most {MAX_OBJECT_BYTES:,}.")
    return data


def output_dir() -> Path:
    """Where a local (stdio) server writes files: MP_MCP_OUTPUT_DIR, else (with no output_file) a cache
    folder in the user's home."""
    if env := os.environ.get("MP_MCP_OUTPUT_DIR"):
        return Path(env).expanduser().resolve()
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return (base / "mp-mcp" / "objects").resolve()


def file_name(method: str, args: dict[str, Any], ext: str) -> str:
    """One name per method (or query path) and arguments, so objects of two materials never share a file."""
    tag = hashlib.sha1(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()[:10]
    return f"{method.replace('.', '_')}_{tag}.{ext}"


def local_file(data: bytes, name: str, output_file: str) -> Path:
    """Write data where a local (stdio) server puts a file. With MP_MCP_OUTPUT_DIR set, it goes there
    under the name of output_file. Otherwise output_file must sit inside the folder the server
    started in (the client's project), and that folder must not be the root folder, the home folder or one
    above it. With no output_file, it goes to output_dir() under name. deliver refuses hidden names. Here,
    a link that resolves into a hidden folder is refused, and so is an existing file under output_file."""
    if os.environ.get("MP_MCP_OUTPUT_DIR") or not output_file:
        path = output_dir() / (Path(output_file).name or name)
    else:
        root = Path.cwd().resolve()
        path = (root / output_file).resolve()
        if root == Path(root.anchor) or Path.home().resolve().is_relative_to(root) or not path.is_relative_to(root):
            raise ValueError(f"output_file must be inside {root}, the folder this server started in, and that folder "
                             "must not be the root folder, the home folder or one above it. Leave output_file empty "
                             f"to write to {output_dir()}.")
        if any(p.startswith(".") for p in path.relative_to(root).parts):  # a link into .git, .env or the like
            raise ValueError("output_file must not be or sit in a hidden file or folder, such as .git or .env.")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not output_file:
        path.unlink(missing_ok=True)  # replace our own file, never write through a link left under its name
    try:
        with path.open("xb") as f:  # never replace a file the user named
            f.write(data)
    except FileExistsError:
        raise ValueError(f"{path} already exists. Choose another output_file, or leave it empty.") from None
    return path
