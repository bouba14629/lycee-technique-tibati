import random
import os
import json
import csv
import re
import unicodedata
import time
import base64
import zipfile
from io import BytesIO
from datetime import date, timedelta
from urllib.request import Request, urlopen
from flask import render_template, request, redirect, url_for, flash, session, abort
from werkzeug.datastructures import FileStorage
from app import app, db
from models import (
    User, Section, Department, SchoolClass, Subject, Teacher, Parent, Student, Grade,
    Room, Equipment, MaintenanceRequest, ScheduleEntry, Course, Reservation, ClassCouncilDecision,
    TuitionImportLog,
)
from utils import (roles_required, notify, user_scoped_department_ids, generate_account_password,
                   check_schedule_conflict, schedule_extra_hours, delete_student_with_dependencies,
                   annual_bulletin_data, current_school_year_label, get_current_school_year,
                   scheduled_courses_for_class, TERMS,
                   LEVEL_ORDER, REPEAT_IF_FAILURE_LEVELS)


ACCOUNT_HOURS_DUE_OPTIONS = (22, 25, 30, 44, 50, 60, 66, 75, 88, 90, 100, 110, 120, 125, 132, 150, 154, 176, 180, 190, 198, 210)


def _account_hours_due_value(raw_value, current=None):
    """Valide une nouvelle valeur tout en conservant une ancienne valeur existante."""
    if raw_value is None or str(raw_value).strip() == "":
        return current if current is not None else ACCOUNT_HOURS_DUE_OPTIONS[0]
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return None
    if value in ACCOUNT_HOURS_DUE_OPTIONS or (current is not None and value == current):
        return value
    return None


CLASS_LEVEL_LABELS = {
    "1A": "PREMIERE ANNEE",
    "2A": "DEUXIEME ANNEE",
    "3A": "TROISIEME ANNEE",
    "4A": "QUATRIEME ANNEE",
    "2nde": "SECONDE",
    "P": "PREMIERE",
    "Tle": "TERMINALE",
}
COUNCIL_CRITERIA_LEVELS = ("1A", "2A", "3A", "2nde")
_ADMISSION_RATES_CACHE = {"at": 0.0, "levels": (), "rates": {}}

DEFAULT_COUNCIL_CRITERIA = {
    "admission_min": 9,
    "admission_max": 20,
    "repeat_min": 6,
    "repeat_max": 8.99,
    "exclusion_min": 0,
    "exclusion_max": 5.99,
}


def normalize_import_header(value):
    """Uniformise les en-têtes de fichiers importés malgré les accents et variantes usuelles."""
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", without_accents.replace("_", " ").strip().lower())


def teacher_name_from_import_row(data):
    """Accepte un nom complet ou l’association de colonnes Nom et Prénom."""
    complete_name = data.get("nom complet") or data.get("noms et prenoms") or data.get("nom et prenom")
    if complete_name:
        return " ".join(str(complete_name).split())
    last_name = data.get("nom") or data.get("nom de famille") or data.get("noms") or ""
    first_name = data.get("prenom") or data.get("prenoms") or data.get("prenom(s)") or ""
    return " ".join(part for part in (str(last_name).strip(), str(first_name).strip()) if part)


def slugify(s):
    return s.lower().replace(" ", ".").replace("'", "")


def gen_username(full_name):
    base = slugify(full_name)
    uname = base
    i = 1
    while User.query.filter_by(username=uname).first():
        i += 1
        uname = f"{base}{i}"
    return uname


UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "uploads", "students")
ALLOWED_PHOTO_EXT = {"jpg", "jpeg", "png", "webp"}
MAX_GROUP_PHOTOS = 500
MAX_PHOTO_BYTES = 5 * 1024 * 1024


def save_student_photo(file_storage, matricule):
    """Enregistre une photo dans le stockage persistant WebDev ; renvoie son URL ou None."""
    if not file_storage or not file_storage.filename:
        return None
    ext = file_storage.filename.rsplit(".", 1)[-1].lower() if "." in file_storage.filename else ""
    if ext not in ALLOWED_PHOTO_EXT:
        return None
    file_bytes = file_storage.read()
    if not file_bytes:
        return None
    content_type = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[ext]
    upload_port = os.getenv("PORT", "3000")
    upload_request = Request(
        f"http://127.0.0.1:{upload_port}/api/ltt/media",
        data=file_bytes,
        method="POST",
        headers={
            "Content-Type": "application/octet-stream",
            "X-LTT-Internal-Token": os.getenv("JWT_SECRET", ""),
            "X-File-Name": f"{matricule}.{ext}",
            "X-File-Type": content_type,
        },
    )
    try:
        with urlopen(upload_request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))["url"]
    except Exception:
        return None


def _photo_import_key(value):
    """Normalise un matricule ou un nom de fichier pour l’association d’une photo."""
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", without_accents.lower())


def _safe_qr_path_part(value, fallback):
    """Nettoie un nom de classe/élève sans perdre les caractères lisibles."""
    cleaned = unicodedata.normalize("NFKC", str(value or "")).strip()
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def _qr_png_bytes(student):
    """Retourne les octets PNG du QR annuel utilisé dans les bulletins."""
    from bulletin_qr import bulletin_qr_data_uri

    data_uri = bulletin_qr_data_uri(student, "Annuel")
    if not data_uri or "," not in data_uri:
        return None
    try:
        return base64.b64decode(data_uri.split(",", 1)[1], validate=True)
    except (ValueError, TypeError):
        return None


@app.route("/eleves/photos/import", methods=["POST"])
@roles_required("directeur")
def students_photos_import():
    """Associe une sélection de photos aux élèves sans modifier leurs autres données."""
    photo_files = [item for item in request.files.getlist("photos") if item and item.filename]
    return_class_id = request.form.get("class_id", type=int)
    if not photo_files:
        flash("Veuillez sélectionner au moins une photo.", "warning")
        return redirect(url_for("students_list", class_id=return_class_id))
    if len(photo_files) > MAX_GROUP_PHOTOS:
        flash(f"La sélection contient trop de photos (maximum : {MAX_GROUP_PHOTOS}).", "danger")
        return redirect(url_for("students_list", class_id=return_class_id))

    students = Student.query.all()
    by_key = {}
    for student in students:
        for value in (student.matricule, student.full_name):
            key = _photo_import_key(value)
            if key and key not in by_key:
                by_key[key] = student
    matched = saved = skipped = invalid = 0
    unmatched_names = []
    names_seen = set()
    try:
        for uploaded_file in photo_files:
            filename = os.path.basename(uploaded_file.filename or "")
            ext = os.path.splitext(filename)[1].lower().lstrip(".")
            if ext not in ALLOWED_PHOTO_EXT:
                invalid += 1
                continue
            image_bytes = uploaded_file.read()
            if not image_bytes or len(image_bytes) > MAX_PHOTO_BYTES:
                invalid += 1
                continue
            stem = os.path.splitext(filename)[0]
            key = _photo_import_key(stem)
            if not key or key in names_seen:
                skipped += 1
                continue
            names_seen.add(key)
            student = by_key.get(key)
            if not student:
                unmatched_names.append(filename)
                skipped += 1
                continue
            matched += 1
            try:
                from PIL import Image
                with Image.open(BytesIO(image_bytes)) as image:
                    image.verify()
            except Exception:
                invalid += 1
                continue
            saved_photo = save_student_photo(
                FileStorage(stream=BytesIO(image_bytes), filename=filename), student.matricule)
            if saved_photo:
                student.photo = saved_photo
                saved += 1
            else:
                invalid += 1
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        flash(f"Sélection de photos invalide : {exc}.", "danger")
        return redirect(url_for("students_list", class_id=return_class_id))
    except Exception:
        db.session.rollback()
        flash("L’importation des photos a échoué ; aucune donnée élève n’a été modifiée.", "danger")
        return redirect(url_for("students_list", class_id=return_class_id))

    flash(f"Photos groupées : {saved} enregistrée(s), {matched - saved} reconnue(s) mais non enregistrée(s), "
          f"{skipped} ignorée(s), {invalid} invalide(s).", "success" if saved else "warning")
    if unmatched_names:
        details = "Photos dont le matricule ou le nom n’a pas été retrouvé :\n" + "\n".join(
            f"- {name}" for name in unmatched_names
        )
        flash(details, "photo_unmatched")
    return redirect(url_for("students_list", class_id=return_class_id))


# ----------------------------------------------------------- utilisateurs ---
@app.route("/directeur/utilisateurs")
@roles_required("directeur", "censeur", "chef_orientation", "conseiller_orientation")
def dir_users():
    from models import STAFF_GRADES
    role_filter = request.args.get("role", "enseignant")
    search = request.args.get("q", "").strip()
    q = User.query
    if role_filter:
        if role_filter == "enseignant" and session.get("role") == "censeur":
            q = q.filter(User.role.in_(("enseignant", "animateur_pedagogique")))
        else:
            q = q.filter_by(role=role_filter)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(User.full_name.ilike(like), User.username.ilike(like), User.email.ilike(like)))
    sort = request.args.get("sort", "full_name")
    sort_dir = request.args.get("dir", "asc")
    sort_col = {"full_name": User.full_name, "username": User.username, "role": User.role}.get(sort, User.full_name)
    sort_col = sort_col.desc() if sort_dir == "desc" else sort_col.asc()
    users = q.order_by(sort_col).all()
    is_director = session.get("role") == "directeur"
    sections = Section.query.order_by(Section.name).all() if is_director else []
    teachers = (Teacher.query.join(User, Teacher.user_id == User.id)
                .filter(User.role == "enseignant", User.active.is_(True))
                .order_by(User.full_name).all()) if is_director else []
    available_students = (Student.query.order_by(Student.last_name, Student.first_name).all()
                          if is_director and role_filter in ("", "parent") else [])
    return render_template("dir_users.html", users=users, role_filter=role_filter, search=search,
                            sort=sort, sort_dir=sort_dir,
                            sections=sections, staff_grades=STAFF_GRADES,
                            available_students=available_students, teachers=teachers,
                            hours_due_options=ACCOUNT_HOURS_DUE_OPTIONS)


@app.route("/directeur/utilisateurs/export.xlsx")
@roles_required("directeur", "censeur")
def dir_users_export():
    from flask import send_file
    from excel_utils import users_workbook
    role_filter = request.args.get("role", "")
    search = request.args.get("q", "").strip()
    q = User.query
    if role_filter:
        q = q.filter_by(role=role_filter)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(User.full_name.ilike(like), User.username.ilike(like), User.email.ilike(like)))
    users = q.order_by(User.role, User.full_name).all()
    from models import ROLE_LABELS
    title = f"LTT — {ROLE_LABELS.get(role_filter, 'Utilisateurs')}" if role_filter else "LTT — Tous les utilisateurs"
    wb_io = users_workbook(users, title, role_filter)
    filename = f"LTT_{role_filter or 'utilisateurs'}.xlsx"
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name=filename)


@app.route("/directeur/utilisateurs/nouveau", methods=["GET", "POST"])
@roles_required("directeur")
def dir_user_new():
    departments = Department.query.order_by(Department.name).all()
    sections = Section.query.order_by(Section.name).all()
    teachers = (Teacher.query.join(User, Teacher.user_id == User.id)
                .filter(User.role == "enseignant", User.active.is_(True))
                .order_by(User.full_name).all())
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        role = request.form.get("role")
        email = request.form.get("email", "").strip()
        phone = request.form.get("phone", "").strip()
        civility = request.form.get("civility", "").strip()
        section_id = request.form.get("section_id", type=int)
        grade = request.form.get("grade", "").strip()
        pedagogical_teacher_id = request.form.get("pedagogical_teacher_id", type=int)
        valid_roles = ("directeur", "censeur", "censeur_crm", "surveillant_general", "conseiller_orientation",
                       "chef_orientation", "chef_travaux", "chef_crm", "intendant", "chef_apps",
                       "animateur_pedagogique", "enseignant")
        pedagogical_teacher = None
        if role == "animateur_pedagogique":
            pedagogical_teacher = next((item for item in teachers if item.id == pedagogical_teacher_id), None)
            if not pedagogical_teacher:
                flash("Sélectionnez un enseignant existant pour le compte Animateur Pédagogique.", "warning")
                return redirect(url_for("dir_user_new"))
            full_name = pedagogical_teacher.user.full_name
        if not full_name or role not in valid_roles:
            flash("Nom complet et rôle valides requis (les élèves/parents sont créés via Inscription).", "warning")
            return redirect(url_for("dir_user_new"))
        if civility and civility not in {"Mme.", "M."}:
            flash("La civilité doit être Mme. ou M.", "warning")
            return redirect(url_for("dir_user_new"))
        hours_due = None
        if role in ("enseignant", "conseiller_orientation"):
            raw_hours_due = (request.form.get("hours_due_enseignant") if role == "enseignant"
                             else request.form.get("hours_due"))
            if raw_hours_due is None:
                raw_hours_due = (request.form.get("hours_due") if role == "enseignant"
                                 else request.form.get("hours_due_enseignant"))
            hours_due = _account_hours_due_value(raw_hours_due)
            if hours_due is None:
                flash("Les heures dues doivent être choisies parmi les valeurs proposées dans la liste.", "warning")
                return redirect(url_for("dir_user_new"))
        uname = gen_username(full_name)
        temp_pw = generate_account_password(full_name, role)
        u = User(username=uname, role=role, full_name=full_name, email=email, phone=phone, civility=civility or None,
                 must_change_password=True,
                 section_id=(pedagogical_teacher.department.section_id if role == "animateur_pedagogique" and pedagogical_teacher and pedagogical_teacher.department else section_id if role in ("censeur", "chef_orientation", "surveillant_general", "chef_travaux") else None),
                 pedagogical_teacher_id=pedagogical_teacher.id if pedagogical_teacher else None,
                 grade=grade if role != "enseignant" else None)
        u.set_password(temp_pw)
        db.session.add(u)
        db.session.flush()
        if role in ("enseignant", "conseiller_orientation"):
            dept_id = request.form.get("department_id", type=int)
            t = Teacher(user_id=u.id,
                        specialty=request.form.get("specialty", "Orientation Scolaire" if role == "conseiller_orientation" else ""),
                        department_id=dept_id if role == "enseignant" else None,
                        grade=grade,
                        hours_due=hours_due,
                        hire_date=date.today())
            db.session.add(t)
        db.session.commit()
        flash(f"Compte créé — identifiant : {uname} — mot de passe : {temp_pw}", "success")
        return redirect(url_for("dir_users"))
    return render_template("dir_user_new.html", departments=departments, sections=sections, teachers=teachers,
                           hours_due_options=ACCOUNT_HOURS_DUE_OPTIONS)


def _intendant_filter_context(values):
    """Construit le périmètre Section → Département → Classe de l'Intendant."""
    section_id = values.get("section_id", type=int)
    department_id = values.get("department_id", type=int)
    class_id = values.get("class_id", type=int)
    search = values.get("q", "").strip()

    sections = Section.query.order_by(Section.name).all()
    section_ids = {section.id for section in sections}
    if section_id not in section_ids:
        section_id = None
    departments_q = Department.query
    if section_id:
        departments_q = departments_q.filter(Department.section_id == section_id)
    departments = departments_q.order_by(Department.name).all()
    department_ids = {department.id for department in departments}
    if department_id not in department_ids:
        department_id = None
    classes_q = SchoolClass.query.join(Department)
    if section_id:
        classes_q = classes_q.filter(Department.section_id == section_id)
    if department_id:
        classes_q = classes_q.filter(SchoolClass.department_id == department_id)
    classes = classes_q.order_by(SchoolClass.name).all()
    class_ids = {school_class.id for school_class in classes}
    if class_id not in class_ids:
        class_id = None

    students_q = Student.query
    if class_id:
        students_q = students_q.filter(Student.class_id == class_id)
    elif class_ids:
        students_q = students_q.filter(Student.class_id.in_(class_ids))
    else:
        students_q = students_q.filter(db.false())
    if search:
        like = f"%{search}%"
        students_q = students_q.filter(db.or_(Student.first_name.ilike(like),
                                              Student.last_name.ilike(like),
                                              Student.matricule.ilike(like)))
    students_q = students_q.order_by(db.func.lower(Student.first_name),
                                     db.func.lower(Student.last_name), Student.id)
    return {"sections": sections, "departments": departments, "classes": classes,
            "students_q": students_q, "section_id": section_id,
            "department_id": department_id, "class_id": class_id, "search": search}


@app.route("/intendant/frais-scolarite", methods=["GET", "POST"])
@roles_required("intendant")
def intendant_tuition():
    """Suivi Section → Département → Classe du règlement des frais."""
    context = _intendant_filter_context(request.values)
    if request.method == "POST":
        paid_ids = {student_id for student_id in request.form.getlist("paid_student_ids", type=int)}
        for student in context["students_q"].all():
            student.school_fees_paid = student.id in paid_ids
        db.session.commit()
        flash("Le règlement des frais de scolarité a été mis à jour.", "success")
        return redirect(url_for("intendant_tuition", section_id=context["section_id"],
                                department_id=context["department_id"], class_id=context["class_id"],
                                q=context["search"]))
    students = context["students_q"].all()
    context["students"] = students
    context["paid_students"] = [student for student in students if student.school_fees_paid]
    context["import_logs"] = TuitionImportLog.query.order_by(TuitionImportLog.created_at.desc()).limit(20).all()
    context.pop("students_q")
    return render_template("intendant_tuition.html", **context)


def _tuition_import_matricules(file):
    """Lit un fichier de matricules et retourne son nom ainsi que les valeurs uniques candidates."""
    from import_utils import read_tabular_rows, get_value

    filename = (file.filename or "").strip()
    parsed_rows = read_tabular_rows(file)
    matricules = []
    for _line_number, row in parsed_rows:
        matricule = get_value(row, "Matricule", "Matricule scolaire", "Identifiant unique", "Identifiant")
        if matricule:
            matricules.append(matricule)
    if not matricules:
        raise ValueError("aucun matricule trouvé dans le fichier")
    return filename, matricules


@app.route("/intendant/frais-scolarite/import-matricules", methods=["POST"])
@roles_required("intendant")
def intendant_tuition_import_matricules():
    """Affiche un aperçu puis coche les élèves après confirmation explicite."""
    action = request.form.get("action", "preview")
    if action == "confirm":
        matricules = [value.strip() for value in request.form.getlist("matricules") if value.strip()]
        filename = request.form.get("source_filename", "matricules_import")[:255]
        students_by_matricule = {student.matricule.strip().casefold(): student for student in Student.query.all()}
        imported = set()
        marked_paid = already_paid = duplicates = 0
        unknown_matricules = []
        for matricule in matricules:
            key = matricule.casefold()
            if key in imported:
                duplicates += 1
                continue
            imported.add(key)
            student = students_by_matricule.get(key)
            if not student:
                unknown_matricules.append(matricule)
            elif student.school_fees_paid:
                already_paid += 1
            else:
                student.school_fees_paid = True
                marked_paid += 1
        log = TuitionImportLog(user_id=session["user_id"], filename=filename,
                               marked_paid=marked_paid, already_paid=already_paid,
                               unknown=len(unknown_matricules), duplicates=duplicates)
        db.session.add(log)
        db.session.commit()
        flash(f"{marked_paid} élève(s) marqué(s) comme payé(s). {already_paid} déjà payé(s).", "success")
        if unknown_matricules:
            sample = " ; ".join(unknown_matricules[:10])
            suffix = " …" if len(unknown_matricules) > 10 else ""
            flash(f"Matricule(s) non retrouvé(s) et ignoré(s) ({len(unknown_matricules)}) : {sample}{suffix}", "warning")
        if duplicates:
            flash(f"{duplicates} doublon(s) ignoré(s) dans le fichier.", "info")
        return redirect(url_for("intendant_tuition"))

    file = request.files.get("matricules_file")
    if not file or not file.filename:
        flash("Veuillez sélectionner un fichier CSV ou Excel contenant les matricules.", "warning")
        return redirect(url_for("intendant_tuition"))
    try:
        filename, matricules = _tuition_import_matricules(file)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("intendant_tuition"))
    students_by_matricule = {student.matricule.strip().casefold(): student for student in Student.query.all()}
    seen = set()
    preview = []
    for matricule in matricules:
        key = matricule.casefold()
        if key in seen:
            preview.append({"matricule": matricule, "status": "Doublon — ignoré"})
        elif key not in students_by_matricule:
            preview.append({"matricule": matricule, "status": "Introuvable — ignoré"})
        elif students_by_matricule[key].school_fees_paid:
            preview.append({"matricule": matricule, "status": "Déjà payé"})
        else:
            preview.append({"matricule": matricule, "status": "Sera marqué payé"})
        seen.add(key)
    context = _intendant_filter_context(request.values)
    students = context["students_q"].all()
    context.update(students=students, paid_students=[student for student in students if student.school_fees_paid],
                   import_logs=TuitionImportLog.query.order_by(TuitionImportLog.created_at.desc()).limit(20).all(),
                   import_preview=preview, import_filename=filename,
                   missing_matricules=[item["matricule"] for item in preview
                                       if item["status"].startswith("Introuvable")])
    context.pop("students_q")
    return render_template("intendant_tuition.html", **context)


@app.route("/intendant/frais-scolarite/modele.<format>")
@roles_required("intendant")
def intendant_tuition_template_download(format):
    """Télécharge un modèle CSV ou XLSX prêt à remplir avec les matricules."""
    from io import BytesIO
    from flask import send_file
    if format == "csv":
        content = "Matricule\nLTT100001\n"
        return send_file(BytesIO(content.encode("utf-8-sig")), as_attachment=True,
                         download_name="modele_matricules_paiement.csv", mimetype="text/csv")
    if format == "xlsx":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Matricules"
        sheet.append(["Matricule"])
        sheet.append(["LTT100001"])
        sheet.column_dimensions["A"].width = 24
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return send_file(output, as_attachment=True, download_name="modele_matricules_paiement.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    abort(404)


@app.route("/intendant/frais-scolarite/export.xlsx")
@roles_required("intendant")
def intendant_tuition_export():
    from flask import send_file
    from excel_utils import tuition_students_workbook
    context = _intendant_filter_context(request.args)
    students = context["students_q"].filter(Student.school_fees_paid == True).all()  # noqa: E712
    filters = {"section": next((item.name for item in context["sections"] if item.id == context["section_id"]), "Toutes"),
               "department": next((item.name for item in context["departments"] if item.id == context["department_id"]), "Tous"),
               "class": next((item.name for item in context["classes"] if item.id == context["class_id"]), "Toutes")}
    return send_file(tuition_students_workbook(students, filters),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="Eleves_frais_scolarite_payes.xlsx")


@app.route("/directeur/utilisateurs/import", methods=["POST"])
@roles_required("directeur")
def teachers_import():
    from openpyxl import load_workbook
    file = request.files.get("import_file")
    if not file or not file.filename:
        flash("Veuillez sélectionner un fichier Excel (.xlsx).", "warning")
        return redirect(url_for("dir_users"))
    filename = file.filename.lower()
    rows = []
    try:
        if filename.endswith(".csv"):
            raw_csv = file.read().decode("utf-8-sig")
            rows = list(csv.reader(raw_csv.splitlines()))
        elif filename.endswith(".xlsx"):
            wb = load_workbook(file, data_only=True)
            rows = list(wb.active.iter_rows(min_row=1, values_only=True))
        else:
            flash("Format non pris en charge — utilisez un fichier CSV ou XLSX.", "danger")
            return redirect(url_for("dir_users"))
    except UnicodeDecodeError:
        flash("Le fichier CSV doit être encodé en UTF-8.", "danger")
        return redirect(url_for("dir_users"))
    except Exception:
        flash("Fichier illisible — vérifiez le format CSV ou XLSX.", "danger")
        return redirect(url_for("dir_users"))
    if not rows:
        flash("Le fichier sélectionné est vide.", "warning")
        return redirect(url_for("dir_users"))

    depts_by_code = {d.code.strip().lower(): d for d in Department.query.all()}
    default_department = Department.query.get(request.form.get("department_id", type=int))
    created, skipped = 0, 0
    skipped_reasons = []

    header_row = [normalize_import_header(value) for value in rows[0]]
    for row in rows[1:]:
        if not any(row):
            continue
        data = dict(zip(header_row, row))
        full_name = teacher_name_from_import_row(data)
        if not full_name:
            skipped += 1
            skipped_reasons.append("Nom complet absent (utilisez « Nom complet » ou « Nom » et « Prénom »).")
            continue
        email = str(data.get("email") or "").strip()
        phone = str(data.get("telephone") or data.get("tel") or data.get("phone") or "").strip()
        dept_code = str(data.get("departement") or data.get("filiere") or "").strip()
        specialty = str(data.get("specialite") or data.get("matiere") or "").strip()
        grade = str(data.get("grade") or "").strip()
        raw_hours_due = data.get("heures dues")
        if raw_hours_due is None or str(raw_hours_due).strip() == "":
            raw_hours_due = data.get("heures")
        hours_due = _account_hours_due_value(raw_hours_due)
        if hours_due is None:
            skipped += 1
            skipped_reasons.append(f"Heures dues invalides pour {full_name} : choisissez une valeur proposée dans la liste.")
            continue
        dept = depts_by_code.get(dept_code.lower()) or default_department
        if dept_code and not dept:
            skipped += 1
            skipped_reasons.append(f"Département introuvable : « {dept_code} » ({full_name})")
            continue

        uname = gen_username(full_name)
        temp_pw = f"LTT{random.randint(1000,9999)}!"
        u = User(username=uname, role="enseignant", full_name=full_name, email=email, phone=phone,
                 must_change_password=True)
        u.set_password(temp_pw)
        db.session.add(u)
        db.session.flush()
        t = Teacher(user_id=u.id, specialty=specialty or (dept.name if dept else ""),
                    department_id=dept.id if dept else None, grade=grade,
                    hours_due=hours_due, hire_date=date.today())
        db.session.add(t)
        created += 1

    db.session.commit()
    msg = f"{created} enseignant(s) importé(s) avec succès."
    if skipped:
        msg += f" {skipped} ligne(s) ignorée(s)."
    flash(msg, "success" if created else "warning")
    if skipped_reasons:
        flash(" · ".join(skipped_reasons[:5]) + (" …" if len(skipped_reasons) > 5 else ""), "warning")
    return redirect(url_for("dir_users"))


@app.route("/directeur/utilisateurs/<int:user_id>/basculer")
@roles_required("directeur")
def dir_user_toggle(user_id):
    u = User.query.get_or_404(user_id)
    u.active = not u.active
    db.session.commit()
    flash(f"Compte {u.username} {'activé' if u.active else 'désactivé'}.", "info")
    return redirect(url_for("dir_users"))


@app.route("/directeur/utilisateurs/<int:user_id>/reinitialiser", methods=["POST"])
@roles_required("directeur")
def dir_user_reset(user_id):
    u = User.query.get_or_404(user_id)
    temp_pw = generate_account_password(u.full_name, u.role)
    u.set_password(temp_pw)
    u.must_change_password = True
    db.session.commit()
    flash(f"Nouveau mot de passe temporaire généré pour {u.username} : {temp_pw}. L’utilisateur devra le remplacer à sa prochaine connexion.", "success")
    return redirect(url_for("dir_users"))


@app.route("/directeur/utilisateurs/<int:user_id>/modifier", methods=["POST"])
@roles_required("directeur")
def dir_user_edit(user_id):
    u = User.query.get_or_404(user_id)
    hours_due = None
    if u.role in ("enseignant", "conseiller_orientation"):
        current_hours_due = u.teacher_profile.hours_due if u.teacher_profile else None
        hours_due = _account_hours_due_value(request.form.get("hours_due"), current=current_hours_due)
        if hours_due is None:
            flash("Les heures dues doivent être choisies parmi les valeurs proposées dans la liste.", "warning")
            return redirect(url_for("dir_users", role=request.form.get("role_filter", u.role)))
    if u.role == "eleve" and u.student_profile:
        first_name = request.form.get("first_name", u.student_profile.first_name).strip()
        last_name = request.form.get("last_name", u.student_profile.last_name).replace(".", "").strip()
        if not first_name:
            flash("Le prénom de l’élève est obligatoire. Le nom est facultatif.", "warning")
            return redirect(url_for("dir_users", role="eleve"))
    u.full_name = request.form.get("full_name", u.full_name).strip()
    u.email = request.form.get("email", u.email or "").strip()
    u.phone = request.form.get("phone", u.phone or "").strip()
    if u.role == "animateur_pedagogique":
        teachers = (Teacher.query.join(User, Teacher.user_id == User.id)
                    .filter(User.role == "enseignant", User.active.is_(True)).all())
        selected_teacher = next((item for item in teachers if item.id == request.form.get("pedagogical_teacher_id", type=int)), None)
        if not selected_teacher:
            flash("Sélectionnez un enseignant existant pour le compte Animateur Pédagogique.", "warning")
            return redirect(url_for("dir_users", role=request.form.get("role_filter", "")))
        u.pedagogical_teacher_id = selected_teacher.id
        u.full_name = selected_teacher.user.full_name
    section_id = request.form.get("section_id", type=int)
    if u.role in ("censeur", "surveillant_general", "chef_travaux"):
        u.section_id = section_id
    grade = request.form.get("grade", "")
    if u.role in ("enseignant", "conseiller_orientation"):
        teacher = u.teacher_profile
        if teacher is None and u.role == "conseiller_orientation":
            teacher = Teacher(user_id=u.id, specialty="Orientation Scolaire", hire_date=date.today())
            db.session.add(teacher)
        if teacher:
            teacher.specialty = request.form.get("specialty", teacher.specialty)
            teacher.grade = grade
            teacher.hours_due = hours_due
    elif u.role == "parent" and u.parent_profile:
        u.parent_profile.phone = request.form.get("phone", u.parent_profile.phone or "").strip()
        u.parent_profile.profession = request.form.get("profession", u.parent_profile.profession or "").strip()
        for student_id in request.form.getlist("student_ids", type=int):
            student = Student.query.get(student_id)
            if student and student not in u.parent_profile.children:
                u.parent_profile.children.append(student)
    elif u.role == "eleve" and u.student_profile:
        student = u.student_profile
        student.first_name = first_name
        student.last_name = last_name
        student.address = request.form.get("address", student.address or "").strip()
        student.birth_place = request.form.get("birth_place", student.birth_place or "").strip()
        student.sex = request.form.get("sex", student.sex or "") or None
        raw_dob = request.form.get("dob", "").strip()
        if raw_dob:
            try:
                student.dob = date.fromisoformat(raw_dob)
            except ValueError:
                flash("Date de naissance invalide.", "warning")
                return redirect(url_for("dir_users", role="eleve"))
        u.full_name = f"{student.first_name} {student.last_name}".strip()
    elif grade:
        u.grade = grade
    new_pw = request.form.get("new_password", "").strip()
    if new_pw:
        u.set_password(new_pw)
        u.must_change_password = False
    db.session.commit()
    flash(f"Compte {u.username} modifié.", "success")
    return redirect(url_for("dir_users", role=request.form.get("role_filter", "")))


@app.route("/directeur/utilisateurs/<int:user_id>/supprimer")
@roles_required("directeur")
def dir_user_delete(user_id):
    u = User.query.get_or_404(user_id)
    if u.role in ("eleve", "parent"):
        flash("Utilisez la fiche de l'élève pour supprimer un compte élève ou parent.", "warning")
        return redirect(url_for("dir_users", role=u.role))
    if u.role == "directeur" and User.query.filter_by(role="directeur").count() <= 1:
        flash("Impossible de supprimer le dernier compte Proviseur.", "danger")
        return redirect(url_for("dir_users"))
    if u.id == session.get("user_id"):
        flash("Vous ne pouvez pas supprimer votre propre compte.", "danger")
        return redirect(url_for("dir_users"))
    uname = u.username
    if u.teacher_profile:
        from models import TeacherIndicator, CustomIndicatorValue, Availability
        teacher = u.teacher_profile
        course_ids = [course.id for course in teacher.courses]
        if course_ids:
            # Nettoyer explicitement toutes les dépendances avant de supprimer
            # les cours, y compris les créneaux déjà programmés. Les suppressions
            # bulk SQL ne déclenchent pas les cascades ORM de Course.
            ScheduleEntry.query.filter(ScheduleEntry.course_id.in_(course_ids)).delete(synchronize_session=False)
            Grade.query.filter(Grade.course_id.in_(course_ids)).delete(synchronize_session=False)
            Attendance.query.filter(Attendance.course_id.in_(course_ids)).delete(synchronize_session=False)
            CustomIndicatorValue.query.filter(CustomIndicatorValue.course_id.in_(course_ids)).delete(synchronize_session=False)
            TeacherIndicator.query.filter(TeacherIndicator.course_id.in_(course_ids)).delete(synchronize_session=False)
            PlannedAssessment.query.filter(PlannedAssessment.course_id.in_(course_ids)).delete(synchronize_session=False)
            Course.query.filter(Course.id.in_(course_ids)).delete(synchronize_session=False)
        Availability.query.filter_by(teacher_id=teacher.id).delete(synchronize_session=False)
        TeacherIndicator.query.filter_by(teacher_id=teacher.id).delete(synchronize_session=False)
        db.session.delete(teacher)
    db.session.delete(u)
    db.session.commit()
    flash(f"Compte « {uname} » supprimé.", "info")
    return redirect(url_for("dir_users"))


# -------------------------------------------------------- inscription élèves ---
@app.route("/parents/nouveau", methods=["GET", "POST"])
@roles_required("directeur", "conseiller_orientation", "chef_orientation")
def parent_new():
    search = request.args.get("q", "").strip()
    students = []
    if search:
        like = f"%{search}%"
        students = (Student.query.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like),
                                                  Student.matricule.ilike(like)))
                    .order_by(Student.last_name).limit(20).all())
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip()
        profession = request.form.get("profession", "").strip()
        student_ids = request.form.getlist("student_ids", type=int)
        if not full_name or not student_ids:
            flash("Nom du parent et au moins un enfant sont obligatoires.", "warning")
            return redirect(url_for("parent_new"))
        uname = gen_username(full_name)
        temp_pw = "0000"
        pu = User(username=uname, role="parent", full_name=full_name, phone=phone,
                  must_change_password=True)
        pu.set_password(temp_pw)
        db.session.add(pu)
        db.session.flush()
        pp = Parent(user_id=pu.id, phone=phone, profession=profession)
        db.session.add(pp)
        db.session.flush()
        for sid in student_ids:
            st = Student.query.get(sid)
            if st:
                pp.children.append(st)
        db.session.commit()
        flash(f"Compte parent créé — identifiant : {uname} — mot de passe : {temp_pw}", "success")
        return redirect(url_for("dir_users", role="parent"))
    return render_template("parent_new.html", search=search, students=students)


@app.route("/eleves/inscription", methods=["GET", "POST"])
@roles_required("directeur")
def student_enroll():
    classes = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level).all()
    existing_parents = Parent.query.join(User).order_by(User.full_name).all()
    return_class_id = request.values.get("return_class_id", type=int)
    if return_class_id and not SchoolClass.query.get(return_class_id):
        return_class_id = None
    if request.method == "POST":
        first = request.form.get("first_name", "").strip()
        last = request.form.get("last_name", "").replace(".", "").strip()
        matricule = request.form.get("matricule", "").strip().upper()
        sex = request.form.get("sex")
        dob = request.form.get("dob")
        address = request.form.get("birth_place", "").strip()
        class_id = request.form.get("class_id", type=int)
        existing_parent_id = request.form.get("existing_parent_id", type=int)
        parent_name = request.form.get("parent_name", "").strip()
        parent_phone = request.form.get("parent_phone", "").strip()
        parent_profession = request.form.get("parent_profession", "").strip()
        reinscription = request.form.get("status") == "Réinscrit"
        is_repeater = request.form.get("is_repeater") == "1"

        if not (first and matricule and class_id):
            flash("Prénom, matricule et classe sont obligatoires. Le nom est facultatif.", "warning")
            return redirect(url_for("student_enroll", return_class_id=return_class_id))
        if len(matricule) > 30:
            flash("Le matricule ne peut pas dépasser 30 caractères.", "warning")
            return redirect(url_for("student_enroll", return_class_id=return_class_id))
        if Student.query.filter_by(matricule=matricule).first():
            flash(f"Le matricule « {matricule} » est déjà utilisé par un autre élève.", "danger")
            return redirect(url_for("student_enroll", return_class_id=return_class_id))

        # Compte de connexion de l'élève — exclusif, pour qu'il consulte uniquement ses propres informations
        full_name = f"{first} {last}".strip()
        student_uname = gen_username(full_name)
        student_temp_pw = "0000"
        su = User(username=student_uname, role="eleve", full_name=full_name,
                  must_change_password=True)
        su.set_password(student_temp_pw)
        db.session.add(su)
        db.session.flush()

        student = Student(user_id=su.id, matricule=matricule, first_name=first, last_name=last, sex=sex,
                           dob=date.fromisoformat(dob) if dob else None, birth_place=address,
                           class_id=class_id, status="Réinscrit" if reinscription else "Inscrit",
                           is_repeater=is_repeater)
        db.session.add(student)
        db.session.flush()
        photo_file = request.files.get("photo")
        photo_name = save_student_photo(photo_file, matricule)
        if photo_name:
            student.photo = photo_name
            db.session.commit()

        msg = (f"Élève {student.full_name} inscrit (matricule {matricule}). "
               f"Compte élève : {student_uname} / {student_temp_pw}")

        if existing_parent_id:
            existing_parent = Parent.query.get(existing_parent_id)
            if existing_parent:
                existing_parent.children.append(student)
                msg += f" — Rattaché au compte parent existant : {existing_parent.user.username}"
        elif parent_name:
            uname = gen_username(parent_name)
            temp_pw = "0000"
            pu = User(username=uname, role="parent", full_name=parent_name,
                      must_change_password=True)
            pu.set_password(temp_pw)
            db.session.add(pu)
            db.session.flush()
            pp = Parent(user_id=pu.id, phone=parent_phone, profession=parent_profession)
            db.session.add(pp)
            db.session.flush()
            pp.children.append(student)
            msg += f" — Compte parent : {uname} / {temp_pw}"

        db.session.commit()
        flash(msg, "success")
        return redirect(url_for("students_list", class_id=return_class_id))
    return render_template("student_enroll.html", classes=classes, existing_parents=existing_parents,
                           return_class_id=return_class_id)


@app.route("/eleves/import", methods=["POST"])
@roles_required("directeur")
def students_import():
    from openpyxl import load_workbook
    file = request.files.get("import_file")
    if not file or not file.filename:
        flash("Veuillez sélectionner un fichier Excel (.xlsx).", "warning")
        return redirect(url_for("student_enroll"))
    try:
        wb = load_workbook(file, data_only=True)
    except Exception:
        flash("Fichier illisible — assurez-vous qu'il s'agit bien d'un fichier .xlsx.", "danger")
        return redirect(url_for("student_enroll"))
    ws = wb.active

    classes_by_name = {c.name.strip().lower(): c for c in SchoolClass.query.all()}
    created, skipped = 0, 0
    skipped_reasons = []
    year_prefix = date.today().year

    header_row = None
    for row in ws.iter_rows(min_row=1, values_only=True):
        if header_row is None:
            header_row = [str(v).strip().lower() if v else "" for v in row]
            continue
        if not any(row):
            continue
        data = dict(zip(header_row, row))
        full_name = str(data.get("nom complet") or "").strip()
        class_name = str(data.get("classe") or "").strip()
        if not full_name or not class_name:
            skipped += 1
            continue
        cls = classes_by_name.get(class_name.lower())
        if not cls:
            skipped += 1
            skipped_reasons.append(f"Classe introuvable : « {class_name} » ({full_name})")
            continue
        parts = full_name.split(" ", 1)
        first, last = (parts[0], parts[1]) if len(parts) > 1 else (parts[0], "")
        sexe = str(data.get("sexe") or "").strip().upper()[:1] or None
        adresse = str(data.get("lieu de naissance") or data.get("adresse") or "").strip()
        matricule = f"LTT{year_prefix}{random.randint(1000,9999)}"
        while Student.query.filter_by(matricule=matricule).first():
            matricule = f"LTT{year_prefix}{random.randint(1000,9999)}"

        student_uname = gen_username(full_name)
        student_temp_pw = "0000"
        su = User(username=student_uname, role="eleve", full_name=full_name, must_change_password=True)
        su.set_password(student_temp_pw)
        db.session.add(su)
        db.session.flush()
        student = Student(user_id=su.id, matricule=matricule, first_name=first, last_name=last,
                           sex=sexe, address=adresse, class_id=cls.id, status="Inscrit")
        db.session.add(student)
        created += 1

    db.session.commit()
    msg = f"{created} élève(s) importé(s) avec succès."
    if skipped:
        msg += f" {skipped} ligne(s) ignorée(s) (classe introuvable ou données manquantes)."
    flash(msg, "success" if created else "warning")
    if skipped_reasons:
        flash(" · ".join(skipped_reasons[:5]) + (" …" if len(skipped_reasons) > 5 else ""), "warning")
    return redirect(url_for("students_list"))


def _teacher_class_ids():
    """Classes où l'enseignant connecté intervient (pour restreindre sa vue des élèves)."""
    user = User.query.get(session["user_id"])
    teacher = user.teacher_profile if user else None
    if not teacher:
        return set()
    return {c.class_id for c in teacher.courses}


def _assert_student_card_access(student):
    """Applique le périmètre élève déjà utilisé par le dossier aux cartes scolaires."""
    from utils import user_scoped_class_ids
    user = User.query.get(session["user_id"])
    if session.get("role") == "enseignant" and student.class_id not in _teacher_class_ids():
        abort(403)
    if session.get("role") == "surveillant_general":
        allowed_ids = user_scoped_class_ids(user)
        if allowed_ids is not None and student.class_id not in allowed_ids:
            abort(403)


@app.route("/eleves")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def students_list():
    from utils import user_scoped_class_ids
    class_id = request.args.get("class_id", type=int)
    search = request.args.get("q", "").strip()
    q = Student.query
    classes = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level).all()
    user = User.query.get(session["user_id"])
    if session.get("role") == "enseignant":
        allowed_ids = _teacher_class_ids()
        classes = [c for c in classes if c.id in allowed_ids]
        q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    elif session.get("role") == "surveillant_general":
        allowed_ids = user_scoped_class_ids(user)
        if allowed_ids is not None:
            classes = [c for c in classes if c.id in allowed_ids]
            q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    if class_id:
        q = q.filter_by(class_id=class_id)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like), Student.matricule.ilike(like)))
    sort = request.args.get("sort", "last_name")
    sort_dir = request.args.get("dir", "asc")
    if session.get("role") == "directeur":
        sort = "first_name"
        sort_dir = "asc"
    if sort == "first_name" and sort_dir == "asc":
        students = q.order_by(db.func.lower(Student.first_name), db.func.lower(Student.last_name)).all()
    elif sort == "last_name" and sort_dir == "asc":
        students = q.order_by(db.func.lower(Student.last_name), db.func.lower(Student.first_name)).all()
    else:
        sort_col = {"last_name": Student.last_name, "matricule": Student.matricule,
                    "dob": Student.dob, "birth_place": Student.birth_place}.get(sort, Student.last_name)
        sort_col = sort_col.desc() if sort_dir == "desc" else sort_col.asc()
        students = q.order_by(sort_col).all()
    return render_template("students_list.html", students=students, classes=classes, class_id=class_id,
                            search=search, sort=sort, sort_dir=sort_dir)


@app.route("/eleves/export.xlsx")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def students_export():
    from flask import send_file
    from excel_utils import students_workbook
    class_id = request.args.get("class_id", type=int)
    search = request.args.get("q", "").strip()
    q = Student.query
    if session.get("role") == "enseignant":
        allowed_ids = _teacher_class_ids()
        q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    if class_id:
        q = q.filter_by(class_id=class_id)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like), Student.matricule.ilike(like)))
    students = q.order_by(db.func.lower(Student.last_name), db.func.lower(Student.first_name)).all()
    class_ids = {student.class_id for student in students if student.class_id is not None}
    class_counts = {}
    if class_ids:
        class_counts = dict(
            db.session.query(Student.class_id, db.func.count(Student.id))
            .filter(Student.class_id.in_(class_ids))
            .group_by(Student.class_id)
            .all()
        )
    wb_io = students_workbook(students, "LYCÉE TECHNIQUE DE TIBATI — LISTE DES ÉLÈVES", class_counts)
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name="LTT_eleves.xlsx")


@app.route("/eleves/<int:student_id>/qr-annuel.png")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def student_annual_qr_download(student_id):
    from flask import send_file
    from utils import user_scoped_class_ids

    student = Student.query.get_or_404(student_id)
    user = User.query.get(session["user_id"])
    if session.get("role") == "enseignant" and student.class_id not in _teacher_class_ids():
        abort(403)
    if session.get("role") == "surveillant_general":
        allowed_ids = user_scoped_class_ids(user)
        if allowed_ids is not None and student.class_id not in allowed_ids:
            abort(403)
    qr_bytes = _qr_png_bytes(student)
    if not qr_bytes:
        abort(404)
    filename = f"{_safe_qr_path_part(student.full_name, student.matricule)}.png"
    return send_file(BytesIO(qr_bytes), mimetype="image/png", as_attachment=True, download_name=filename)


@app.route("/eleves/qr-annuels.zip")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def students_annual_qr_zip():
    from flask import send_file
    from utils import user_scoped_class_ids

    class_id = request.args.get("class_id", type=int)
    search = request.args.get("q", "").strip()
    q = Student.query
    user = User.query.get(session["user_id"])
    if session.get("role") == "enseignant":
        allowed_ids = _teacher_class_ids()
        q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    elif session.get("role") == "surveillant_general":
        allowed_ids = user_scoped_class_ids(user)
        if allowed_ids is not None:
            q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    if class_id:
        q = q.filter_by(class_id=class_id)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like), Student.matricule.ilike(like)))
    students = q.order_by(db.func.lower(Student.last_name), db.func.lower(Student.first_name)).all()

    output = BytesIO()
    used_paths = set()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for student in students:
            qr_bytes = _qr_png_bytes(student)
            if not qr_bytes:
                continue
            class_name = _safe_qr_path_part(
                student.school_class.name if student.school_class else "Classe non renseignée",
                "Classe_non_renseignee",
            )
            student_name = _safe_qr_path_part(student.full_name, student.matricule)
            archive_path = f"{class_name}/{student_name}.png"
            if archive_path in used_paths:
                archive_path = f"{class_name}/{student_name} - {student.matricule}.png"
            used_paths.add(archive_path)
            archive.writestr(archive_path, qr_bytes)
    output.seek(0)
    return send_file(output, mimetype="application/zip", as_attachment=True, download_name="LTT_QR_annuels.zip")


@app.route("/eleves/export.pdf")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def students_export_pdf():
    from flask import send_file, abort
    from pdf_utils import render_pdf
    class_id = request.args.get("class_id", type=int)
    search = request.args.get("q", "").strip()
    q = Student.query
    if session.get("role") == "enseignant":
        allowed_ids = _teacher_class_ids()
        q = q.filter(Student.class_id.in_(allowed_ids)) if allowed_ids else q.filter(db.false())
    if class_id:
        q = q.filter_by(class_id=class_id)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like), Student.matricule.ilike(like)))
    students = q.order_by(db.func.lower(Student.last_name), db.func.lower(Student.first_name)).all()
    pdf = render_pdf("pdf/students_list_pdf.html", students=students)
    if not pdf:
        abort(500)
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name="LTT_eleves.pdf")


@app.route("/eleves/<int:student_id>")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def student_detail(student_id):
    from utils import general_average, subject_averages, user_scoped_class_ids
    student = Student.query.get_or_404(student_id)
    classes = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level, SchoolClass.name).all()
    return_class_id = request.args.get("return_class_id", type=int)
    if return_class_id and not SchoolClass.query.get(return_class_id):
        return_class_id = None
    user = User.query.get(session["user_id"])
    if session.get("role") == "enseignant" and student.class_id not in _teacher_class_ids():
        abort(403)
    if session.get("role") == "surveillant_general":
        allowed_ids = user_scoped_class_ids(user)
        if allowed_ids is not None and student.class_id not in allowed_ids:
            abort(403)
    avg = general_average(student.id)
    subj_avgs = subject_averages(student.id)
    return render_template("student_detail.html", student=student, classes=classes, avg=avg,
                           subj_avgs=subj_avgs, return_class_id=return_class_id)


@app.route("/eleves/<int:student_id>/certificat-scolarite")
@roles_required("directeur")
def director_student_schooling_certificate(student_id):
    """Télécharge le certificat officiel personnalisé depuis le dossier Proviseur."""
    from flask import send_file
    from certificate_utils import render_schooling_certificate

    student = Student.query.get_or_404(student_id)
    principal = User.query.get(session["user_id"])
    pdf = render_schooling_certificate(
        student,
        get_current_school_year(),
        principal_name=principal.full_name if principal else "",
    )
    filename = f"Certificat_de_scolarite_{student.matricule or student.id}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/eleves/<int:student_id>/carte")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def student_card_preview(student_id):
    from app import student_photo_url
    from student_card_utils import card_qr_data_uri, card_school_year, card_validity
    student = Student.query.get_or_404(student_id)
    _assert_student_card_access(student)
    return render_template("student_card.html", student=student, photo_url=student_photo_url(student.photo),
                           qr_data_uri=card_qr_data_uri(student), school_year=card_school_year(student),
                           validity=card_validity(student))


@app.route("/eleves/<int:student_id>/carte/telecharger.pdf")
@roles_required("directeur", "censeur", "surveillant_general", "conseiller_orientation", "enseignant")
def student_card_pdf(student_id):
    from flask import send_file
    from app import LTT_ASSETS
    from pdf_utils import pdf_asset, render_pdf
    from student_card_utils import card_qr_file, card_school_year, card_validity
    student = Student.query.get_or_404(student_id)
    _assert_student_card_access(student)
    storage_photo = student.photo if student.photo and student.photo.startswith("/manus-storage/") else LTT_ASSETS["img/avatar_placeholder.png"]
    photo_path = pdf_asset(("img", "avatar_placeholder.png"), storage_photo)
    logo_path = pdf_asset(("img", "logo.png"), LTT_ASSETS["img/logo.png"])
    photo_path = photo_path if os.path.exists(photo_path) else None
    logo_path = logo_path if os.path.exists(logo_path) else None
    pdf = render_pdf("pdf/student_card_pdf.html", student=student, photo_path=photo_path, logo_path=logo_path,
                     qr_path=card_qr_file(student), school_year=card_school_year(student), validity=card_validity(student))
    if not pdf:
        abort(500)
    filename = f"Carte_scolaire_{student.matricule}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/cartes-scolaires/verifier/<token>")
def student_card_verify(token):
    from student_card_utils import validate_card_token, card_school_year, card_validity
    payload = validate_card_token(token)
    student = Student.query.get(payload["student_id"]) if payload else None
    valid = bool(student and student.status in {"Inscrit", "Réinscrit"} and payload["school_year"] == card_school_year(student))
    return render_template("student_card_verify.html", valid=valid, student=student if valid else None,
                           school_year=card_school_year(student) if valid else None,
                           validity=card_validity(student) if valid else None)


@app.route("/eleves/<int:student_id>/modifier", methods=["POST"])
@roles_required("directeur")
def student_edit(student_id):
    student = Student.query.get_or_404(student_id)
    return_class_id = request.form.get("return_class_id", type=int)
    if return_class_id and not SchoolClass.query.get(return_class_id):
        return_class_id = None
    first_name = request.form.get("first_name", student.first_name).strip()
    last_name = request.form.get("last_name", student.last_name).replace(".", "").strip()
    if not first_name:
        flash("Le prénom de l’élève est obligatoire. Le nom est facultatif.", "warning")
        return redirect(url_for("student_detail", student_id=student.id,
                                return_class_id=return_class_id))
    student.first_name = first_name
    student.last_name = last_name
    student.sex = request.form.get("sex", student.sex)
    if "dob" in request.form:
        raw_dob = request.form.get("dob", "").strip()
        try:
            student.dob = date.fromisoformat(raw_dob) if raw_dob else None
        except ValueError:
            flash("La date de naissance est invalide. Utilisez le format JJ/MM/AAAA ou AAAA-MM-JJ.", "danger")
            return redirect(url_for("student_detail", student_id=student.id,
                                    return_class_id=return_class_id))
    student.birth_place = request.form.get("birth_place", student.birth_place)
    student.is_repeater = request.form.get("is_repeater") == "1"
    new_matricule = request.form.get("matricule", "").strip()
    if new_matricule and new_matricule != student.matricule:
        if Student.query.filter(Student.matricule == new_matricule, Student.id != student.id).first():
            flash(f"Le matricule « {new_matricule} » est déjà utilisé par un autre élève.", "danger")
            return redirect(url_for("student_detail", student_id=student.id,
                                    return_class_id=return_class_id))
        student.matricule = new_matricule
    class_id = request.form.get("class_id", type=int)
    if class_id:
        student.class_id = class_id
    photo_file = request.files.get("photo")
    photo_name = save_student_photo(photo_file, student.matricule)
    if photo_name:
        student.photo = photo_name
    new_pw = request.form.get("new_password", "").strip()
    if new_pw and student.user:
        student.user.set_password(new_pw)
        student.user.must_change_password = False
    if student.user:
        student.user.full_name = f"{student.first_name} {student.last_name}".strip()
    db.session.commit()
    flash("Fiche élève modifiée.", "success")
    if return_class_id:
        return redirect(url_for("students_list", class_id=return_class_id))
    return redirect(url_for("student_detail", student_id=student.id))


@app.route("/eleves/<int:student_id>/supprimer")
@roles_required("directeur")
def student_delete(student_id):
    student = Student.query.get_or_404(student_id)
    return_class_id = request.args.get("return_class_id", type=int)
    if return_class_id and not SchoolClass.query.get(return_class_id):
        return_class_id = None
    name = student.full_name
    delete_student_with_dependencies(student)
    db.session.commit()
    flash(f"Élève « {name} » et toutes ses données ont été supprimés.", "info")
    return redirect(url_for("students_list", class_id=return_class_id))


@app.route("/eleves/<int:student_id>/sanction", methods=["POST"])
@roles_required("surveillant_general")
def student_sanction(student_id):
    from models import Sanction
    from utils import user_scoped_class_ids
    student = Student.query.get_or_404(student_id)
    user = User.query.get(session["user_id"])
    allowed_ids = user_scoped_class_ids(user)
    if allowed_ids is not None and student.class_id not in allowed_ids:
        abort(403)
    db.session.add(Sanction(student_id=student.id, type=request.form.get("type"),
                             description=request.form.get("description", ""),
                             date=date.today(), issued_by_id=session["user_id"]))
    if student.user_id:
        notify(student.user_id, f"Une sanction a été enregistrée dans votre dossier ({request.form.get('type')}).")
    for p in student.parents:
        notify(p.user_id, f"Une sanction a été enregistrée pour {student.full_name} ({request.form.get('type')}).")
    db.session.commit()
    flash("Sanction enregistrée.", "info")
    return redirect(url_for("student_detail", student_id=student.id))


@app.route("/eleves/<int:student_id>/recompense", methods=["POST"])
@roles_required("surveillant_general")
def student_reward(student_id):
    from models import Reward
    from utils import user_scoped_class_ids
    student = Student.query.get_or_404(student_id)
    user = User.query.get(session["user_id"])
    allowed_ids = user_scoped_class_ids(user)
    if allowed_ids is not None and student.class_id not in allowed_ids:
        abort(403)
    db.session.add(Reward(student_id=student.id, description=request.form.get("description", ""),
                           date=date.today(), issued_by_id=session["user_id"]))
    for p in student.parents:
        notify(p.user_id, f"{student.full_name} a reçu une distinction : {request.form.get('description', '')}")
    db.session.commit()
    flash("Récompense enregistrée.", "success")
    return redirect(url_for("student_detail", student_id=student.id))


# --------------------------------------------------- structure pédagogique ---
@app.route("/directeur/structure/classe/<int:class_id>/professeur-principal", methods=["POST"])
@roles_required("directeur", "censeur")
def dir_class_homeroom(class_id):
    cls = SchoolClass.query.get_or_404(class_id)
    user = User.query.get(session["user_id"])
    scoped_dept_ids = user_scoped_department_ids(user) if user.role == "censeur" else None
    if scoped_dept_ids is not None and cls.department_id not in scoped_dept_ids:
        abort(403)
    teacher_id = request.form.get("teacher_id", type=int)
    teacher = Teacher.query.get(teacher_id) if teacher_id else None
    if teacher and teacher.department_id != cls.department_id:
        flash("Le professeur principal peut être choisi parmi tous les enseignants autorisés.", "warning")
    cls.homeroom_teacher_id = teacher.id if teacher else None
    if teacher:
        tm = Subject.query.filter(Subject.department_id == cls.department_id,
                                  db.func.lower(Subject.name) == "travail manuel").first()
        if not tm:
            tm = Subject(name="Travail Manuel", coefficient=0, category="Enseignements Divers",
                         department_id=cls.department_id, class_id=cls.id)
            db.session.add(tm)
            db.session.flush()
        if not Course.query.filter_by(subject_id=tm.id, teacher_id=teacher.id, class_id=cls.id).first():
            db.session.add(Course(subject_id=tm.id, teacher_id=teacher.id, class_id=cls.id))
    db.session.commit()
    flash(f"Professeur principal de {cls.name} mis à jour.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure")
@roles_required("directeur", "censeur", "censeur_crm")
def dir_structure():
    from utils import user_scoped_department_ids
    user = User.query.get(session["user_id"])
    scoped_dept_ids = user_scoped_department_ids(user)
    if scoped_dept_ids is not None and user.section_id:
        # Censeur STT ou Industriel : uniquement sa propre section
        sections = Section.query.filter_by(id=user.section_id).all()
    else:
        # Proviseur ou Censeur Enseignements Généraux (portée transversale) : les deux sections
        sections = Section.query.order_by(Section.name).all()
    last_subject_class_id = None
    if user.role == "censeur":
        saved_class_id = session.get("last_subject_class_id")
        available_class_ids = {
            school_class.id
            for section in sections
            for department in section.departments
            for school_class in department.classes
        }
        if saved_class_id in available_class_ids:
            last_subject_class_id = saved_class_id
        elif saved_class_id is not None:
            session.pop("last_subject_class_id", None)
    available_classes = [school_class for section in sections for department in section.departments for school_class in department.classes]
    available_levels = sorted({school_class.level for school_class in available_classes if school_class.level})
    teachers_q = Teacher.query.join(User, Teacher.user_id == User.id).order_by(User.full_name)
    if scoped_dept_ids is not None:
        teachers_q = teachers_q.filter(Teacher.department_id.in_(scoped_dept_ids))
    available_teachers = teachers_q.all()
    # Les matières affichées et celles proposées dans l’emploi du temps
    # proviennent des mêmes objets Subject/Course ; le tri serveur stabilise
    # l’ordre, sans dupliquer ni modifier les données existantes.
    for section in sections:
        for department in section.departments:
            department.classes.sort(key=lambda item: (item.name or "").casefold())
            department.subjects.sort(key=lambda item: (item.name or "").casefold())
    return render_template("dir_structure.html", sections=sections, scoped_dept_ids=scoped_dept_ids,
                           last_subject_class_id=last_subject_class_id, available_classes=available_classes,
                           available_levels=available_levels, available_teachers=available_teachers)


@app.route("/directeur/structure/section/nouvelle", methods=["POST"])
@roles_required("directeur")
def dir_section_new():
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    if not name or not code:
        flash("Le nom et le code de la section sont requis.", "warning")
    elif len(code) > 20:
        flash("Le code de section ne peut pas dépasser 20 caractères.", "warning")
    elif Section.query.filter((Section.name == name) | (Section.code == code)).first():
        flash("Une section avec ce nom ou ce code existe déjà.", "warning")
    else:
        db.session.add(Section(name=name, code=code))
        db.session.commit()
        flash("Section ajoutée. Vous pouvez maintenant créer ses filières.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/section/<int:section_id>/modifier", methods=["POST"])
@roles_required("directeur")
def dir_section_edit(section_id):
    section = Section.query.get_or_404(section_id)
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    if not name or not code:
        flash("Le nom et le code de la section sont requis.", "warning")
        return redirect(url_for("dir_structure"))
    if len(code) > 20:
        flash("Le code de section ne peut pas dépasser 20 caractères.", "warning")
        return redirect(url_for("dir_structure"))
    duplicate = Section.query.filter(Section.id != section.id).filter(
        (Section.name == name) | (Section.code == code)
    ).first()
    if duplicate:
        flash("Une autre section utilise déjà ce nom ou ce code.", "warning")
        return redirect(url_for("dir_structure"))
    section.name = name
    section.code = code
    db.session.commit()
    flash("Section modifiée.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/section/<int:section_id>/supprimer")
@roles_required("directeur")
def dir_section_delete(section_id):
    section = Section.query.get_or_404(section_id)
    if section.departments:
        flash(f"Impossible de supprimer « {section.name} » : {len(section.departments)} filière(s) y sont rattachée(s). Supprimez d'abord les filières.", "danger")
        return redirect(url_for("dir_structure"))
    db.session.delete(section)
    db.session.commit()
    flash("Section supprimée.", "info")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/filiere/nouvelle", methods=["POST"])
@roles_required("directeur")
def dir_department_new():
    section_id = request.form.get("section_id", type=int)
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    if name and code and section_id:
        db.session.add(Department(name=name, code=code, section_id=section_id))
        db.session.commit()
        flash("Filière ajoutée.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/filiere/<int:dept_id>/modifier", methods=["POST"])
@roles_required("directeur")
def dir_department_edit(dept_id):
    dept = Department.query.get_or_404(dept_id)
    dept.name = request.form.get("name", dept.name).strip()
    db.session.commit()
    flash("Filière modifiée.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/filiere/<int:dept_id>/supprimer")
@roles_required("directeur")
def dir_department_delete(dept_id):
    dept = Department.query.get_or_404(dept_id)
    if dept.classes:
        flash(f"Impossible de supprimer « {dept.name} » : {len(dept.classes)} classe(s) y sont rattachées. Supprimez d'abord les classes.", "danger")
        return redirect(url_for("dir_structure"))
    db.session.delete(dept)
    db.session.commit()
    flash("Filière supprimée.", "info")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/classe/nouvelle", methods=["POST"])
@roles_required("directeur")
def dir_class_new():
    dept_id = request.form.get("department_id", type=int)
    level = request.form.get("level", "").strip()
    specialty = request.form.get("specialty", "").strip()
    class_code = request.form.get("code", "").strip().upper()
    dept = Department.query.get_or_404(dept_id)
    code = specialty or dept.code
    name = f"{CLASS_LEVEL_LABELS.get(level, level)} {code}"
    if not class_code:
        flash("Le code de la classe est requis.", "warning")
    elif SchoolClass.query.filter_by(code=class_code).first():
        flash("Ce code de classe est déjà utilisé.", "warning")
    elif not SchoolClass.query.filter_by(name=name, department_id=dept_id).first():
        db.session.add(SchoolClass(name=name, code=class_code, level=level, specialty=specialty or None, department_id=dept_id,
                                    capacity=request.form.get("capacity", 48, type=int)))
        db.session.commit()
        flash(f"Classe {name} créée.", "success")
    else:
        flash("Cette classe existe déjà.", "warning")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/classe/<int:class_id>/modifier", methods=["POST"])
@roles_required("directeur")
def dir_class_edit(class_id):
    cls = SchoolClass.query.get_or_404(class_id)
    new_level = request.form.get("level", "").strip() or cls.level
    new_specialty = request.form.get("specialty", "").strip()
    new_code = request.form.get("code", "").strip().upper()
    code = new_specialty or cls.department.code
    new_name = f"{CLASS_LEVEL_LABELS.get(new_level, new_level)} {code}"
    if not new_code:
        flash("Le code de la classe est requis.", "warning")
        return redirect(url_for("dir_structure"))
    if SchoolClass.query.filter(SchoolClass.code == new_code, SchoolClass.id != cls.id).first():
        flash("Ce code de classe est déjà utilisé.", "danger")
        return redirect(url_for("dir_structure"))
    if new_name != cls.name and SchoolClass.query.filter(
        SchoolClass.name == new_name,
        SchoolClass.department_id == cls.department_id,
        SchoolClass.id != cls.id,
    ).first():
        flash(f"Une classe « {new_name} » existe déjà dans cette filière.", "danger")
        return redirect(url_for("dir_structure"))
    cls.level = new_level
    cls.specialty = new_specialty or None
    cls.name = new_name
    cls.code = new_code
    cls.capacity = request.form.get("capacity", cls.capacity, type=int)
    db.session.commit()
    flash(f"Classe {cls.name} modifiée.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/classe/<int:class_id>/supprimer")
@roles_required("directeur")
def dir_class_delete(class_id):
    from sqlalchemy.exc import IntegrityError
    from models import PlannedAssessment, TeacherIndicator, CustomIndicatorValue
    cls = SchoolClass.query.get_or_404(class_id)
    if cls.students:
        flash(f"Impossible de supprimer « {cls.name} » : {len(cls.students)} élève(s) y sont inscrit(s).", "danger")
        return redirect(url_for("dir_structure"))
    name = cls.name
    course_ids = [course.id for course in cls.courses]
    if course_ids:
        # Les données de planification sont liées à un cours et ne peuvent être
        # conservées sans classe. Les supprimer avant la cascade évite une
        # violation de contrainte MySQL et une erreur 500.
        PlannedAssessment.query.filter(PlannedAssessment.course_id.in_(course_ids)).delete(synchronize_session=False)
        TeacherIndicator.query.filter(TeacherIndicator.course_id.in_(course_ids)).delete(synchronize_session=False)
        CustomIndicatorValue.query.filter(CustomIndicatorValue.course_id.in_(course_ids)).delete(synchronize_session=False)
    try:
        db.session.delete(cls)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash(f"La classe « {name} » possède encore des données liées et ne peut pas être supprimée. Supprimez d’abord ses éléments associés.", "danger")
        return redirect(url_for("dir_structure"))
    flash(f"Classe {name} supprimée.", "info")
    return redirect(url_for("dir_structure"))


def _subject_name_key(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(without_accents.split()).casefold()


def _subject_duplicate_for_class(name, school_class, exclude_id=None):
    """Détecte une matière portant le même nom pour la classe ou sa filière."""
    candidates = Subject.query.filter(Subject.department_id == school_class.department_id)
    for subject in candidates.all():
        if exclude_id is not None and subject.id == exclude_id:
            continue
        if subject.class_id not in (None, school_class.id):
            continue
        if _subject_name_key(subject.name) == _subject_name_key(name):
            return subject
    return None


@app.route("/directeur/structure/matiere/nouvelle", methods=["POST"])
@roles_required("censeur", "chef_orientation")
def dir_subject_new():
    from utils import user_scoped_department_ids
    name = request.form.get("name", "").strip()
    coef = request.form.get("coefficient", 1, type=int)
    category = request.form.get("category", "Enseignements Généraux")
    user = User.query.get(session["user_id"])
    creation_mode = request.form.get("creation_mode", "classe")
    scoped_dept_ids = user_scoped_department_ids(user)
    if not name:
        flash("Le nom de la matière est requis.", "warning")
        return redirect(url_for("dir_structure"))
    if scoped_dept_ids is None:
        category = "Enseignements Généraux"

    if creation_mode == "tronc_commun":
        class_ids = list(dict.fromkeys(request.form.getlist("tronc_class_ids", type=int)))
        classes = SchoolClass.query.filter(SchoolClass.id.in_(class_ids)).all() if class_ids else []
        if len(classes) < 2:
            flash("Sélectionnez au moins deux classes pour créer un tronc commun.", "warning")
            return redirect(url_for("dir_structure"))
        levels = {school_class.level for school_class in classes}
        if len(levels) != 1:
            flash("Les classes d’un tronc commun doivent être du même niveau.", "danger")
            return redirect(url_for("dir_structure"))
        if scoped_dept_ids is not None and any(school_class.department_id not in scoped_dept_ids for school_class in classes):
            flash("Vous ne pouvez créer un tronc commun qu’entre les classes de votre périmètre.", "danger")
            return redirect(url_for("dir_structure"))
        duplicate_class = next((_subject_duplicate_for_class(name, school_class) for school_class in classes), None)
        if duplicate_class:
            flash(f"La matière « {name} » existe déjà dans la classe {duplicate_class.name} ou sa filière.", "warning")
            return redirect(url_for("dir_structure"))
        for school_class in classes:
            db.session.add(Subject(name=name, coefficient=max(1, coef), category=category,
                                   department_id=school_class.department_id, class_id=school_class.id,
                                   is_tronc_commun=True))
        db.session.commit()
        flash(f"Tronc commun « {name} » créé pour {len(classes)} classes de niveau {next(iter(levels))}.", "success")
        return redirect(url_for("dir_structure"))

    target_scope = request.form.get("target_scope", "")
    scope_type, _, scope_id = target_scope.partition(":")
    if scope_type == "classe" and scope_id.isdigit():
        target_class = SchoolClass.query.get_or_404(int(scope_id))
        dept = target_class.department
    else:
        flash("Choisissez une classe avant d’ajouter la matière.", "warning")
        return redirect(url_for("dir_structure"))
    if scoped_dept_ids is not None and dept.id not in scoped_dept_ids:
        flash("Vous ne pouvez ajouter une matière que dans les filières de votre section.", "danger")
        return redirect(url_for("dir_structure"))
    duplicate = _subject_duplicate_for_class(name, target_class)
    if duplicate:
        flash(f"La matière « {name} » existe déjà dans la classe {target_class.name} ou sa filière.", "warning")
        return redirect(url_for("dir_structure"))
    session["last_subject_class_id"] = target_class.id
    db.session.add(Subject(name=name, coefficient=max(1, coef), category=category, department_id=dept.id,
                           class_id=target_class.id, is_tronc_commun=False))
    db.session.commit()
    flash(f"Matière ajoutée à la classe {target_class.name}.", "success")
    return redirect(url_for("dir_structure"))


def _subject_in_scope(subject, user):
    from utils import user_scoped_department_ids
    if user.role == "directeur":
        return True
    scoped_ids = user_scoped_department_ids(user)
    if scoped_ids is not None:
        return subject.department_id in scoped_ids
    if user.role in ("censeur", "chef_orientation"):
        # Les comptes pédagogiques peuvent gérer les matières de leur périmètre.
        return subject.category == "Enseignements Généraux" if user.role == "censeur" and scoped_ids is None else True
    return False  # Censeur CRM = consultation seule désormais


@app.route("/directeur/structure/matiere/<int:subject_id>/modifier", methods=["POST"])
@roles_required("directeur", "censeur", "chef_orientation", "censeur_crm")
def dir_subject_edit(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    user = User.query.get(session["user_id"])
    if not _subject_in_scope(subject, user):
        abort(403)
    new_name = request.form.get("name", subject.name).strip()
    if not new_name:
        flash("Le nom de la matière est requis.", "warning")
        return redirect(url_for("dir_structure"))
    if subject.class_id:
        school_class = SchoolClass.query.get(subject.class_id)
        duplicate = _subject_duplicate_for_class(new_name, school_class, exclude_id=subject.id) if school_class else None
        if duplicate:
            flash(f"La matière « {new_name} » existe déjà dans la classe {school_class.name} ou sa filière.", "warning")
            return redirect(url_for("dir_structure"))
    subject.name = new_name
    subject.coefficient = request.form.get("coefficient", subject.coefficient, type=int)
    subject.category = request.form.get("category", subject.category)
    db.session.commit()
    flash("Matière modifiée.", "success")
    return redirect(url_for("dir_structure"))


@app.route("/directeur/structure/matiere/<int:subject_id>/supprimer")
@roles_required("directeur", "censeur", "chef_orientation", "censeur_crm")
def dir_subject_delete(subject_id):
    subject = Subject.query.get_or_404(subject_id)
    user = User.query.get(session["user_id"])
    if not _subject_in_scope(subject, user):
        abort(403)
    scheduled = (ScheduleEntry.query.join(Course)
                 .filter(Course.subject_id == subject.id)
                 .first())
    if scheduled:
        flash(f"Impossible de supprimer « {subject.name} » : elle est déjà programmée dans un emploi du temps.", "danger")
        return redirect(url_for("dir_structure"))
    name = subject.name
    db.session.delete(subject)
    db.session.commit()
    flash(f"Matière « {name} » supprimée.", "info")
    return redirect(url_for("dir_structure"))


# ------------------------------------------------------ salles / équipements ---
def _room_in_scope(room, user):
    """Vérifie qu'une salle relève bien du périmètre du Chef des Travaux (sa section) ou du Chef de Centre CRM (CRM uniquement)."""
    if user.role == "chef_crm":
        return room.department_id is None
    if user.role == "chef_travaux":
        scoped_ids = user_scoped_department_ids(user)
        if scoped_ids is None:  # pas de section assignée : accès complet (compatibilité)
            return True
        return room.department_id in scoped_ids
    return True


def _notify_equipment_maintenance(equipment):
    """Alerte interne les responsables concernés lorsqu'un équipement devient indisponible."""
    if equipment.status not in ("En panne", "En maintenance"):
        return
    recipients = User.query.filter(User.active == True, User.role.in_(("directeur", "chef_travaux", "chef_crm"))).all()  # noqa: E712
    for recipient in recipients:
        if _room_in_scope(equipment.room, recipient):
            notify(recipient.id, f"Maintenance équipement : {equipment.name} — {equipment.status} ({equipment.room.name}).",
                   link=url_for("rooms_list"))


@app.route("/salles")
@roles_required("directeur", "censeur", "enseignant", "chef_travaux", "chef_crm")
def rooms_list():
    from utils import user_scoped_department_ids
    user = User.query.get(session["user_id"])
    rooms = Room.query.order_by(Room.type, Room.name).all()
    maintenance = MaintenanceRequest.query.order_by(MaintenanceRequest.date.desc()).limit(15).all()
    reservations = Reservation.query.order_by(Reservation.date.desc()).limit(15).all()
    scoped_dept_ids = user_scoped_department_ids(user) if user.role == "chef_travaux" else None
    scoped_departments = Department.query.filter(Department.id.in_(scoped_dept_ids)).all() if scoped_dept_ids else Department.query.all()
    return render_template("rooms_list.html", rooms=rooms, maintenance=maintenance, reservations=reservations,
                            room_in_scope=lambda r: _room_in_scope(r, user), scoped_departments=scoped_departments)


@app.route("/salles/occupation")
@roles_required("directeur", "censeur", "enseignant", "chef_travaux", "chef_crm")
def rooms_occupation():
    """Calendrier hebdomadaire combinant créneaux réguliers et réservations ponctuelles."""
    raw_week = request.args.get("semaine", "")
    try:
        anchor = date.fromisoformat(raw_week) if raw_week else date.today()
    except ValueError:
        anchor = date.today()
        flash("La semaine demandée est invalide ; la semaine en cours est affichée.", "warning")
    week_start = anchor - timedelta(days=anchor.weekday())
    week_days = [week_start + timedelta(days=offset) for offset in range(5)]
    day_names = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi")
    rooms = Room.query.order_by(Room.name).all()
    occupancy = {room.id: {day.isoformat(): [] for day in week_days} for room in rooms}
    occupancy_minutes = {room.id: 0 for room in rooms}

    def slot_duration(start, end):
        try:
            sh, sm = map(int, start.split(":"))
            eh, em = map(int, end.split(":"))
            return max(0, (eh * 60 + em) - (sh * 60 + sm))
        except (TypeError, ValueError):
            return 0
    day_by_name = dict(zip(day_names, week_days))
    for entry in ScheduleEntry.query.filter(ScheduleEntry.day.in_(day_names)).all():
        slot_day = day_by_name.get(entry.day)
        if slot_day and entry.room_id in occupancy:
            occupancy[entry.room_id][slot_day.isoformat()].append({
                "kind": "Cours", "start": entry.start_time, "end": entry.end_time,
                "label": f"{entry.course.school_class.name} · {entry.course.subject.name}",
            })
            occupancy_minutes[entry.room_id] += slot_duration(entry.start_time, entry.end_time)
    reservations = Reservation.query.filter(Reservation.date >= week_days[0], Reservation.date <= week_days[-1]).all()
    for reservation in reservations:
        key = reservation.date.isoformat()
        if reservation.room_id in occupancy and key in occupancy[reservation.room_id]:
            occupancy[reservation.room_id][key].append({
                "kind": "Réservation", "start": reservation.start_time, "end": reservation.end_time,
                "label": reservation.purpose,
            })
            occupancy_minutes[reservation.room_id] += slot_duration(reservation.start_time, reservation.end_time)
    for by_day in occupancy.values():
        for slots in by_day.values():
            slots.sort(key=lambda item: item["start"])
    weekly_capacity_minutes = 5 * 10 * 60  # 5 jours, plage indicative 07:30–17:30
    room_utilisation = [{"room": room, "minutes": occupancy_minutes[room.id],
                         "rate": min(100, round(occupancy_minutes[room.id] * 100 / weekly_capacity_minutes))}
                        for room in rooms]
    return render_template("rooms_occupation.html", rooms=rooms, occupancy=occupancy, room_utilisation=room_utilisation,
                           week_days=week_days, week_start=week_start, previous_week=week_start - timedelta(days=7),
                           next_week=week_start + timedelta(days=7))


@app.route("/salles/nouvelle", methods=["POST"])
@roles_required("directeur", "chef_travaux", "chef_crm")
def room_new():
    user = User.query.get(session["user_id"])
    name = request.form.get("name", "").strip()
    room_type = request.form.get("type", "Salle").strip()
    capacity = request.form.get("capacity", type=int) or 40
    dept_id = request.form.get("department_id", type=int)
    if not name:
        flash("Le nom de la salle est obligatoire.", "warning")
        return redirect(url_for("rooms_list"))
    if room_type not in ("Salle", "Atelier", "Laboratoire"):
        flash("Le type de salle est invalide.", "warning")
        return redirect(url_for("rooms_list"))
    if capacity < 1 or capacity > 2000:
        flash("La capacité doit être comprise entre 1 et 2 000 places.", "warning")
        return redirect(url_for("rooms_list"))
    if dept_id and not Department.query.get(dept_id):
        flash("La filière sélectionnée n’existe plus.", "warning")
        return redirect(url_for("rooms_list"))
    if user.role == "chef_crm":
        dept_id = None
    elif user.role == "chef_travaux" and user.section_id:
        scoped_ids = user_scoped_department_ids(user)
        if dept_id not in (scoped_ids or []):
            abort(403)
    db.session.add(Room(name=name, type=room_type, capacity=capacity,
                         location=request.form.get("location", "").strip(), department_id=dept_id))
    db.session.commit()
    flash("Salle/atelier ajouté à l'inventaire.", "success")
    return redirect(url_for("rooms_list"))


@app.route("/salles/<int:room_id>/equipement", methods=["POST"])
@roles_required("directeur", "chef_travaux", "chef_crm")
def equipment_new(room_id):
    user = User.query.get(session["user_id"])
    room = Room.query.get_or_404(room_id)
    if not _room_in_scope(room, user):
        abort(403)
    equipment = Equipment(name=request.form.get("name"), room_id=room_id,
                          status=request.form.get("status", "Opérationnel"),
                          quantity=request.form.get("quantity", 1, type=int))
    db.session.add(equipment)
    db.session.flush()
    _notify_equipment_maintenance(equipment)
    db.session.commit()
    flash("Équipement ajouté.", "success")
    return redirect(url_for("rooms_list"))


@app.route("/salles/<int:room_id>/modifier", methods=["POST"])
@roles_required("chef_travaux", "chef_crm", "directeur")
def room_edit(room_id):
    user = User.query.get(session["user_id"])
    room = Room.query.get_or_404(room_id)
    if not _room_in_scope(room, user):
        abort(403)
    room.name = request.form.get("name", room.name).strip()
    room.type = request.form.get("type", room.type)
    room.capacity = request.form.get("capacity", room.capacity, type=int)
    room.location = request.form.get("location", room.location)
    db.session.commit()
    flash("Salle modifiée.", "success")
    return redirect(url_for("rooms_list"))


@app.route("/salles/<int:room_id>/supprimer")
@roles_required("chef_travaux", "chef_crm", "directeur")
def room_delete(room_id):
    user = User.query.get(session["user_id"])
    room = Room.query.get_or_404(room_id)
    if not _room_in_scope(room, user):
        abort(403)
    name = room.name
    db.session.delete(room)
    db.session.commit()
    flash(f"Salle « {name} » supprimée.", "info")
    return redirect(url_for("rooms_list"))


@app.route("/salles/equipement/<int:equipment_id>/modifier", methods=["POST"])
@roles_required("chef_travaux", "chef_crm", "directeur")
def equipment_edit(equipment_id):
    user = User.query.get(session["user_id"])
    eq = Equipment.query.get_or_404(equipment_id)
    if not _room_in_scope(eq.room, user):
        abort(403)
    eq.name = request.form.get("name", eq.name).strip()
    previous_status = eq.status
    eq.status = request.form.get("status", eq.status)
    eq.quantity = request.form.get("quantity", eq.quantity, type=int)
    if eq.status != previous_status:
        _notify_equipment_maintenance(eq)
    db.session.commit()
    flash("Équipement modifié.", "success")
    return redirect(url_for("rooms_list"))


@app.route("/salles/equipement/<int:equipment_id>/supprimer")
@roles_required("chef_travaux", "chef_crm", "directeur")
def equipment_delete(equipment_id):
    user = User.query.get(session["user_id"])
    eq = Equipment.query.get_or_404(equipment_id)
    if not _room_in_scope(eq.room, user):
        abort(403)
    db.session.delete(eq)
    db.session.commit()
    flash("Équipement supprimé.", "info")
    return redirect(url_for("rooms_list"))


@app.route("/salles/reservation", methods=["POST"])
@roles_required("directeur", "censeur", "enseignant", "chef_travaux", "chef_crm")
def reservation_new():
    room_id = request.form.get("room_id", type=int)
    purpose = request.form.get("purpose", "").strip()
    start_time = request.form.get("start_time", "")
    end_time = request.form.get("end_time", "")
    try:
        first_date = date.fromisoformat(request.form.get("date", ""))
    except ValueError:
        flash("La date de réservation est invalide.", "danger")
        return redirect(url_for("rooms_list"))
    repeat_weeks = min(max(request.form.get("repeat_weeks", 1, type=int) or 1, 1), 52)
    room = Room.query.get(room_id)
    if not room or not purpose or not start_time or not end_time or start_time >= end_time:
        flash("Renseignez une salle, un motif et des horaires valides.", "danger")
        return redirect(url_for("rooms_list"))
    day_names = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
    conflicts = []
    target_dates = [first_date + timedelta(weeks=index) for index in range(repeat_weeks)]
    for target_date in target_dates:
        recurring_conflicts = check_schedule_conflict(day_names[target_date.weekday()], start_time, end_time, room_id=room_id)
        if recurring_conflicts:
            conflicts.extend([f"{target_date.strftime('%d/%m/%Y')} : {item}" for item in recurring_conflicts])
        existing = Reservation.query.filter_by(room_id=room_id, date=target_date).all()
        for reservation in existing:
            if start_time < reservation.end_time and reservation.start_time < end_time:
                conflicts.append(f"{target_date.strftime('%d/%m/%Y')} : réservation existante de {reservation.start_time} à {reservation.end_time}")
    if conflicts:
        flash("Réservation non créée — conflit : " + " | ".join(dict.fromkeys(conflicts)), "danger")
        return redirect(url_for("rooms_list"))
    for target_date in target_dates:
        db.session.add(Reservation(room_id=room_id, purpose=purpose, date=target_date,
                                   start_time=start_time, end_time=end_time, requested_by_id=session["user_id"]))
    db.session.commit()
    flash(f"{repeat_weeks} réservation(s) enregistrée(s).", "success")
    return redirect(url_for("rooms_list"))


@app.route("/salles/maintenance", methods=["POST"])
@roles_required("directeur", "censeur", "enseignant", "chef_travaux", "chef_crm")
def maintenance_new():
    record = MaintenanceRequest(room_id=request.form.get("room_id", type=int),
                                description=request.form.get("description"),
                                reported_by_id=session["user_id"])
    db.session.add(record)
    room = Room.query.get(record.room_id)
    if room:
        recipients = User.query.filter(User.active == True, User.role.in_(("directeur", "chef_travaux", "chef_crm"))).all()  # noqa: E712
        for recipient in recipients:
            if _room_in_scope(room, recipient):
                notify(recipient.id, f"Maintenance à examiner : {room.name} — {record.description}", link=url_for("rooms_list"))
    db.session.commit()
    flash("Demande de maintenance signalée.", "info")
    return redirect(url_for("rooms_list"))


@app.route("/salles/maintenance/<int:req_id>/statut", methods=["POST"])
@roles_required("chef_travaux", "chef_crm")
def maintenance_status(req_id):
    user = User.query.get(session["user_id"])
    m = MaintenanceRequest.query.get_or_404(req_id)
    if m.room and not _room_in_scope(m.room, user):
        abort(403)
    m.status = request.form.get("status", m.status)
    db.session.commit()
    return redirect(url_for("rooms_list"))


# ----------------------------------------------------- validation EDT ---
@app.route("/directeur/emplois-du-temps")
@roles_required("directeur")
def dir_schedule_validate():
    schedule_view = request.args.get("view", "classe")
    if schedule_view not in {"classe", "individuel"}:
        schedule_view = "classe"
    section_id = request.args.get("section_id", type=int)
    department_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    sections = []
    departments = []
    available_classes = []
    classes = []
    if schedule_view == "classe":
        sections = Section.query.order_by(db.func.lower(Section.name)).all()
        if section_id and section_id not in {section.id for section in sections}:
            abort(404)

        departments_q = Department.query
        if section_id:
            departments_q = departments_q.filter(Department.section_id == section_id)
        departments = departments_q.order_by(db.func.lower(Department.name)).all()
        if department_id and department_id not in {department.id for department in departments}:
            abort(404)

        classes_q = SchoolClass.query.join(Department)
        if section_id:
            classes_q = classes_q.filter(Department.section_id == section_id)
        if department_id:
            classes_q = classes_q.filter(SchoolClass.department_id == department_id)
        available_classes = classes_q.order_by(db.func.lower(SchoolClass.name)).all()
        if class_id and class_id not in {school_class.id for school_class in available_classes}:
            abort(404)
        classes = [school_class for school_class in available_classes if school_class.id == class_id] if class_id else available_classes
    teacher_query = request.args.get("q", "").strip() if schedule_view == "individuel" else ""
    teachers = []
    teacher_schedule_slots = {}
    if schedule_view == "individuel":
        teachers_q = Teacher.query.join(User, Teacher.user_id == User.id)
        if teacher_query:
            teachers_q = teachers_q.filter(db.func.lower(User.full_name).like(f"%{teacher_query.lower()}%"))
        teachers = teachers_q.order_by(db.func.lower(User.full_name)).all()
        if teachers:
            from utils import build_official_grid, filled_official_slots
            teacher_ids = [teacher.id for teacher in teachers]
            entries_by_teacher = {teacher_id: [] for teacher_id in teacher_ids}
            entries = ScheduleEntry.query.join(Course).filter(Course.teacher_id.in_(teacher_ids)).all()
            for entry in entries:
                entries_by_teacher[entry.course.teacher_id].append(entry)
            teacher_schedule_slots = {
                teacher_id: filled_official_slots(build_official_grid(teacher_entries))
                for teacher_id, teacher_entries in entries_by_teacher.items()
            }
    return render_template("dir_schedule_validate.html", schedule_view=schedule_view, classes=classes, teachers=teachers,
                           sections=sections, departments=departments, available_classes=available_classes,
                           section_id=section_id, department_id=department_id, class_id=class_id,
                           teacher_query=teacher_query, teacher_schedule_slots=teacher_schedule_slots)


@app.route("/directeur/emplois-du-temps/enseignants/<int:teacher_id>")
@roles_required("directeur")
def dir_teacher_schedule_official(teacher_id):
    from utils import DAYS, OFFICIAL_PERIODS, build_official_grid, filled_official_slots
    from enseignant_routes import DAY_EN
    teacher = Teacher.query.get_or_404(teacher_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.teacher_id == teacher.id).all()
    grid = build_official_grid(entries)
    planned_slots = filled_official_slots(grid)
    extra_hours = schedule_extra_hours(planned_slots, teacher.hours_due)
    classes_tenues = ", ".join(sorted({course.school_class.code or course.school_class.name for course in teacher.courses}))
    return render_template("schedule_official.html", mode="individuel", teacher=teacher, grid=grid,
                           periods=OFFICIAL_PERIODS, days=DAYS[:5], day_en=DAY_EN,
                           hours_faites=planned_slots, planned_slots=planned_slots, extra_hours=extra_hours, classes_tenues=classes_tenues,
                           pdf_url=url_for("dir_teacher_schedule_official_pdf", teacher_id=teacher.id),
                           xlsx_url=url_for("dir_teacher_schedule_official_xlsx", teacher_id=teacher.id))


@app.route("/directeur/emplois-du-temps/enseignants/<int:teacher_id>/officiel.pdf")
@roles_required("directeur")
def dir_teacher_schedule_official_pdf(teacher_id):
    from flask import send_file
    from pdf_utils import render_pdf
    from utils import DAYS, OFFICIAL_PERIODS, build_official_grid, filled_official_slots
    from enseignant_routes import DAY_EN
    teacher = Teacher.query.get_or_404(teacher_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.teacher_id == teacher.id).all()
    grid = build_official_grid(entries)
    planned_slots = filled_official_slots(grid)
    extra_hours = schedule_extra_hours(planned_slots, teacher.hours_due)
    pdf = render_pdf("pdf/schedule_official_pdf.html", mode="individuel", teacher=teacher, grid=grid,
                     periods=OFFICIAL_PERIODS, days=DAYS[:5], day_en=DAY_EN,
                     hours_faites=planned_slots, planned_slots=planned_slots, extra_hours=extra_hours,
                     classes_tenues=", ".join(sorted({course.school_class.code or course.school_class.name for course in teacher.courses})))
    if not pdf:
        abort(500)
    filename = f"Emploi_du_temps_{teacher.user.full_name}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/directeur/emplois-du-temps/enseignants/<int:teacher_id>/officiel.xlsx")
@roles_required("directeur")
def dir_teacher_schedule_official_xlsx(teacher_id):
    from flask import send_file
    from excel_utils import teacher_schedule_workbook
    from utils import DAYS, OFFICIAL_PERIODS, build_official_grid, filled_official_slots
    teacher = Teacher.query.get_or_404(teacher_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.teacher_id == teacher.id).all()
    grid_raw = {day: [] for day in DAYS[:5]}
    for entry in entries:
        if entry.day in grid_raw:
            grid_raw[entry.day].append(entry)
    planned_slots = filled_official_slots(build_official_grid(entries))
    extra_hours = schedule_extra_hours(planned_slots, teacher.hours_due)
    workbook = teacher_schedule_workbook(teacher, grid_raw, DAYS[:5], OFFICIAL_PERIODS, planned_slots=planned_slots, extra_hours=extra_hours)
    filename = f"Emploi_du_temps_{teacher.user.full_name}.xlsx".replace(" ", "_")
    return send_file(workbook, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


# ----------------------------------------------------- conseil de classe ---
def _annual_council_defaults_for_class(school_class, students, courses, school_year):
    """Calcule les choix automatiques du Conseil en une seule passe groupée.

    Cette vue n'a besoin que de la moyenne annuelle et de la décision ; elle
    évite donc les rangs et profils détaillés du bulletin annuel complet.
    """
    from models import Attendance, CouncilDecisionCriterion, OrientationAssignment, Sanction

    student_ids = [student.id for student in students]
    course_ids = [course.id for course in courses]
    grade_values = {}
    if student_ids and course_ids:
        grades = Grade.query.filter(
            Grade.student_id.in_(student_ids), Grade.course_id.in_(course_ids), Grade.term.in_(TERMS[:3])
        ).all()
        for grade in grades:
            grade_values.setdefault((grade.student_id, grade.course_id, grade.term), []).append(
                grade.value / (grade.max_value or 20) * 20
            )
    criteria = CouncilDecisionCriterion.query.filter_by(level=school_class.level).first()
    criterion_matches = lambda value, minimum, maximum: (
        value is not None and (minimum is None or value >= minimum) and (maximum is None or value <= maximum)
    )
    admissions = {}
    repeat_level = school_class.level in REPEAT_IF_FAILURE_LEVELS
    absences = Attendance.query.filter(Attendance.student_id.in_(student_ids), Attendance.type == "Absence").all() if student_ids else []
    sanctions = Sanction.query.filter(Sanction.student_id.in_(student_ids)).all() if student_ids else []
    absences_by_student, sanctions_by_student = {}, {}
    for absence in absences:
        absences_by_student.setdefault(absence.student_id, []).append(absence)
    for sanction in sanctions:
        sanctions_by_student.setdefault(sanction.student_id, []).append(sanction)
    orientation = OrientationAssignment.query.filter(
        OrientationAssignment.student_id.in_(student_ids), OrientationAssignment.school_year == school_year
    ).all() if student_ids else []
    orientation_by_student = {item.student_id: item for item in orientation}
    next_class_name = None
    if school_class.level in LEVEL_ORDER and LEVEL_ORDER.index(school_class.level) + 1 < len(LEVEL_ORDER):
        next_level = LEVEL_ORDER[LEVEL_ORDER.index(school_class.level) + 1]
        candidates = SchoolClass.query.filter_by(
            department_id=school_class.department_id, level=next_level
        ).order_by(SchoolClass.name).all()
        matching = [item for item in candidates if item.specialty == school_class.specialty]
        next_class_name = (matching or candidates)[0].name if (matching or candidates) else None

    for student in students:
        points, coefficients = 0.0, 0
        for course in courses:
            term_averages = []
            for term in TERMS[:3]:
                values = grade_values.get((student.id, course.id, term), [])
                if values:
                    term_averages.append(sum(values) / len(values))
            if term_averages:
                coefficient = course.subject.coefficient or 1
                points += (sum(term_averages) / len(term_averages)) * coefficient
                coefficients += coefficient
        average = round(points / coefficients, 2) if coefficients else None
        student_absences = absences_by_student.get(student.id, [])
        absence_hours = 0.0
        for absence in student_absences:
            try:
                h1, m1 = map(int, (absence.start_time or "").split(":"))
                h2, m2 = map(int, (absence.end_time or "").split(":"))
                absence_hours += max(0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
            except (AttributeError, TypeError, ValueError):
                pass
        sanction_text = " ".join(
            f"{sanction.type or ''} {sanction.description or ''}" for sanction in sanctions_by_student.get(student.id, [])
        ).casefold()
        definitive = absence_hours > 30 or any(marker in sanction_text for marker in (
            "exclusion définitive", "exclusion definitive", "exclu définitivement", "exclu definitivement"
        ))
        rank_is_nc = average is not None and average < 3
        exclusion = (
            criterion_matches(average, criteria.exclusion_min, criteria.exclusion_max)
            if criteria and (criteria.exclusion_min is not None or criteria.exclusion_max is not None)
            else average is not None and average < 6
        )
        exclusion = (not bool(student.school_fees_paid) or rank_is_nc or bool(student.is_repeater)
                     or definitive or exclusion)
        repeat = (
            criterion_matches(average, criteria.repeat_min, criteria.repeat_max)
            if criteria and (criteria.repeat_min is not None or criteria.repeat_max is not None)
            else average is not None and 6 <= average <= 8.99
        )
        repeat = bool(repeat_level and repeat)
        if repeat:
            exclusion = False
        admitted = (
            criterion_matches(average, criteria.admission_min, criteria.admission_max)
            if criteria and (criteria.admission_min is not None or criteria.admission_max is not None)
            else average is not None and average >= 9
        ) and not exclusion and not repeat
        admitted_detail = next_class_name
        assigned = orientation_by_student.get(student.id)
        if admitted and assigned and assigned.target_class:
            admitted_detail = assigned.target_class.name
        reasons = []
        if not student.school_fees_paid:
            reasons.append("Insolvabilité")
        if rank_is_nc:
            reasons.append("Démissionnaire")
        if student.is_repeater:
            reasons.append("Ne peut tripler")
        if definitive:
            reasons.append("Conduite")
        if exclusion and average is not None and average < 6:
            reasons.append("Compétences non acquises")
        if exclusion:
            admissions[student.id] = {"type": "excluded", "detail": ", ".join(reasons) or "Décision d’exclusion"}
        elif admitted and admitted_detail:
            admissions[student.id] = {"type": "admitted", "detail": admitted_detail}
        elif repeat:
            admissions[student.id] = {"type": "repeat", "detail": school_class.name}
        else:
            admissions[student.id] = {"type": "", "detail": ""}
    return admissions


def _annual_council_default(student, calculation_cache=None):
    """Convertit la décision calculée du bulletin annuel en choix éditable."""
    data = annual_bulletin_data(student, _cache=calculation_cache)
    marks = data.get("decision_marks", {})
    if marks.get("excluded"):
        reasons = []
        reason_labels = (
            ("insolvency", "Insolvabilité"),
            ("resigning", "Démissionnaire"),
            ("cannot_triplicate", "Ne peut tripler"),
            ("conduct", "Conduite"),
            ("competencies_not_acquired", "Compétences non acquises"),
        )
        reasons.extend(label for key, label in reason_labels if marks.get(key))
        return {"type": "excluded", "detail": ", ".join(reasons) or "Décision d’exclusion"}
    if marks.get("admitted") and data.get("next_class_name"):
        return {"type": "admitted", "detail": data["next_class_name"]}
    if marks.get("repeat_if_failure") and data.get("repeat_class_name"):
        return {"type": "repeat", "detail": data["repeat_class_name"]}
    return {"type": "", "detail": ""}


@app.route("/directeur/conseil-de-classe", methods=["GET", "POST"])
@roles_required("directeur")
def directeur_conseil_de_classe():
    """Prépare les décisions du Conseil de classe du compte Proviseur."""
    school_year = get_current_school_year()
    classes = SchoolClass.query.join(Department).order_by(db.func.lower(Department.name),
                                                          db.func.lower(SchoolClass.name)).all()
    class_id = request.values.get("class_id", type=int)
    cls = SchoolClass.query.get_or_404(class_id) if class_id else None
    if request.method == "POST":
        if not cls:
            flash("Sélectionnez une classe avant d’enregistrer les décisions.", "warning")
            return redirect(url_for("directeur_conseil_de_classe"))
        valid_types = {"", "admitted", "repeat", "excluded"}
        students = sorted(list(cls.students), key=lambda item: ((item.first_name or "").casefold(),
                                                                  (item.last_name or "").casefold()))
        saved = {item.student_id: item for item in ClassCouncilDecision.query.filter_by(school_year=school_year)
                 .join(Student).filter(Student.class_id == cls.id).all()}
        for student in students:
            choice = request.form.get(f"decision_type_{student.id}", "").strip()
            detail = request.form.get(f"decision_detail_{student.id}", "").strip()
            if choice not in valid_types:
                flash(f"Décision invalide pour {student.full_name}.", "danger")
                continue
            if choice in {"admitted", "repeat", "excluded"} and not detail:
                flash(f"Précisez la classe ou le motif pour {student.full_name}.", "warning")
                continue
            record = saved.get(student.id)
            if not choice:
                if record:
                    db.session.delete(record)
                continue
            if not record:
                record = ClassCouncilDecision(student_id=student.id, school_year=school_year,
                                              decision_type=choice, detail=detail, updated_by_id=session["user_id"])
                db.session.add(record)
            else:
                record.decision_type = choice
                record.detail = detail
                record.updated_by_id = session["user_id"]
        db.session.commit()
        flash("Les décisions du Conseil de classe ont été enregistrées.", "success")
        return redirect(url_for("directeur_conseil_de_classe", class_id=cls.id))

    rows = []
    if cls:
        students = sorted(list(cls.students), key=lambda item: ((item.first_name or "").casefold(),
                                                                  (item.last_name or "").casefold()))
        saved = {item.student_id: item for item in ClassCouncilDecision.query.filter_by(school_year=school_year)
                 .join(Student).filter(Student.class_id == cls.id).all()}
        courses = [course for course in scheduled_courses_for_class(cls.id)
                   if "orientation scolaire" not in (course.subject.name or "").casefold()]
        automatic_by_student = _annual_council_defaults_for_class(cls, students, courses, school_year)
        for student in students:
            automatic = automatic_by_student.get(student.id, {"type": "", "detail": ""})
            record = saved.get(student.id)
            rows.append({"student": student, "automatic": automatic, "saved": record or automatic})
    return render_template("directeur_conseil.html", classes=classes, cls=cls, class_id=class_id,
                           rows=rows, school_year=school_year)


# ----------------------------------------------------- calendrier scolaire ---
@app.route("/directeur/calendrier")
@roles_required("directeur")
def dir_calendar():
    from models import SchoolCalendarEvent
    events = SchoolCalendarEvent.query.order_by(SchoolCalendarEvent.position).all()
    return render_template("dir_calendar.html", events=events)


@app.route("/directeur/calendrier/nouveau", methods=["POST"])
@roles_required("directeur")
def dir_calendar_new():
    from models import SchoolCalendarEvent
    label = request.form.get("label", "").strip()
    date_text = request.form.get("date_text", "").strip()
    if label and date_text:
        max_pos = db.session.query(db.func.max(SchoolCalendarEvent.position)).scalar() or 0
        db.session.add(SchoolCalendarEvent(label=label, date_text=date_text, position=max_pos + 1))
        db.session.commit()
        flash("Événement ajouté au calendrier scolaire.", "success")
    return redirect(url_for("dir_calendar"))


@app.route("/directeur/calendrier/<int:event_id>/modifier", methods=["POST"])
@roles_required("directeur")
def dir_calendar_edit(event_id):
    from models import SchoolCalendarEvent
    e = SchoolCalendarEvent.query.get_or_404(event_id)
    e.label = request.form.get("label", e.label).strip()
    e.date_text = request.form.get("date_text", e.date_text).strip()
    db.session.commit()
    flash("Événement modifié.", "success")
    return redirect(url_for("dir_calendar"))


@app.route("/directeur/calendrier/<int:event_id>/supprimer")
@roles_required("directeur")
def dir_calendar_delete(event_id):
    from models import SchoolCalendarEvent
    e = SchoolCalendarEvent.query.get_or_404(event_id)
    db.session.delete(e)
    db.session.commit()
    flash("Événement supprimé.", "info")
    return redirect(url_for("dir_calendar"))


# ----------------------------------------------------- paramètres généraux ---
def _student_counts_by_level():
    """Retourne l’effectif inscrit, regroupé par niveau de classe."""
    rows = (db.session.query(SchoolClass.level, db.func.count(Student.id))
            .outerjoin(Student, Student.class_id == SchoolClass.id)
            .group_by(SchoolClass.level).all())
    return {level: int(count or 0) for level, count in rows}


def _admission_rates_by_level(levels):
    """Calcule le taux d'admission annuel selon les critères enregistrés.

    Le calcul reste en mémoire et utilise une lecture groupée des notes. Il ne
    doit pas appeler annual_bulletin_data pour chaque élève : cette fonction
    calcule aussi les rangs de toute la classe et rendrait l'ouverture de la
    page trop lente sur un établissement complet.
    """
    levels = tuple(levels)
    now = time.monotonic()
    if (_ADMISSION_RATES_CACHE["levels"] == levels
            and now - _ADMISSION_RATES_CACHE["at"] < 60):
        return dict(_ADMISSION_RATES_CACHE["rates"])
    from models import CouncilDecisionCriterion
    classes = SchoolClass.query.filter(SchoolClass.level.in_(levels)).all()
    students_by_level = {level: [] for level in levels}
    courses_by_class = {}
    for school_class in classes:
        students_by_level.setdefault(school_class.level, []).extend(school_class.students)
        courses_by_class[school_class.id] = [
            course for course in scheduled_courses_for_class(school_class.id)
            if "orientation scolaire" not in (course.subject.name or "").casefold()
        ]
    all_students = [student for students in students_by_level.values() for student in students]
    all_student_ids = [student.id for student in all_students]
    all_course_ids = [course.id for courses in courses_by_class.values() for course in courses]
    grade_values = {}
    if all_student_ids and all_course_ids:
        grades = Grade.query.filter(
            Grade.student_id.in_(all_student_ids),
            Grade.course_id.in_(all_course_ids),
            Grade.term.in_(TERMS),
        ).all()
        for grade in grades:
            grade_values.setdefault((grade.student_id, grade.course_id, grade.term), []).append(
                grade.value / (grade.max_value or 20) * 20
            )
    criteria = {item.level: item for item in CouncilDecisionCriterion.query.filter(
        CouncilDecisionCriterion.level.in_(levels)
    ).all()}

    def matches(value, minimum, maximum):
        return value is not None and (minimum is None or value >= minimum) and (maximum is None or value <= maximum)

    rates = {}
    for level, students in students_by_level.items():
        if not students:
            rates[level] = None
            continue
        admitted_count = 0
        for student in students:
            points, coefficients = 0.0, 0
            for course in courses_by_class.get(student.class_id, []):
                term_averages = []
                for term in TERMS:
                    values = grade_values.get((student.id, course.id, term), [])
                    if values:
                        term_averages.append(sum(values) / len(values))
                if term_averages:
                    coefficient = course.subject.coefficient or 1
                    points += (sum(term_averages) / len(term_averages)) * coefficient
                    coefficients += coefficient
            average = round(points / coefficients, 2) if coefficients else None
            criterion = criteria.get(level)
            minimum = criterion.admission_min if criterion and criterion.admission_min is not None else 9
            maximum = criterion.admission_max if criterion and criterion.admission_max is not None else 20
            if matches(average, minimum, maximum) and student.school_fees_paid and not student.is_repeater:
                admitted_count += 1
        rates[level] = round(admitted_count / len(students) * 100, 1)
    _ADMISSION_RATES_CACHE.update({"at": time.monotonic(), "levels": levels, "rates": dict(rates)})
    return rates


def _invalidate_admission_rates_cache():
    _ADMISSION_RATES_CACHE.update({"at": 0.0, "levels": (), "rates": {}})


@app.route("/directeur/parametres", methods=["GET", "POST"])
@roles_required("directeur")
def dir_settings():
    from models import AppSetting, CouncilDecisionCriterion
    setting = AppSetting.query.first()
    if not setting:
        setting = AppSetting(current_school_year=current_school_year_label())
        db.session.add(setting)
        db.session.commit()
    current_year = current_school_year_label()
    current_start = int(current_year.split("-", 1)[0])
    school_year_options = [f"{year}-{year + 1}" for year in range(current_start - 5, current_start + 6)]
    if setting.current_school_year not in school_year_options:
        school_year_options.append(setting.current_school_year)
        school_year_options.sort()
    if request.method == "POST":
        action = request.form.get("action", "school_year")
        if action == "council_criteria":
            parsed = {}
            errors = []
            fields = ("admission_min", "admission_max", "repeat_min", "repeat_max", "exclusion_min", "exclusion_max")
            for level in COUNCIL_CRITERIA_LEVELS:
                values = {}
                for field in fields:
                    raw = request.form.get(f"{field}_{level}", "").strip().replace(",", ".")
                    if not raw:
                        values[field] = None
                        continue
                    try:
                        value = float(raw)
                    except ValueError:
                        errors.append(f"{CLASS_LEVEL_LABELS[level]} : valeur invalide")
                        continue
                    if value < 0 or value > 20:
                        errors.append(f"{CLASS_LEVEL_LABELS[level]} : les moyennes doivent être entre 0 et 20")
                    values[field] = value
                for prefix in ("admission", "repeat", "exclusion"):
                    minimum, maximum = values.get(f"{prefix}_min"), values.get(f"{prefix}_max")
                    if minimum is not None and maximum is not None and minimum > maximum:
                        errors.append(f"{CLASS_LEVEL_LABELS[level]} : le minimum {prefix} dépasse le maximum")
                parsed[level] = values
            if errors:
                flash("Critères non enregistrés : " + " ; ".join(errors[:3]), "danger")
                return redirect(url_for("dir_settings"))
            existing = {item.level: item for item in CouncilDecisionCriterion.query.all()}
            for level, values in parsed.items():
                if not any(value is not None for value in values.values()):
                    if level in existing:
                        db.session.delete(existing[level])
                    continue
                criterion = existing.get(level)
                if not criterion:
                    criterion = CouncilDecisionCriterion(level=level)
                    db.session.add(criterion)
                for field, value in values.items():
                    setattr(criterion, field, value)
            db.session.commit()
            _invalidate_admission_rates_cache()
            flash("Les critères de décision du Conseil ont été enregistrés.", "success")
            return redirect(url_for("dir_settings"))
        new_year = request.form.get("school_year", "").strip()
        if new_year:
            match = re.fullmatch(r"(\d{4})-(\d{4})", new_year)
            if not match or int(match.group(2)) != int(match.group(1)) + 1:
                flash("Année scolaire invalide : choisissez une période au format AAAA-AAAA.", "danger")
            else:
                setting.current_school_year = new_year
                db.session.commit()
                flash(f"Année scolaire mise à jour : {new_year}. Elle s'applique désormais partout.", "success")
        return redirect(url_for("dir_settings"))
    criteria = {item.level: item for item in CouncilDecisionCriterion.query.all()}
    student_counts = _student_counts_by_level()
    council_level_labels = {level: CLASS_LEVEL_LABELS[level] for level in COUNCIL_CRITERIA_LEVELS}
    admission_rates = _admission_rates_by_level(COUNCIL_CRITERIA_LEVELS)
    return render_template("dir_settings.html", setting=setting, criteria=criteria,
                           class_level_labels=council_level_labels, student_counts=student_counts,
                           council_defaults=DEFAULT_COUNCIL_CRITERIA, admission_rates=admission_rates,
                           school_year_options=school_year_options, current_school_year=current_year)
