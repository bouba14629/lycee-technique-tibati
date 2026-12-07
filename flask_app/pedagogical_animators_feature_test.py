import os
import sys

os.environ["DATABASE_URL"] = "sqlite:////tmp/ltt-pedagogical-animators.sqlite"
os.environ["LTT_ENV"] = "development"
os.environ["LTT_INITIAL_ADMIN_PASSWORD"] = "FoundateurTest#2026"

for module_name in [name for name in list(sys.modules) if name in {"app", "models", "utils", "directeur_routes", "censeur_routes"}]:
    del sys.modules[module_name]

from app import app
from models import Department, PedagogicalAnimator, Section, Subject, Teacher, User, db


def make_user(username, role, section_id=None):
    item = User(username=username, full_name=username, role=role, active=True, section_id=section_id)
    item.set_password("Test#2026")
    return item


with app.app_context():
    db.drop_all()
    db.create_all()
    section = Section(name="Section Animateurs", code="SA")
    db.session.add(section)
    db.session.flush()
    department = Department(name="Filière Animateurs", code="FA", section_id=section.id)
    db.session.add(department)
    db.session.flush()
    other_section = Section(name="Autre Section", code="AS")
    other_department = Department(name="Autre Filière", code="AF", section=other_section)
    db.session.add(other_section)
    db.session.add(other_department)
    db.session.flush()
    censeur = make_user("censeur.animateurs", "censeur", section.id)
    teacher_user = make_user("enseignant.animateur", "enseignant")
    other_teacher_user = make_user("enseignant.animateur2", "enseignant")
    animator_account = make_user("compte.animateur", "animateur_pedagogique", section.id)
    other_animator_account = make_user("compte.animateur2", "animateur_pedagogique", section.id)
    db.session.add_all([censeur, teacher_user, other_teacher_user, animator_account, other_animator_account])
    db.session.flush()
    teacher = Teacher(user_id=teacher_user.id, department_id=department.id)
    other_teacher = Teacher(user_id=other_teacher_user.id, department_id=department.id)
    db.session.add_all([teacher, other_teacher])
    db.session.flush()
    animator_account.pedagogical_teacher_id = teacher.id
    other_animator_account.pedagogical_teacher_id = other_teacher.id
    first = Subject(name="Anglais", coefficient=1, department_id=department.id)
    second = Subject(name="Mathématiques", coefficient=2, department_id=department.id)
    third = Subject(name="Physique", coefficient=2, department_id=department.id)
    establishment_subject = Subject(name="Matière Autre Section", coefficient=1, department_id=other_department.id)
    db.session.add_all([first, second, third, establishment_subject])
    db.session.commit()
    first_id, second_id, third_id, establishment_subject_id = first.id, second.id, third.id, establishment_subject.id

    with app.test_client() as client:
        login = client.post("/login", data={"username": "censeur.animateurs", "password": "Test#2026"})
        assert login.status_code in (302, 303)

        page = client.get("/censeur/animateurs-pedagogiques")
        assert page.status_code == 200
        assert b"Ajouter Un Animateur P\xc3\xa9dagogique" in page.data
        assert page.data.index(b"Anglais") < page.data.index(b"Math") < page.data.index(b"Physique")
        assert b"Mati\xc3\xa8re Autre Section" in page.data

        added = client.post("/censeur/animateurs-pedagogiques", data={
            "division": "Division des sciences",
            "teacher_id": str(animator_account.id),
            "subject_ids": [str(first_id), str(second_id), str(establishment_subject_id)],
        }, follow_redirects=True)
        assert added.status_code == 200
        animator = PedagogicalAnimator.query.one()
        assert {subject.id for subject in animator.subjects} == {first_id, second_id, establishment_subject_id}
        assert b"Division des sciences" in added.data

        edited = client.post(f"/censeur/animateurs-pedagogiques/{animator.id}/modifier", data={
            "division": "Division modifiée", "teacher_id": str(other_animator_account.id)
        }, follow_redirects=True)
        assert edited.status_code == 200
        assert animator.division == "Division modifiée"
        assert animator.teacher_id == other_teacher.id

        edit_page = client.get("/censeur/animateurs-pedagogiques")
        assert edit_page.status_code == 200
        assert b"Modifier les mati\xc3\xa8res" in edit_page.data
        assert b"Division modifi\xc3\xa9e" in edit_page.data
        assert other_animator_account.formal_name.encode("utf-8") in edit_page.data
        assert f'name="subject_ids" value="{second_id}" checked'.encode() in edit_page.data

        replaced = client.post(f"/censeur/animateurs-pedagogiques/{animator.id}/matieres/modifier", data={
            "subject_ids": [str(third_id)],
        }, follow_redirects=True)
        assert replaced.status_code == 200
        assert b"Les mati\xc3\xa8res de la Division P\xc3\xa9dagogique ont \xc3\xa9t\xc3\xa9 remplac\xc3\xa9es." in replaced.data
        assert {subject.id for subject in animator.subjects} == {third_id}

        client.post(f"/censeur/animateurs-pedagogiques/{animator.id}/matieres/{third_id}/ajouter")
        assert third_id in {subject.id for subject in animator.subjects}
        client.post(f"/censeur/animateurs-pedagogiques/{animator.id}/matieres/{second_id}/ajouter")
        assert {subject.id for subject in animator.subjects} == {third_id, second_id}

        deleted = client.post(f"/censeur/animateurs-pedagogiques/{animator.id}/supprimer", follow_redirects=True)
        assert deleted.status_code == 200
        assert PedagogicalAnimator.query.count() == 0

print("PEDAGOGICAL_ANIMATORS_FEATURE_TEST_OK")
