"""Régression des téléchargements QR annuels individuels et groupés."""
import io
import os
import sys
import zipfile
from urllib.parse import unquote
from pathlib import Path

TEST_DATABASE_PATH = "/tmp/ltt-student-annual-qr-download.sqlite"
if os.path.exists(TEST_DATABASE_PATH):
    os.remove(TEST_DATABASE_PATH)
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DATABASE_PATH}"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"
os.environ["JWT_SECRET"] = "student-annual-qr-download-test-secret"
os.environ["PORT"] = "3000"
sys.path.insert(0, str(Path(__file__).parent))

from app import app  # noqa: E402
import directeur_routes  # noqa: E402
from models import Department, Section, SchoolClass, Student, db  # noqa: E402

PNG_BYTES = b"\x89PNG\r\n\x1a\nqr-test"
app.config.update(TESTING=True)
with app.app_context():
    section = Section(name="Section QR", code="SQR")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Département QR", code="DQR", section_id=section.id)
    db.session.add(department)
    db.session.flush()
    school_class = SchoolClass(name="TERMINALE QR", code="TQR", level="Tle", department_id=department.id)
    db.session.add(school_class)
    db.session.flush()
    first = Student(matricule="QR-DL-001", first_name="Awa", last_name="Élève", class_id=school_class.id)
    second = Student(matricule="QR-DL-002", first_name="Awa", last_name="Élève", class_id=school_class.id)
    db.session.add_all([first, second])
    db.session.commit()
    first_id = first.id
    second_id = second.id

original_qr_bytes = directeur_routes._qr_png_bytes
directeur_routes._qr_png_bytes = lambda _student: PNG_BYTES
try:
    with app.test_client() as client:
        login = client.post("/login", data={
            "username": "proviseur",
            "password": os.environ["LTT_INITIAL_ADMIN_PASSWORD"],
        })
        assert "/premiere-connexion" in login.headers["Location"]
        changed = client.post("/premiere-connexion", data={
            "password": "NouveauMotDePasse#2026",
            "confirmation": "NouveauMotDePasse#2026",
        })
        assert "/dashboard" in changed.headers["Location"]

        individual = client.get(f"/eleves/{first_id}/qr-annuel.png")
        assert individual.status_code == 200
        assert individual.data == PNG_BYTES
        content_disposition = unquote(individual.headers["Content-Disposition"])
        assert "Awa Élève.png" in content_disposition

        grouped = client.get("/eleves/qr-annuels.zip")
        assert grouped.status_code == 200
        with zipfile.ZipFile(io.BytesIO(grouped.data)) as archive:
            names = sorted(archive.namelist())
            assert names == [
                "TERMINALE QR/Awa Élève - QR-DL-002.png",
                "TERMINALE QR/Awa Élève.png",
            ]
            assert archive.read(names[0]) == PNG_BYTES
            assert archive.read(names[1]) == PNG_BYTES
finally:
    directeur_routes._qr_png_bytes = original_qr_bytes

print("STUDENT_ANNUAL_QR_DOWNLOAD_TEST_OK")
