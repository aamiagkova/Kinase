import io

from openpyxl import Workbook
from rdkit import Chem

from patent_app.intake import records_from_csv, records_from_sdf, records_from_xlsx


def test_csv_records_accept_id_and_canonical_smiles_headers():
    content = b"compound_id,canonical_smiles\nC001,CCO\nC002,CCN\n"

    records = records_from_csv(content)

    assert records == [
        {"id": "C001", "smiles": "CCO"},
        {"id": "C002", "smiles": "CCN"},
    ]


def test_sdf_records_preserve_names_and_flag_invalid_records():
    molecule = Chem.MolFromSmiles("CCO")
    molecule.SetProp("_Name", "ethanol")
    content = (Chem.MolToMolBlock(molecule) + "\n$$$$\ninvalid\n$$$$\n").encode()

    records, invalid_count = records_from_sdf(content)

    assert records[0]["id"] == "ethanol"
    assert records[0]["smiles"] == "CCO"
    assert invalid_count == 1


def test_xlsx_smiles_in_first_column_is_supported():
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["smiles", "id"])
    worksheet.append(["CCO", "C001"])
    content = io.BytesIO()
    workbook.save(content)

    records = records_from_xlsx(content.getvalue())

    assert records == [{"id": "C001", "smiles": "CCO"}]
