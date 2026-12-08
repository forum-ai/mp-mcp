import numpy as np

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


def test_entry_ids_in_summaries(monkeypatch):
    from emmet.core.mpid import MPID
    from emmet.core.types.pymatgen_types.computed_entries_adapter import EntryID
    from emmet.core.vasp.calc_types.enums import RunType
    from pymatgen.analysis.phase_diagram import PDEntry, PhaseDiagram
    from pymatgen.analysis.pourbaix_diagram import IonEntry, PourbaixEntry
    from pymatgen.core import Composition
    from pymatgen.core.ion import Ion
    from pymatgen.entries.computed_entries import ComputedEntry

    monkeypatch.delenv("MP_MCP_ID_FORMAT", raising=False)
    fe = ComputedEntry("Fe", -8.0, entry_id=EntryID.model_validate("mp-13-r2SCAN"))
    ulid = EntryID(identifier=MPID("01ARZ3NDEKTSV4RRFFQ69G5FAV-0"), suffix=RunType.r2SCAN)
    pd = PhaseDiagram([fe, PDEntry(Composition("O2"), 0.0)])
    text, _ = objects.summarize(pd)
    assert "Fe (mp-aaaaaaan, r2SCAN): formation energy 0.000 eV/atom" in text and "O2 (no id):" in text
    assert "Fe (mp-13, r2SCAN): formation energy 0.000 eV/atom" in objects.summarize(pd, id_format="legacy")[0]
    list_text = objects.summarize([fe, ComputedEntry("O2", 0.0, entry_id=None), ComputedEntry("Li", -2.0, entry_id=ulid)])[0]
    assert "mp-aaaaaaan, r2SCAN  Fe  -8.0000 eV/atom" in list_text
    assert "-  O2  0.0000 eV/atom" in list_text and "01ARZ3NDEKTSV4RRFFQ69G5FAV-0, r2SCAN  Li" in list_text
    pbx = [PourbaixEntry(fe), PourbaixEntry(IonEntry(Ion.from_formula("Fe[2+]"), -1.0), entry_id="ion-0")]
    pbx_text = objects.summarize(pbx)[0]
    assert "mp-aaaaaaan, r2SCAN" in pbx_text and "ion-0" in pbx_text and "mp-13-r2SCAN" not in pbx_text
    monkeypatch.setenv("MP_MCP_ID_FORMAT", "legacy")
    assert "Fe (mp-13, r2SCAN): formation energy 0.000 eV/atom" in objects.summarize(pd)[0]
    assert "Fe (mp-aaaaaaan, r2SCAN): formation energy 0.000 eV/atom" in objects.summarize(pd, id_format="")[0]
    assert "mp-13, r2SCAN  Fe  -8.0000 eV/atom" in objects.summarize([fe])[0]
    assert "mp-13, r2SCAN" in objects.summarize(pbx)[0] and "ion-0" in objects.summarize(pbx)[0]


def test_dos_summary():
    from pymatgen.electronic_structure.core import Spin
    from pymatgen.electronic_structure.dos import Dos

    e = np.linspace(-5, 5, 201)
    d = np.where(np.abs(e) > 1, 1.0, 0.0)
    text, _ = objects.summarize(Dos(0.0, e, {Spin.up: d}))
    assert "gap" in text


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
