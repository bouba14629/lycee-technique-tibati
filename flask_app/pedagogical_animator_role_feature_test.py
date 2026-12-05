import os
import sys

os.environ["DATABASE_URL"] = "sqlite:////tmp/ltt-pedagogical-animator-role.sqlite"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"

for module_name in [name for name in list(sys.modules) if name in {"app", "models", "utils", "directeur_routes", "censeur_routes"}]:
    del sys.modules[module_name]

from app import app
from models import Department, Section, Teacher, User, db


def make_user(username, role, section_id=None):
    item = User(username=username, full_name=username, role=role, active=True,
                section_id=section_id, must_change_password=False)
    item.set_password("Test#2026")
    return item


with app.app_context():
    db.drop_all()
    db.create_all()
    section = Section(name="Section Rôle Animateur", code="SRA")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Département Rôle Animateur", code="DRA", section_id=section.id)
    director = make_user("proviseur.role.animateur", "directeur")
    censeur = make_user("censeur.role.animateur", "censeur", section.id)
    teacher_user = make_user("enseignant.role.animateur", "enseignant")
    db.session.add_all([department, director, censeur, teacher_user])
    db.session.flush()
    teacher = Teacher(user_id=teacher_user.id, department_id=department.id, specialty="Électricité")
    db.session.add(teacher)
    db.session.commit()

    with app.test_client() as client:
        login = client.post("/login", data={"username": director.username, "password": "Test#2026"})
        assert login.status_code in (302, 303)
        new_page = client.get("/directeur/utilisateurs/nouveau")
        assert new_page.status_code == 200
        assert b"animateur_pedagogique" in new_page.data
        assert "Animateur Pédagogique".encode() in new_page.data
        assert teacher_user.full_name.encode() in new_page.data

        created = client.post("/directeur/utilisateurs/nouveau", data={
            "role": "animateur_pedagogique",
            "pedagogical_teacher_id": str(teacher.id),
            "email": "animateur.role@example.test",
            "phone": "690000001",
        }, follow_redirects=True)
        assert created.status_code == 200
        account = User.query.filter_by(role="animateur_pedagogique").one()
        assert account.full_name == teacher_user.full_name
        assert account.pedagogical_teacher_id == teacher.id
        assert account.section_id == section.id
        assert teacher_user.full_name.encode() in created.data
        animator_users_page = client.get("/directeur/utilisateurs?role=animateur_pedagogique")
        assert animator_users_page.status_code == 200
        assert "Animateurs Pédagogiques".encode() in animator_users_page.data
        assert account.full_name.encode() in animator_users_page.data

        client.get("/logout")
        account.must_change_password = False
        db.session.commit()
        login = client.post("/login", data={"username": account.username, "password": account.plain_password})
        assert login.status_code in (302, 303)
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert "Compte rattaché".encode() in dashboard.data

        client.get("/logout")
        login = client.post("/login", data={"username": censeur.username, "password": "Test#2026"})
        assert login.status_code in (302, 303)
        censeur_page = client.get("/censeur/animateurs-pedagogiques")
        assert censeur_page.status_code == 200
        assert teacher_user.full_name.encode() in censeur_page.data
        assert "Sélectionner un Animateur Pédagogique enregistré".encode() in censeur_page.data
        censeur_teachers = client.get("/directeur/utilisateurs?role=enseignant")
        assert censeur_teachers.status_code == 200
        assert account.full_name.encode() in censeur_teachers.data
        assert account.username.encode() in censeur_teachers.data
        assert account.plain_password.encode() in censeur_teachers.data

print("PEDAGOGICAL_ANIMATOR_ROLE_FEATURE_TEST_OK")
