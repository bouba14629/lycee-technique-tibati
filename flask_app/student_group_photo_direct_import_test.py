"""Régression de l’import direct de plusieurs photos depuis la liste Élèves."""
import io
import os
import sys
from pathlib import Path

from PIL import Image

TEST_DATABASE_PATH = "/tmp/ltt-student-group-photo-direct.sqlite"
if os.path.exists(TEST_DATABASE_PATH):
    os.remove(TEST_DATABASE_PATH)
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DATABASE_PATH}"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"
os.environ["JWT_SECRET"] = "student-photo-direct-test-secret"
os.environ["PORT"] = "3000"
sys.path.insert(0, str(Path(__file__).parent))

from app import app  # noqa: E402
import directeur_routes  # noqa: E402
from models import Department, Section, SchoolClass, Student, db  # noqa: E402


def make_image(fmt):
    stream = io.BytesIO()
    Image.new("RGB", (40, 60), (25, 80, 140)).save(stream, format=fmt)
    stream.seek(0)
    return stream


def login_founder(client):
    response = client.post("/login", data={"username": "proviseur", "password": os.environ["LTT_INITIAL_ADMIN_PASSWORD"]})
    assert "/premiere-connexion" in response.headers["Location"]
    response = client.post("/premiere-connexion", data={
        "password": "NouveauMotDePasse#2026",
        "confirmation": "NouveauMotDePasse#2026",
    })
    assert "/dashboard" in response.headers["Location"]


app.config.update(TESTING=True)
with app.app_context():
    section = Section(name="Section photos directe", code="SPD")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Département photos", code="DPH", section_id=section.id)
    db.session.add(department)
    db.session.flush()
    school_class = SchoolClass(name="Classe photos", code="CPH", level="1A", department_id=department.id)
    db.session.add(school_class)
    db.session.flush()
    first = Student(matricule="DIRECT-001", first_name="Awa", last_name="PHOTO", class_id=school_class.id)
    second = Student(matricule="DIRECT-002", first_name="Bello", last_name="IMAGE", class_id=school_class.id)
    db.session.add_all([first, second])
    db.session.commit()
    class_id = school_class.id

original_save_photo = directeur_routes.save_student_photo
directeur_routes.save_student_photo = lambda _file, matricule: f"/manus-storage/students/{matricule}.jpg"
try:
    with app.test_client() as client:
        login_founder(client)
        response = client.post(
            "/eleves/photos/import",
            data={
                "class_id": str(class_id),
                "photos": [
                    (make_image("JPEG"), "DIRECT-001.jpg"),
                    (make_image("PNG"), "DIRECT-002.png"),
                    (make_image("WEBP"), "DIRECT-002.webp"),
                    (make_image("JPEG"), "DIRECT-999.jpg"),
                    (io.BytesIO(b"not-an-image"), "DIRECT-001.jpeg"),
                    (io.BytesIO(b"text"), "DIRECT-999.gif"),
                ],
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert b"DIRECT-999.jpg" in response.data
        with app.app_context():
            assert Student.query.filter_by(matricule="DIRECT-001").one().photo == "/manus-storage/students/DIRECT-001.jpg"
            assert Student.query.filter_by(matricule="DIRECT-002").one().photo == "/manus-storage/students/DIRECT-002.jpg"
finally:
    directeur_routes.save_student_photo = original_save_photo

print("STUDENT_GROUP_PHOTO_DIRECT_IMPORT_TEST_OK")
