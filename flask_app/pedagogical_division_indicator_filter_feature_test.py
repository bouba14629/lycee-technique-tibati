import os
import sys

os.environ["DATABASE_URL"] = "sqlite:////tmp/ltt-pedagogical-division-indicator-filter.sqlite"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"

for module_name in [name for name in list(sys.modules) if name in {"app", "models", "utils", "directeur_routes", "censeur_routes"}]:
    del sys.modules[module_name]

from app import app
from models import (Course, Department, PedagogicalAnimator, Section, ScheduleEntry, SchoolClass,
                    Subject, Teacher, TeacherIndicator, User, db)


def make_user(username, role, section_id=None):
    item = User(username=username, full_name=username, role=role, active=True, section_id=section_id)
    item.set_password("Test#2026")
    return item


with app.app_context():
    db.drop_all()
    db.create_all()
    section = Section(name="Section Indicateurs", code="SI")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Filière Indicateurs", code="FI", section_id=section.id)
    db.session.add(department)
    db.session.flush()
    school_class = SchoolClass(name="Classe Indicateurs", code="IND-1", level="1A", department_id=department.id)
    censeur = make_user("censeur.indicateurs", "censeur", section.id)
    teacher_a_user = make_user("enseignant.division.a", "enseignant")
    teacher_b_user = make_user("enseignant.division.b", "enseignant")
    db.session.add_all([school_class, censeur, teacher_a_user, teacher_b_user])
    db.session.flush()
    teacher_a = Teacher(user_id=teacher_a_user.id, department_id=department.id)
    teacher_b = Teacher(user_id=teacher_b_user.id, department_id=department.id)
    subject_a = Subject(name="Anglais", department_id=department.id)
    subject_b = Subject(name="Mathématiques", department_id=department.id)
    db.session.add_all([teacher_a, teacher_b, subject_a, subject_b])
    db.session.flush()
    course_a = Course(subject_id=subject_a.id, teacher_id=teacher_a.id, class_id=school_class.id)
    course_b = Course(subject_id=subject_b.id, teacher_id=teacher_b.id, class_id=school_class.id)
    course_a_other_subject = Course(subject_id=subject_b.id, teacher_id=teacher_a.id, class_id=school_class.id)
    db.session.add_all([course_a, course_b, course_a_other_subject])
    db.session.flush()
    db.session.add_all([
        ScheduleEntry(course_id=course_a.id, day="Lundi", start_time="07:30", end_time="09:30", published=True),
        ScheduleEntry(course_id=course_b.id, day="Mardi", start_time="07:30", end_time="09:30", published=True),
        ScheduleEntry(course_id=course_a_other_subject.id, day="Mercredi", start_time="07:30", end_time="09:30", published=True),
        TeacherIndicator(teacher_id=teacher_a.id, course_id=course_a.id, term="Trimestre 1", hours_due=2, hours_done=2),
        TeacherIndicator(teacher_id=teacher_b.id, course_id=course_b.id, term="Trimestre 1", hours_due=2, hours_done=1),
        TeacherIndicator(teacher_id=teacher_a.id, course_id=course_a_other_subject.id, term="Trimestre 1", hours_due=4, hours_done=4),
    ])
    animator_a = PedagogicalAnimator(division="Division A", teacher_id=teacher_a.id, section_id=section.id)
    animator_b = PedagogicalAnimator(division="Division B", teacher_id=teacher_b.id, section_id=section.id)
    animator_a.subjects = [subject_a]
    animator_b.subjects = [subject_b]
    db.session.add_all([animator_a, animator_b])
    db.session.commit()

    with app.test_client() as client:
        login = client.post("/login", data={"username": "censeur.indicateurs", "password": "Test#2026"})
        assert login.status_code in (302, 303)
        all_rows = client.get("/censeur/indicateurs?term=Trimestre+1")
        assert all_rows.status_code == 200
        assert b"Division A" in all_rows.data and b"Division B" in all_rows.data
        filtered = client.get("/censeur/indicateurs?term=Trimestre+1&division_name=Division+A")
        assert filtered.status_code == 200
        assert b"enseignant.division.a" in filtered.data
        assert b"enseignant.division.b" not in filtered.data
        assert "Mathématiques".encode() not in filtered.data
        assert b'name="division_name"' in filtered.data
        assert b'onchange="this.form.submit()"' in filtered.data
        exported = client.get("/censeur/indicateurs/export.xlsx?term=Trimestre+1&division_name=Division+A")
        assert exported.status_code == 200
        assert exported.data.startswith(b"PK")
        stats = client.get("/censeur/conseil-de-classe/statistiques?term=Trimestre+1&division_name=Division+A")
        assert stats.status_code == 200
        assert b"Anglais" in stats.data
        assert b"Math\xc3\xa9matiques" not in stats.data
        stats_export = client.get("/censeur/conseil-de-classe/statistiques/export.xlsx?term=Trimestre+1&division_name=Division+A")
        assert stats_export.status_code == 200
        assert stats_export.data.startswith(b"PK")

print("PEDAGOGICAL_DIVISION_INDICATOR_FILTER_FEATURE_TEST_OK")
