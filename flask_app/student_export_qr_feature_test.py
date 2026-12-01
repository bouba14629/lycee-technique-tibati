"""Régression de la colonne QR dans l’export Excel des élèves."""
import base64
from io import BytesIO
from types import SimpleNamespace

from openpyxl import load_workbook

from excel_utils import students_workbook

# PNG QR minimal valide, utilisé pour vérifier l’intégration Excel sans compte ni base réelle.
qr_png = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "YAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
student = SimpleNamespace(
    id=101,
    matricule="QR-001",
    full_name="Awa QR",
    sex="F",
    dob=None,
    birth_place="Tibati",
    school_class=SimpleNamespace(name="1A TEST"),
    status="Inscrit",
    address="",
    parents=[],
)
workbook_stream = students_workbook(
    [student],
    "LISTE TEST",
    qr_data_uris={student.id: "data:image/png;base64," + qr_png},
)
workbook = load_workbook(BytesIO(workbook_stream.getvalue()))
sheet = workbook["Élèves"]
assert sheet.cell(3, 11).value == "Code QR — Bulletin annuel"
assert sheet.cell(4, 1).value == "QR-001"
assert len(sheet._images) == 1
assert sheet._images[0].anchor._from.col == 10
assert sheet.row_dimensions[4].height == 62
assert base64.b64decode(qr_png)
workbook.close()
print("STUDENT_EXPORT_QR_FEATURE_TEST_OK")
