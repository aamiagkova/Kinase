

def test_fused_ring_pair_reconstructs_both_xo_structures():
    from patent_app.markush_optimizer import rank_and_cover
    from patent_app.markush_compiler import prepare_family, compile_family
    records = [{"id": "A", "smiles": "O=c1[nH]c(=O)c2[nH]ncc2[nH]1"},
               {"id": "B", "smiles": "O=c1[nH]cnc2[nH]ncc12"}]
    for fraction, expected in [(0.3, 1), (0.8, 2)]:
        data = {"identities": {r["smiles"]: [r["id"]] for r in records},
                "min_fixed_fraction": fraction, "families": [], "selected_family_indices": []}
        rank_and_cover(data, records)
        assert len(data["selected_family_indices"]) == expected
        if expected == 1:
            family = prepare_family(data["families"][0], records)
            scope = compile_family(family, records, studio=True)
            assert set(scope["covered"]) == {"A", "B"}
            assert not scope["hypothetical"]
