import os
import sys
from io import BytesIO

from openpyxl import load_workbook

os.environ["DATABASE_URL"] = "sqlite:////tmp/ltt-pedagogical-animator-indicators.sqlite"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"

for module_name in [name for name in list(sys.modules) if name in {"app", "models", "utils", "directeur_routes", "censeur_routes"}]:
    del sys.modules[module_name]

from app import app
from models import (Course, Department, Grade, PedagogicalAnimator, ScheduleEntry, Section, SchoolClass,
                    Student, Subject, Teacher, TeacherIndicator, User, db)


def make_user(username, role, section_id=None):
    item = User(username=username, full_name=username, role=role, active=True,
                section_id=section_id, must_change_password=False)
    item.set_password("Test#2026")
    return item


with app.app_context():
    db.drop_all()
    db.create_all()
    section = Section(name="Section Indicateurs Animateur", code="SIA")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Filière Indicateurs Animateur", code="FIA", section_id=section.id)
    db.session.add(department)
    db.session.flush()
    school_class = SchoolClass(name="Classe Animateur", code="ANI-1", level="1A", department_id=department.id)
    animator_user = make_user("compte.animateur.indicateurs", "animateur_pedagogique", section.id)
    teacher_user = make_user("enseignant.animateur.indicateurs", "enseignant")
    other_teacher_user = make_user("autre.enseignant.division", "enseignant")
    db.session.add_all([school_class, animator_user, teacher_user, other_teacher_user])
    db.session.flush()
    teacher = Teacher(user_id=teacher_user.id, department_id=department.id)
    other_teacher = Teacher(user_id=other_teacher_user.id, department_id=department.id)
    animator_user.pedagogical_teacher_id = teacher.id
    subject_a = Subject(name="Anglais Animateur", department_id=department.id)
    subject_b = Subject(name="Mathématiques Hors Division", department_id=department.id)
    db.session.add_all([teacher, other_teacher, subject_a, subject_b])
    db.session.flush()
    animator_user.pedagogical_teacher_id = teacher.id
    db.session.flush()
    course_a = Course(subject_id=subject_a.id, teacher_id=teacher.id, class_id=school_class.id)
    course_b = Course(subject_id=subject_b.id, teacher_id=teacher.id, class_id=school_class.id)
    course_a_other_teacher = Course(subject_id=subject_a.id, teacher_id=other_teacher.id, class_id=school_class.id)
    db.session.add_all([course_a, course_b, course_a_other_teacher])
    db.session.flush()
    student_f = Student(matricule="ANI-F-001", first_name="Fille", last_name="Test", sex="F", class_id=school_class.id)
    student_m = Student(matricule="ANI-M-001", first_name="Garçon", last_name="Test", sex="M", class_id=school_class.id)
    student_f_without_grade = Student(matricule="ANI-F-002", first_name="Fille", last_name="Sans Note", sex="F", class_id=school_class.id)
    db.session.add_all([student_f, student_m, student_f_without_grade])
    db.session.flush()
    db.session.add_all([
        ScheduleEntry(course_id=course_a.id, day="Lundi", start_time="07:30", end_time="09:30", published=True),
        ScheduleEntry(course_id=course_b.id, day="Mardi", start_time="07:30", end_time="09:30", published=True),
        ScheduleEntry(course_id=course_a_other_teacher.id, day="Mercredi", start_time="07:30", end_time="09:30", published=True),
        Grade(student_id=student_f.id, course_id=course_a.id, term="Trimestre 1", value=12, max_value=20),
        Grade(student_id=student_m.id, course_id=course_a.id, term="Trimestre 1", value=8, max_value=20),
        TeacherIndicator(teacher_id=teacher.id, course_id=course_a.id, term="Trimestre 1", hours_due=2, hours_done=2),
        TeacherIndicator(teacher_id=teacher.id, course_id=course_b.id, term="Trimestre 1", hours_due=4, hours_done=1),
        TeacherIndicator(teacher_id=other_teacher.id, course_id=course_a_other_teacher.id, term="Trimestre 1", hours_due=3, hours_done=3),
    ])
    assignment = PedagogicalAnimator(division="Division Anglais", teacher_id=teacher.id, section_id=section.id)
    assignment.subjects = [subject_a]
    assignment_math = PedagogicalAnimator(division="Division Mathématiques", teacher_id=teacher.id, section_id=section.id)
    assignment_math.subjects = [subject_b]
    db.session.add_all([assignment, assignment_math])
    db.session.commit()

    with app.test_client() as client:
        login = client.post("/login", data={"username": animator_user.username, "password": "Test#2026"})
        assert login.status_code in (302, 303)
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert b"Cours de ma division" in dashboard.data
        assert b"Division Anglais" in dashboard.data
        assert b"Division Math\xc3\xa9matiques" in dashboard.data
        dedicated_indicators = client.get("/animateur-pedagogique/indicateurs")
        assert dedicated_indicators.status_code == 200
        assert b"Anglais Animateur" in dedicated_indicators.data
        assert b"Math\xc3\xa9matiques Hors Division" not in dedicated_indicators.data
        assert b"name=\"division_name\"" in dedicated_indicators.data
        assert b"Division Math\xc3\xa9matiques" in dedicated_indicators.data
        english_indicators = client.get("/animateur-pedagogique/indicateurs?division_name=Division+Anglais")
        assert english_indicators.status_code == 200
        assert b"Anglais Animateur" in english_indicators.data
        assert b"Math\xc3\xa9matiques Hors Division" not in english_indicators.data
        math_indicators = client.get("/animateur-pedagogique/indicateurs?division_name=Division+Math%C3%A9matiques")
        assert math_indicators.status_code == 200
        assert b"Math\xc3\xa9matiques Hors Division" in math_indicators.data
        assert b"Anglais Animateur" not in math_indicators.data
        indicators = client.get("/censeur/indicateurs?term=Trimestre+1&date_from=2000-01-01&date_to=2100-01-01")
        assert indicators.status_code == 200
        assert b"Anglais Animateur" in indicators.data
        assert b"autre.enseignant.division" in indicators.data
        assert b"Math\xc3\xa9matiques Hors Division" not in indicators.data
        assert b"Effectif par genre" in indicators.data
        assert b"Effectif par genre" in indicators.data[:indicators.data.index(b"Moyennes \xe2\x89\xa5 10 par genre")]
        assert b">2</td><td>1</td><td>3</td>" in indicators.data
        filtered = client.get(f"/censeur/indicateurs?term=Trimestre+1&class_ids={school_class.id}")
        assert filtered.status_code == 200
        exported = client.get("/censeur/indicateurs/export.xlsx?term=Trimestre+1&date_from=2000-01-01&date_to=2100-01-01")
        assert exported.status_code == 200
        assert exported.data.startswith(b"PK")
        workbook = load_workbook(BytesIO(exported.data), read_only=True)
        worksheet = workbook["Indicateurs"]
        group_headers = [worksheet.cell(row=3, column=index).value for index in range(1, worksheet.max_column + 1)]
        assert "EFFECTIF PAR GENRE" in group_headers
        assert group_headers.index("EFFECTIF PAR GENRE") < group_headers.index("MOYENNES ≥ 10 PAR GENRE")
        effectif_start = group_headers.index("EFFECTIF PAR GENRE")
        subject_column = 3
        subject_row = next(row for row in range(5, worksheet.max_row + 1)
                           if worksheet.cell(row=row, column=1).value == "enseignant.animateur.indicateurs"
                           and worksheet.cell(row=row, column=subject_column).value == "Anglais Animateur")
        row_values = [worksheet.cell(row=subject_row, column=index).value for index in range(1, worksheet.max_column + 1)]
        assert row_values[effectif_start:effectif_start + 3] == [2, 1, 3], (group_headers, row_values)
        total_row = worksheet.max_row
        total_values = [worksheet.cell(row=total_row, column=index).value for index in range(1, worksheet.max_column + 1)]
        assert total_values[effectif_start:effectif_start + 3] == [4, 2, 6], (total_row, total_values)
        division_export = client.get("/censeur/indicateurs/export.xlsx?term=Trimestre+1&division_name=Division+Anglais")
        assert division_export.status_code == 200
        assert division_export.data.startswith(b"PK")

print("PEDAGOGICAL_ANIMATOR_INDICATORS_FEATURE_TEST_OK")
