import os
import tempfile


def main():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmp, 'censeur-general-subjects.db')}"
        os.environ["LTT_ENV"] = "test"
        from app import app, db
        from models import Course, Department, Section, ScheduleEntry, SchoolClass, Subject, Teacher, TeacherIndicator, User

        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        with app.app_context():
            db.create_all()
            section = Section(name="Section Test", code="TEST")
            department = Department(name="Département Test", code="DT", section=section)
            school_class = SchoolClass(name="Classe Test", code="CT", level="1A", department=department)
            censeur = User(username="censeur.general.subjects", full_name="Censeur Général", role="censeur", active=True)
            censeur.set_password("Test#2026")
            teacher_user = User(username="enseignant.general.subjects", full_name="Enseignant Général", role="enseignant", active=True)
            teacher_user.set_password("Test#2026")
            teacher = Teacher(user=teacher_user, department=department, specialty="Matières communes")
            subjects = [
                Subject(name="Mathématiques", coefficient=3, category="Enseignements Généraux", department=department),
                Subject(name="EPS", coefficient=1, category="Enseignements Divers", department=department),
                Subject(name="Travail Manuel", coefficient=1, category="Enseignements Divers", department=department),
                Subject(name="Atelier Test", coefficient=2, category="Enseignements Professionnels Pratiques", department=department),
            ]
            db.session.add_all([section, department, school_class, censeur, teacher_user, teacher, *subjects])
            db.session.flush()
            courses = [Course(subject=subject, teacher=teacher, school_class=school_class) for subject in subjects]
            db.session.add_all(courses)
            db.session.flush()
            for course in courses:
                db.session.add(ScheduleEntry(course=course, day="Lundi", start_time="07:30", end_time="08:20", published=True))
                db.session.add(TeacherIndicator(teacher=teacher, course=course, term="Trimestre 1", hours_due=10, hours_done=8))
            db.session.commit()

            with app.test_client() as client:
                login = client.post("/login", data={"username": censeur.username, "password": "Test#2026"})
                assert login.status_code == 302
                page = client.get("/censeur/indicateurs?term=Trimestre+1")
                assert page.status_code == 200
                assert b"EPS" in page.data
                assert b"Travail Manuel" in page.data
                assert b"Atelier Test" not in page.data
                exported = client.get("/censeur/indicateurs/export.xlsx?term=Trimestre+1")
                assert exported.status_code == 200
                assert exported.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

            db.drop_all()

    print("CENSEUR_GENERAL_SUBJECTS_FEATURE_TEST_OK")


if __name__ == "__main__":
    main()
