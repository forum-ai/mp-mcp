import re

import numpy as np
import pytest

from mp_mcp import objects


def test_discovers_object_methods_from_mp_api():
    found = objects.discover()
    for name in ("get_bandstructure_by_material_id", "get_dos_by_material_id", "get_phonon_dos_by_material_id",
                 "get_entries_in_chemsys", "materials.thermo.get_phase_diagram_from_chemsys"):
        assert name in found
    assert "phonon" in objects.describe(found, "phonon")


def test_phase_diagram_summary():
    from pymatgen.analysis.phase_diagram import PDEntry, PhaseDiagram
    from pymatgen.core import Composition

    pd = PhaseDiagram([PDEntry(Composition(c), e) for c, e in [("Na", 0), ("Cl2", 0), ("NaCl", -8.4), ("NaCl3", -6)]])
    text, png = objects.summarize(pd)
    assert "Cl-Na" in text and "NaCl" in text and "eV/atom" in text and png and png.startswith(b"\x89PNG")


def test_entry_ids_in_summaries():
    from emmet.core.mpid import MPID
    from emmet.core.types.pymatgen_types.computed_entries_adapter import EntryID
    from emmet.core.vasp.calc_types.enums import RunType
    from pymatgen.analysis.phase_diagram import PDEntry, PhaseDiagram
    from pymatgen.analysis.pourbaix_diagram import IonEntry, PourbaixEntry
    from pymatgen.core import Composition
    from pymatgen.core.ion import Ion
    from pymatgen.entries.computed_entries import ComputedEntry

    fe = ComputedEntry("Fe", -8.0, entry_id=EntryID.model_validate("mp-13-r2SCAN"))
    ulid = EntryID(identifier=MPID("01ARZ3NDEKTSV4RRFFQ69G5FAV-0"), suffix=RunType.r2SCAN)
    pd = PhaseDiagram([fe, PDEntry(Composition("O2"), 0.0)])
    text, _ = objects.summarize(pd)
    assert "Fe (mp-aaaaaaan, r2SCAN): formation energy 0.000 eV/atom" in text and "O2 (no id):" in text
    assert "Fe (mp-13, r2SCAN): formation energy 0.000 eV/atom" in objects.summarize(pd, id_format="legacy")[0]
    list_text = objects.summarize([fe, ComputedEntry("O2", 0.0, entry_id=None), ComputedEntry("Li", -2.0, entry_id=ulid)])[0]
    assert "mp-aaaaaaan, r2SCAN  Fe  -8.0000 eV/atom" in list_text
    assert "-  O2  0.0000 eV/atom" in list_text and "01ARZ3NDEKTSV4RRFFQ69G5FAV-0, r2SCAN  Li" in list_text
    assert "mp-13, r2SCAN  Fe  -8.0000 eV/atom" in objects.summarize([fe], id_format="legacy")[0]
    pbx = [
        PourbaixEntry(fe),
        PourbaixEntry(IonEntry(Ion.from_formula("Fe[2+]"), -1.0), entry_id="ion-0"),
        PourbaixEntry(ComputedEntry("O2", 0.0, entry_id=None)),
    ]
    pbx_text = objects.summarize(pbx)[0]
    assert "mp-aaaaaaan, r2SCAN" in pbx_text and "ion-0" in pbx_text and "mp-13-r2SCAN" not in pbx_text
    assert f"\n  {'-':>20}  " in pbx_text
    pbx_legacy = objects.summarize(pbx, id_format="legacy")[0]
    assert "mp-13, r2SCAN" in pbx_legacy and "ion-0" in pbx_legacy


def test_dos_summary():
    from pymatgen.electronic_structure.core import Spin
    from pymatgen.electronic_structure.dos import Dos

    e = np.linspace(-5, 5, 201)
    d = np.where(np.abs(e) > 1, 1.0, 0.0)
    text, _ = objects.summarize(Dos(0.0, e, {Spin.up: d}))
    assert "gap" in text


def test_json_of_entries_whose_data_has_element_keys():
    """MP entries carry data['oxidation_states'] keyed by Element, which pymatgen's own as_dict cannot write."""
    import json

    from monty.json import MontyDecoder
    from pymatgen.analysis.phase_diagram import PhaseDiagram
    from pymatgen.core import Element
    from pymatgen.entries.computed_entries import ComputedEntry

    def entries():
        return [ComputedEntry(c, e, data={"oxidation_states": {Element(el): 0.0 for el in els}})
                for c, e, els in [("Li", -1.9, ["Li"]), ("O2", -9.8, ["O"]), ("Li2O", -14.3, ["Li", "O"])]]

    with pytest.raises(TypeError, match="keys must be"):
        entries()[0].as_dict()
    back = json.loads(objects.to_json(entries()), cls=MontyDecoder)
    assert [type(e).__name__ for e in back] == ["ComputedEntry"] * 3
    assert back[2].data["oxidation_states"] == {"Li": 0.0, "O": 0.0}
    pd = json.loads(objects.to_json(PhaseDiagram(entries())), cls=MontyDecoder)
    assert sorted(e.composition.reduced_formula for e in pd.stable_entries) == ["Li", "Li2O", "O2"]


def test_unknown_objects_fall_back_to_json_text():
    text, png = objects.summarize({"a": 1})
    assert "dict" in text and png is None


def test_discovery_needs_no_network(monkeypatch):
    import mp_api.client.mprester as m
    import requests
    from mp_api.client.core.client import _Rester

    def boom(url, **kw):
        raise AssertionError(f"network call to {url}")

    monkeypatch.setattr(m, "get", boom)  # requests.get as used by MPRester.get_emmet_version
    monkeypatch.setattr(requests, "get", boom)  # requests.get as used by _get_heartbeat_info
    m.MPRester.get_emmet_version.cache_clear()  # an earlier test may have cached real answers
    _Rester._get_heartbeat_info.cache_clear()
    found = objects.discover()
    assert "get_structure_by_material_id" in found
    assert "materials.thermo.get_phase_diagram_from_chemsys" in found


def test_band_structure_without_structure_still_summarizes():
    from pymatgen.core import Lattice
    from pymatgen.electronic_structure.bandstructure import BandStructureSymmLine
    from pymatgen.electronic_structure.core import Spin

    lat = Lattice.cubic(5.0).reciprocal_lattice
    bs = BandStructureSymmLine([[0, 0, 0], [0.5, 0, 0]], {Spin.up: np.array([[-1.0, -1.2], [1.0, 1.5]])}, lat, 0.0,
                               {"G": [0, 0, 0], "X": [0.5, 0, 0]})
    text, _ = objects.summarize(bs)
    assert text.startswith("Band structure") and "band gap: 2.000 eV" in text


def test_store_evicts_oldest_when_full(monkeypatch):
    monkeypatch.setattr(objects, "STORE_BYTES", 25)
    st = objects.Store()
    t1 = st.put(b"a" * 10, "1.json")
    t2 = st.put(b"b" * 10, "2.json")
    t3 = st.put(b"c" * 10, "3.json")
    assert st.get(t1) is None and st.get(t2) and st.get(t3)


def test_output_dir_is_never_the_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv("MP_MCP_OUTPUT_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert objects.output_dir() == (tmp_path / "mp-mcp" / "objects").resolve()
    monkeypatch.setenv("MP_MCP_OUTPUT_DIR", str(tmp_path / "x"))
    assert objects.output_dir() == (tmp_path / "x").resolve()


def test_emmet_models_are_unwrapped_to_pymatgen():
    from functools import cached_property

    class FakePhononDOS:
        @cached_property
        def to_pmg(self):
            from pymatgen.phonon.dos import PhononDos

            return PhononDos([0.0, 1.0, 2.0], [0.0, 1.0, 0.0])

    class WithMethod:
        def to_pmg(self):
            return "converted"

    assert type(objects.unwrap(FakePhononDOS())).__name__ == "PhononDos"
    assert objects.unwrap(WithMethod()) == "converted"
    assert objects.unwrap({"plain": 1}) == {"plain": 1}
    text, png = objects.summarize(objects.unwrap(FakePhononDOS()))
    assert text.startswith("Phonon DOS") and png and png.startswith(b"\x89PNG")


def test_wulff_and_pourbaix_summaries():
    from pymatgen.analysis.pourbaix_diagram import PourbaixEntry
    from pymatgen.analysis.wulff import WulffShape
    from pymatgen.core import Lattice
    from pymatgen.entries.computed_entries import ComputedEntry

    w = WulffShape(Lattice.cubic(3.0), [(1, 0, 0), (1, 1, 1)], [1.0, 0.8])
    text, png = objects.summarize(w)
    assert "weighted surface energy" in text and "111" in text and "H2" not in text

    class EntryID:  # what mp-api puts in entry_id: an object, not a str
        def __str__(self):
            return "mp-1"

    pe = [PourbaixEntry(ComputedEntry("ZnO", -5.0), entry_id=EntryID()), PourbaixEntry(ComputedEntry("Zn", 0.0), entry_id="mp-2")]
    text, png = objects.summarize(pe)
    assert text.startswith("2 Pourbaix entries") and "mp-1" in text and png is None


def test_unwrap_returns_original_when_to_pmg_fails():
    from functools import cached_property

    class BrokenMethod:
        def to_pmg(self):
            raise RuntimeError("boom")

    class BrokenProperty:
        @cached_property
        def to_pmg(self):
            raise ValueError("bad cached_property")

    for obj in (BrokenMethod(), BrokenProperty()):
        assert objects.unwrap(obj) is obj


def test_png_returns_none_when_plotter_fails():
    def boom():
        raise RuntimeError("plot failed")

    assert objects._png(boom) is None


@pytest.fixture
def si():
    from pymatgen.core import Lattice, Structure

    return Structure(Lattice.cubic(5.47), ["Si"], [[0, 0, 0]])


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


def test_complete_dos_summary_plots_element_dos(si):
    from pymatgen.electronic_structure.core import Orbital, Spin
    from pymatgen.electronic_structure.dos import CompleteDos, Dos

    energies = np.linspace(-5, 5, 51)
    densities = np.where(np.abs(energies) > 1, 1.0, 0.0)
    total = Dos(0.0, energies, {Spin.up: densities})
    pdos = {si[0]: {Orbital.s: {Spin.up: densities}}}
    cdos = CompleteDos(si, total, pdos)

    text, png = objects.summarize(cdos)
    assert "Density of states" in text and "gap" in text
    assert png and png.startswith(b"\x89PNG")


def test_phonon_band_structure_summary(si):
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine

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


def test_volumetric_data_summary(si):
    from pymatgen.io.common import VolumetricData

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


def test_structure_text_refuses_a_list_of_structures(si):
    assert "_cell_length_a" in objects.structure_text([si], "cif")
    for fmt in ("cif", "poscar"):
        msg = f"format {fmt} gives one structure, and this method returned 2 structures. Use json, which loadfn reads as a list."
        with pytest.raises(TypeError, match=f"^{re.escape(msg)}$"):
            objects.structure_text([si, si], fmt)
