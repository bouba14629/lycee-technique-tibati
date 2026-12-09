import os
import json
import random
import re
import secrets
import sys
from datetime import datetime, date, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from flask import Flask, Response, render_template, request, redirect, url_for, session, flash, abort, jsonify, send_file
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import joinedload

from models import (
    db, User, Section, Department, SchoolClass, Subject, Teacher, Parent, Student,
    Course, Grade, Attendance, Sanction, Reward, Room, Equipment, Reservation,
    ScheduleEntry, Message, Announcement, Notification, MaintenanceRequest,
    Availability, ActivityLog, BulletinApproval, ClassCouncilDecision, CouncilDecisionCriterion, OrientationAssignment, PedagogicalAnimator, ROLES, ROLE_LABELS,
)
from utils import (
    login_required, roles_required, notify, student_average, subject_averages,
    general_average, check_schedule_conflict, parse_date, DAYS, TERMS, generate_account_password, user_scoped_class_ids,
)
import seed as seed_module

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
# Les routes importent historiquement « app ». Lors d’un lancement direct de
# ce fichier, réutiliser le même module évite de charger Flask deux fois.
if __name__ == "__main__":
    sys.modules.setdefault("app", sys.modules[__name__])
app.config["ENVIRONMENT"] = os.getenv("LTT_ENV", "development")
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True
app.config["SECRET_KEY"] = os.getenv("LTT_SECRET_KEY") or os.getenv("SECRET_KEY") or "ltt-dev-secret-change-before-production"
database_url = os.getenv("DATABASE_URL") or f"sqlite:///{os.path.join(BASE_DIR, 'instance', 'ltt.db')}"
if database_url.startswith("mysql://"):
    database_url = database_url.replace("mysql://", "mysql+pymysql://", 1)
if database_url.startswith("mysql+pymysql://"):
    parsed_database_url = urlsplit(database_url)
    database_query = [(key, value) for key, value in parse_qsl(parsed_database_url.query, keep_blank_values=True)
                      if key.lower() not in {"ssl", "sslmode"}]
    database_url = urlunsplit((parsed_database_url.scheme, parsed_database_url.netloc,
                               parsed_database_url.path, urlencode(database_query), parsed_database_url.fragment))
app.config["SQLALCHEMY_DATABASE_URI"] = database_url
if database_url.startswith("mysql+pymysql://"):
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "connect_args": {"ssl": {"ca": None}},
        "pool_pre_ping": True,
        "pool_recycle": 240,
        "pool_timeout": 20,
    }
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("LTT_COOKIE_SECURE", "0") == "1"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

LTT_ASSETS = {
    "css/style.css": "/manus-storage/style_fabb8241.css",
    "img/avatar_placeholder.png": "/manus-storage/avatar_placeholder_0074e93d.png",
    "img/logo.png": "/manus-storage/logo_1bfe095c.png",
    "img/logo.svg": "/manus-storage/logo_83de0e49.svg",
    "img/hero/couture.jpg": "/manus-storage/couture_8afe4400.jpg",
    "img/hero/cuisine.jpg": "/manus-storage/cuisine_8b65c9cb.jpg",
    "img/hero/electricite.jpg": "/manus-storage/electricite_45fe4f51.jpg",
    "img/hero/informatique.jpg": "/manus-storage/informatique_e56b28f0.jpg",
    "img/hero/maconnerie.jpg": "/manus-storage/maconnerie_3610ec86.jpg",
    "img/hero/mecanique.jpg": "/manus-storage/mecanique_e88cb2c4.jpg",
    "img/hero/menuiserie.jpg": "/manus-storage/menuiserie_3d26771b.jpg",
    "vendor/chartjs/chart.js": "/manus-storage/chart_ea4567ab.js",
    "vendor/css/bootstrap.min.css": "/manus-storage/bootstrap.min_764ee383.css",
    "vendor/icons/bootstrap-icons.min.css": "/manus-storage/bootstrap-icons.min_16fc5d8a.css",
    "vendor/js/bootstrap.bundle.min.js": "/manus-storage/bootstrap.bundle.min_733b2261.js",
}


def ltt_url_for(endpoint, **values):
    """Redirige les ressources lourdes vers le stockage WebDev sans toucher aux templates."""
    if endpoint == "static":
        filename = values.get("filename", "")
        if filename in LTT_ASSETS:
            return LTT_ASSETS[filename]
        return url_for(endpoint, **values)
    return url_for(endpoint, **values)


def student_photo_url(photo):
    """Retourne une URL stable pour une photo élève ou un avatar de repli."""
    placeholder = ltt_url_for("static", filename="img/avatar_placeholder.png")
    if not photo:
        return placeholder
    value = str(photo).strip()
    if value.startswith(("/manus-storage/", "https://", "http://", "/static/")):
        return value
    if value.startswith("static/"):
        value = value[len("static/"):]
    value = value.lstrip("/")
    if value.startswith("uploads/students/"):
        return ltt_url_for("static", filename=value)
    return ltt_url_for("static", filename=f"uploads/students/{value}")


def dashboard_calendar_events():
    """Charge les événements de calendrier en reprenant une déconnexion MySQL ponctuelle."""
    from models import SchoolCalendarEvent
    try:
        return SchoolCalendarEvent.query.order_by(SchoolCalendarEvent.position).all()
    except OperationalError:
        db.session.rollback()
        db.session.remove()
        return SchoolCalendarEvent.query.order_by(SchoolCalendarEvent.position).all()


@app.get("/manifest.webmanifest")
def web_app_manifest():
    manifest = {
        "name": "LT Tibati",
        "short_name": "LT Tibati",
        "start_url": "/login",
        "scope": "/",
        "display": "standalone",
        "background_color": "#0B2545",
        "theme_color": "#0B2545",
        "description": "Plateforme numérique de gestion du Lycée Technique de Tibati.",
        "icons": [
            {"src": LTT_ASSETS["img/logo.png"], "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": LTT_ASSETS["img/logo.png"], "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }
    return Response(json.dumps(manifest), mimetype="application/manifest+json")


@app.get("/service-worker.js")
def service_worker():
    orbit_assets = [LTT_ASSETS[asset] for asset in (
        "img/hero/maconnerie.jpg", "img/hero/electricite.jpg", "img/hero/menuiserie.jpg",
        "img/hero/couture.jpg", "img/hero/informatique.jpg", "img/hero/cuisine.jpg", "img/hero/mecanique.jpg",
    )]
    assets = ["/manifest.webmanifest", LTT_ASSETS["css/style.css"], LTT_ASSETS["img/logo.png"], *orbit_assets]
    script = """
    const CACHE_NAME = 'ltt-shell-v21';
const ASSETS = __ASSETS__;
self.addEventListener('install', event => event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(ASSETS)).catch(() => null).then(() => self.skipWaiting())));
self.addEventListener('activate', event => event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key)))).then(() => self.clients.claim())));
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || !url.pathname.startsWith('/manus-storage/')) return;
  event.respondWith(caches.match(event.request).then(cached => cached || fetch(event.request).then(response => {
    const copy = response.clone(); caches.open(CACHE_NAME).then(cache => cache.put(event.request, copy)); return response;
  })));
});
"""
    script = script.replace("__ASSETS__", json.dumps(assets))
    return Response(script, mimetype="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/pwa-install.js")
def pwa_install_script():
    script = """
let installPrompt;
const installButtons = () => document.querySelectorAll('[data-pwa-install]');
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault(); installPrompt = event;
  installButtons().forEach(button => button.classList.remove('d-none'));
});
window.addEventListener('appinstalled', () => installButtons().forEach(button => button.classList.add('d-none')));
document.addEventListener('click', async event => {
  const button = event.target.closest('[data-pwa-install]');
  if (!button || !installPrompt) return;
  installPrompt.prompt(); await installPrompt.userChoice;
  installPrompt = null; installButtons().forEach(item => item.classList.add('d-none'));
});
if ('serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('/service-worker.js'));
"""
    return Response(script, mimetype="application/javascript", headers={"Cache-Control": "no-cache"})

db.init_app(app)

with app.app_context():
    os.makedirs(os.path.join(BASE_DIR, "instance"), exist_ok=True)
    db.create_all()
    # Migration additive et non destructive pour les observations Orientation.
    try:
        from sqlalchemy import inspect, text
        if "observations" not in {col["name"] for col in inspect(db.engine).get_columns("teacher_indicator")}:
            with db.engine.begin() as connection:
                connection.execute(text("ALTER TABLE teacher_indicator ADD COLUMN observations TEXT NULL" if db.engine.dialect.name == "mysql" else "ALTER TABLE teacher_indicator ADD COLUMN observations TEXT DEFAULT ''"))
        if "school_fees_paid" not in {col["name"] for col in inspect(db.engine).get_columns("student")}:
            with db.engine.begin() as connection:
                connection.execute(text("ALTER TABLE student ADD COLUMN school_fees_paid BOOLEAN NOT NULL DEFAULT FALSE" if db.engine.dialect.name == "mysql" else "ALTER TABLE student ADD COLUMN school_fees_paid BOOLEAN NOT NULL DEFAULT 0"))
        if "pedagogical_teacher_id" not in {col["name"] for col in inspect(db.engine).get_columns("user")}:
            with db.engine.begin() as connection:
                connection.execute(text("ALTER TABLE `user` ADD COLUMN pedagogical_teacher_id INTEGER NULL" if db.engine.dialect.name == "mysql" else "ALTER TABLE user ADD COLUMN pedagogical_teacher_id INTEGER NULL"))
    except Exception:
        app.logger.exception("Impossible d'appliquer les migrations additives")
    if os.getenv("LTT_BOOTSTRAP_MODE", "founder") == "demo":
        seed_module.seed()
    else:
        seed_module.bootstrap_founder()


# ---------------------------------------------------------------- context ---
@app.context_processor
def inject_globals():
    from utils import get_current_school_year
    user = None
    unread_msgs = 0
    unread_notifs = 0
    unread_announcements = 0
    if "user_id" in session:
        user = User.query.get(session["user_id"])
        if user:
            if user.role in ("eleve", "parent"):
                _issue_bulletin_release_notifications(user)
            unread_msgs = Message.query.filter_by(recipient_id=user.id, read=False).count()
            unread_notifs = Notification.query.filter_by(user_id=user.id, read=False).count()
            unread_announcements = Notification.query.filter_by(user_id=user.id, read=False, link="/annonces").count()
    return dict(current_user=user, unread_msgs=unread_msgs, unread_notifs=unread_notifs,
                unread_announcements=unread_announcements,
                ROLE_LABELS=ROLE_LABELS, now=datetime.utcnow(), school_year=get_current_school_year(),
                url_for=ltt_url_for, student_photo_url=student_photo_url)


def _issue_bulletin_release_notifications(user):
    """Crée une seule notification interne lorsque la date officielle de remise est atteinte."""
    approvals = BulletinApproval.query.filter(
        BulletinApproval.status == "Validé",
        BulletinApproval.official_release_date.isnot(None),
        BulletinApproval.official_release_date <= date.today(),
    ).all()
    if not approvals:
        return
    targets = []
    if user.role == "eleve" and user.student_profile:
        targets = [(user.student_profile, f"/eleve/notes")]
    elif user.role == "parent" and user.parent_profile:
        targets = [(child, f"/parent/enfant/{child.id}") for child in user.parent_profile.children]
    created = False
    for student, path in targets:
        for approval in approvals:
            if approval.class_id != student.class_id:
                continue
            link = f"{path}?term={approval.term.replace(' ', '+')}&remise={approval.id}"
            if Notification.query.filter_by(user_id=user.id, link=link).first():
                continue
            notify(user.id, f"Remise officielle — {approval.term} : le bulletin de {student.full_name} est remis aujourd’hui par le Censeur.", link)
            created = True
    if created:
        db.session.commit()


# -------------------------------------------------------------------- auth ---
@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(username=username).first()
        if user and user.active and user.check_password(password):
            session.clear()
            user.session_token = secrets.token_urlsafe(24)
            user.last_login_at = datetime.utcnow()
            db.session.commit()
            session["user_id"] = user.id
            session["role"] = user.role
            session["name"] = user.full_name
            session["session_token"] = user.session_token
            flash(f"Bienvenue, {user.full_name} !", "success")
            if user.must_change_password:
                return redirect(url_for("first_password_change"))
            return redirect(url_for("dashboard"))
        flash("Identifiant ou mot de passe incorrect.", "danger")
    from models import SchoolCalendarEvent
    upcoming_events = SchoolCalendarEvent.query.order_by(SchoolCalendarEvent.position).limit(3).all()
    public_announcements = Announcement.query.filter_by(target_role="tous").order_by(Announcement.date.desc()).limit(3).all()
    return render_template("login.html", upcoming_events=upcoming_events, public_announcements=public_announcements)


@app.before_request
def enforce_initial_password_change():
    """Garantit une session unique et empêche l’accès interne avant la première configuration."""
    if request.endpoint in {"login", "logout", "health", "static"} or not session.get("user_id"):
        return None
    user = User.query.get(session["user_id"])
    if (not user or not user.active or not session.get("session_token")
            or not user.session_token or not secrets.compare_digest(session["session_token"], user.session_token)):
        session.clear()
        flash("Session fermée : ce compte vient de se connecter depuis un autre appareil. Veuillez vous reconnecter si nécessaire.", "session_closed")
        return redirect(url_for("login"))
    if request.endpoint in {"login", "logout", "first_password_change"}:
        return None
    if user and user.must_change_password:
        flash("Veuillez définir votre mot de passe personnel avant de continuer.", "warning")
        return redirect(url_for("first_password_change"))
    return None


@app.route("/premiere-connexion", methods=["GET", "POST"])
@login_required
def first_password_change():
    user = User.query.get(session["user_id"])
    if not user or not user.must_change_password:
        return redirect(url_for("dashboard"))
    generated_password = user.plain_password
    if not generated_password:
        generated_password = generate_account_password(user.full_name, user.role)
        user.plain_password = generated_password
        db.session.commit()
    if request.method == "POST":
        user.set_password(generated_password)
        user.must_change_password = False
        db.session.commit()
        flash("Votre mot de passe personnel généré a été enregistré. Conservez-le dans un lieu sûr.", "success")
        return redirect(url_for("dashboard"))
    return render_template("first_password_change.html", user=user, generated_password=generated_password)


@app.route("/logout")
def logout():
    user = User.query.get(session.get("user_id")) if session.get("user_id") else None
    if user and session.get("session_token") and user.session_token == session.get("session_token"):
        user.session_token = None
        db.session.commit()
    session.clear()
    flash("Vous avez été déconnecté.", "info")
    return redirect(url_for("login"))


# --------------------------------------------------------------- dashboard ---
def _dashboard_filter_context(user):
    """Construit les filtres de pilotage en respectant la portée du compte."""
    from utils import user_scoped_class_ids

    scoped_ids = user_scoped_class_ids(user) if user.role in ("censeur", "censeur_crm", "chef_orientation", "surveillant_general") else None
    teacher_course_ids = None
    if user.role in ("enseignant", "conseiller_orientation") and user.teacher_profile:
        teacher_course_ids = {course.class_id for course in user.teacher_profile.courses if course.class_id}
        scoped_ids = teacher_course_ids
    class_query = SchoolClass.query
    if scoped_ids is not None:
        class_query = class_query.filter(SchoolClass.id.in_(scoped_ids))
    allowed_classes = class_query.order_by(SchoolClass.name).all()
    allowed_class_ids = {school_class.id for school_class in allowed_classes}
    allowed_department_ids = {school_class.department_id for school_class in allowed_classes}
    allowed_departments = (Department.query.filter(Department.id.in_(allowed_department_ids)).order_by(Department.name).all()
                           if allowed_department_ids else [])
    allowed_section_ids = {department.section_id for department in allowed_departments}
    sections = (Section.query.filter(Section.id.in_(allowed_section_ids)).order_by(Section.name).all()
                if allowed_section_ids else [])

    section_id = request.args.get("attendance_section_id", type=int)
    department_id = request.args.get("attendance_department_id", type=int)
    selected_class_ids = set(request.args.getlist("attendance_class_id", type=int)) & allowed_class_ids
    selected_subject_ids = set(request.args.getlist("attendance_subject_id", type=int))
    if section_id not in allowed_section_ids:
        section_id = None
    if department_id not in allowed_department_ids:
        department_id = None
    if section_id:
        allowed_departments = [d for d in allowed_departments if d.section_id == section_id]
    if department_id:
        allowed_departments = [d for d in allowed_departments if d.id == department_id]
    filtered_department_ids = {d.id for d in allowed_departments}
    filtered_classes = [c for c in allowed_classes if c.department_id in filtered_department_ids]
    filtered_class_ids = {c.id for c in filtered_classes}
    if selected_class_ids:
        selected_class_ids &= filtered_class_ids
        rate_class_ids = selected_class_ids
    else:
        rate_class_ids = filtered_class_ids
    subject_class_ids = selected_class_ids if selected_class_ids else filtered_class_ids
    if subject_class_ids:
        subjects_query = Subject.query.join(Course).filter(Course.class_id.in_(subject_class_ids))
        if user.role in ("enseignant", "conseiller_orientation") and user.teacher_profile:
            subjects_query = subjects_query.filter(Course.teacher_id == user.teacher_profile.id)
        subject_rows = subjects_query.order_by(Subject.name).all()
        unique_subjects = {}
        for subject in subject_rows:
            unique_subjects.setdefault(subject.id, subject)
        subjects = list(unique_subjects.values())
    else:
        subjects = []
    subject_ids = {subject.id for subject in subjects}
    selected_subject_ids &= subject_ids
    return {
        "sections": sections,
        "departments": allowed_departments,
        "classes": filtered_classes,
        "subjects": subjects,
        "section_id": section_id,
        "department_id": department_id,
        "class_ids": sorted(rate_class_ids),
        "subject_ids": sorted(selected_subject_ids),
        "selected_class_ids": sorted(selected_class_ids),
        "selected_subject_ids": sorted(selected_subject_ids),
    }


@app.route("/dashboard/effectifs-genre/export.xlsx")
@login_required
def dashboard_demographics_export():
    user = User.query.get(session["user_id"])
    if user.role not in {"directeur", "censeur", "censeur_crm", "chef_orientation", "conseiller_orientation", "surveillant_general"}:
        abort(403)
    class_ids = list(dict.fromkeys(request.args.getlist("attendance_class_id", type=int)))
    scoped = user_scoped_class_ids(user) if user.role in {"censeur", "surveillant_general"} else None
    if scoped is not None:
        if any(cid not in scoped for cid in class_ids):
            abort(403)
        if not class_ids:
            class_ids = list(scoped)
    query = Student.query
    if class_ids:
        query = query.filter(Student.class_id.in_(class_ids))
    students = query.all()
    keys = ("Filles", "Garçons", "Non renseigné")
    def gender(value):
        value = (value or "").strip().upper()
        return "Filles" if value in {"F", "FILLE", "FILLES"} else "Garçons" if value in {"M", "G", "GARÇON", "GARCONS", "GARÇONS"} else "Non renseigné"
    def counts(items, predicate=lambda _student: True):
        return {key: sum(1 for student in items if predicate(student) and gender(student.sex) == key) for key in keys}
    grouped = {}
    for student in students:
        grouped.setdefault(student.school_class.name if student.school_class else "Classe non renseignée", []).append(student)
    demographics = {"effectifs": counts(students), "redoublants": counts(students, lambda student: bool(student.is_repeater)), "non_redoublants": counts(students, lambda student: not bool(student.is_repeater)), "classes": []}
    for name, items in sorted(grouped.items(), key=lambda item: item[0].casefold()):
        demographics["classes"].append({"name": name, "effectifs": counts(items), "redoublants": counts(items, lambda student: bool(student.is_repeater)), "non_redoublants": counts(items, lambda student: not bool(student.is_repeater))})
    from excel_utils import demographics_workbook
    return send_file(demographics_workbook(demographics), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", as_attachment=True, download_name="Effectifs_par_genre.xlsx")


@app.route("/enseignant/presences/export.xlsx")
@roles_required("enseignant", "conseiller_orientation")
def teacher_presence_export():
    """Export Excel du même périmètre de présences que le tableau enseignant."""
    teacher = User.query.get(session["user_id"]).teacher_profile
    if not teacher:
        abort(403)
    class_id = request.args.get("presence_class_id", type=int)
    date_from_raw = (request.args.get("presence_date_from") or "").strip()
    date_to_raw = (request.args.get("presence_date_to") or "").strip()
    try:
        date_from = date.fromisoformat(date_from_raw) if date_from_raw else None
    except ValueError:
        date_from, date_from_raw = None, ""
    try:
        date_to = date.fromisoformat(date_to_raw) if date_to_raw else None
    except ValueError:
        date_to, date_to_raw = None, ""
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
        date_from_raw, date_to_raw = date_to_raw, date_from_raw
    from excel_utils import teacher_presence_workbook
    allowed_class_ids = {course.class_id for course in teacher.courses if course.class_id}
    if class_id and class_id not in allowed_class_ids:
        abort(403)
    query = (Attendance.query.join(Course).join(Student)
             .filter(Course.teacher_id == teacher.id))
    if class_id:
        query = query.filter(Student.class_id == class_id)
    if date_from:
        query = query.filter(Attendance.date >= date_from)
    if date_to:
        query = query.filter(Attendance.date <= date_to)
    query = query.options(joinedload(Attendance.student).joinedload(Student.school_class),
                          joinedload(Attendance.course).joinedload(Course.subject))
    rows = []
    for attendance in query.order_by(Attendance.date.desc(), Attendance.id.desc()).all():
        try:
            start_h, start_m = map(int, (attendance.start_time or "0:0").split(":"))
            end_h, end_m = map(int, (attendance.end_time or "0:0").split(":"))
            minutes = max(0, (end_h * 60 + end_m) - (start_h * 60 + start_m))
        except (TypeError, ValueError):
            minutes = 0
        rows.append({"attendance": attendance, "minutes": minutes, "hours": minutes / 60})
    filename = f"Presences_{teacher.user.full_name}.xlsx".replace(" ", "_")
    return send_file(teacher_presence_workbook(teacher, rows, date_from_raw, date_to_raw),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


def _equipment_inventory_rows(user, name_filter="", room_type="", department_id=None):
    """Retourne l'inventaire agrégé dans le périmètre du Chef des Travaux."""
    from utils import user_scoped_department_ids

    query = Equipment.query.join(Room)
    if user.role == "chef_crm":
        query = query.filter(Room.department_id.is_(None))
    elif user.role == "chef_travaux":
        scoped_ids = user_scoped_department_ids(user)
        if scoped_ids is not None:
            query = query.filter(Room.department_id.in_(scoped_ids)) if scoped_ids else query.filter(db.false())
    name_filter = (name_filter or "").strip().casefold()
    if name_filter:
        query = query.filter(db.func.lower(Equipment.name).contains(name_filter))
    if room_type:
        query = query.filter(Room.type == room_type)
    if department_id:
        query = query.filter(Room.department_id == department_id)

    grouped = {}
    for equipment in query.options(joinedload(Equipment.room)).all():
        key = (equipment.name or "").strip().casefold()
        row = grouped.setdefault(key, {
            "designation": (equipment.name or "").strip(),
            "departments": set(),
            "operationnel": 0,
            "panne": 0,
            "maintenance": 0,
        })
        if equipment.room and equipment.room.department:
            row["departments"].add(equipment.room.department.name)
        quantity = max(int(equipment.quantity or 1), 0)
        if equipment.status == "En panne":
            row["panne"] += quantity
        elif equipment.status == "En maintenance":
            row["maintenance"] += quantity
        else:
            row["operationnel"] += quantity
    for row in grouped.values():
        row["departement"] = ", ".join(sorted(row.pop("departments"), key=str.casefold)) or "Commun"
        row["total"] = row["operationnel"] + row["panne"] + row["maintenance"]
    return sorted(grouped.values(), key=lambda row: row["designation"].casefold())


@app.route("/dashboard/chef-travaux/equipements/export")
@roles_required("chef_travaux", "chef_crm")
def chef_travaux_equipment_export():
    user = User.query.get(session["user_id"])
    rows = _equipment_inventory_rows(user, request.args.get("equipment_name"), request.args.get("equipment_room_type"), request.args.get("department_id", type=int))
    from excel_utils import equipment_inventory_workbook
    return send_file(
        equipment_inventory_workbook(rows),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="Inventaire_des_equipements.xlsx",
    )


@app.route("/dashboard")
@login_required
def dashboard():
    role = session["role"]
    user = User.query.get(session["user_id"])
    dashboard_filters = _dashboard_filter_context(user)

    def student_demographics(class_ids=None):
        query = Student.query
        if class_ids is not None:
            query = query.filter(Student.class_id.in_(class_ids)) if class_ids else query.filter(db.false())
        students = query.all()
        def gender(value):
            value = (value or "").strip().upper()
            return "Filles" if value in {"F", "FILLE", "FILLES"} else "Garçons" if value in {"M", "G", "GARÇON", "GARCONS", "GARÇONS"} else "Non renseigné"
        keys = ("Filles", "Garçons", "Non renseigné")
        def counts(items, predicate=lambda _student: True):
            return {key: sum(1 for student in items if predicate(student) and gender(student.sex) == key) for key in keys}
        class_rows = {}
        for student in students:
            class_name = student.school_class.name if student.school_class else "Classe non renseignée"
            class_rows.setdefault(class_name, []).append(student)
        return {"effectifs": counts(students),
                "redoublants": counts(students, lambda student: bool(student.is_repeater)),
                "non_redoublants": counts(students, lambda student: not bool(student.is_repeater)),
                "classes": [{"name": name, "effectifs": counts(items),
                             "redoublants": counts(items, lambda student: bool(student.is_repeater)),
                             "non_redoublants": counts(items, lambda student: not bool(student.is_repeater))}
                            for name, items in sorted(class_rows.items(), key=lambda item: item[0].casefold())]}

    if role == "directeur":
        stats = dict(
            students=Student.query.count(),
            teachers=Teacher.query.count(),
            parents=Parent.query.count(),
            classes=SchoolClass.query.count(),
            sections=Section.query.count(),
            rooms=Room.query.count(),
            absences_month=Attendance.query.filter_by(type="Absence").count(),
            sanctions=Sanction.query.count(),
            maintenance_open=MaintenanceRequest.query.filter(MaintenanceRequest.status != "Résolue").count(),
            demographics=student_demographics(dashboard_filters["class_ids"]),
        )
        by_section = [(name, count) for name, count in
                      db.session.query(Section.name, db.func.count(Student.id))
                      .select_from(Section)
                      .outerjoin(Department, Department.section_id == Section.id)
                      .outerjoin(SchoolClass, SchoolClass.department_id == Department.id)
                      .outerjoin(Student, Student.class_id == SchoolClass.id)
                      .group_by(Section.id, Section.name).order_by(Section.name).all()]
        recent_announcements = Announcement.query.order_by(Announcement.date.desc()).limit(5).all()
        from utils import dashboard_rates, department_success_rates, evolution_series, dashboard_alerts, recent_activity_feed
        rates = dashboard_rates(dashboard_filters["class_ids"], dashboard_filters["subject_ids"])
        success_by_dept = department_success_rates()
        evolution = evolution_series()
        alerts = dashboard_alerts()
        activities = recent_activity_feed()
        calendar_events = dashboard_calendar_events()
        setup_steps = [
            {"label": "Structurer les sections et filières", "value": stats["sections"], "endpoint": "dir_structure", "icon": "bi-diagram-3-fill"},
            {"label": "Créer les classes", "value": stats["classes"], "endpoint": "dir_structure", "icon": "bi-building"},
            {"label": "Ajouter l’équipe éducative", "value": stats["teachers"], "endpoint": "dir_users", "icon": "bi-person-workspace"},
            {"label": "Déclarer les salles et ateliers", "value": stats["rooms"], "endpoint": "rooms_list", "icon": "bi-door-open-fill"},
            {"label": "Inscrire les premiers élèves", "value": stats["students"], "endpoint": "student_enroll", "icon": "bi-mortarboard-fill"},
        ]
        setup_progress = round(100 * sum(1 for item in setup_steps if item["value"] > 0) / len(setup_steps))
        chart_summary = {
            "labels": ["Filières", "Classes", "Équipe", "Élèves"],
            "values": [Department.query.count(), stats["classes"], stats["teachers"], stats["students"]],
        }
        total_capacity = sum((school_class.capacity or 0) for school_class in SchoolClass.query.all())
        school_summary = {
            "capacity": total_capacity,
            "available_seats": max(total_capacity - stats["students"], 0),
            "student_teacher_ratio": round(stats["students"] / stats["teachers"], 1) if stats["teachers"] else None,
            "classes_per_teacher": round(stats["classes"] / stats["teachers"], 1) if stats["teachers"] else None,
        }
        return render_template("dashboard_directeur.html", stats=stats, by_section=by_section,
                                announcements=recent_announcements, rates=rates, success_by_dept=success_by_dept,
                                evolution=evolution, alerts=alerts, activities=activities, calendar_events=calendar_events,
                                setup_steps=setup_steps, setup_progress=setup_progress, chart_summary=chart_summary,
                                school_summary=school_summary,
                                is_founder_setup=User.query.count() == 1 and stats["students"] == 0,
                                dashboard_filters=dashboard_filters)

    if role == "animateur_pedagogique":
        teacher = user.pedagogical_teacher
        assignments = (PedagogicalAnimator.query.filter_by(teacher_id=teacher.id)
                       .order_by(PedagogicalAnimator.division).all()) if teacher else []
        subject_ids = sorted({subject.id for assignment in assignments for subject in assignment.subjects})
        scoped_courses = (Course.query.filter(Course.subject_id.in_(subject_ids or [-1])).all()
                          if teacher else [])
        class_ids = sorted({course.class_id for course in scoped_courses})
        stats = {
            "students": Student.query.filter(Student.class_id.in_(class_ids)).count() if class_ids else 0,
            "classes": len(class_ids),
            "subjects": len(subject_ids),
            "courses": len(scoped_courses),
        }
        from utils import dashboard_rates
        rates = dashboard_rates(class_ids, subject_ids)
        return render_template("dashboard_animateur_pedagogique.html", teacher=teacher, assignments=assignments,
                               stats=stats, rates=rates, dashboard_filters={"class_ids": class_ids,
                                                                              "subject_ids": subject_ids})

    if role in ("censeur", "chef_orientation"):
        from utils import user_scoped_class_ids, user_scoped_department_ids
        scoped_ids = user_scoped_class_ids(user)
        if scoped_ids is not None:
            students_count = Student.query.filter(Student.class_id.in_(scoped_ids)).count()
            teachers_count = Teacher.query.join(Department).filter(Department.section_id == user.section_id).count()
            schedules_count = ScheduleEntry.query.join(Course).filter(Course.class_id.in_(scoped_ids)).count()
        else:
            students_count = Student.query.count()
            teachers_count = Teacher.query.count()
            schedules_count = ScheduleEntry.query.count()
        recent_absences = Attendance.query.order_by(Attendance.date.desc()).limit(10).all()
        recent_sanctions = Sanction.query.order_by(Sanction.date.desc()).limit(5).all()
        stats = dict(students=students_count, teachers=teachers_count, rooms=Room.query.count())
        from utils import dashboard_rates, department_success_rates, evolution_series, dashboard_alerts, recent_activity_feed
        scoped_dept_ids = user_scoped_department_ids(user)
        subjects_count = Subject.query.filter(Subject.department_id.in_(scoped_dept_ids)).count() if scoped_dept_ids else Subject.query.count()
        stats = dict(students=students_count, teachers=teachers_count, rooms=Room.query.count(),
                     schedules=schedules_count, subjects=subjects_count,
                     demographics=student_demographics(dashboard_filters["class_ids"]))
        rates = dashboard_rates(dashboard_filters["class_ids"], dashboard_filters["subject_ids"])
        success_by_dept = department_success_rates(scoped_dept_ids)
        evolution = evolution_series(scoped_ids)
        alerts = dashboard_alerts(scoped_ids, scoped_dept_ids)
        activities = recent_activity_feed(scoped_ids, scoped_dept_ids)
        calendar_events = dashboard_calendar_events()
        return render_template("dashboard_censeur.html", rates=rates, success_by_dept=success_by_dept,
                                evolution=evolution, alerts=alerts, activities=activities,
                                recent_absences=recent_absences, recent_sanctions=recent_sanctions, stats=stats,
                                calendar_events=calendar_events, dashboard_filters=dashboard_filters)

    if role == "censeur_crm":
        teacher_count = (Course.query.join(Subject)
                         .filter(Subject.category == "Enseignements Généraux")
                         .with_entities(Course.teacher_id).distinct().count())
        stats = dict(students=Student.query.count(), teachers=teacher_count,
                     rooms=Room.query.count(), demographics=student_demographics(dashboard_filters["class_ids"]))
        from utils import dashboard_rates, department_success_rates, evolution_series, dashboard_alerts, recent_activity_feed
        rates = dashboard_rates(dashboard_filters["class_ids"], dashboard_filters["subject_ids"])
        success_by_dept = department_success_rates()
        evolution = evolution_series()
        alerts = dashboard_alerts()
        activities = recent_activity_feed()
        calendar_events = dashboard_calendar_events()
        return render_template("dashboard_censeur.html", rates=rates, success_by_dept=success_by_dept,
                                evolution=evolution, alerts=alerts, activities=activities,
                                recent_absences=[], recent_sanctions=[], stats=stats, calendar_events=calendar_events,
                                dashboard_filters=dashboard_filters)

    if role == "surveillant_general":
        from utils import user_scoped_class_ids
        scoped_ids = user_scoped_class_ids(user)
        att_q = Attendance.query
        sanction_q = Sanction.query
        reward_q = Reward.query
        students_count = Student.query.count()
        if scoped_ids is not None:
            att_q = att_q.join(Student).filter(Student.class_id.in_(scoped_ids))
            sanction_q = sanction_q.join(Student).filter(Student.class_id.in_(scoped_ids))
            reward_q = reward_q.join(Student).filter(Student.class_id.in_(scoped_ids))
            students_count = Student.query.filter(Student.class_id.in_(scoped_ids)).count()
        stats = dict(
            students=students_count,
            absences_month=att_q.filter(Attendance.type == "Absence").count(),
            retards_month=att_q.filter(Attendance.type == "Retard").count(),
            unjustified=att_q.filter(Attendance.justified == False).count(),  # noqa: E712
            sanctions=sanction_q.count(),
            rewards=reward_q.count(),
            demographics=student_demographics(dashboard_filters["class_ids"]),
        )
        recent_absences = att_q.order_by(Attendance.date.desc()).limit(10).all()
        recent_sanctions = sanction_q.order_by(Sanction.date.desc()).limit(5).all()
        from utils import dashboard_alerts, dashboard_rates
        rates = dashboard_rates(dashboard_filters["class_ids"], dashboard_filters["subject_ids"])
        return render_template("dashboard_surveillant.html", stats=stats, rates=rates,
                                recent_absences=recent_absences, recent_sanctions=recent_sanctions,
                                life_alerts=dashboard_alerts(class_ids=scoped_ids), dashboard_filters=dashboard_filters)

    if role == "intendant":
        total_students = Student.query.count()
        paid_students_count = Student.query.filter(Student.school_fees_paid == True).count()  # noqa: E712
        unpaid_students_count = total_students - paid_students_count
        paid_students = (Student.query.filter(Student.school_fees_paid == True)  # noqa: E712
                         .order_by(db.func.lower(Student.first_name), db.func.lower(Student.last_name), Student.id)
                         .limit(12).all())
        tuition_stats = {
            "total": total_students,
            "paid": paid_students_count,
            "unpaid": unpaid_students_count,
            "paid_rate": round(100 * paid_students_count / total_students, 1) if total_students else 0,
        }
        return render_template("dashboard_intendant.html", tuition_stats=tuition_stats,
                               paid_students=paid_students)

    if role == "chef_apps":
        return render_template("dashboard_apps.html")

    if role in ("chef_travaux", "chef_crm"):
        from utils import user_scoped_department_ids
        scoped_ids = user_scoped_department_ids(user) if role == "chef_travaux" else None
        if role == "chef_crm":
            rooms_q = Room.query.filter(Room.department_id.is_(None))
        elif scoped_ids is not None:
            rooms_q = Room.query.filter(Room.department_id.in_(scoped_ids))
        else:
            rooms_q = Room.query
        rooms = rooms_q.all()
        room_ids = [room.id for room in rooms]
        stats = dict(
            rooms=len(room_ids),
            ateliers=sum(1 for room in rooms if room.type == "Atelier"),
            laboratoires=sum(1 for room in rooms if room.type == "Laboratoire"),
            salles=sum(1 for room in rooms if room.type == "Salle"),
            equipments=Equipment.query.filter(Equipment.room_id.in_(room_ids)).count() if room_ids else 0,
            maintenance_open=MaintenanceRequest.query.filter(
                MaintenanceRequest.status != "Résolue", MaintenanceRequest.room_id.in_(room_ids)).count() if room_ids else 0,
        )
        recent_maintenance = (MaintenanceRequest.query.filter(MaintenanceRequest.room_id.in_(room_ids))
                               .order_by(MaintenanceRequest.date.desc()).limit(8).all()) if room_ids else []
        from utils import equipment_rates
        rates = equipment_rates(room_ids, scoped_ids if role == "chef_travaux" else None)
        equipment_name = request.args.get("equipment_name", "").strip()
        equipment_room_type = request.args.get("equipment_room_type", "").strip()
        equipment_department_id = request.args.get("equipment_department_id", type=int)
        department_query = Department.query.order_by(Department.name)
        if scoped_ids is not None:
            department_query = department_query.filter(Department.id.in_(scoped_ids))
        equipment_departments = department_query.all()
        if equipment_department_id and equipment_department_id not in {item.id for item in equipment_departments}:
            abort(403)
        equipment_rows = _equipment_inventory_rows(user, equipment_name, equipment_room_type, equipment_department_id)
        return render_template("dashboard_chef_travaux.html", stats=stats, recent_maintenance=recent_maintenance,
                               rates=rates, equipment_rows=equipment_rows,
                               equipment_name=equipment_name, equipment_room_type=equipment_room_type,
                               equipment_department_id=equipment_department_id, equipment_departments=equipment_departments)

    if role in ("enseignant", "conseiller_orientation"):
        teacher = user.teacher_profile
        if not teacher and role == "conseiller_orientation":
            # Un conseiller affecté à des cours dispose du même profil pédagogique
            # qu’un enseignant ; la création ne touche pas à ses identifiants.
            teacher = Teacher(user_id=user.id, specialty="Orientation Scolaire",
                              grade=user.grade or "", hours_due=30)
            db.session.add(teacher)
            db.session.commit()
        if teacher:
            my_schedule = (ScheduleEntry.query.join(Course)
                           .filter(Course.teacher_id == teacher.id)
                           .order_by(ScheduleEntry.day, ScheduleEntry.start_time, Course.class_id, Course.subject_id)
                           .all())
            scheduled_ids = list(dict.fromkeys(entry.course_id for entry in my_schedule))
            courses_by_id = {course.id: course for course in teacher.courses if course.id in scheduled_ids}
            courses = [courses_by_id[course_id] for course_id in scheduled_ids if course_id in courses_by_id]
        else:
            my_schedule = []
            courses = []
        teacher_class_ids = sorted({course.class_id for course in courses if course.class_id})
        teacher_subject_ids = sorted({course.subject_id for course in courses if course.subject_id})
        selected_presence_class_id = request.args.get("presence_class_id", type=int)
        presence_date_from_raw = (request.args.get("presence_date_from") or "").strip()
        presence_date_to_raw = (request.args.get("presence_date_to") or "").strip()
        try:
            presence_date_from = date.fromisoformat(presence_date_from_raw) if presence_date_from_raw else None
        except ValueError:
            presence_date_from = None
            presence_date_from_raw = ""
        try:
            presence_date_to = date.fromisoformat(presence_date_to_raw) if presence_date_to_raw else None
        except ValueError:
            presence_date_to = None
            presence_date_to_raw = ""
        if presence_date_from and presence_date_to and presence_date_from > presence_date_to:
            presence_date_from, presence_date_to = presence_date_to, presence_date_from
            presence_date_from_raw, presence_date_to_raw = presence_date_to_raw, presence_date_from_raw
        teacher_presence_rows = []
        teacher_absence_hours = 0
        teacher_absent_students = []
        if teacher:
            # Périmètre strict : uniquement les appels rattachés aux cours de
            # cet enseignant, jamais les absences d’une classe entière.
            own_attendances = (Attendance.query.join(Course)
                               .filter(Course.teacher_id == teacher.id,
                                       Attendance.type == "Absence").all())
            presence_query = (Attendance.query.join(Course).join(Student)
                              .filter(Course.teacher_id == teacher.id))
            if selected_presence_class_id in teacher_class_ids:
                presence_query = presence_query.filter(Student.class_id == selected_presence_class_id)
            elif selected_presence_class_id:
                selected_presence_class_id = None
            if presence_date_from:
                presence_query = presence_query.filter(Attendance.date >= presence_date_from)
            if presence_date_to:
                presence_query = presence_query.filter(Attendance.date <= presence_date_to)
            presence_query = presence_query.options(joinedload(Attendance.student).joinedload(Student.school_class),
                                                     joinedload(Attendance.course).joinedload(Course.subject))
            for attendance in presence_query.order_by(Attendance.date.desc(), Attendance.id.desc()).all():
                try:
                    start_h, start_m = map(int, (attendance.start_time or "0:0").split(":"))
                    end_h, end_m = map(int, (attendance.end_time or "0:0").split(":"))
                    minutes = max(0, (end_h * 60 + end_m) - (start_h * 60 + start_m))
                except (TypeError, ValueError):
                    minutes = 0
                teacher_presence_rows.append({"attendance": attendance, "minutes": minutes,
                                              "hours": minutes / 60})
            total_minutes = 0
            absence_by_student = {}
            for attendance in own_attendances:
                try:
                    start_h, start_m = map(int, (attendance.start_time or "0:0").split(":"))
                    end_h, end_m = map(int, (attendance.end_time or "0:0").split(":"))
                    minutes = max(0, (end_h * 60 + end_m) - (start_h * 60 + start_m))
                    total_minutes += minutes
                    absence_by_student.setdefault(attendance.student_id, {"student": attendance.student, "minutes": 0})["minutes"] += minutes
                except (TypeError, ValueError):
                    continue
            teacher_absence_hours = total_minutes // 60
            teacher_absent_students = sorted(
                ({"student": item["student"], "hours": item["minutes"] // 60} for item in absence_by_student.values()),
                key=lambda item: ((item["student"].first_name or "").strip().casefold(),
                                  (item["student"].last_name or "").strip().casefold(), item["student"].id),
            )
        from utils import dashboard_rates
        return render_template("dashboard_enseignant.html", teacher=teacher, courses=courses,
                                schedule=my_schedule,
                                teacher_absence_hours=teacher_absence_hours,
                                teacher_absent_students=teacher_absent_students,
                                teacher_presence_rows=teacher_presence_rows,
                                teacher_presence_classes=sorted({course.school_class for course in courses if course.school_class},
                                                                key=lambda item: (item.name or "").casefold()),
                                selected_presence_class_id=selected_presence_class_id,
                                presence_date_from=presence_date_from_raw,
                                presence_date_to=presence_date_to_raw,
                                rates=dashboard_rates(dashboard_filters["class_ids"], dashboard_filters["subject_ids"], teacher.id) if teacher else {
                                    "success_rate": 0, "absence_rate": 0, "attendance_rate": 100,
                                    "retard_rate": 0, "active_rate": 0,
                                }, dashboard_filters=dashboard_filters)

    if role == "eleve":
        student = user.student_profile
        avg = general_average(student.id) if student else None
        recent_grades = Grade.query.filter_by(student_id=student.id).order_by(Grade.date.desc()).limit(6).all() if student else []
        announcements = Announcement.query.filter(Announcement.target_role.in_(["tous", "eleve"])).order_by(Announcement.date.desc()).limit(5).all()
        return render_template("dashboard_eleve.html", student=student, avg=avg,
                                recent_grades=recent_grades, announcements=announcements)

    if role == "parent":
        parent = user.parent_profile
        children = parent.children if parent else []
        child_data = [(c, general_average(c.id)) for c in children]
        announcements = Announcement.query.filter(Announcement.target_role.in_(["tous", "parent"])).order_by(Announcement.date.desc()).limit(5).all()
        return render_template("dashboard_parent.html", child_data=child_data, announcements=announcements)

    abort(403)


# ----------------------------------------------------------------- profil ---
@app.route("/profil", methods=["GET", "POST"])
@login_required
def profil():
    user = User.query.get(session["user_id"])
    if request.method == "POST":
        user.email = request.form.get("email", user.email).strip()
        user.phone = request.form.get("phone", user.phone).strip()
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm_pw = request.form.get("confirm_password", "")

        password_error = False
        if new_pw or current_pw or confirm_pw:
            if not current_pw or not user.check_password(current_pw):
                flash("Votre mot de passe actuel est incorrect.", "danger")
                password_error = True
            elif len(new_pw) < 8:
                flash("Le nouveau mot de passe doit contenir au moins 8 caractères.", "danger")
                password_error = True
            elif new_pw != confirm_pw:
                flash("La confirmation du nouveau mot de passe ne correspond pas.", "danger")
                password_error = True
            elif new_pw == current_pw:
                flash("Le nouveau mot de passe doit être différent de l’ancien.", "danger")
                password_error = True
            else:
                user.set_password(new_pw)
                flash("Mot de passe mis à jour.", "success")
        db.session.commit()
        if not password_error:
            flash("Profil mis à jour.", "success")
        return redirect(url_for("profil"))
    return render_template("profil.html", user=user)


# --------------------------------------------------------------- messages ---
@app.route("/messages")
@login_required
def messages_inbox():
    uid = session["user_id"]
    box = request.args.get("box", "reception")
    if box == "envois":
        msgs = Message.query.filter_by(sender_id=uid).order_by(Message.date.desc()).all()
    else:
        msgs = Message.query.filter_by(recipient_id=uid).order_by(Message.date.desc()).all()
    return render_template("messages.html", msgs=msgs, box=box)


@app.route("/messages/nouveau", methods=["GET", "POST"])
@login_required
def messages_new():
    user = User.query.get(session["user_id"])
    # Destinataires autorisés selon le rôle
    role = user.role
    if role in ("directeur", "censeur"):
        candidates = User.query.filter(User.id != user.id).order_by(User.role, User.full_name).all()
    elif role == "enseignant":
        candidates = User.query.filter(User.role.in_(["directeur", "censeur", "eleve", "parent"])).order_by(User.role, User.full_name).all()
    elif role == "eleve":
        candidates = User.query.filter(User.role.in_(["directeur", "censeur", "enseignant"])).order_by(User.role, User.full_name).all()
    else:  # parent
        candidates = User.query.filter(User.role.in_(["directeur", "censeur", "enseignant"])).order_by(User.role, User.full_name).all()

    prefill_to = request.args.get("to", type=int)

    if request.method == "POST":
        recipient_id = request.form.get("recipient_id", type=int)
        subject = request.form.get("subject", "").strip()
        body = request.form.get("body", "").strip()
        if not (recipient_id and subject and body):
            flash("Veuillez remplir tous les champs.", "warning")
        else:
            db.session.add(Message(sender_id=user.id, recipient_id=recipient_id, subject=subject, body=body))
            notify(recipient_id, f"Nouveau message de {user.full_name} : {subject}", link=url_for("messages_inbox"))
            db.session.commit()
            flash("Message envoyé.", "success")
            return redirect(url_for("messages_inbox"))
    return render_template("message_new.html", candidates=candidates, prefill_to=prefill_to)


@app.route("/messages/<int:msg_id>")
@login_required
def message_view(msg_id):
    msg = Message.query.get_or_404(msg_id)
    uid = session["user_id"]
    if uid not in (msg.sender_id, msg.recipient_id):
        abort(403)
    if msg.recipient_id == uid and not msg.read:
        msg.read = True
        db.session.commit()
    return render_template("message_view.html", msg=msg)


# ------------------------------------------------------------ annonces ---
@app.route("/annonces", methods=["GET", "POST"])
@login_required
def announcements():
    user = User.query.get(session["user_id"])
    if request.method == "POST" and user.role in ("directeur", "censeur", "chef_orientation"):
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        target = request.form.get("target_role", "tous")
        if title and body:
            allowed_targets = {"tous", "enseignant", "eleve", "parent", "censeur", "chef_travaux"}
            if target not in allowed_targets:
                target = "tous"
            announcement = Announcement(title=title, body=body, author_id=user.id, target_role=target)
            db.session.add(announcement)
            db.session.flush()
            target_roles = {"directeur", "censeur", "chef_travaux", "chef_orientation", "enseignant", "eleve", "parent"} if target == "tous" else {target}
            for recipient in User.query.filter(User.active == True, User.role.in_(target_roles)).all():  # noqa: E712
                notify(recipient.id, f"Nouvelle annonce : {title}", "/annonces")
            db.session.commit()
            flash("Annonce publiée.", "success")
        return redirect(url_for("announcements"))

    if user.role in ("directeur", "censeur", "chef_orientation"):
        items = Announcement.query.order_by(Announcement.date.desc()).all()
    else:
        items = Announcement.query.filter(Announcement.target_role.in_(["tous", user.role])).order_by(Announcement.date.desc()).all()
        Notification.query.filter_by(user_id=user.id, read=False, link="/annonces").update({"read": True}, synchronize_session=False)
        db.session.commit()
    return render_template("announcements.html", items=items)


@app.route("/annonces/<int:announcement_id>/modifier", methods=["GET", "POST"])
@roles_required("directeur")
def announcement_edit(announcement_id):
    announcement = Announcement.query.get_or_404(announcement_id)
    if request.method == "POST":
        announcement.title = request.form.get("title", announcement.title).strip()
        announcement.body = request.form.get("body", announcement.body).strip()
        announcement.target_role = request.form.get("target_role", announcement.target_role)
        if not announcement.title or not announcement.body:
            flash("Le titre et le message sont obligatoires.", "danger")
        else:
            db.session.commit()
            flash("Annonce modifiée.", "success")
            return redirect(url_for("announcements"))
    return render_template("announcement_edit.html", announcement=announcement)


@app.post("/annonces/<int:announcement_id>/supprimer")
@roles_required("directeur")
def announcement_delete(announcement_id):
    announcement = Announcement.query.get_or_404(announcement_id)
    db.session.delete(announcement)
    db.session.commit()
    flash("Annonce supprimée.", "info")
    return redirect(url_for("announcements"))


@app.route("/notifications/lu/<int:notif_id>")
@login_required
def notif_read(notif_id):
    n = Notification.query.get_or_404(notif_id)
    if n.user_id != session["user_id"]:
        abort(403)
    n.read = True
    db.session.commit()
    return redirect(n.link or url_for("dashboard"))


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="Accès refusé — vous n'avez pas la permission d'accéder à cette page."), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="Page introuvable."), 404

@app.errorhandler(500)
def internal_error(e):
    db.session.rollback()
    return render_template("error.html", code=500, message="Une erreur inattendue est survenue. Réessayez ou contactez l'administration."), 500

@app.get("/health")
def health():
    return jsonify({"status": "ok", "service": "ltt", "environment": app.config["ENVIRONMENT"]})


@app.get("/manus-routes.json")
def manus_routes_manifest():
    """Expose the public page routes for the managed Preview runtime."""
    routes = []
    for rule in app.url_map.iter_rules():
        path = rule.rule
        if (rule.endpoint == "manus_routes_manifest" or "GET" not in rule.methods
                or path.startswith(("/api/", "/static/", "/manus-storage/", "/health"))):
            continue
        path = re.sub(r"<[^:>]+:([^>]+)>", r":\1", path)
        path = re.sub(r"<([^>]+)>", r":\1", path)
        if not path.startswith("/") or "//" in path or any(char.isspace() for char in path):
            continue
        endpoint_title = rule.endpoint.rsplit(".", 1)[-1].replace("_", " ").strip().title()
        routes.append({"path": path, "title": endpoint_title[:256]})
    routes.sort(key=lambda item: (item["path"], item["title"]))
    return jsonify({"routes": routes})


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.pop("X-Frame-Options", None)
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response

# Enregistrement des routes par rôle (importées après la création de `app`
# pour éviter les imports circulaires).
import directeur_routes   # noqa: E402,F401
import censeur_routes     # noqa: E402,F401
import enseignant_routes  # noqa: E402,F401
import eleve_routes       # noqa: E402,F401
import parent_routes      # noqa: E402,F401
import import_routes      # noqa: E402,F401
import life_school_routes # noqa: E402,F401
import evaluation_routes  # noqa: E402,F401
import bulletin_qr        # noqa: E402,F401  # route publique QR chargée au démarrage
