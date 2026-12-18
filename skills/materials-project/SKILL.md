---
name: materials-project
description: Answer questions about inorganic materials and molecules from the Materials Project (MP) through the materials-project MCP tools. Use whenever a question touches stability or energy above hull, band gaps and band structures, crystal structures and polymorphs, phonons, elastic, dielectric, piezoelectric or magnetic properties, battery electrodes, surfaces, synthesis recipes, phase diagrams, similar materials, or names an mp-id, even when MP is not mentioned. Use the tools, never an mp-api script.
---

# Materials Project through the MCP tools

The `materials-project` server exposes every MP REST endpoint and every `mp-api` object method as seven tools. Use them for any MP data. Do not `pip install mp-api`, write an `mp-api` script, or fetch the REST API yourself: what would be a script with an environment, a key file and an install step is one `query` call here. If the tools are not visible, say so instead of working around them.

## The routine

1. `list_endpoints` once, then `describe_endpoint(path, search)` for the endpoint you need, with `search` set to the property word (`"gap"`, `"hull"`, `"modulus"`). It returns the exact filter names and field names; never guess them. When you do not know which endpoint holds a property, call `list_endpoints(search)` with the property word first. It names every endpoint with a matching filter or field. Do this before saying MP has no such value.
2. `query(path, fields, params, limit, sort)`. Query each filter once with every field you will need. Several formulas or material_ids go in one call, comma-separated (`"formula": "Fe2O3,Fe3O4"`). The first line of the result is the total number of matches. The rows it returns go to a JSON file, or a download link to save first, and the reply shows the first few. To count, sort, or filter rows you already have, load the file in Python and print only what you need, instead of querying again. Pass `output_file` (for example `data/gaps.json`) to name the file. A local server writes it there. A hosted server's link says to save it under that name.
3. For an object (band structure, DOS, phonons, phase diagram, structure file), `list_objects(search)` then `get_object(method, args, format)`.
4. For how MP computes something, run `docs_search(query)` once per sub-question and answer from its passages. Open `docs_page` only where a passage you need is cut. A `query` for a few example rows can confirm a number the docs do not give.

## Which call answers what

| Question | Call |
|---|---|
| A property of a known material | `query("/materials/summary/", fields=[...], params={"material_ids": "mp-2741"})` |
| Every polymorph of a formula, with stability | `query("/materials/summary/", fields=["material_id","symmetry.symbol","energy_above_hull"], params={"formula": "HfO2"}, limit=50)`; lowest `energy_above_hull` is MP's ground state |
| Stable phases in a chemical system | the phase diagram (the "A phase diagram" row below). A `query` with `params={"chemsys": "K-Nb-O", "is_stable": True}` matches only that exact system, so it returns the stable ternaries without the elements and binaries |
| A screen by property ranges | `params={"elements": "Sr,S", "nelements": 3, "is_stable": True, "band_gap_min": 1, "band_gap_max": 2}`; ranges are `<field>_min` / `<field>_max` |
| How many materials satisfy a filter | the same `query`. The total is on the first line whatever the `limit`, so set `limit` to the rows you will also list |
| A ranked list ("ten highest bulk moduli") | `sort="-k_vrh"` on `/materials/summary/`, and also filter `"k_vrh_min": 0` so documents without the value drop out. Only summary, electrodes, XAS and molecules support `sort`; elsewhere fetch and sort yourself |
| What a compound decomposes into | `fields=["material_id","energy_above_hull","decomposes_to"]` |
| Direct or indirect gap, band edges | `fields=["band_gap","is_gap_direct","vbm","cbm"]` |
| Elastic, dielectric, magnetic, electrode, surface, provenance, XAS, synthesis data | the endpoint of that name (`/materials/elasticity/`, `/materials/dielectric/`, `/materials/magnetism/`, `/materials/insertion_electrodes/`, `/materials/surface_properties/`, `/materials/provenance/`, `/materials/xas/`, `/materials/synthesis/`); `describe_endpoint` lists its fields. Summary also carries `bulk_modulus` and `shear_modulus` (objects with `voigt`, `reuss` and `vrh`, filtered as `k_vrh_min` and so on), `ordering`, `total_magnetization`, `e_total`, `n` |
| A structure as a file | `get_object("get_structure_by_material_id", {"material_id": "mp-2741", "conventional_unit_cell": True}, format="cif")` or `"poscar"`; `format="summary"` gives formula, space group and lattice parameters |
| Which MP entry matches a given structure | `query("/materials/core/find_structure/", body=<pymatgen Structure as_dict>)` |
| Band structure or DOS, with a plot | `get_object("get_bandstructure_by_material_id", {"material_id": "mp-2741"})` / `get_dos_by_material_id`; the summary gives gap, direct or indirect, and the transition k-points |
| Phonons, dynamical stability | `get_object("get_phonon_bandstructure_by_material_id", {...})` reports imaginary modes and the frequency range; `get_phonon_dos_by_material_id` gives Cv, S and F at several temperatures |
| A phase diagram | `get_object("materials.thermo.get_phase_diagram_from_chemsys", {"chemsys": "K-Nb-O"})`: stable phases with formation energies, and the plot |
| Entries for your own thermodynamics | `get_object("get_entries_in_chemsys", {"elements": "K-Nb-O"}, format="json")` |
| Pourbaix (aqueous stability) | `get_object("get_pourbaix_entries", {"chemsys": "Cr"})`, then build the diagram from the JSON |
| Equilibrium crystal shape, surface energies | `get_object("get_wulff_shape", {"material_id": "mp-124"})` |
| More than 500 rows | `limit` above 500, then pass the `"_skip"` the reply names in `params` and call again |

## Answering

- Ask for `formula_pretty` beside `material_id` in every `query`, so each row carries a name a person can read next to its id. Give the value with its unit, the formula, and the mp-id it came from. For lists, give formula, mp-id, and the property per row. What a field means, its unit, and how MP computed it are in `describe_endpoint` with `search` (MP's own field descriptions) and `docs_search`. Take them from there rather than from memory.
- `/materials/thermo/` returns one document per functional (`thermo_type`); filter `thermo_types` or use `/materials/summary/`, which carries one value per material.
- When a count is the question, report the total from the first line of the result, not the number of rows returned.
- Results may include the GNoME dataset depending on the API key's access and query settings. GNoME consists mainly of predicted structures that are stable on the convex hull. Queries that include GNoME therefore return higher total counts and a larger share of on-hull compounds than core MP. Report the counts and stability values returned by the tools.
- MP's identifiers are AlphaIDs (`mp-aaaaaebl`) and results carry them in that form; cite them as returned. Queries accept the older `mp-2741` form too. When the user gave an id in the `mp-2741` form, or you are matching ids in a paper, add `"id_format": "legacy"` to `params` so the results come back in that form; otherwise leave ids as MP returns them.
- A tool error that names a missing filter or field means the name was wrong: run `describe_endpoint` and use the name it lists.
