import os
import sys
from io import BytesIO
from zipfile import ZipFile

os.environ["DATABASE_URL"] = "sqlite:////tmp/ltt-student-ranking.sqlite"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"
for name in [name for name in list(sys.modules) if name in {"app", "models", "utils", "directeur_routes", "censeur_routes"}]:
    del sys.modules[name]

from app import app
from models import (Section, Department, SchoolClass, User, Teacher, Subject, Course,
                    Student, Grade, PedagogicalAnimator, db)


def make_user(username, role, section_id=None):
    user = User(username=username, full_name=username, role=role, active=True, section_id=section_id)
    user.set_password("Test#2026")
    return user


with app.app_context():
    db.drop_all()
    db.create_all()
    section = Section(name="Section Ranking", code="SR")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Département Ranking", code="DR", section_id=section.id)
    school_class = SchoolClass(name="Classe Ranking", code="CR1", level="1A", department=department)
    censeur = make_user("censeur.ranking", "censeur", section.id)
    censeur_general = make_user("censeur.general.ranking", "censeur")
    teacher_user = make_user("teacher.ranking", "enseignant")
    db.session.add_all([department, school_class, censeur, censeur_general, teacher_user])
    db.session.flush()
    teacher = Teacher(user_id=teacher_user.id, department_id=department.id)
    subject_a = Subject(name="Matière Division A", category="Enseignements Professionnels Théoriques", department_id=department.id, coefficient=1)
    subject_b = Subject(name="Matière Division B", category="Enseignements Professionnels Théoriques", department_id=department.id, coefficient=1)
    general_subject = Subject(name="Français", category="Enseignements Généraux", coefficient=1, department_id=department.id)
    eps_subject = Subject(name="EPS", category="Enseignements Divers", coefficient=1, department_id=department.id)
    manual_work_subject = Subject(name="Travail Manuel", category="Enseignements Divers", coefficient=1, department_id=department.id)
    db.session.add_all([teacher, subject_a, subject_b, general_subject, eps_subject, manual_work_subject])
    db.session.flush()
    course_a = Course(subject_id=subject_a.id, teacher_id=teacher.id, class_id=school_class.id)
    course_b = Course(subject_id=subject_b.id, teacher_id=teacher.id, class_id=school_class.id)
    general_course = Course(subject_id=general_subject.id, teacher_id=teacher.id, class_id=school_class.id)
    eps_course = Course(subject_id=eps_subject.id, teacher_id=teacher.id, class_id=school_class.id)
    manual_work_course = Course(subject_id=manual_work_subject.id, teacher_id=teacher.id, class_id=school_class.id)
    alice = Student(first_name="Alice", last_name="Zed", matricule="A1", class_id=school_class.id, sex="F")
    bob = Student(first_name="Bob", last_name="Alpha", matricule="B1", class_id=school_class.id, sex="M")
    db.session.add_all([course_a, course_b, general_course, eps_course, manual_work_course, alice, bob])
    db.session.flush()
    db.session.add_all([
        Grade(student_id=alice.id, course_id=course_a.id, value=18, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=alice.id, course_id=course_b.id, value=10, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=bob.id, course_id=course_a.id, value=12, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=bob.id, course_id=course_b.id, value=14, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=alice.id, course_id=general_course.id, value=18, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=alice.id, course_id=eps_course.id, value=16, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=alice.id, course_id=manual_work_course.id, value=14, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=bob.id, course_id=general_course.id, value=12, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=bob.id, course_id=eps_course.id, value=10, max_value=20, term="Trimestre 1", type="Évaluation"),
        Grade(student_id=bob.id, course_id=manual_work_course.id, value=8, max_value=20, term="Trimestre 1", type="Évaluation"),
    ])
    animator_a = PedagogicalAnimator(division="Division A", teacher_id=teacher.id, section_id=section.id, subjects=[subject_a])
    animator_b = PedagogicalAnimator(division="Division B", teacher_id=teacher.id, section_id=section.id, subjects=[subject_b])
    db.session.add_all([animator_a, animator_b])
    db.session.commit()

    with app.test_client() as client:
        assert client.post("/login", data={"username": "censeur.ranking", "password": "Test#2026"}).status_code in (302, 303)
        page = client.get("/censeur/classement-eleves?term=Trimestre+1")
        assert page.status_code == 200
        assert page.data.index(b"Alice Zed") < page.data.index(b"Bob Alpha")
        assert b"14.00" in page.data and b"13.00" in page.data
        assert b"16.00" not in page.data and b"10.00" not in page.data
        assert b"Division A" in page.data and b"Division B" in page.data
        filtered = client.get("/censeur/classement-eleves?term=Trimestre+1&division_name=Division+A")
        assert filtered.status_code == 200
        assert b"18.00" in filtered.data and b"12.00" in filtered.data
        exported = client.get("/censeur/classement-eleves/export.xlsx?term=Trimestre+1&division_name=Division+A")
        assert exported.status_code == 200 and exported.data.startswith(b"PK")
        client.get("/logout")
        assert client.post("/login", data={"username": "censeur.general.ranking", "password": "Test#2026"}).status_code in (302, 303)
        general_page = client.get("/censeur/classement-eleves?term=Trimestre+1")
        assert general_page.status_code == 200
        assert b"Alice Zed" in general_page.data and b"Bob Alpha" in general_page.data
        assert b"15.20" in general_page.data and b"11.20" in general_page.data
        assert b"Sexe" in general_page.data and b">F<" in general_page.data and b">M<" in general_page.data
        general_filtered = client.get("/censeur/classement-eleves?term=Trimestre+1&division_name=Division+A")
        assert general_filtered.status_code == 200
        assert b"18.00" in general_filtered.data and b"12.00" in general_filtered.data
        general_exported = client.get("/censeur/classement-eleves/export.xlsx?term=Trimestre+1&division_name=Division+A")
        assert general_exported.status_code == 200 and general_exported.data.startswith(b"PK")
        with ZipFile(BytesIO(general_exported.data)) as workbook_zip:
            workbook_xml = b"".join(workbook_zip.read(name) for name in workbook_zip.namelist() if name.endswith(".xml"))
        assert b"Sexe" in workbook_xml

print("STUDENT_RANKING_FEATURE_TEST_OK")
