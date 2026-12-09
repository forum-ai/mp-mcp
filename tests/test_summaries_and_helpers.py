import httpx
import numpy as np

from mp_mcp import keys, objects, spec


def test_version_returns_unknown_for_missing_package():
    try:
        assert keys._version("mp-mcp-nonexistent-package-test") == "unknown"
    finally:
        keys._version.cache_clear()


def test_describe_falls_back_when_signature_unavailable():
    out = objects.describe({"get_opaque": object()})
    assert out.startswith("get_opaque(...)")


def test_call_walks_dotted_methods_and_unwraps(monkeypatch):
    seen = {}

    class Wrapped:
        def to_pmg(self):
            return "unwrapped-value"

    class Route:
        def get_nested(self, chemsys):
            return Wrapped() if chemsys == "Li-O" else chemsys

    class FakeClient:
        def __init__(self, key):
            seen["key"] = key
            self.materials = type("Group", (), {"thermo": Route()})()

        def get_top(self, x):
            return {"x": x}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            seen["closed"] = True

    monkeypatch.setattr(objects, "_client", FakeClient)
    assert objects.call("my-key", "get_top", {"x": 7}) == {"x": 7}
    assert seen == {"key": "my-key", "closed": True}
    assert objects.call("my-key", "materials.thermo.get_nested", {"chemsys": "Li-O"}) == "unwrapped-value"


def test_complete_dos_summary_plots_element_dos():
    from pymatgen.core import Lattice, Structure
    from pymatgen.electronic_structure.core import Orbital, Spin
    from pymatgen.electronic_structure.dos import CompleteDos, Dos

    si = Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])
    energies = np.linspace(-5, 5, 51)
    densities = np.where(np.abs(energies) > 1, 1.0, 0.0)
    total = Dos(0.0, energies, {Spin.up: densities})
    pdos = {si[0]: {Orbital.s: {Spin.up: densities}}}
    cdos = CompleteDos(si, total, pdos)

    text, png = objects.summarize(cdos)
    assert "Density of states" in text and "gap" in text
    assert png and png.startswith(b"\x89PNG")


def test_phonon_band_structure_summary():
    from pymatgen.core import Lattice, Structure
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine

    si = Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])
    qpoints = [[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]]
    frequencies = np.array([[0.0, 1.0], [1.5, 2.0], [3.0, 4.0]])
    pbs = PhononBandStructureSymmLine(
        qpoints,
        frequencies,
        si.lattice.reciprocal_lattice,
        labels_dict={"G": [0.0, 0.0, 0.0], "X": [0.5, 0.0, 0.0]},
        structure=si,
    )

    text, png = objects.summarize(pbs)
    assert "Phonon band structure" in text
    assert "imaginary modes: False" in text
    assert "highest 4.00 THz" in text
    assert png and png.startswith(b"\x89PNG")


def test_volumetric_data_summary():
    from pymatgen.core import Lattice, Structure
    from pymatgen.io.common import VolumetricData

    si = Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])
    vol = VolumetricData(si, {"total": np.zeros((2, 3, 4))})
    text, png = objects.summarize(vol)
    assert "VolumetricData for Si (1 sites): grid 2x3x4, 1 data set(s) (total)" in text
    assert png is None


def test_entry_list_truncation_and_long_fallback_json():
    from pymatgen.entries.computed_entries import ComputedEntry

    entries = [ComputedEntry("Si", -5.4, entry_id=f"mp-{i}") for i in range(52)]
    text, png = objects.summarize(entries)
    assert text.startswith("52 entries") and "mp-0" in text and "2 more; ask for json for all" in text
    assert png is None

    big_text, big_png = objects.summarize({"blob": "x" * 5000})
    assert big_text.startswith("dict: ") and "characters in all; ask for json]" in big_text
    assert big_png is None


def test_structure_text_formats_multiple_structures():
    from pymatgen.core import Lattice, Structure

    si = Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])
    cif = objects.structure_text([si, si], "cif")
    assert "# structure 1 of 2" in cif and "# structure 2 of 2" in cif and "_cell_length_a" in cif
    poscar = objects.structure_text([si, si], "poscar")
    assert "# structure 1 of 2" in poscar and "# structure 2 of 2" in poscar


def test_load_spec_rejects_non_openapi_json_and_endpoints_skips_non_methods(monkeypatch):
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
