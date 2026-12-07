import os
import tempfile


def main():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmp, 'censeur-stt-entrepreneurship.db')}"
        os.environ["LTT_ENV"] = "test"
        from app import app, db
        from models import Course, Department, Section, ScheduleEntry, SchoolClass, Subject, Teacher, TeacherIndicator, User

        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        with app.app_context():
            db.create_all()
            stt = Section(name="Sciences et Technologies du Tertiaire", code="STT")
            industrial = Section(name="Industrielle", code="IND")
            stt_department = Department(name="Département STT", code="STT-D", section=stt)
            industrial_department = Department(name="Département Industriel", code="IND-D", section=industrial)
            stt_class = SchoolClass(name="Classe STT", code="STT-1", level="1A", department=stt_department)
            industrial_class = SchoolClass(name="Classe Industrielle", code="IND-1", level="1A", department=industrial_department)
            censeur_stt = User(username="censeur.stt.entrepreneurship", full_name="Censeur STT", role="censeur", active=True, section=stt)
            censeur_stt.set_password("Test#2026")
            censeur_ind = User(username="censeur.ind.entrepreneurship", full_name="Censeur Industriel", role="censeur", active=True, section=industrial)
            censeur_ind.set_password("Test#2026")
            teacher_user = User(username="teacher.entrepreneurship", full_name="Enseignant Transversal", role="enseignant", active=True)
            teacher_user.set_password("Test#2026")
            teacher = Teacher(user=teacher_user, department=industrial_department)
            entrepreneurship = Subject(name="Entrepreneuriat", coefficient=1, department=industrial_department)
            social_life = Subject(name="Vie Sociale", coefficient=1, department=industrial_department)
            marketing = Subject(name="Marketing", coefficient=1, department=stt_department)
            db.session.add_all([stt, industrial, stt_department, industrial_department, stt_class, industrial_class,
                                censeur_stt, censeur_ind, teacher_user, teacher, entrepreneurship, social_life, marketing])
            db.session.flush()
            entrepreneurship_course = Course(subject=entrepreneurship, teacher=teacher, school_class=stt_class)
            social_life_course = Course(subject=social_life, teacher=teacher, school_class=stt_class)
            marketing_course = Course(subject=marketing, teacher=teacher, school_class=industrial_class)
            db.session.add_all([entrepreneurship_course, social_life_course, marketing_course])
            db.session.flush()
            for course in (entrepreneurship_course, social_life_course, marketing_course):
                db.session.add(ScheduleEntry(course=course, day="Lundi", start_time="07:30", end_time="08:20", published=True))
                db.session.add(TeacherIndicator(teacher=teacher, course=course, term="Trimestre 1", hours_due=10, hours_done=8))
            db.session.commit()

            with app.test_client() as client:
                login = client.post("/login", data={"username": censeur_stt.username, "password": "Test#2026"})
                assert login.status_code == 302
                stt_page = client.get("/censeur/indicateurs?term=Trimestre+1")
                assert stt_page.status_code == 200
                assert b"Entrepreneuriat" in stt_page.data
                assert b"Vie Sociale" in stt_page.data
                assert b"STT-1" in stt_page.data and b"IND-1" not in stt_page.data
                stt_subjects = client.get("/censeur/indicateurs?term=Trimestre+1&subject_ids=" + str(entrepreneurship.id))
                assert stt_subjects.status_code == 200
                stt_export = client.get("/censeur/indicateurs/export.xlsx?term=Trimestre+1")
                assert stt_export.status_code == 200 and stt_export.data[:2] == b"PK"

                client.get("/logout")
                login = client.post("/login", data={"username": censeur_ind.username, "password": "Test#2026"})
                assert login.status_code == 302
                industrial_page = client.get("/censeur/indicateurs?term=Trimestre+1")
                assert industrial_page.status_code == 200
                assert b"Marketing" in industrial_page.data
                assert b"IND-1" in industrial_page.data and b"STT-1" not in industrial_page.data

            db.drop_all()

    print("CENSEUR_STT_ENTREPRENEURSHIP_FEATURE_TEST_OK")


if __name__ == "__main__":
    main()
