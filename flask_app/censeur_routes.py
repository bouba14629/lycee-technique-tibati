from datetime import date, datetime, timedelta
import re
import unicodedata
from flask import render_template, request, redirect, url_for, flash, session, abort
from sqlalchemy import and_, or_
from sqlalchemy.orm import joinedload, selectinload
from app import app, db
from models import (
    SchoolClass, Course, Room, ScheduleEntry, Attendance, Sanction, Student, Department, Section, Subject, Teacher, User,
    Grade, PlannedAssessment, BulletinApproval, BulletinWorkAppreciation, OrientationAssignment,
    TeacherIndicator, CustomIndicatorValue, PedagogicalAnimator,
)
from utils import (roles_required, check_schedule_conflict, DAYS, general_average, subject_averages,
                    OFFICIAL_PERIODS, build_official_grid, filled_official_slots, user_scoped_class_ids, user_scoped_department_ids, TERMS,
                    TERM_SEQUENCES, council_statistics, sort_classes_by_level, annual_bulletin_data,
                    bulletin_data, scheduled_courses_for_class, get_current_school_year, schedule_extra_hours)


PEDAGOGICAL_HOURS_DUE_OPTIONS = (22, 25, 30, 44, 50, 60, 66, 75, 88, 90, 100, 110, 120, 125, 132, 150, 154, 176, 180, 190, 198, 210)


def _pedagogical_hours_due_allowed(value, current=None):
    """Autorise les options officielles ou la réédition inchangée d’une ancienne valeur."""
    return value in PEDAGOGICAL_HOURS_DUE_OPTIONS or (current is not None and value == current)


def _is_stt_class(school_class):
    """Retourne vrai uniquement pour les classes rattachées à la section STT."""
    section = school_class.department.section if school_class and school_class.department else None
    values = ((section.code if section else ""), (section.name if section else ""))
    return any((value or "").strip().upper() == "STT" for value in values)


# Niveaux concernés par l’orientation vers la classe immédiatement supérieure.
ORIENTATION_SOURCE_LEVELS = ("1A", "2nde")
ORIENTATION_NEXT_LEVEL = {"1A": "2A", "2A": "3A", "3A": "4A", "4A": "2nde", "2nde": "P"}


def _orientation_target_classes(school_class):
    next_level = ORIENTATION_NEXT_LEVEL.get(school_class.level)
    current_department = school_class.department
    section_id = current_department.section_id if current_department else None
    if not next_level or not section_id:
        return []
    return (SchoolClass.query.filter_by(level=next_level).join(Department)
            .filter(Department.section_id == section_id)
            .order_by(db.func.lower(Department.name), db.func.lower(SchoolClass.name)).all())


@app.route("/orientation", methods=["GET", "POST"])
@roles_required("chef_orientation")
def orientation_assignments():
    """Affecte une classe supérieure aux élèves du premier cycle et de Seconde."""
    school_year = get_current_school_year()
    classes = SchoolClass.query.filter(SchoolClass.level.in_(ORIENTATION_SOURCE_LEVELS)).join(Department).order_by(
        db.func.lower(Department.name), db.func.lower(SchoolClass.name)
    ).all()
    class_id = request.values.get("class_id", type=int)
    cls = SchoolClass.query.get_or_404(class_id) if class_id else None
    if cls and cls.level not in ORIENTATION_SOURCE_LEVELS:
        abort(403)
    if request.method == "POST":
        if not cls:
            flash("Sélectionnez une classe avant d’enregistrer l’orientation.", "warning")
            return redirect(url_for("orientation_assignments"))
        targets = {item.id: item for item in _orientation_target_classes(cls)}
        students = sorted(list(cls.students), key=lambda item: ((item.first_name or "").casefold(),
                                                                  (item.last_name or "").casefold()))
        saved = {item.student_id: item for item in OrientationAssignment.query.filter_by(school_year=school_year)
                 .join(Student).filter(Student.class_id == cls.id).all()}
        for student in students:
            raw_target_id = request.form.get(f"target_class_{student.id}", "").strip()
            current = saved.get(student.id)
            if not raw_target_id:
                if current:
                    db.session.delete(current)
                continue
            try:
                target_id = int(raw_target_id)
            except ValueError:
                flash(f"Classe d’orientation invalide pour {student.full_name}.", "danger")
                continue
            if target_id not in targets:
                flash(f"La classe choisie n’est pas autorisée pour {student.full_name}.", "danger")
                continue
            if not current:
                db.session.add(OrientationAssignment(student_id=student.id, school_year=school_year,
                                                     target_class_id=target_id, updated_by_id=session["user_id"]))
            else:
                current.target_class_id = target_id
                current.updated_by_id = session["user_id"]
        db.session.commit()
        flash("Les choix d’orientation ont été enregistrés.", "success")
        return redirect(url_for("orientation_assignments", class_id=cls.id))
    rows = []
    if cls:
        targets = _orientation_target_classes(cls)
        saved = {item.student_id: item for item in OrientationAssignment.query.filter_by(school_year=school_year)
                 .join(Student).filter(Student.class_id == cls.id).all()}
        students = sorted(list(cls.students), key=lambda item: ((item.first_name or "").casefold(),
                                                                  (item.last_name or "").casefold()))
        rows = [{"student": student, "targets": targets, "saved": saved.get(student.id)} for student in students]
    return render_template("orientation_assignments.html", classes=classes, cls=cls, class_id=class_id,
                           rows=rows, school_year=school_year)


def _subject_compatible_with_class(subject, school_class):
    """Vérifie qu’une matière partagée ou un tronc commun correspond à la classe cible."""
    if not subject or not school_class:
        return False
    if subject.is_tronc_commun:
        return subject.class_id == school_class.id
    if subject.class_id is not None:
        return False
    return subject.department_id is None or subject.department_id == school_class.department_id


def _crm_subject_filter(query):
    """Matières numériques suivies par le Centre de Ressources Multimédia."""
    return query.filter(or_(Subject.name.ilike("%informatique%"),
                           Subject.name.ilike("%bureautique%"),
                           Subject.name.ilike("%cgao%")))


def _cross_section_subject_condition(user):
    """Construit la condition des matières transversales autorisées."""
    if user.section and (user.section.code or "").strip().casefold() == "stt":
        return or_(Subject.name.ilike("%gso%"),
                   Subject.name.ilike("%marketing%"),
                   Subject.name.ilike("%entrepreneuriat%"),
                   Subject.name.ilike("%vie sociale%"))
    return or_(Subject.name.ilike("%gso%"), Subject.name.ilike("%marketing%"))


def _cross_section_subject_filter(query, user):
    """Ajoute les matières transversales autorisées pour la section du Censeur."""
    return query.filter(_cross_section_subject_condition(user))


_GENERAL_CENSEUR_EXTRA_SUBJECT_NAMES = ("eps", "travail manuel", "travaux manuels")


def _general_censeur_subject_filter(query):
    """Matières communes visibles par le Censeur Enseignements Généraux.

    EPS et Travail Manuel sont enregistrés comme « Enseignements Divers » dans
    certaines installations ; leur nom complète donc le filtre de catégorie
    sans modifier la catégorie stockée ni les données existantes.
    """
    return query.filter(or_(
        Subject.category == "Enseignements Généraux",
        db.func.lower(Subject.name).in_(_GENERAL_CENSEUR_EXTRA_SUBJECT_NAMES),
    ))


def _move_course_indicators(old_course_id, new_course_id, teacher_id):
    """Conserve les indicateurs quand un créneau change d'enseignant.

    Les indicateurs sont rattachés au cours (classe + matière), et non au
    créneau. Lorsqu'un cours équivalent existe déjà pour le nouvel enseignant,
    on déplace les valeurs saisies vers ce cours au lieu de les perdre.
    """
    if not old_course_id or old_course_id == new_course_id:
        return
    source_indicators = TeacherIndicator.query.filter_by(course_id=old_course_id).all()
    for source in source_indicators:
        target = TeacherIndicator.query.filter_by(
            course_id=new_course_id, term=source.term
        ).first()
        if target is None:
            source.course_id = new_course_id
            source.teacher_id = teacher_id
            continue
        # Le cours cible peut déjà avoir une ligne vide créée auparavant.
        # Les valeurs du cours d'origine restent prioritaires puisqu'elles ont
        # été saisies avant le changement d'emploi du temps.
        for field in (
            "hours_due", "hours_done", "lessons_planned", "lessons_done",
            "digital_lessons_planned", "digital_lessons_done", "tp_planned",
            "tp_done", "digital_tp_planned", "digital_tp_done", "observations",
        ):
            setattr(target, field, getattr(source, field))
        db.session.delete(source)

    source_values = CustomIndicatorValue.query.filter_by(course_id=old_course_id).all()
    for source in source_values:
        target = CustomIndicatorValue.query.filter_by(
            course_id=new_course_id,
            indicator_type_id=source.indicator_type_id,
            term=source.term,
        ).first()
        if target is None:
            source.course_id = new_course_id
            continue
        target.planned = source.planned
        target.done = source.done
        db.session.delete(source)


@app.route("/censeur/service-des-professeurs")
@roles_required("censeur", "censeur_crm", "directeur")
def censeur_teacher_service():
    """Grille du Service des Professeurs conforme au modèle importé, alimentée par les créneaux."""
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    teachers_q = (Teacher.query.join(User, Teacher.user_id == User.id)
                  .filter(User.role == "enseignant")
                  .order_by(User.full_name))
    if user.role in ("censeur", "chef_orientation") and user.section_id:
        teachers_q = teachers_q.filter(Teacher.department.has(section_id=user.section_id))
    teachers = teachers_q.all()
    teacher_ids = [teacher.id for teacher in teachers]
    entries_q = ScheduleEntry.query.join(Course).filter(Course.teacher_id.in_(teacher_ids or [-1]))
    if scoped_class_ids is not None:
        entries_q = entries_q.filter(Course.class_id.in_(scoped_class_ids))
    entries = entries_q.all()
    scheduled_teacher_ids = {entry.course.teacher_id for entry in entries}
    teachers = [teacher for teacher in teachers if teacher.id in scheduled_teacher_ids]
    by_teacher = {teacher.id: {day: [None] * len(OFFICIAL_PERIODS) for day in DAYS[:5]} for teacher in teachers}
    hours_done = {teacher.id: 0.0 for teacher in teachers}
    for entry in entries:
        if entry.day not in by_teacher[entry.course.teacher_id]:
            continue
        # Une heure faite correspond à une matière programmée dans une cellule officielle.
        for index, (start_time, end_time) in enumerate(OFFICIAL_PERIODS):
            if entry.start_time < end_time and start_time < entry.end_time:
                if by_teacher[entry.course.teacher_id][entry.day][index] is None:
                    by_teacher[entry.course.teacher_id][entry.day][index] = entry
                    hours_done[entry.course.teacher_id] += 1
    services = [{"teacher": teacher, "grid": by_teacher[teacher.id],
                 "hours_done": round(hours_done[teacher.id], 2), "hours_due": teacher.hours_due or 0}
                for teacher in teachers]
    services.sort(key=lambda item: item["teacher"].user.full_name.upper())
    return render_template("censeur_teacher_service.html", services=services,
                           days=DAYS[:5], periods=OFFICIAL_PERIODS,
                           school_year=get_current_school_year())


def _censeur_animator_scope(user):
    """Retourne les comptes autorisés et toutes les matières de l'établissement."""
    animator_accounts_query = User.query.filter(User.role == "animateur_pedagogique", User.active.is_(True))
    subjects_query = Subject.query.join(Department)
    animator_accounts = animator_accounts_query.order_by(db.func.lower(User.full_name)).all()
    if user.section_id:
        animator_accounts = [account for account in animator_accounts
                             if account.section_id == user.section_id
                             or (account.pedagogical_teacher and account.pedagogical_teacher.department
                                 and account.pedagogical_teacher.department.section_id == user.section_id)]
    animator_accounts = [account for account in animator_accounts if account.pedagogical_teacher]
    return (animator_accounts, subjects_query.order_by(db.func.lower(Subject.name), Subject.id).all())


def _animator_indicator_scope(user):
    """Retourne les divisions et matières strictement affectées à un Animateur."""
    teacher = user.pedagogical_teacher
    if not teacher:
        return None, [], set()
    assignments = (PedagogicalAnimator.query
                   .filter(PedagogicalAnimator.teacher_id == teacher.id)
                   .options(selectinload(PedagogicalAnimator.subjects))
                   .order_by(db.func.lower(PedagogicalAnimator.division), PedagogicalAnimator.id).all())
    divisions = sorted({assignment.division for assignment in assignments}, key=str.casefold)
    subject_ids = {subject.id for assignment in assignments for subject in assignment.subjects}
    return teacher, divisions, subject_ids


def _censeur_animator_or_404(animator_id, user):
    animator = PedagogicalAnimator.query.get_or_404(animator_id)
    if user.section_id and animator.section_id != user.section_id:
        abort(403)
    return animator


@app.route("/censeur/animateurs-pedagogiques", methods=["GET", "POST"])
@roles_required("censeur")
def censeur_pedagogical_animators():
    user = User.query.get(session["user_id"])
    animator_accounts, subjects = _censeur_animator_scope(user)
    animator_account_ids = {account.id for account in animator_accounts}
    subject_ids = {subject.id for subject in subjects}
    if request.method == "POST":
        division = request.form.get("division", "").strip()
        animator_account_id = request.form.get("teacher_id", type=int)
        selected_account = next((account for account in animator_accounts if account.id == animator_account_id), None)
        teacher_id = selected_account.pedagogical_teacher_id if selected_account else None
        selected_subject_ids = {int(value) for value in request.form.getlist("subject_ids") if value.isdigit()}
        if not division or animator_account_id not in animator_account_ids or not teacher_id:
            flash("Sélectionnez un Animateur Pédagogique enregistré et renseignez la Division Pédagogique.", "warning")
        elif not selected_subject_ids or not selected_subject_ids.issubset(subject_ids):
            flash("Sélectionnez au moins une matière valide.", "warning")
        else:
            animator = PedagogicalAnimator(division=division, teacher_id=teacher_id, section_id=user.section_id)
            animator.subjects = [subject for subject in subjects if subject.id in selected_subject_ids]
            db.session.add(animator)
            db.session.commit()
            flash("Animateur pédagogique ajouté avec succès.", "success")
            return redirect(url_for("censeur_pedagogical_animators"))
    animators_query = PedagogicalAnimator.query.order_by(db.func.lower(PedagogicalAnimator.division), PedagogicalAnimator.id)
    if user.section_id:
        animators_query = animators_query.filter_by(section_id=user.section_id)
    return render_template("censeur_pedagogical_animators.html", animator_accounts=animator_accounts, subjects=subjects,
                           animators=animators_query.all())


@app.route("/censeur/animateurs-pedagogiques/<int:animator_id>/modifier", methods=["POST"])
@roles_required("censeur")
def censeur_pedagogical_animator_edit(animator_id):
    user = User.query.get(session["user_id"])
    animator = _censeur_animator_or_404(animator_id, user)
    animator_accounts, _ = _censeur_animator_scope(user)
    animator_account_id = request.form.get("teacher_id", type=int)
    selected_account = next((account for account in animator_accounts if account.id == animator_account_id), None)
    teacher_id = selected_account.pedagogical_teacher_id if selected_account else None
    division = request.form.get("division", "").strip()
    if not division or not selected_account or not teacher_id:
        flash("La division et l’Animateur Pédagogique sélectionné sont obligatoires.", "warning")
    else:
        animator.division = division
        animator.teacher_id = teacher_id
        db.session.commit()
        flash("Animateur pédagogique modifié.", "success")
    return redirect(url_for("censeur_pedagogical_animators"))


@app.route("/censeur/animateurs-pedagogiques/<int:animator_id>/matieres/modifier", methods=["POST"])
@roles_required("censeur")
def censeur_pedagogical_animator_subjects_edit(animator_id):
    """Remplace les matières affectées à une division pédagogique."""
    user = User.query.get(session["user_id"])
    animator = _censeur_animator_or_404(animator_id, user)
    _, subjects = _censeur_animator_scope(user)
    subject_ids = {int(value) for value in request.form.getlist("subject_ids") if value.isdigit()}
    allowed_subject_ids = {subject.id for subject in subjects}
    if not subject_ids or not subject_ids.issubset(allowed_subject_ids):
        flash("Sélectionnez au moins une matière valide.", "warning")
    else:
        animator.subjects = [subject for subject in subjects if subject.id in subject_ids]
        db.session.commit()
        flash("Les matières de la Division Pédagogique ont été remplacées.", "success")
    return redirect(url_for("censeur_pedagogical_animators"))


@app.route("/censeur/animateurs-pedagogiques/<int:animator_id>/supprimer", methods=["POST"])
@roles_required("censeur")
def censeur_pedagogical_animator_delete(animator_id):
    user = User.query.get(session["user_id"])
    animator = _censeur_animator_or_404(animator_id, user)
    db.session.delete(animator)
    db.session.commit()
    flash("Animateur pédagogique supprimé.", "info")
    return redirect(url_for("censeur_pedagogical_animators"))


@app.route("/censeur/animateurs-pedagogiques/<int:animator_id>/matieres/<int:subject_id>/ajouter", methods=["POST"])
@roles_required("censeur")
def censeur_pedagogical_subject_add(animator_id, subject_id):
    user = User.query.get(session["user_id"])
    animator = _censeur_animator_or_404(animator_id, user)
    _, subjects = _censeur_animator_scope(user)
    subject = next((item for item in subjects if item.id == subject_id), None)
    if subject is None:
        abort(403)
    if subject not in animator.subjects:
        animator.subjects.append(subject)
        db.session.commit()
        flash("Matière ajoutée à la division pédagogique.", "success")
    return redirect(url_for("censeur_pedagogical_animators"))


@app.route("/censeur/animateurs-pedagogiques/<int:animator_id>/matieres/<int:subject_id>/supprimer", methods=["POST"])
@roles_required("censeur")
def censeur_pedagogical_subject_delete(animator_id, subject_id):
    user = User.query.get(session["user_id"])
    animator = _censeur_animator_or_404(animator_id, user)
    subject = next((item for item in animator.subjects if item.id == subject_id), None)
    if subject is None:
        abort(404)
    animator.subjects.remove(subject)
    db.session.commit()
    flash("Matière retirée de la division pédagogique.", "info")
    return redirect(url_for("censeur_pedagogical_animators"))


@app.route("/censeur/emplois-du-temps", methods=["GET", "POST"])
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation", "directeur")
def censeur_schedule():
    import uuid
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    # Le directeur et tous les censeurs construisent ; le conseiller d’orientation reste en consultation seule.
    can_build_schedule = user.role == "directeur" or user.role in {"censeur", "conseiller_orientation"}
    is_readonly = not can_build_schedule
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    classes = classes_q.all()
    class_id = request.args.get("class_id", type=int) or (classes[0].id if classes else None)
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    rooms = Room.query.order_by(Room.name).all()
    current_class = SchoolClass.query.get(class_id) if class_id else None
    can_create_tronc_commun = bool(current_class) and can_build_schedule
    if current_class:
        if user.role in ("conseiller_orientation", "chef_orientation"):
            subjects = Subject.query.filter(db.func.lower(Subject.name) == "orientation scolaire").order_by(Subject.name).all()
        else:
            subjects_q = Subject.query.filter(or_(
            Subject.class_id == current_class.id,
            and_(Subject.class_id.is_(None), or_(Subject.department_id == current_class.department_id, Subject.department_id.is_(None))),
        ))
            subjects = subjects_q.order_by(db.func.lower(Subject.name), Subject.id).all()
    else:
        subjects = []
    # Les Conseillers d’orientation peuvent aussi être affectés à un créneau.
    # Les profils Teacher manquants sont créés sans modifier leur compte ni leur mot de passe.
    orientation_users = User.query.filter_by(role="conseiller_orientation").all()
    created_orientation_profiles = False
    for orientation_user in orientation_users:
        if orientation_user.teacher_profile is None:
            db.session.add(Teacher(user_id=orientation_user.id, specialty="Orientation Scolaire",
                                   grade=orientation_user.grade or "", hours_due=30))
            created_orientation_profiles = True
    if created_orientation_profiles:
        db.session.commit()
    all_teachers = Teacher.query.join(User, Teacher.user_id == User.id).order_by(User.full_name).all()
    if user.role == "chef_orientation":
        all_teachers = [teacher for teacher in all_teachers if teacher.user.role == "conseiller_orientation"]
    # Les troncs communs réunissent des classes du même niveau ; le périmètre du censeur reste appliqué.
    tronc_commun_classes = []
    if can_create_tronc_commun:
        tc_q = (SchoolClass.query.join(Department)
                .filter(SchoolClass.level == current_class.level,
                        SchoolClass.id != current_class.id))
        if scoped_class_ids is not None:
            tc_q = tc_q.filter(SchoolClass.id.in_(scoped_class_ids))
        tronc_commun_classes = tc_q.order_by(Department.name, SchoolClass.name).all()
    conflicts = None

    if request.method == "POST":
        if not can_build_schedule or is_readonly:
            abort(403)
        if scoped_class_ids is not None and class_id not in scoped_class_ids:
            abort(403)
        subject_id = request.form.get("subject_id", type=int)
        teacher_id = request.form.get("teacher_id", type=int)
        room_id = request.form.get("room_id", type=int)
        day = request.form.get("day")
        start = request.form.get("start_time")
        end = request.form.get("end_time")
        tronc_commun_ids = sorted(set(request.form.getlist("tronc_commun_class_ids", type=int)))
        subject = Subject.query.get(subject_id)
        teacher = Teacher.query.get(teacher_id)
        room = Room.query.get(room_id) if room_id else None

        if not current_class or not subject or not teacher or (room_id and not room):
            flash("Sélectionnez une classe, une matière et un enseignant valides. La salle est facultative.", "danger")
            return redirect(url_for("censeur_schedule", class_id=class_id))
        subject_matches_class = subject.class_id == current_class.id or _subject_compatible_with_class(subject, current_class)
        if not subject_matches_class:
            flash("La matière sélectionnée ne relève pas de cette classe.", "danger")
            return redirect(url_for("censeur_schedule", class_id=class_id))
        if day not in DAYS or not start or not end or len(start) != 5 or len(end) != 5 or start >= end:
            flash("Indiquez un jour et des horaires valides : l’heure de fin doit être postérieure au début.", "danger")
            return redirect(url_for("censeur_schedule", class_id=class_id))

        target_class_ids = [class_id]
        target_subjects = {class_id: subject}
        if tronc_commun_ids:
            if not can_create_tronc_commun:
                flash("Les troncs communs sont disponibles uniquement depuis une classe valide.", "danger")
                return redirect(url_for("censeur_schedule", class_id=class_id))
            for cid in tronc_commun_ids:
                if scoped_class_ids is not None and cid not in scoped_class_ids:
                    abort(403)
                other = SchoolClass.query.get(cid)
                if not other or other.id == current_class.id or other.level != current_class.level:
                    flash("Le tronc commun ne peut réunir que des classes du même niveau.", "danger")
                    return redirect(url_for("censeur_schedule", class_id=class_id))
                if subject.is_tronc_commun:
                    target_subject = Subject.query.filter_by(
                        name=subject.name, category=subject.category, class_id=other.id, is_tronc_commun=True
                    ).first()
                elif subject.class_id is not None:
                    target_subject = Subject.query.filter(
                        Subject.name == subject.name,
                        Subject.category == subject.category,
                        or_(Subject.class_id == other.id,
                            and_(Subject.class_id.is_(None), Subject.department_id == other.department_id)),
                    ).first()
                else:
                    target_subject = subject if subject.department_id in (None, other.department_id) else Subject.query.filter_by(
                        name=subject.name, category=subject.category, department_id=other.department_id, class_id=None
                    ).first()
                if not target_subject or not _subject_compatible_with_class(target_subject, other):
                    flash("La matière sélectionnée n’est pas compatible avec toutes les classes ciblées. Créez la même matière partagée dans chaque département concerné.", "danger")
                    return redirect(url_for("censeur_schedule", class_id=class_id))
                target_subjects[cid] = target_subject
            target_class_ids += tronc_commun_ids

        group_key = str(uuid.uuid4()) if len(target_class_ids) > 1 else None
        all_conflicts = []
        for cid in target_class_ids:
            c = check_schedule_conflict(day, start, end, room_id=room_id, teacher_id=teacher_id,
                                         class_id=cid, group_key=group_key)
            all_conflicts += c
        all_conflicts = list(dict.fromkeys(all_conflicts))
        if all_conflicts:
            flash("Conflit détecté : " + " | ".join(all_conflicts), "danger")
        else:
            for cid in target_class_ids:
                selected_subject = target_subjects.get(cid, subject)
                course = Course.query.filter_by(subject_id=selected_subject.id, teacher_id=teacher_id, class_id=cid).first()
                if not course:
                    course = Course(subject_id=selected_subject.id, teacher_id=teacher_id, class_id=cid)
                    db.session.add(course)
                    db.session.flush()
                db.session.add(ScheduleEntry(course_id=course.id, room_id=room.id if room else None, day=day,
                                              start_time=start, end_time=end, published=True, group_key=group_key))
            db.session.commit()
            if group_key:
                flash(f"Créneau en tronc commun ajouté pour {len(target_class_ids)} classes.", "success")
            else:
                flash("Créneau ajouté à l'emploi du temps.", "success")
        return redirect(url_for("censeur_schedule", class_id=class_id))

    schedule = ScheduleEntry.query.join(Course).filter(Course.class_id == class_id).all() if class_id else []
    if user.role == "chef_orientation":
        schedule = [entry for entry in schedule if entry.course.teacher.user.role == "conseiller_orientation"]
    edit_entry = None
    edit_entry_id = request.args.get("edit_entry_id", type=int)
    if edit_entry_id:
        edit_entry = ScheduleEntry.query.get_or_404(edit_entry_id)
        if scoped_class_ids is not None and edit_entry.course.class_id not in scoped_class_ids:
            abort(403)

    grid = {d: [] for d in DAYS}
    for e in schedule:
        grid[e.day].append(e)
    for d in grid:
        grid[d].sort(key=lambda e: e.start_time)

    return render_template("censeur_schedule.html", classes=classes, class_id=class_id, is_readonly=is_readonly,
                           rooms=rooms, all_teachers=all_teachers, subjects=subjects, grid=grid, days=DAYS,
                           tronc_commun_classes=tronc_commun_classes, can_create_tronc_commun=can_create_tronc_commun,
                           edit_entry=edit_entry)


@app.route("/censeur/emplois-du-temps/<int:entry_id>/modifier", methods=["POST"])
@roles_required("censeur", "censeur_crm", "conseiller_orientation", "directeur")
def censeur_schedule_edit(entry_id):
    import uuid
    user = User.query.get(session["user_id"])
    entry = ScheduleEntry.query.get_or_404(entry_id)
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and entry.course.class_id not in scoped_class_ids:
        abort(403)

    group_entries = (ScheduleEntry.query.filter_by(group_key=entry.group_key).all()
                     if entry.group_key else [entry])
    existing_class_ids = {item.course.class_id for item in group_entries}
    if scoped_class_ids is not None and any(item.course.class_id not in scoped_class_ids for item in group_entries):
        abort(403)
    teacher_id = request.form.get("teacher_id", type=int)
    room_id = request.form.get("room_id", type=int)
    day = request.form.get("day")
    start = request.form.get("start_time")
    end = request.form.get("end_time")
    selected_ids = sorted(set(request.form.getlist("tronc_commun_class_ids", type=int)))
    teacher = Teacher.query.get(teacher_id) if teacher_id else None
    room = Room.query.get(room_id) if room_id else None
    if not teacher or (room_id and not room):
        flash("Sélectionnez un enseignant valide. La salle est facultative.", "danger")
        return redirect(url_for("censeur_schedule", class_id=entry.course.class_id, edit_entry_id=entry.id))
    if day not in DAYS or not start or not end or len(start) != 5 or len(end) != 5 or start >= end:
        flash("Indiquez un jour et des horaires valides : l’heure de fin doit être postérieure au début.", "danger")
        return redirect(url_for("censeur_schedule", class_id=entry.course.class_id, edit_entry_id=entry.id))

    target_classes = []
    if selected_ids:
        if user.role != "directeur" and user.role != "censeur":
            abort(403)
        for class_id in selected_ids:
            if class_id in existing_class_ids:
                continue
            if scoped_class_ids is not None and class_id not in scoped_class_ids:
                abort(403)
            target = SchoolClass.query.get(class_id)
            if not target or target.level != entry.course.school_class.level:
                flash("Les classes ajoutées au tronc commun doivent être du même niveau.", "danger")
                return redirect(url_for("censeur_schedule", class_id=entry.course.class_id, edit_entry_id=entry.id))
            target_classes.append(target)

    conflicts = []
    for item in group_entries:
        conflicts.extend(check_schedule_conflict(day, start, end, room_id=room_id, teacher_id=teacher_id,
                                                 class_id=item.course.class_id, exclude_id=item.id,
                                                 group_key=entry.group_key))
    for target in target_classes:
        conflicts.extend(check_schedule_conflict(day, start, end, room_id=room_id, teacher_id=teacher_id,
                                                 class_id=target.id, group_key=entry.group_key))
    conflicts = list(dict.fromkeys(conflicts))
    if conflicts:
        flash("Conflit détecté : " + " | ".join(conflicts), "danger")
        return redirect(url_for("censeur_schedule", class_id=entry.course.class_id, edit_entry_id=entry.id))

    group_key = entry.group_key or (str(uuid.uuid4()) if target_classes else None)
    for item in group_entries:
        old_course_id = item.course_id
        course = Course.query.filter_by(subject_id=item.course.subject_id, teacher_id=teacher_id,
                                        class_id=item.course.class_id).first()
        if not course:
            course = Course(subject_id=item.course.subject_id, teacher_id=teacher_id, class_id=item.course.class_id)
            db.session.add(course)
            db.session.flush()
        _move_course_indicators(old_course_id, course.id, teacher_id)
        item.course_id = course.id
        item.room_id = room.id if room else None
        item.day = day
        item.start_time = start
        item.end_time = end
        item.group_key = group_key

    for target in target_classes:
        subject = Subject.query.filter(
            Subject.name == entry.course.subject.name,
            Subject.category == entry.course.subject.category,
            or_(Subject.class_id == target.id,
                and_(Subject.class_id.is_(None), or_(Subject.department_id == target.department_id, Subject.department_id.is_(None))))
        ).first()
        if not subject or not _subject_compatible_with_class(subject, target):
            flash("La matière du créneau n’est pas compatible avec toutes les classes sélectionnées.", "danger")
            db.session.rollback()
            return redirect(url_for("censeur_schedule", class_id=entry.course.class_id, edit_entry_id=entry.id))
        course = Course.query.filter_by(subject_id=subject.id, teacher_id=teacher_id, class_id=target.id).first()
        if not course:
            course = Course(subject_id=subject.id, teacher_id=teacher_id, class_id=target.id)
            db.session.add(course)
            db.session.flush()
        db.session.add(ScheduleEntry(course_id=course.id, room_id=room.id if room else None,
                                     day=day, start_time=start, end_time=end, published=True, group_key=group_key))
    db.session.commit()
    flash("Créneau modifié" + (" et tronc commun étendu." if target_classes else " pour tout le tronc commun." if entry.group_key else "."), "success")
    return redirect(url_for("censeur_schedule", class_id=entry.course.class_id))


def _censeur_teacher_schedule_in_scope(teacher, user):
    scoped_dept_ids = user_scoped_department_ids(user)
    return scoped_dept_ids is None or teacher.department_id in scoped_dept_ids


def _teacher_schedule_context(teacher):
    from enseignant_routes import DAY_EN
    from utils import OFFICIAL_PERIODS, build_official_grid, filled_official_slots
    entries = (ScheduleEntry.query.join(Course).filter(Course.teacher_id == teacher.id)
               .options(joinedload(ScheduleEntry.course).joinedload(Course.school_class)
                        .joinedload(SchoolClass.department).joinedload(Department.section),
                        joinedload(ScheduleEntry.course).joinedload(Course.subject))
               .all())
    grid = build_official_grid(entries)
    return {
        "mode": "individuel",
        "teacher": teacher,
        "grid": grid,
        "periods": OFFICIAL_PERIODS,
        "days": DAYS[:5],
        "day_en": DAY_EN,
        "hours_faites": filled_official_slots(grid),
        "extra_hours": schedule_extra_hours(filled_official_slots(grid), teacher.hours_due),
        "classes_tenues": ", ".join(sorted({entry.course.school_class.code or entry.course.school_class.name for entry in entries})),
        "entries": entries,
    }


@app.route("/censeur/emplois-du-temps/enseignants")
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation")
def censeur_teacher_schedule_list():
    user = User.query.get(session["user_id"])
    teachers_q = Teacher.query.join(User, Teacher.user_id == User.id)
    scoped_dept_ids = user_scoped_department_ids(user)
    if scoped_dept_ids is not None:
        teachers_q = teachers_q.filter(Teacher.department_id.in_(scoped_dept_ids))
    teachers = teachers_q.order_by(db.func.lower(User.full_name)).all()
    if user.role == "chef_orientation":
        teachers = [teacher for teacher in teachers if teacher.user.role == "conseiller_orientation"]
    entries_by_teacher = {}
    teacher_ids = [teacher.id for teacher in teachers]
    if teacher_ids:
        schedule_entries = (ScheduleEntry.query.join(Course).filter(Course.teacher_id.in_(teacher_ids))
                            .options(joinedload(ScheduleEntry.course).joinedload(Course.school_class))
                            .all())
        for entry in schedule_entries:
            entries_by_teacher.setdefault(entry.course.teacher_id, []).append(entry)
    teacher_hours_faites = {}
    teacher_extra_hours = {}
    for teacher in teachers:
        entries = entries_by_teacher.get(teacher.id, [])
        teacher_hours_faites[teacher.id] = filled_official_slots(build_official_grid(entries))
        teacher_extra_hours[teacher.id] = schedule_extra_hours(
            teacher_hours_faites[teacher.id], teacher.hours_due or 0
        )
    return render_template("censeur_teacher_schedule_list.html", teachers=teachers,
                           teacher_hours_faites=teacher_hours_faites,
                           teacher_extra_hours=teacher_extra_hours)


@app.route("/censeur/emplois-du-temps/enseignants/<int:teacher_id>")
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation")
def censeur_teacher_schedule_official(teacher_id):
    user = User.query.get(session["user_id"])
    teacher = Teacher.query.get_or_404(teacher_id)
    if user.role == "chef_orientation" and teacher.user.role != "conseiller_orientation":
        abort(403)
    if not _censeur_teacher_schedule_in_scope(teacher, user):
        abort(403)
    context = _teacher_schedule_context(teacher)
    context.update(
        pdf_url=url_for("censeur_teacher_schedule_official_pdf", teacher_id=teacher.id),
        xlsx_url=url_for("censeur_teacher_schedule_official_xlsx", teacher_id=teacher.id),
    )
    return render_template("schedule_official.html", **context)


@app.route("/censeur/emplois-du-temps/enseignants/<int:teacher_id>/officiel.pdf")
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation")
def censeur_teacher_schedule_official_pdf(teacher_id):
    from flask import send_file
    from pdf_utils import render_pdf
    user = User.query.get(session["user_id"])
    teacher = Teacher.query.get_or_404(teacher_id)
    if user.role == "chef_orientation" and teacher.user.role != "conseiller_orientation":
        abort(403)
    if not _censeur_teacher_schedule_in_scope(teacher, user):
        abort(403)
    context = _teacher_schedule_context(teacher)
    context.pop("entries")
    pdf = render_pdf("pdf/schedule_official_pdf.html", **context)
    if not pdf:
        abort(500)
    filename = f"Emploi_du_temps_{teacher.user.full_name}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/censeur/emplois-du-temps/enseignants/imprimer-tous.pdf")
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation")
def censeur_teacher_schedule_bulk_pdf():
    from flask import send_file
    from pdf_utils import render_pdf

    user = User.query.get(session["user_id"])
    teachers_q = Teacher.query.join(User, Teacher.user_id == User.id)
    scoped_dept_ids = user_scoped_department_ids(user)
    if scoped_dept_ids is not None:
        teachers_q = teachers_q.filter(Teacher.department_id.in_(scoped_dept_ids))
    teachers = teachers_q.order_by(db.func.lower(User.full_name)).all()
    if user.role == "chef_orientation":
        teachers = [teacher for teacher in teachers if teacher.user.role == "conseiller_orientation"]

    schedules = []
    for teacher in teachers:
        context = _teacher_schedule_context(teacher)
        context.pop("entries", None)
        schedules.append(context)
    pdf = render_pdf("pdf/schedule_official_bulk_pdf.html", schedules=schedules)
    if not pdf:
        abort(500)
    return send_file(pdf, mimetype="application/pdf", as_attachment=True,
                     download_name="Emplois_du_temps_individuels.pdf")


@app.route("/censeur/emplois-du-temps/enseignants/<int:teacher_id>/officiel.xlsx")
@roles_required("censeur", "chef_orientation", "censeur_crm", "conseiller_orientation")
def censeur_teacher_schedule_official_xlsx(teacher_id):
    from flask import send_file
    from excel_utils import teacher_schedule_workbook
    from utils import OFFICIAL_PERIODS
    user = User.query.get(session["user_id"])
    teacher = Teacher.query.get_or_404(teacher_id)
    if user.role == "chef_orientation" and teacher.user.role != "conseiller_orientation":
        abort(403)
    if not _censeur_teacher_schedule_in_scope(teacher, user):
        abort(403)
    context = _teacher_schedule_context(teacher)
    grid_raw = {day: [] for day in DAYS[:5]}
    for entry in context["entries"]:
        if entry.day in grid_raw:
            grid_raw[entry.day].append(entry)
    workbook = teacher_schedule_workbook(teacher, grid_raw, DAYS[:5], OFFICIAL_PERIODS,
                                         planned_slots=context["hours_faites"], extra_hours=context["extra_hours"])
    filename = f"Emploi_du_temps_{teacher.user.full_name}.xlsx".replace(" ", "_")
    return send_file(workbook, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


@app.route("/censeur/emplois-du-temps/<int:entry_id>/supprimer")
@roles_required("censeur", "censeur_crm")
def censeur_schedule_delete(entry_id):
    user = User.query.get(session["user_id"])
    if user.role == "censeur_crm":
        abort(403)  # Censeur CRM : consultation uniquement désormais
    e = ScheduleEntry.query.get_or_404(entry_id)
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and e.course.class_id not in scoped_class_ids:
        abort(403)
    class_id = e.course.class_id
    db.session.delete(e)
    db.session.commit()
    flash("Créneau supprimé.", "info")
    return redirect(url_for("censeur_schedule", class_id=class_id))


@app.route("/censeur/absences")
@roles_required("surveillant_general", "conseiller_orientation")
def censeur_absences():
    user = User.query.get(session["user_id"])
    class_id = request.args.get("class_id", type=int)
    raw_date = request.args.get("date", "").strip()
    selected_date = None
    if raw_date:
        try:
            selected_date = date.fromisoformat(raw_date)
        except ValueError:
            raw_date = ""
    scoped_class_ids = user_scoped_class_ids(user) if user.role == "surveillant_general" else None
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    classes = classes_q.all()
    if class_id and scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    records_q = (Attendance.query.join(Student)
                 .options(joinedload(Attendance.student).joinedload(Student.school_class)
                          .joinedload(SchoolClass.department))
                 .filter(Attendance.type == "Absence"))
    if class_id:
        records_q = records_q.filter(Student.class_id == class_id)
    elif scoped_class_ids is not None:
        records_q = records_q.filter(Student.class_id.in_(scoped_class_ids))
    if selected_date:
        records_q = records_q.filter(Attendance.date == selected_date)
    records = records_q.order_by(Attendance.date.desc()).all()
    grouped = {}
    for record in records:
        grouped.setdefault(record.student_id, []).append(record)
    absence_rows = []
    for student_id, student_records in grouped.items():
        student = student_records[0].student
        absence_rows.append({
            "student": student,
            "records": student_records,
            "record_details": [{
                "record": record,
                "date": record.date.strftime("%d/%m/%Y") if record.date else "—",
                "hours": _attendance_duration(record),
            } for record in student_records],
            # Inclut toutes les matières, notamment Orientation Scolaire.
            "hours": round(sum(_attendance_duration(record) for record in student_records), 2),
            "count": len(student_records),
            "types": ", ".join(sorted({r.type for r in student_records})),
            "reasons": ", ".join(sorted({r.reason for r in student_records if r.reason})) or "—",
        })
    absence_rows.sort(key=lambda row: (-row["hours"], row["student"].last_name, row["student"].first_name))
    total_hours = round(sum(row["hours"] for row in absence_rows), 2)
    return render_template("censeur_absences.html", absence_rows=absence_rows, classes=classes, class_id=class_id,
                           selected_date=raw_date, total_hours=total_hours)


def _attendance_duration(record):
    try:
        h1, m1 = map(int, (record.start_time or "00:00").split(":"))
        h2, m2 = map(int, (record.end_time or record.start_time or "00:00").split(":"))
        return max(0, round((h2 * 60 + m2 - h1 * 60 - m1) / 60, 2))
    except Exception:
        return 0


def _daily_absence_rows(user, selected_date=None, class_id=None):
    scoped = user_scoped_class_ids(user) if user.role == "surveillant_general" else None
    if class_id and scoped is not None and class_id not in scoped:
        abort(403)
    q = (Attendance.query.join(Student).join(Course)
         .options(joinedload(Attendance.student).joinedload(Student.school_class),
                  joinedload(Attendance.course).joinedload(Course.teacher).joinedload(Teacher.user),
                  joinedload(Attendance.course).joinedload(Course.subject))
         .filter(Attendance.type == "Absence"))
    if selected_date:
        q = q.filter(Attendance.date == selected_date)
    if class_id:
        q = q.filter(Student.class_id == class_id)
    elif scoped is not None:
        q = q.filter(Student.class_id.in_(scoped))
    rows = []
    for record in q.order_by(Attendance.date.desc(), Student.last_name, Student.first_name).all():
        teacher_name = record.course.teacher.user.full_name if record.course and record.course.teacher and record.course.teacher.user else "—"
        rows.append({"record": record, "student": record.student,
                     "class_name": record.student.school_class.name if record.student.school_class else "—",
                     "hours": _attendance_duration(record), "type": record.type,
                     "date": record.date.strftime("%d/%m/%Y") if record.date else "—",
                     "teacher": teacher_name,
                     "subject": record.course.subject.name if record.course and record.course.subject else "—"})
    return rows


@app.route("/surveillant/absences-quotidiennes")
@roles_required("surveillant_general")
def surveillant_daily_absences():
    user = User.query.get(session["user_id"])
    raw_date = request.args.get("date") or date.today().isoformat()
    try:
        selected_date = date.fromisoformat(raw_date)
    except ValueError:
        selected_date = date.today()
        raw_date = selected_date.isoformat()
    class_id = request.args.get("class_id", type=int)
    scoped = user_scoped_class_ids(user)
    classes = SchoolClass.query.filter(SchoolClass.id.in_(scoped)).order_by(SchoolClass.name).all() if scoped is not None else SchoolClass.query.order_by(SchoolClass.name).all()
    rows = _daily_absence_rows(user, selected_date, class_id)
    rows.sort(key=lambda row: (-row["hours"], row["student"].last_name, row["student"].first_name))
    total_hours = round(sum(row["hours"] for row in rows), 2)
    return render_template("surveillant_daily_absences.html", rows=rows, classes=classes, class_id=class_id, selected_date=raw_date, total_hours=total_hours)


@app.route("/surveillant/absences-quotidiennes/export.xlsx")
@roles_required("surveillant_general")
def surveillant_daily_absences_export_xlsx():
    from flask import send_file
    from excel_utils import daily_absences_workbook
    user = User.query.get(session["user_id"])
    raw_date = request.args.get("date") or date.today().isoformat()
    try:
        selected_date = date.fromisoformat(raw_date)
    except ValueError:
        selected_date = date.today()
    rows = _daily_absence_rows(user, selected_date, request.args.get("class_id", type=int))
    return send_file(daily_absences_workbook(rows, f"Absences quotidiennes — {selected_date.strftime('%d/%m/%Y')}"),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=f"Absences_quotidiennes_{selected_date.isoformat()}.xlsx")


def _absence_class_rows(user, class_id):
    scoped_class_ids = user_scoped_class_ids(user) if user.role == "surveillant_general" else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    rows = []
    for student in sorted(school_class.students, key=lambda item: (item.last_name, item.first_name)):
        records = Attendance.query.filter_by(student_id=student.id, type="Absence").order_by(Attendance.date.desc()).all()
        rows.append({"student": student, "hours": _absence_hours(student.id), "count": len(records), "records": records})
    return school_class, rows


@app.route("/surveillant/absences/export.xlsx")
@roles_required("surveillant_general")
def surveillant_absences_export_all_xlsx():
    from flask import send_file
    from excel_utils import absence_justification_workbook
    user = User.query.get(session["user_id"])
    class_id = request.args.get("class_id", type=int)
    raw_date = request.args.get("date", "").strip()
    selected_date = None
    if raw_date:
        try:
            selected_date = date.fromisoformat(raw_date)
        except ValueError:
            raw_date = ""
    scoped = user_scoped_class_ids(user)
    q = Attendance.query.join(Student).filter(Attendance.type == "Absence")
    if class_id:
        if scoped is not None and class_id not in scoped:
            abort(403)
        q = q.filter(Student.class_id == class_id)
    elif scoped is not None:
        q = q.filter(Student.class_id.in_(scoped))
    if selected_date:
        q = q.filter(Attendance.date == selected_date)
    grouped = {}
    for record in q.order_by(Attendance.date.desc()).all():
        grouped.setdefault(record.student_id, []).append(record)
    rows = []
    for records in grouped.values():
        student = records[0].student
        rows.append({"student": student, "records": records,
                     "hours": round(sum(_attendance_duration(record) for record in records), 2), "count": len(records),
                     "types": ", ".join(sorted({r.type for r in records})),
                     "reasons": ", ".join(sorted({r.reason for r in records if r.reason})) or "—"})
    rows.sort(key=lambda row: (-row["hours"], row["student"].last_name, row["student"].first_name))
    title = "Absences à justifier" + (f" — {rows[0]['student'].school_class.name}" if class_id and rows else "")
    if selected_date:
        title += f" — {selected_date.strftime('%d/%m/%Y')}"
    return send_file(absence_justification_workbook(rows, title), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="Absences_a_justifier.xlsx")


@app.route("/surveillant/absences/classe/<int:class_id>/export.xlsx")
@roles_required("surveillant_general")
def surveillant_absences_export_xlsx(class_id):
    return redirect(url_for("surveillant_absences_export_all_xlsx", class_id=class_id))


@app.route("/surveillant/absences/classe/<int:class_id>/export.pdf")
@roles_required("surveillant_general")
def surveillant_absences_export_pdf(class_id):
    from flask import send_file, abort
    from pdf_utils import render_pdf
    school_class, rows = _absence_class_rows(User.query.get(session["user_id"]), class_id)
    pdf = render_pdf("pdf/absence_class_pdf.html", school_class=school_class, rows=rows)
    if not pdf:
        abort(500)
    return send_file(pdf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"Absences_{school_class.name}.pdf".replace(" ", "_"))


@app.route("/censeur/absences/<int:att_id>/modifier", methods=["POST"])
@roles_required("surveillant_general")
def censeur_absence_edit(att_id):
    user = User.query.get(session["user_id"])
    absence = Attendance.query.get_or_404(att_id)
    scoped = user_scoped_class_ids(user)
    if scoped is not None and absence.student.class_id not in scoped:
        abort(403)
    absence.reason = request.form.get("reason", "").strip() or None
    raw_date = request.form.get("date", "").strip()
    if raw_date:
        try:
            absence.date = date.fromisoformat(raw_date)
        except ValueError:
            flash("La date de l’absence est invalide.", "danger")
            return redirect(url_for("censeur_absences"))
    db.session.commit()
    flash("Absence modifiée.", "success")
    return redirect(url_for("censeur_absences", class_id=absence.student.class_id))


@app.route("/censeur/absences/<int:att_id>/supprimer", methods=["POST"])
@roles_required("surveillant_general")
def censeur_absence_delete(att_id):
    user = User.query.get(session["user_id"])
    absence = Attendance.query.get_or_404(att_id)
    scoped = user_scoped_class_ids(user)
    if scoped is not None and absence.student.class_id not in scoped:
        abort(403)
    class_id = absence.student.class_id
    db.session.delete(absence)
    db.session.commit()
    flash("Absence supprimée.", "info")
    return redirect(url_for("censeur_absences", class_id=class_id))


@app.route("/censeur/absences/<int:att_id>/justifier")
@roles_required("surveillant_general")
def censeur_absence_justify(att_id):
    user = User.query.get(session["user_id"])
    a = Attendance.query.get_or_404(att_id)
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and a.student.class_id not in scoped_class_ids:
        abort(403)
    a.justified = True
    db.session.commit()
    flash("Absence marquée comme justifiée.", "success")
    return redirect(url_for("censeur_absences"))


@app.route("/censeur/conseils-de-classe")
@roles_required("censeur", "directeur")
def censeur_conseil():
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    classes = classes_q.all()
    class_id = request.args.get("class_id", type=int)
    if class_id and scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    report = []
    cls = None
    if class_id:
        cls = SchoolClass.query.get_or_404(class_id)
        for st in cls.students:
            report.append({
                "student": st,
                "avg": general_average(st.id),
                "subjects": subject_averages(st.id),
                "absences": Attendance.query.filter_by(student_id=st.id, type="Absence").count(),
                "sanctions": Sanction.query.filter_by(student_id=st.id).count(),
            })
        report.sort(key=lambda r: -(r["avg"] or 0))
    return render_template("censeur_conseil.html", classes=classes, class_id=class_id, cls=cls, report=report)


@app.route("/censeur/emplois-du-temps/apercu-global")
@roles_required("censeur", "censeur_crm", "chef_crm", "chef_orientation")
def censeur_global_schedule_preview():
    """Aperçu imprimable unique de tous les emplois accessibles au censeur."""
    from models import ScheduleEntry, Course
    from enseignant_routes import DAY_EN
    user = User.query.get(session["user_id"])
    mode = request.args.get("mode", "classe")
    scoped_class_ids = user_scoped_class_ids(user)
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level, SchoolClass.name)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    classes = classes_q.all()
    schedules = []
    if mode == "individuel":
        teachers_q = Teacher.query.join(User, Teacher.user_id == User.id)
        scoped_dept_ids = user_scoped_department_ids(user)
        if scoped_dept_ids is not None:
            teachers_q = teachers_q.filter(Teacher.department_id.in_(scoped_dept_ids))
        for teacher in teachers_q.order_by(db.func.lower(User.full_name)).all():
            context = _teacher_schedule_context(teacher)
            schedules.append({"kind": "individuel", "teacher": teacher, **context})
    else:
        entries_q = (ScheduleEntry.query.join(Course)
                     .filter(Course.class_id.in_([school_class.id for school_class in classes]))
                     .options(joinedload(ScheduleEntry.course).joinedload(Course.subject),
                              joinedload(ScheduleEntry.course).joinedload(Course.teacher).joinedload(Teacher.user))) if classes else None
        entries_by_class = {}
        for entry in (entries_q.all() if entries_q is not None else []):
            entries_by_class.setdefault(entry.course.class_id, []).append(entry)
        for school_class in classes:
            entries = entries_by_class.get(school_class.id, [])
            schedules.append({"kind": "classe", "school_class": school_class, "grid": build_official_grid(entries),
                              "entries": entries, "censeur_label": school_class.department.section.code if school_class.department and school_class.department.section else ""})
    return render_template("censeur_global_schedule_preview.html", mode=mode, schedules=schedules,
                           periods=OFFICIAL_PERIODS, days=DAYS[:5], day_en=DAY_EN,
                           school_year=get_current_school_year())


@app.route("/censeur/emplois-du-temps/consultation")
@roles_required("chef_orientation", "chef_crm")
def role_schedule_validate():
    """Vue de consultation des classes, avec exactement le modèle du Proviseur."""
    schedule_view = request.args.get("view", "classe")
    if schedule_view not in {"classe", "individuel"}:
        schedule_view = "classe"
    section_id = request.args.get("section_id", type=int)
    department_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role == "chef_orientation" else None
    sections = Section.query.order_by(db.func.lower(Section.name)).all()
    departments_q = Department.query
    if section_id:
        departments_q = departments_q.filter(Department.section_id == section_id)
    departments = departments_q.order_by(db.func.lower(Department.name)).all()
    classes_q = (SchoolClass.query.join(Department)
                 .options(joinedload(SchoolClass.department).joinedload(Department.section),
                          selectinload(SchoolClass.courses).selectinload(Course.schedule_entries)))
    if section_id:
        classes_q = classes_q.filter(Department.section_id == section_id)
    if department_id:
        classes_q = classes_q.filter(SchoolClass.department_id == department_id)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    available_classes = classes_q.order_by(db.func.lower(SchoolClass.name)).all()
    if class_id and class_id not in {item.id for item in available_classes}:
        abort(403)
    classes = [item for item in available_classes if item.id == class_id] if class_id else available_classes
    return render_template("dir_schedule_validate.html", schedule_view="classe", classes=classes,
                           teachers=[], sections=sections, departments=departments,
                           available_classes=available_classes, section_id=section_id,
                           department_id=department_id, class_id=class_id,
                           teacher_query="", teacher_schedule_slots={})


@app.route("/censeur/emplois-du-temps/<int:class_id>/officiel")
@roles_required("censeur", "censeur_crm", "chef_crm", "chef_orientation", "conseiller_orientation", "directeur")
def class_schedule_official(class_id):
    from models import ScheduleEntry, Course
    from enseignant_routes import DAY_EN
    cls = SchoolClass.query.get_or_404(class_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.class_id == class_id).all()
    grid = build_official_grid(entries)
    return render_template("schedule_official.html", mode="classe", school_class=cls, grid=grid,
                            periods=OFFICIAL_PERIODS, days=DAYS[:5], day_en=DAY_EN,
                            pdf_url=url_for("class_schedule_official_pdf", class_id=class_id),
                            xlsx_url=url_for("class_schedule_official_xlsx", class_id=class_id))


@app.route("/censeur/emplois-du-temps/<int:class_id>/officiel.pdf")
@roles_required("censeur", "censeur_crm", "chef_crm", "chef_orientation", "conseiller_orientation", "directeur")
def class_schedule_official_pdf(class_id):
    from flask import send_file, abort
    from models import ScheduleEntry, Course
    from pdf_utils import render_pdf
    from enseignant_routes import DAY_EN
    cls = SchoolClass.query.get_or_404(class_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.class_id == class_id).all()
    grid = build_official_grid(entries)
    pdf = render_pdf("pdf/schedule_official_pdf.html", mode="classe", school_class=cls, grid=grid,
                      periods=OFFICIAL_PERIODS, days=DAYS[:5], day_en=DAY_EN)
    if not pdf:
        abort(500)
    filename = f"Emploi_du_temps_{cls.name}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/censeur/emplois-du-temps/<int:class_id>/officiel.xlsx")
@roles_required("censeur", "censeur_crm", "chef_crm", "chef_orientation", "conseiller_orientation", "directeur")
def class_schedule_official_xlsx(class_id):
    from flask import send_file
    from models import ScheduleEntry, Course
    from excel_utils import class_schedule_workbook
    cls = SchoolClass.query.get_or_404(class_id)
    entries = ScheduleEntry.query.join(Course).filter(Course.class_id == class_id).all()
    grid_raw = {d: [] for d in DAYS[:5]}
    for e in entries:
        if e.day in grid_raw:
            grid_raw[e.day].append(e)
    wb_io = class_schedule_workbook(cls, grid_raw, DAYS[:5], OFFICIAL_PERIODS)
    filename = f"Emploi_du_temps_{cls.name}.xlsx".replace(" ", "_")
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name=filename)


def _chef_travaux_practical_classes(user):
    """Classes accessibles au Chef des Travaux, uniquement avec des cours pratiques."""
    scoped_class_ids = user_scoped_class_ids(user)
    scoped_dept_ids = user_scoped_department_ids(user)
    query = (SchoolClass.query
             .join(Course, Course.class_id == SchoolClass.id)
             .join(Subject, Course.subject_id == Subject.id)
             .join(ScheduleEntry, ScheduleEntry.course_id == Course.id)
             .filter(Subject.category == "Enseignements Professionnels Pratiques",
                     ScheduleEntry.published.is_(True)))
    if scoped_class_ids is not None:
        query = query.filter(SchoolClass.id.in_(scoped_class_ids))
    if scoped_dept_ids is not None:
        query = query.filter(SchoolClass.department_id.in_(scoped_dept_ids))
    # TiDB/MySQL peut refuser SELECT DISTINCT avec un ORDER BY non sélectionné.
    # Les créneaux produisent des doublons : on les retire après le tri, sans
    # modifier les données métier ni la règle d'accessibilité.
    classes = query.order_by(SchoolClass.name).all()
    unique_classes = {}
    for school_class in classes:
        unique_classes.setdefault(school_class.id, school_class)
    return list(unique_classes.values())


@app.route("/chef-travaux/emplois-du-temps/classes")
@roles_required("chef_travaux")
def chef_travaux_classes_schedule():
    """Liste des classes pratiques du Chef des Travaux, sans aucune édition."""
    user = User.query.get(session["user_id"])
    classes = _chef_travaux_practical_classes(user)
    rows = []
    for school_class in classes:
        published_count = (ScheduleEntry.query.join(Course)
                           .join(Subject, Course.subject_id == Subject.id)
                           .filter(Course.class_id == school_class.id,
                                   Subject.category == "Enseignements Professionnels Pratiques",
                                   ScheduleEntry.published.is_(True)).count())
        rows.append({"school_class": school_class, "published_count": published_count})
    return render_template("chef_travaux_classes.html", class_rows=rows)


@app.route("/chef-travaux/emplois-du-temps/classe/<int:class_id>")
@roles_required("chef_travaux")
def chef_travaux_class_schedule(class_id):
    """Grille publiée d’une classe pratique, strictement en lecture seule."""
    user = User.query.get(session["user_id"])
    allowed_ids = {school_class.id for school_class in _chef_travaux_practical_classes(user)}
    if class_id not in allowed_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    entries = (ScheduleEntry.query.join(Course)
               .join(Subject, Course.subject_id == Subject.id)
               .filter(Course.class_id == class_id,
                       Subject.category == "Enseignements Professionnels Pratiques",
                       ScheduleEntry.published.is_(True))
               .options(joinedload(ScheduleEntry.course).joinedload(Course.subject),
                        joinedload(ScheduleEntry.course).joinedload(Course.teacher))
               .order_by(ScheduleEntry.day, ScheduleEntry.start_time).all())
    grid = {day: [] for day in DAYS}
    for entry in entries:
        if entry.day in grid:
            grid[entry.day].append(entry)
    return render_template("student_schedule.html", grid=grid, days=DAYS,
                           student=None, schedule_class=school_class,
                           chef_travaux_view=True, published_only=True)


@app.route("/chef-travaux/service-des-professeurs")
@roles_required("chef_travaux")
def chef_travaux_teacher_service():
    """Service en lecture seule, limité aux créneaux pratiques publiés du CDT."""
    user = User.query.get(session["user_id"])
    allowed_class_ids = {school_class.id for school_class in _chef_travaux_practical_classes(user)}
    entries = []
    if allowed_class_ids:
        entries = (ScheduleEntry.query
                   .join(Course)
                   .join(Subject, Course.subject_id == Subject.id)
                   .join(Teacher, Course.teacher_id == Teacher.id)
                   .join(User, Teacher.user_id == User.id)
                   .filter(Course.class_id.in_(allowed_class_ids),
                           Subject.category == "Enseignements Professionnels Pratiques",
                           User.role == "enseignant",
                           ScheduleEntry.published.is_(True))
                   .options(joinedload(ScheduleEntry.course).joinedload(Course.subject),
                            joinedload(ScheduleEntry.course).joinedload(Course.school_class),
                            joinedload(ScheduleEntry.course).joinedload(Course.teacher).joinedload(Teacher.user))
                   .order_by(ScheduleEntry.day, ScheduleEntry.start_time)
                   .all())

    teachers = {}
    for entry in entries:
        teacher = entry.course.teacher
        if teacher and teacher.user:
            teachers[teacher.id] = teacher

    grids = {teacher_id: {day: [None] * len(OFFICIAL_PERIODS) for day in DAYS[:5]}
             for teacher_id in teachers}
    hours_done = {teacher_id: 0 for teacher_id in teachers}
    for entry in entries:
        teacher_id = entry.course.teacher_id
        if teacher_id not in grids or entry.day not in grids[teacher_id]:
            continue
        for index, (start_time, end_time) in enumerate(OFFICIAL_PERIODS):
            if entry.start_time < end_time and start_time < entry.end_time:
                if grids[teacher_id][entry.day][index] is None:
                    grids[teacher_id][entry.day][index] = entry
                    hours_done[teacher_id] += 1

    services = [{"teacher": teachers[teacher_id], "grid": grids[teacher_id],
                 "hours_done": hours_done[teacher_id],
                 "hours_due": teachers[teacher_id].hours_due or 0}
                for teacher_id in teachers]
    services.sort(key=lambda item: (item["teacher"].user.full_name or "").casefold())
    return render_template("censeur_teacher_service.html", services=services,
                           days=DAYS[:5], periods=OFFICIAL_PERIODS,
                           school_year=get_current_school_year(), chef_travaux_view=True)


@app.route("/censeur/bulletins")
@roles_required("censeur", "directeur")
def censeur_bulletins():
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    all_classes = classes_q.all()
    class_id = request.args.get("class_id", type=int)
    department_id = request.args.get("department_id", type=int)
    accessible_class_ids = {school_class.id for school_class in all_classes}
    accessible_department_ids = {school_class.department_id for school_class in all_classes}
    if class_id and class_id not in accessible_class_ids:
        abort(403)
    selected_class = next((school_class for school_class in all_classes if school_class.id == class_id), None)
    if selected_class and department_id is None:
        department_id = selected_class.department_id
    if department_id is not None and department_id not in accessible_department_ids:
        abort(403)
    if selected_class and selected_class.department_id != department_id:
        abort(400)
    departments = (Department.query.filter(Department.id.in_(sorted(accessible_department_ids)))
                   .order_by(Department.name).all()) if accessible_department_ids else []
    classes = [school_class for school_class in all_classes if school_class.department_id == department_id]
    classes_by_department = {}
    for school_class in all_classes:
        classes_by_department.setdefault(str(school_class.department_id), []).append({
            "id": school_class.id,
            "name": school_class.name,
            "department": school_class.department.name,
        })
    period_options = TERMS[:2] + ["Annuel"]
    term = request.args.get("term", TERMS[0])
    if term == "Trimestre 3":
        term = "Annuel"
    if term not in period_options:
        term = TERMS[0]
    search = request.args.get("q", "").strip()
    students = []
    current_class = None
    class_teachers = []
    if class_id:
        current_class = SchoolClass.query.get_or_404(class_id)
        students = sorted(current_class.students, key=lambda s: s.last_name)
        class_teachers = sorted(current_class.department.teachers, key=lambda teacher: teacher.user.full_name)
        if search:
            like = search.lower()
            students = [s for s in students if like in s.full_name.lower() or like in s.matricule.lower()]
    approval = BulletinApproval.query.filter_by(class_id=class_id, term=term, status="Validé").first() if class_id else None
    annual_approval = BulletinApproval.query.filter_by(class_id=class_id, term="Annuel", status="Validé").first() if class_id else None
    return render_template("censeur_bulletins.html", classes=classes, all_classes=all_classes,
                           departments=departments, department_id=department_id,
                           classes_by_department=classes_by_department,
                           class_id=class_id, students=students, search=search,
                           term=term, terms=period_options, approval=approval, annual_approval=annual_approval,
                           current_class=current_class, class_teachers=class_teachers)


def _bulletins_url(class_id=None, term=None):
    params = {}
    if class_id:
        school_class = db.session.get(SchoolClass, class_id)
        params.update(class_id=class_id, department_id=school_class.department_id if school_class else None)
    if term:
        params["term"] = term
    return url_for("censeur_bulletins", **params)


def _competency_bulletin_data(student, term, cache=None):
    """Adapte les données trimestrielles existantes au nouveau modèle importé.

    Cette préparation est distincte de ``bulletin_data`` et ne modifie ni les
    notes enregistrées ni le rendu du bulletin trimestriel historique.
    """
    from utils import bulletin_data

    data = bulletin_data(student, term=term, _cache=cache)
    section_names = {
        "Enseignements Professionnels Pratiques": "MODULES DES COMPÉTENCES PARTICULIÈRES",
        "Enseignements Professionnels Théoriques": "MODULES DES COMPÉTENCES GÉNÉRALES",
        "Enseignements Généraux": "MODULES DES ENSEIGNEMENTS GÉNÉRAUX",
        "Enseignements Divers": "MODULES DES ENSEIGNEMENTS COMPLÉMENTAIRES",
    }
    sections = {}
    section_order = (
        "MODULES DES COMPÉTENCES PARTICULIÈRES",
        "MODULES DES COMPÉTENCES GÉNÉRALES",
        "MODULES DES ENSEIGNEMENTS GÉNÉRAUX",
        "MODULES DES ENSEIGNEMENTS COMPLÉMENTAIRES",
    )
    for section_name in section_order:
        sections[section_name] = []
    final_points = 0.0
    final_coefficients = 0

    def competency_result(final_score):
        if final_score is None:
            return "—", "—", "—"
        if final_score >= 90:
            return "E", "Excellent", "S"
        if final_score >= 85:
            return "B", "Très Bien", "S"
        if final_score >= 80:
            return "C", "Bien", "S"
        if final_score >= 75:
            return "D", "Assez Bien", "S"
        if final_score >= 70:
            return "E", "Passable", "S"
        return "-", "Non Acquise - A Reprendre", "E"

    for category in data.get("categories", []):
        section_name = section_names.get(category.get("name"), "MODULES DES COMPÉTENCES GÉNÉRALES")
        for row in category.get("rows", []):
            def scaled(value, factor):
                return round(value * factor, 1) if value is not None else None

            uea = scaled(row.get("eval_a"), 3)
            integrale = scaled(row.get("eval_b"), 2)
            final_score = round(uea + integrale, 1) if uea is not None and integrale is not None else None
            mention, appreciation, sanction = competency_result(final_score)
            coefficient = row.get("coef")
            if final_score is not None and coefficient is not None:
                final_points += final_score * coefficient
                final_coefficients += coefficient
            sections[section_name].append({
                "module": row["course"].subject.name,
                "uea": uea,
                "integrale": integrale,
                "final": final_score,
                "credit": coefficient if coefficient is not None else "—",
                "mention": mention,
                "sanction": sanction,
                "appreciation": appreciation,
                "signature": row["course"].teacher.user.formal_name if row["course"].teacher and row["course"].teacher.user else "—",
            })
    overall_final = round(final_points / final_coefficients, 1) if final_coefficients else None
    class_final = scaled(data.get("class_avg"), 5)
    highest_final = scaled(data.get("highest_avg"), 5)
    lowest_final = scaled(data.get("lowest_avg"), 5)
    rank = data.get("rank")
    size = data.get("class_size") or 0
    if rank and size:
        position = "Tête de classe" if rank <= max(1, round(size / 3)) else "Milieu de classe" if rank <= max(1, round(size * 2 / 3)) else "En difficulté"
    else:
        position = "—"
    return {
        "sections": [(name, sections[name]) for name in section_order],
        "overall_final": overall_final,
        "class_final": class_final,
        "highest_final": highest_final,
        "lowest_final": lowest_final,
        "position": position,
        "success": overall_final is not None and overall_final >= 70,
        "remediation": False,
        "professional_validation": any(sections[name] for name in (section_order[0],)),
        "school_year": get_current_school_year(),
        "term": term,
        "term_number": 1 if term == TERMS[0] else 2,
        "data": data,
    }


@app.route("/censeur/classes/<int:class_id>/professeur-principal", methods=["POST"])
@roles_required("censeur")
def censeur_class_homeroom(class_id):
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    teacher_id = request.form.get("teacher_id", type=int)
    teacher = Teacher.query.get(teacher_id) if teacher_id else None
    if teacher and teacher.department_id != school_class.department_id:
        flash("Le professeur principal doit appartenir au département de cette classe.", "danger")
        return redirect(_bulletins_url(class_id, request.form.get("term", TERMS[0])))
    school_class.homeroom_teacher_id = teacher.id if teacher else None
    db.session.commit()
    flash(f"Professeur principal de {school_class.name} mis à jour.", "success")
    return redirect(_bulletins_url(class_id, request.form.get("term", TERMS[0])))


DEFAULT_HONOR_CONGRATULATIONS = "pour son travail apprécié et sa bonne conduite."


def _honor_congratulations():
    text = " ".join(request.args.get("congratulations", "").split())
    return (text[:280] or DEFAULT_HONOR_CONGRATULATIONS)


def _honor_recipients(school_class, term):
    return _honor_recipients_bulk([school_class], term).get(school_class.id, [])


def _honor_recipients_bulk(school_classes, term):
    """Calcule les lauréats de plusieurs classes avec trois lectures groupées."""
    from collections import defaultdict

    classes = [school_class for school_class in school_classes if school_class is not None]
    if not classes:
        return {}
    class_ids = [school_class.id for school_class in classes]
    students_by_class = {school_class.id: list(school_class.students) for school_class in classes}
    student_ids = [student.id for students in students_by_class.values() for student in students]
    courses = (Course.query.join(ScheduleEntry).filter(Course.class_id.in_(class_ids))
               .join(Subject).filter(db.func.lower(Subject.name) != "orientation scolaire")
               .distinct().all())
    courses_by_class = defaultdict(list)
    for course in courses:
        courses_by_class[course.class_id].append(course)
    course_ids = [course.id for course in courses]
    grades = (Grade.query.filter(Grade.student_id.in_(student_ids), Grade.course_id.in_(course_ids), Grade.term == term)
              .order_by(Grade.date.desc(), Grade.id.desc()).all()) if student_ids and course_ids else []
    devoir_values = defaultdict(list)
    latest_evaluations = {}
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    for grade in grades:
        normalized = grade.value / (grade.max_value or 20) * 20
        key = (grade.student_id, grade.course_id)
        if grade.type == "Devoir":
            devoir_values[key].append(normalized)
        elif grade.type == "Évaluation" and grade.sequence in (seq_a, seq_b):
            latest_evaluations.setdefault((grade.student_id, grade.course_id, grade.sequence), normalized)
    values = {key: [sum(items) / len(items)] for key, items in devoir_values.items()}
    for (student_id, course_id, _sequence), value in latest_evaluations.items():
        values.setdefault((student_id, course_id), []).append(value)

    result = {}
    for school_class in classes:
        class_courses = courses_by_class[school_class.id]
        coefficients = {course.id: course.subject.coefficient or 1 for course in class_courses}
        averages = {}
        for student in students_by_class[school_class.id]:
            total_points = 0.0
            total_coefficients = 0
            for course_id, coefficient in coefficients.items():
                course_values = values.get((student.id, course_id), [])
                if course_values:
                    total_points += (sum(course_values) / len(course_values)) * coefficient
                    total_coefficients += coefficient
            if total_coefficients:
                averages[student.id] = round(total_points / total_coefficients, 2)
        ranked = sorted(averages.items(), key=lambda item: (-item[1], item[0]))
        ranks = {student_id: index + 1 for index, (student_id, _average) in enumerate(ranked)}
        class_size = len(averages)
        recipients = []
        for student in students_by_class[school_class.id]:
            average = averages.get(student.id)
            if average is None or not 12 <= average <= 20:
                continue
            rank = ranks.get(student.id)
            if rank == 1:
                suffix = "ère" if student.sex in {"F", "Féminin"} else "er"
                rank_label = f"1{suffix}"
            else:
                rank_label = f"{rank}e" if rank else "—"
            recipients.append({"student": student, "average": average, "rank": rank, "rank_label": rank_label,
                               "sex": student.sex or "—", "class_size": class_size})
        recipients.sort(key=lambda item: (-item["average"], item["student"].last_name, item["student"].first_name))
        result[school_class.id] = recipients
    return result


def _honor_classes(user):
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level, SchoolClass.name)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    return classes_q.all(), scoped_class_ids


def _honor_scope(user, term, class_id=None):
    classes, scoped_class_ids = _honor_classes(user)
    if class_id and scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    if class_id:
        classes = [school_class for school_class in classes if school_class.id == class_id]
        if not classes:
            abort(404)
    rows = []
    recipients_by_class = _honor_recipients_bulk(classes, term)
    for school_class in classes:
        for recipient in recipients_by_class.get(school_class.id, []):
            rows.append({"school_class": school_class, **recipient})
    rows.sort(key=lambda item: (item["school_class"].name, item["rank"] or 999,
                                item["student"].last_name, item["student"].first_name))
    return rows


@app.route("/censeur/bulletins/classe/<int:class_id>/tableaux-honneur/apercu")
@roles_required("censeur", "directeur")
def censeur_honor_roll_preview(class_id):
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    term = request.args.get("term", TERMS[0])
    recipients = _honor_recipients(school_class, term)
    if not recipients:
        return "<p style='font-family:Arial;padding:24px'>Aucun élève de cette classe n’a une moyenne complète comprise entre 12/20 et 20/20 pour ce trimestre.</p>", 404
    return render_template("pdf/honor_roll_pdf.html", school_class=school_class, recipients=recipients, term=term,
                           school_year=get_current_school_year(), congratulations=_honor_congratulations())


@app.route("/censeur/tableaux-honneur/eleve/<int:student_id>/apercu")
@roles_required("censeur", "directeur")
def censeur_honor_roll_student_preview(student_id):
    user = User.query.get(session["user_id"])
    student = Student.query.get_or_404(student_id)
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and student.class_id not in scoped_class_ids:
        abort(403)
    term = request.args.get("term", TERMS[0])
    recipient = next((item for item in _honor_recipients(student.school_class, term) if item["student"].id == student.id), None)
    if not recipient:
        return "<p style='font-family:Arial;padding:24px'>Cet élève n’est pas admissible au tableau d’honneur pour ce trimestre.</p>", 404
    return render_template("pdf/honor_roll_pdf.html", school_class=student.school_class, recipients=[recipient], term=term,
                           school_year=get_current_school_year(), congratulations=_honor_congratulations())


@app.route("/censeur/bulletins/classe/<int:class_id>/tableaux-honneur.pdf")
@roles_required("censeur", "directeur")
def censeur_honor_roll_pdf(class_id):
    from flask import send_file
    from pdf_utils import render_pdf
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    term = request.args.get("term", TERMS[0])
    recipients = _honor_recipients(school_class, term)
    if not recipients:
        flash("Aucun élève de cette classe n’a une moyenne complète comprise entre 12/20 et 20/20 pour ce trimestre.", "warning")
        return redirect(url_for("censeur_bulletins", class_id=class_id, term=term))
    pdf = render_pdf("pdf/honor_roll_pdf.html", school_class=school_class, recipients=recipients, term=term,
                     school_year=get_current_school_year(), congratulations=_honor_congratulations())
    if not pdf:
        abort(500)
    filename = f"Tableaux_honneur_{school_class.name}_{term}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/censeur/tableaux-honneur/registre")
@roles_required("censeur", "directeur")
def censeur_honor_roll_register():
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    class_id = request.args.get("class_id", type=int)
    classes, _ = _honor_classes(user)
    rows = _honor_scope(user, term, class_id)
    return render_template("honor_roll_register.html", rows=rows, term=term, terms=TERMS, classes=classes,
                           class_id=class_id, school_year=get_current_school_year())


@app.route("/censeur/tableaux-honneur/registre/export.xlsx")
@roles_required("censeur", "directeur")
def censeur_honor_roll_register_export():
    from flask import send_file
    from excel_utils import honor_roll_register_workbook
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    class_id = request.args.get("class_id", type=int)
    workbook = honor_roll_register_workbook(_honor_scope(user, term, class_id), term, get_current_school_year())
    filename = f"Registre_tableaux_honneur_{term}.xlsx".replace(" ", "_")
    return send_file(workbook, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


@app.route("/censeur/tableaux-honneur/registre/export.pdf")
@roles_required("censeur", "directeur")
def censeur_honor_roll_register_export_pdf():
    from flask import send_file
    from pdf_utils import render_pdf
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    class_id = request.args.get("class_id", type=int)
    classes, _ = _honor_classes(user)
    selected_class = next((school_class for school_class in classes if school_class.id == class_id), None) if class_id else None
    rows = _honor_scope(user, term, class_id)
    pdf = render_pdf("pdf/honor_roll_register_pdf.html", rows=rows, term=term, school_year=get_current_school_year(),
                     selected_class=selected_class)
    if not pdf:
        abort(500)
    suffix = selected_class.name if selected_class else "toutes_classes"
    filename = f"Registre_tableaux_honneur_{term}_{suffix}.pdf".replace(" ", "_")
    return send_file(pdf, mimetype="application/pdf", as_attachment=True, download_name=filename)


@app.route("/censeur/bulletins/annuel/<int:student_id>.pdf")
@roles_required("censeur", "directeur")
def censeur_annual_bulletin_pdf(student_id):
    from flask import send_file
    from pdf_utils import render_grouped_bulletins_pdf, get_student_photo_source
    from bulletin_qr import bulletin_qr_data_uri
    user = User.query.get(session["user_id"])
    student = Student.query.get_or_404(student_id)
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and student.class_id not in scoped_class_ids:
        abort(403)
    data = annual_bulletin_data(student)
    if not data:
        abort(404)
    approval = BulletinApproval.query.filter_by(class_id=student.class_id, term="Annuel", status="Validé").first()
    photo_source = get_student_photo_source(student)
    pdf = render_grouped_bulletins_pdf("pdf/class_annual_bulletins_pdf.html",
                     students_data=[{"student": student, "data": data,
                                     "photo_path": photo_source, "photo_available": bool(photo_source), "qr_data_uri": bulletin_qr_data_uri(student, "Annuel")}],
                     school_year=get_current_school_year(), approval=approval, avatar_path=None)
    if not pdf:
        abort(500)
    inline_preview = request.args.get("preview") == "1"
    return send_file(pdf, mimetype="application/pdf", as_attachment=not inline_preview,
                     download_name=f"Bulletin_annuel_{student.matricule}.pdf")


@app.route("/censeur/bulletins/annuel/<int:student_id>")
@roles_required("censeur", "directeur")
def censeur_annual_bulletin_preview(student_id):
    user = User.query.get(session["user_id"])
    student = Student.query.get_or_404(student_id)
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and student.class_id not in scoped_class_ids:
        abort(403)
    data = annual_bulletin_data(student)
    if not data:
        return render_template("bulletin_annual_unavailable.html", student=student), 404
    approval = BulletinApproval.query.filter_by(class_id=student.class_id, term="Annuel", status="Validé").first()
    return render_template("bulletin_annual_preview.html", student=student, data=data, school_year=get_current_school_year(), approval=approval,
                           pdf_url=url_for("censeur_annual_bulletin_pdf", student_id=student.id),
                           preview_pdf_url=url_for("censeur_annual_bulletin_pdf", student_id=student.id, preview=1))


@app.route("/censeur/bulletins/classe/<int:class_id>/annuels/generer")
@roles_required("censeur", "directeur")
def censeur_annual_bulletins_generation_preview(class_id):
    """Prépare les données annuelles de toute une classe avant l’impression individuelle par le Censeur."""
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    rows = []
    for student in sorted(school_class.students, key=lambda item: (
        (item.first_name or "").strip().casefold(),
        (item.last_name or "").strip().casefold(),
        item.id,
    )):
        annual_data = annual_bulletin_data(student)
        rows.append({"student": student, "data": annual_data})
    approval = BulletinApproval.query.filter_by(class_id=class_id, term="Annuel", status="Validé").first()
    return render_template("annual_class_generation_preview.html", school_class=school_class, rows=rows,
                           approval=approval, school_year=get_current_school_year())


@app.route("/censeur/bulletins/classe/<int:class_id>/valider-annuel", methods=["POST"])
@roles_required("censeur")
def censeur_bulletins_validate_annual(class_id):
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    release_date = request.form.get("official_release_date")
    try:
        release_date = datetime.strptime(release_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        flash("Indiquez la date officielle de remise annuelle.", "danger")
        return redirect(_bulletins_url(class_id, "Annuel"))
    approval = BulletinApproval.query.filter_by(class_id=class_id, term="Annuel").first()
    if not approval:
        approval = BulletinApproval(class_id=class_id, term="Annuel")
        db.session.add(approval)
    approval.status = "Validé"
    approval.validated_by_id = user.id
    approval.validated_at = datetime.utcnow()
    approval.official_release_date = release_date
    approval.revocation_reason = None
    db.session.commit()
    flash("Bulletins annuels validés : le visa numérique sera apposé aux PDF.", "success")
    return redirect(_bulletins_url(class_id, "Annuel"))


@app.route("/censeur/bulletins/classe/<int:class_id>/valider", methods=["POST"])
@roles_required("censeur")
def censeur_bulletins_validate(class_id):
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    cls = SchoolClass.query.get_or_404(class_id)
    term = request.form.get("term", TERMS[0])
    release_value = request.form.get("official_release_date", "").strip()
    try:
        official_release_date = __import__("datetime").date.fromisoformat(release_value)
    except ValueError:
        flash("Choisissez la date officielle de remise avant de valider la diffusion.", "warning")
        return redirect(_bulletins_url(class_id, term))
    from utils import bulletin_data
    pending = []
    for student in cls.students:
        data = bulletin_data(student, term=term)
        if any(row.get("pending") for category in data.get("categories", []) for row in category["rows"]):
            pending.append(student.full_name)
    if pending:
        flash(f"Validation impossible : des notes sont encore en attente pour {len(pending)} élève(s).", "warning")
        return redirect(_bulletins_url(class_id, term))
    approval = BulletinApproval.query.filter_by(class_id=class_id, term=term).first()
    if approval is None:
        approval = BulletinApproval(class_id=class_id, term=term, validated_by_id=user.id,
                                    official_release_date=official_release_date)
        db.session.add(approval)
    else:
        approval.status = "Validé"
        approval.validated_by_id = user.id
        approval.validated_at = __import__("datetime").datetime.utcnow()
        approval.official_release_date = official_release_date
        approval.revoked_by_id = None
        approval.revoked_at = None
        approval.revocation_reason = None
    db.session.commit()
    flash(f"Les bulletins de {cls.name} pour {term} sont validés. La notification sera visible le {official_release_date.strftime('%d/%m/%Y')}, jour de remise officielle.", "success")
    return redirect(_bulletins_url(class_id, term))


@app.route("/censeur/bulletins/<int:student_id>/appreciation", methods=["GET", "POST"])
@roles_required("censeur")
def censeur_bulletin_work_appreciation(student_id):
    user = User.query.get(session["user_id"])
    student = Student.query.get_or_404(student_id)
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and student.class_id not in scoped_class_ids:
        abort(403)
    term = request.values.get("term", TERMS[0])
    if term not in TERMS:
        abort(400)
    appreciation = BulletinWorkAppreciation.query.filter_by(student_id=student.id, term=term).first()
    if request.method == "POST":
        content = request.form.get("content", "").strip()
        if not content:
            flash("Saisissez une appréciation avant d’enregistrer.", "warning")
        elif len(content) > 500:
            flash("L’appréciation ne doit pas dépasser 500 caractères.", "warning")
        else:
            if not appreciation:
                appreciation = BulletinWorkAppreciation(student_id=student.id, term=term, updated_by_id=user.id, content=content)
                db.session.add(appreciation)
            else:
                appreciation.content = content
                appreciation.updated_by_id = user.id
            db.session.commit()
            flash("Appréciation du travail enregistrée sur le bulletin.", "success")
            return redirect(_bulletins_url(student.class_id, term))
    return render_template("censeur_bulletin_appreciation.html", student=student, term=term, appreciation=appreciation)


@app.route("/censeur/bulletins/classe/<int:class_id>/annuler-validation", methods=["POST"])
@roles_required("censeur")
def censeur_bulletins_revoke_validation(class_id):
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user)
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    term = request.form.get("term", TERMS[0])
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Indiquez le motif du retrait de validation.", "warning")
        return redirect(_bulletins_url(class_id, term))
    approval = BulletinApproval.query.filter_by(class_id=class_id, term=term, status="Validé").first()
    if approval is None:
        flash("Aucune validation active à annuler.", "warning")
        return redirect(_bulletins_url(class_id, term))
    approval.status = "Retiré"
    approval.revoked_by_id = user.id
    approval.revoked_at = __import__("datetime").datetime.utcnow()
    approval.revocation_reason = reason
    db.session.commit()
    flash("Validation retirée : les bulletins redeviennent indisponibles à la diffusion.", "info")
    return redirect(_bulletins_url(class_id, term))


@app.route("/censeur/bulletins/classe/<int:class_id>/telecharger.pdf")
@roles_required("censeur", "directeur")
def censeur_bulletins_class_pdf(class_id):
    from flask import send_file
    from pdf_utils import render_grouped_bulletins_pdf, get_student_photo_source, bulletin_logo_pdf_path
    from bulletin_qr import bulletin_qr_data_uri
    from utils import annual_bulletin_data, bulletin_data, prefill_course_average_cache, TERMS as T, TERM_SEQUENCES, TERM_ORDINALS
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    cls = SchoolClass.query.get_or_404(class_id)
    term = request.args.get("term", T[0])
    if term == "Trimestre 3":
        term = "Annuel"
    approval = BulletinApproval.query.filter_by(class_id=class_id, term=term, status="Validé").first()
    # Le placeholder est du texte : aucune requête vers un avatar n'est utile.
    fallback_photo = None
    students = sorted(cls.students, key=lambda s: (
        (s.first_name or "").strip().casefold(),
        (s.last_name or "").strip().casefold(),
    ))
    bulletin_cache = {}
    if term == "Annuel":
        students_data = []
        for st in students:
            photo_source = get_student_photo_source(st)
            students_data.append({
                "student": st,
                "data": annual_bulletin_data(st, _cache=bulletin_cache),
                # Embarquement base64 : le PDF ne dépend plus du chemin local
                # ou du proxy de stockage au moment du rendu xhtml2pdf.
                "photo_path": photo_source,
                "photo_available": bool(photo_source),
                "qr_data_uri": bulletin_qr_data_uri(st, "Annuel"),
            })
        pdf = render_grouped_bulletins_pdf("pdf/class_annual_bulletins_pdf.html", students_data=students_data,
                         school_year=get_current_school_year(), approval=approval)
        if not pdf:
            flash("Le PDF n’a pas pu être généré. Veuillez réessayer ; aucun bulletin sans ses photos n’a été envoyé.", "warning")
            return redirect(_bulletins_url(class_id, term))
        filename = f"Bulletins_annuels_{cls.name}.pdf".replace(" ", "_")
        inline_preview = request.args.get("preview") == "1"
        return send_file(pdf, mimetype="application/pdf", as_attachment=not inline_preview, download_name=filename)
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    students_data = []
    scheduled_courses = scheduled_courses_for_class(class_id)
    prefill_course_average_cache(
        bulletin_cache,
        [student.id for student in students],
        [course.id for course in scheduled_courses],
        term,
    )
    for st in students:
        student_data = bulletin_data(st, term=term, _cache=bulletin_cache)
        # Le bulletin groupé doit suivre l'ordre alphabétique des matières dans
        # chaque groupe, sans modifier les notes ni les autres données saisies.
        for category in student_data.get("categories", []):
            category["rows"] = sorted(
                category.get("rows", []),
                key=lambda item: (item["course"].subject.name or "").strip().casefold(),
            )
        # Une unique résolution de Student.photo pour cet élève ; le serveur
        # de stockage est sélectionné par pdf_utils, jamais par le Host Flask.
        photo_source = get_student_photo_source(st)
        students_data.append({
            "student": st,
            "data": student_data,
            "bulletin_ref": f"{st.matricule}-T{T.index(term)+1}-2025",
            "photo_path": photo_source,
            "photo_available": bool(photo_source),
            "qr_data_uri": bulletin_qr_data_uri(st, term),
        })
    pdf = render_grouped_bulletins_pdf("pdf/class_bulletins_pdf.html", students_data=students_data, term=term,
                      TERM_SEQ_A=seq_a, TERM_SEQ_B=seq_b, term_ordinal=TERM_ORDINALS.get(term, ""),
                      approval=approval, school_year=get_current_school_year(),
                      logo_path=bulletin_logo_pdf_path(),
                      avatar_path=fallback_photo)
    if not pdf:
        flash("Le PDF n’a pas pu être généré. Veuillez réessayer ; aucun bulletin sans ses photos n’a été envoyé.", "warning")
        return redirect(_bulletins_url(class_id, term))
    filename = f"Bulletins_{cls.name}_{term}.pdf".replace(" ", "_")
    inline_preview = request.args.get("preview") == "1"
    return send_file(pdf, mimetype="application/pdf", as_attachment=not inline_preview, download_name=filename)


@app.route("/censeur/bulletins/classe/<int:class_id>/competences.pdf")
@roles_required("censeur", "directeur")
def censeur_bulletins_competences_pdf(class_id):
    """Imprime le nouveau modèle importé sans remplacer le bulletin historique."""
    from flask import send_file
    from pdf_utils import render_grouped_bulletins_pdf, get_student_photo_source, bulletin_logo_pdf_path
    from utils import TERMS as T, prefill_course_average_cache

    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    cls = SchoolClass.query.get_or_404(class_id)
    term = request.args.get("term", T[0])
    if term not in T[:2]:
        term = T[0]
    students = sorted(cls.students, key=lambda s: ((s.first_name or "").strip().casefold(), (s.last_name or "").strip().casefold()))
    cache = {}
    scheduled_courses = scheduled_courses_for_class(class_id)
    prefill_course_average_cache(cache, [student.id for student in students], [course.id for course in scheduled_courses], term)
    students_data = []
    for student in students:
        photo_path = get_student_photo_source(student)
        students_data.append({
            "student": student,
            "data": _competency_bulletin_data(student, term, cache=cache),
            "photo_path": photo_path,
            "photo_available": bool(photo_path),
        })
    pdf = render_grouped_bulletins_pdf(
        "pdf/class_competency_bulletins_pdf.html",
        students_data=students_data,
        logo_path=bulletin_logo_pdf_path(),
        school_year=get_current_school_year(),
    )
    if not pdf:
        flash("Le nouveau bulletin de compétences n’a pas pu être généré. Veuillez réessayer.", "warning")
        return redirect(_bulletins_url(class_id, term))
    filename = f"Bulletins_competences_{cls.name}_{term}.pdf".replace(" ", "_")
    inline_preview = request.args.get("preview") == "1"
    return send_file(pdf, mimetype="application/pdf", as_attachment=not inline_preview, download_name=filename)


def _sanctioned_students_query(user, search, date_from, date_to, class_id=None):
    """Retourne les élèves du périmètre avec sanctions et absences préchargées."""
    q = Student.query.options(selectinload(Student.sanctions), selectinload(Student.attendances),
                              selectinload(Student.school_class))
    if class_id:
        q = q.filter(Student.class_id == class_id)
    if search:
        like = f"%{search}%"
        q = q.filter(db.or_(Student.first_name.ilike(like), Student.last_name.ilike(like), Student.matricule.ilike(like)))
    return q.order_by(db.func.lower(Student.first_name), db.func.lower(Student.last_name)).all()


_EXCLUSION_DAYS = (3, 4, 5, 8, 10)
EXCLUSION_TYPE_OPTIONS = (
    "Exclusion définitive", "Exclusion de 03 jours", "Exclusion de 04 jours",
    "Exclusion de 05 jours", "Exclusion de 08 jours", "Exclusion de 10 jours",
)


def _normalize_exclusion_type(value):
    """Normalise un libellé du bulletin vers les types affichés dans la liste."""
    if not value:
        return None
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().casefold()
    if any(marker in text for marker in ("definitive", "definitivement", "definitif")):
        return "Exclusion définitive"
    if "exclu" not in text and "exclusion" not in text and not re.search(r"\b(?:0?[3458]|10)\s*(?:jours?|j)\b", text):
        return None
    match = re.search(r"\b(3|03|4|04|5|05|8|08|10)\s*(?:jours?|j)\b", text)
    if not match:
        return None
    days = int(match.group(1))
    return f"Exclusion de {days:02d} jours" if days in _EXCLUSION_DAYS else None


def _student_exclusion_types(student, date_from=None, date_to=None):
    """Retourne les exclusions disciplinaires du bulletin sans recalculer ses notes."""
    values = []
    absence_hours = 0.0
    for absence in student.attendances:
        if absence.type != "Absence":
            continue
        if date_from and (not absence.date or absence.date < date_from):
            continue
        if date_to and (not absence.date or absence.date > date_to):
            continue
        try:
            h1, m1 = map(int, (absence.start_time or "").split(":"))
            h2, m2 = map(int, (absence.end_time or "").split(":"))
            absence_hours += max(0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
        except (AttributeError, TypeError, ValueError):
            continue
    if 16 <= absence_hours <= 20:
        values.append("03 jours")
    elif 21 <= absence_hours <= 25:
        values.append("05 jours")
    elif 26 <= absence_hours <= 30:
        values.append("08 jours")
    elif absence_hours > 30:
        values.append("Définitive")
    for sanction in student.sanctions:
        if date_from and (not sanction.date or sanction.date < date_from):
            continue
        if date_to and (not sanction.date or sanction.date > date_to):
            continue
        values.extend((sanction.type, sanction.description))
    result = []
    for value in values:
        raw = value.get("type") if hasattr(value, "type") else value
        label = _normalize_exclusion_type(raw)
        if label and label not in result:
            result.append(label)
    return result


def _sanction_rows(user, search, date_from, date_to, class_id=None, exclusion_type=None):
    rows = []
    for student in _sanctioned_students_query(user, search, date_from, date_to, class_id=class_id):
        absences = [a for a in student.attendances if a.type == "Absence"
                    and (not date_from or (a.date and a.date >= date_from))
                    and (not date_to or (a.date and a.date <= date_to))]
        exclusion_types = _student_exclusion_types(student, date_from, date_to)
        if not exclusion_types or (exclusion_type and exclusion_type not in exclusion_types):
            continue
        rows.append({
            "student": student,
            "absence_hours": _absence_hours_from_records(absences),
            "sanction_type": " / ".join(exclusion_types),
        })
    return rows


def _absence_hours(student_id):
    return _absence_hours_from_records(Attendance.query.filter_by(student_id=student_id, type="Absence").all())


def _absence_hours_from_records(records):
    total = 0.0
    for a in records:
        try:
            h1, m1 = map(int, a.start_time.split(":"))
            h2, m2 = map(int, a.end_time.split(":"))
            total += max(0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
        except Exception:
            pass
    return round(total, 2)


@app.route("/surveillant/sanctions")
@roles_required("surveillant_general")
def surveillant_sanctions():
    from utils import parse_date
    user = User.query.get(session["user_id"])
    search = request.args.get("q", "").strip()
    date_from = parse_date(request.args.get("date_from", ""))
    date_to = parse_date(request.args.get("date_to", ""))
    available_classes = SchoolClass.query.order_by(db.func.lower(SchoolClass.name)).all()
    class_id = request.args.get("class_id", type=int)
    if class_id not in {item.id for item in available_classes}:
        class_id = None
    exclusion_type = request.args.get("exclusion_type", "").strip()
    if exclusion_type not in EXCLUSION_TYPE_OPTIONS:
        exclusion_type = None
    all_rows = _sanction_rows(user, search, date_from, date_to, exclusion_type=exclusion_type)
    class_counts = {}
    for row in all_rows:
        student_class = row["student"].school_class
        if student_class:
            class_counts[student_class.id] = class_counts.get(student_class.id, 0) + 1
    rows = ([row for row in all_rows if row["student"].class_id == class_id]
            if class_id is not None else all_rows)
    return render_template("surveillant_sanctions.html", rows=rows, search=search,
                            date_from=request.args.get("date_from", ""), date_to=request.args.get("date_to", ""),
                            available_classes=available_classes, selected_class_id=class_id,
                            exclusion_type_options=EXCLUSION_TYPE_OPTIONS, selected_exclusion_type=exclusion_type,
                            class_counts=class_counts, total_class_count=len(all_rows))


@app.route("/surveillant/sanctions/export.xlsx")
@roles_required("surveillant_general")
def surveillant_sanctions_export():
    from flask import send_file
    from utils import parse_date
    from excel_utils import sanctions_workbook
    user = User.query.get(session["user_id"])
    search = request.args.get("q", "").strip()
    date_from = parse_date(request.args.get("date_from", ""))
    date_to = parse_date(request.args.get("date_to", ""))
    available_class_ids = {item.id for item in SchoolClass.query.with_entities(SchoolClass.id).all()}
    class_id = request.args.get("class_id", type=int)
    if class_id not in available_class_ids:
        class_id = None
    exclusion_type = request.args.get("exclusion_type", "").strip()
    if exclusion_type not in EXCLUSION_TYPE_OPTIONS:
        exclusion_type = None
    rows = _sanction_rows(user, search, date_from, date_to, class_id=class_id, exclusion_type=exclusion_type)
    wb_io = sanctions_workbook(rows)
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name="LTT_eleves_sanctionnes.xlsx")


def _pct(a, b):
    return round(a / b * 100, 1) if b else None


def _gender_course_metrics(course, term):
    """Retourne l'effectif inscrit et les métriques notées par genre pour une matière."""
    buckets = {"Filles": [], "Garçons": []}
    enrollment = {"Filles": 0, "Garçons": 0}
    for student in course.school_class.students:
        sex = (student.sex or "").strip().upper()
        if sex in {"F", "FILLE", "FILLES"}:
            enrollment["Filles"] += 1
        elif sex in {"M", "G", "GARÇON", "GARCONS", "GARÇONS"}:
            enrollment["Garçons"] += 1
    for student in course.school_class.students:
        grades = Grade.query.filter_by(student_id=student.id, course_id=course.id, term=term).all()
        if not grades:
            continue
        average = sum((grade.value / (grade.max_value or 20) * 20) for grade in grades) / len(grades)
        sex = (student.sex or "").strip().upper()
        if sex in {"F", "FILLE", "FILLES"}:
            key = "Filles"
        elif sex in {"M", "G", "GARÇON", "GARCONS", "GARÇONS"}:
            key = "Garçons"
        else:
            continue
        buckets[key].append(average)
    successful = {key: sum(value >= 10 for value in values) for key, values in buckets.items()}
    evaluated = {key: len(values) for key, values in buckets.items()}
    successful["Total"] = sum(successful.values())
    evaluated["Total"] = sum(evaluated.values())
    enrollment["Total"] = sum(enrollment.values())
    rates = {key: _pct(successful[key], evaluated[key]) for key in buckets}
    rates["Total"] = _pct(successful["Total"], evaluated["Total"])
    averages = {key: round(sum(values) / len(values), 2) if values else None for key, values in buckets.items()}
    all_values = [value for values in buckets.values() for value in values]
    averages["Total"] = round(sum(all_values) / len(all_values), 2) if all_values else None
    return {"counts": enrollment, "successful": successful, "rates": rates, "averages": averages}


def _gender_course_metrics_bulk(courses, term):
    """Calcule les métriques par genre pour tous les cours avec une lecture des notes."""
    course_ids = [course.id for course in courses]
    class_ids = {course.class_id for course in courses}
    students = Student.query.filter(Student.class_id.in_(class_ids)).all() if class_ids else []
    student_by_id = {student.id: student for student in students}
    grades = (Grade.query.filter(Grade.course_id.in_(course_ids), Grade.term == term).all()
              if course_ids else [])
    sums = {}
    counts = {}
    for grade in grades:
        key = (grade.course_id, grade.student_id)
        sums[key] = sums.get(key, 0.0) + grade.value / (grade.max_value or 20) * 20
        counts[key] = counts.get(key, 0) + 1
    metrics = {}
    for course in courses:
        buckets = {"Filles": [], "Garçons": []}
        enrollment = {"Filles": 0, "Garçons": 0}
        for student in students:
            sex = (student.sex or "").strip().upper()
            if sex in {"F", "FILLE", "FILLES"}:
                bucket = "Filles"
            elif sex in {"M", "G", "GARÇON", "GARCONS", "GARÇONS"}:
                bucket = "Garçons"
            else:
                continue
            enrollment[bucket] += 1
            key = (course.id, student.id)
            if key not in sums:
                continue
            buckets[bucket].append(sums[key] / counts[key])
        successful = {key: sum(value >= 10 for value in values) for key, values in buckets.items()}
        evaluated = {key: len(values) for key, values in buckets.items()}
        successful["Total"] = sum(successful.values())
        evaluated["Total"] = sum(evaluated.values())
        enrollment["Total"] = sum(enrollment.values())
        rates = {key: _pct(successful[key], evaluated[key]) for key in buckets}
        rates["Total"] = _pct(successful["Total"], evaluated["Total"])
        averages = {key: round(sum(values) / len(values), 2) if values else None for key, values in buckets.items()}
        all_values = [value for values in buckets.values() for value in values]
        averages["Total"] = round(sum(all_values) / len(all_values), 2) if all_values else None
        metrics[course.id] = {"counts": enrollment, "successful": successful, "rates": rates, "averages": averages}
    return metrics


def _compute_indicators(user, term, department_id=None, class_ids=None, subject_ids=None, course_id=None, date_from=None, date_to=None, division_name=None):
    from models import TeacherIndicator, Teacher, Course, Subject, CustomIndicatorType, CustomIndicatorValue
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation", "chef_travaux") else None
    division_subject_ids = None
    teachers_q = Teacher.query
    animator_teacher = None
    if user.role == "animateur_pedagogique":
        animator_teacher, _, animator_subject_ids = _animator_indicator_scope(user)
        division_subject_ids = sorted(animator_subject_ids)
    if user.role == "conseiller_orientation" and getattr(user, "teacher_profile", None):
        teachers_q = teachers_q.filter(Teacher.id == user.teacher_profile.id)
    if scoped_dept_ids is not None:
        if user.role == "censeur" and user.section_id:
            cross_section_teacher_ids = {
                teacher_id for (teacher_id,) in (
                    _cross_section_subject_filter(
                        Course.query.join(SchoolClass, Course.class_id == SchoolClass.id)
                        .join(Subject, Course.subject_id == Subject.id)
                        .filter(SchoolClass.department_id.in_(scoped_dept_ids)), user
                    ).with_entities(Course.teacher_id).distinct().all()
                )
            }
            teachers_q = teachers_q.filter(or_(Teacher.department_id.in_(scoped_dept_ids),
                                               Teacher.id.in_(cross_section_teacher_ids or [-1])))
        else:
            teachers_q = teachers_q.filter(Teacher.department_id.in_(scoped_dept_ids))
    if division_name:
        animator_assignments_q = PedagogicalAnimator.query.filter(
            PedagogicalAnimator.division == division_name
        )
        if user.role == "animateur_pedagogique" and animator_teacher:
            animator_assignments_q = animator_assignments_q.filter(
                PedagogicalAnimator.teacher_id == animator_teacher.id
            )
        if user.section_id:
            animator_assignments_q = animator_assignments_q.filter(PedagogicalAnimator.section_id == user.section_id)
        animator_assignments = animator_assignments_q.options(selectinload(PedagogicalAnimator.subjects)).all()
        division_subject_ids = sorted({subject.id for assignment in animator_assignments for subject in assignment.subjects})
    teachers = teachers_q.options(joinedload(Teacher.user)).all()
    if user.role == "chef_orientation":
        # Les saisies des conseillers sont centralisées exclusivement ici.
        counselor_teachers = Teacher.query.join(User, Teacher.user_id == User.id).filter(User.role == "conseiller_orientation").all()
        teachers = list({teacher.id: teacher for teacher in teachers + counselor_teachers}.values())
    teacher_ids = [t.id for t in teachers]
    orientation_mode = user.role in ("conseiller_orientation", "chef_orientation")
    if teacher_ids:
        courses_q = Course.query.join(SchoolClass).filter(Course.teacher_id.in_(teacher_ids))
        if user.role == "censeur" and scoped_dept_ids is not None:
            courses_q = courses_q.filter(SchoolClass.department_id.in_(scoped_dept_ids))
        if user.role == "chef_travaux":
            courses_q = courses_q.join(Subject, Course.subject_id == Subject.id).filter(Subject.category == "Enseignements Professionnels Pratiques")
            if scoped_dept_ids is not None:
                courses_q = courses_q.filter(SchoolClass.department_id.in_(scoped_dept_ids))
        elif user.role in ("censeur_crm", "chef_crm"):
            courses_q = _crm_subject_filter(courses_q.join(Subject, Course.subject_id == Subject.id))
        # Les indicateurs d'orientation peuvent être renseignés pour toute classe,
        # y compris lorsqu'aucun créneau du conseiller n'y est encore programmé.
        if not orientation_mode:
            courses_q = courses_q.join(ScheduleEntry).distinct()
    else:
        courses_q = None
    if courses_q is not None and department_id:
        courses_q = courses_q.filter(SchoolClass.department_id == department_id)
    if courses_q is not None and class_ids:
        courses_q = courses_q.filter(Course.class_id.in_(class_ids))
    if courses_q is not None and subject_ids:
        courses_q = courses_q.filter(Course.subject_id.in_(subject_ids))
    if courses_q is not None and division_subject_ids is not None:
        courses_q = courses_q.filter(Course.subject_id.in_(division_subject_ids))
    if courses_q is not None and course_id:
        courses_q = courses_q.filter(Course.id == course_id)
    courses = (courses_q.options(
        joinedload(Course.teacher).joinedload(Teacher.user),
        joinedload(Course.subject),
        joinedload(Course.school_class).joinedload(SchoolClass.department),
    ).all() if courses_q is not None else [])
    if orientation_mode:
        courses = [c for c in courses if (c.subject.name or "").strip().casefold() == "orientation scolaire"]
    elif user.role in ("directeur", "censeur", "censeur_crm"):
        # Les saisies du conseiller sont réservées au Chef de Service Orientation.
        courses = [c for c in courses if c.teacher.user.role != "conseiller_orientation"]
    course_ids = [course.id for course in courses]
    indicators_q = (TeacherIndicator.query.filter(TeacherIndicator.course_id.in_(course_ids), TeacherIndicator.term == term)
                    if course_ids else None)
    if indicators_q is not None and date_from:
        indicators_q = indicators_q.filter(TeacherIndicator.updated_at >= datetime.combine(date_from, datetime.min.time()))
    if indicators_q is not None and date_to:
        indicators_q = indicators_q.filter(TeacherIndicator.updated_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    inds = {i.course_id: i for i in indicators_q.all()} if indicators_q is not None else {}

    custom_types_q = CustomIndicatorType.query
    if user.role in ("censeur_crm", "chef_crm"):
        custom_types_q = custom_types_q.filter(db.false())
    if user.role in ("censeur", "chef_orientation") and user.section_id:
        custom_types_q = custom_types_q.filter(db.or_(CustomIndicatorType.section_id == user.section_id,
                                                        CustomIndicatorType.section_id.is_(None)))
    custom_types = custom_types_q.order_by(CustomIndicatorType.label).all()
    custom_values_by_course = {}
    custom_type_ids = [ct.id for ct in custom_types]
    custom_values = (CustomIndicatorValue.query
                     .filter(CustomIndicatorValue.indicator_type_id.in_(custom_type_ids),
                             CustomIndicatorValue.term == term).all()) if custom_type_ids else []
    for value in custom_values:
        value.pct = _pct(value.done, value.planned)  # attribut transitoire (non persisté), pour l'affichage uniquement
        custom_values_by_course.setdefault(value.course_id, {})[value.indicator_type_id] = value

    rows = []
    missing = []
    # Les métriques par genre ne sont pas affichées ni exportées pour ce rôle.
    # Ne pas charger élèves et notes supplémentaires à l’ouverture de la page.
    gender_metrics = {} if user.role in ("chef_travaux", "censeur_crm", "chef_crm") else _gender_course_metrics_bulk(courses, term)
    for c in courses:
        ind = inds.get(c.id)
        if not ind:
            missing.append(c)
            continue
        subject_name_key = (c.subject.name or "").strip().casefold()
        display_category = c.subject.category or "Enseignements Généraux"
        if subject_name_key in {"santé et sécurité", "sante et securite", "qhse", "gso"}:
            display_category = "Enseignements Professionnels Théoriques"
        rows.append({
            "teacher": c.teacher, "course": c, "ind": ind, "display_category": display_category,
            "pct_hours": _pct(ind.hours_done, ind.hours_due),
            "pct_lessons": _pct(ind.lessons_done, ind.lessons_planned),
            "pct_digital_lessons": _pct(ind.digital_lessons_done, ind.digital_lessons_planned),
            "pct_tp": _pct(ind.tp_done, ind.tp_planned),
            "pct_digital_tp": _pct(ind.digital_tp_done, ind.digital_tp_planned),
            "gender_metrics": gender_metrics.get(c.id, {"counts": {}, "successful": {}, "rates": {}, "averages": {}}),
            "custom": custom_values_by_course.get(c.id, {}),
        })
    rows.sort(key=lambda r: (r["teacher"].user.full_name, r["course"].school_class.name))
    gender_counts = {
        key: sum(row["gender_metrics"].get("counts", {}).get(key, 0) for row in rows)
        for key in ("Filles", "Garçons", "Total")
    }
    totals = {k: sum(r["ind"].__getattribute__(k) for r in rows) for k in
              ["hours_due", "hours_done", "lessons_planned", "lessons_done",
               "digital_lessons_planned", "digital_lessons_done",
               "tp_planned", "tp_done", "digital_tp_planned", "digital_tp_done"]}
    totals["gender_counts"] = gender_counts
    totals["pct_hours"] = _pct(totals["hours_done"], totals["hours_due"])
    totals["pct_lessons"] = _pct(totals["lessons_done"], totals["lessons_planned"])
    totals["pct_digital_lessons"] = _pct(totals["digital_lessons_done"], totals["digital_lessons_planned"])
    totals["pct_tp"] = _pct(totals["tp_done"], totals["tp_planned"])
    totals["pct_digital_tp"] = _pct(totals["digital_tp_done"], totals["digital_tp_planned"])
    return rows, totals, missing, custom_types


@app.route("/censeur/indicateurs")
@roles_required("censeur", "chef_orientation", "chef_travaux", "censeur_crm", "chef_crm", "conseiller_orientation", "directeur", "animateur_pedagogique")
def censeur_indicators():
    user = User.query.get(session["user_id"])
    crm_mode = user.role in ("censeur_crm", "chef_crm")
    animator_teacher, animator_divisions, animator_subject_ids = _animator_indicator_scope(user) if user.role == "animateur_pedagogique" else (None, [], None)
    term = request.args.get("term", TERMS[0])
    view = request.args.get("view", "cours")
    sequence = request.args.get("sequence", type=int)
    department_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    class_ids = list(dict.fromkeys(request.args.getlist("class_ids", type=int)))
    if class_id and class_id not in class_ids:
        class_ids.append(class_id)
    subject_ids = list(dict.fromkeys(request.args.getlist("subject_ids", type=int)))
    division_name = request.args.get("division_name", "").strip()
    course_id = request.args.get("course_id", type=int)
    assessment_id = request.args.get("assessment_id", type=int)
    def _query_date(name):
        raw = request.args.get(name, "").strip()
        try:
            return date.fromisoformat(raw) if raw else None
        except ValueError:
            return None
    date_from = _query_date("date_from")
    date_to = _query_date("date_to")
    valid_sequences = TERM_SEQUENCES.get(term, ())
    if sequence not in valid_sequences:
        sequence = None
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation", "chef_travaux") else None
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation", "chef_travaux") else None
    departments_q = Department.query.order_by(Department.name)
    if scoped_dept_ids is not None:
        departments_q = departments_q.filter(Department.id.in_(scoped_dept_ids))
    available_departments = departments_q.all()
    divisions_q = PedagogicalAnimator.query.with_entities(PedagogicalAnimator.division).distinct()
    if user.role == "animateur_pedagogique" and animator_teacher:
        divisions_q = divisions_q.filter(PedagogicalAnimator.teacher_id == animator_teacher.id)
    if user.section_id:
        divisions_q = divisions_q.filter(PedagogicalAnimator.section_id == user.section_id)
    available_divisions = [item[0] for item in divisions_q.order_by(db.func.lower(PedagogicalAnimator.division)).all()]
    if division_name and division_name not in available_divisions:
        division_name = None
    if user.role == "animateur_pedagogique" and len(available_divisions) >= 2 and not division_name:
        division_name = available_divisions[0]
    division_subject_ids = None
    if division_name:
        division_assignments_q = PedagogicalAnimator.query.filter(PedagogicalAnimator.division == division_name)
        if user.role == "animateur_pedagogique" and animator_teacher:
            division_assignments_q = division_assignments_q.filter(PedagogicalAnimator.teacher_id == animator_teacher.id)
        if user.section_id:
            division_assignments_q = division_assignments_q.filter(PedagogicalAnimator.section_id == user.section_id)
        division_subject_ids = {subject.id for assignment in division_assignments_q.options(
            selectinload(PedagogicalAnimator.subjects)
        ).all() for subject in assignment.subjects}
    animator_visible_subject_ids = (division_subject_ids if user.role == "animateur_pedagogique" and division_name
                                    else animator_subject_ids)
    if department_id and department_id not in {item.id for item in available_departments}:
        abort(403)
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    if department_id:
        classes_q = classes_q.filter(SchoolClass.department_id == department_id)
    if user.role == "animateur_pedagogique":
        classes_q = (classes_q.join(Course, Course.class_id == SchoolClass.id)
                     .filter(Course.subject_id.in_(animator_visible_subject_ids or [-1])))
    scoped_classes = sort_classes_by_level(classes_q.all())
    if any(item_id not in {item.id for item in scoped_classes} for item_id in class_ids):
        abort(403)
    subjects_q = Subject.query.order_by(Subject.name)
    if scoped_dept_ids is not None:
        if user.role == "censeur" and user.section_id:
            subjects_q = subjects_q.filter(or_(Subject.department_id.in_(scoped_dept_ids),
                                               _cross_section_subject_condition(user)))
        else:
            subjects_q = subjects_q.filter(Subject.department_id.in_(scoped_dept_ids))
    if department_id:
        subjects_q = subjects_q.filter(Subject.department_id == department_id)
    if user.role == "chef_travaux":
        subjects_q = subjects_q.filter(Subject.category == "Enseignements Professionnels Pratiques")
    available_subjects = subjects_q.all()
    if crm_mode:
        available_subjects = [item for item in available_subjects if any(
            token in (item.name or "").casefold() for token in ("informatique", "bureautique", "cgao")
        )]
    if division_subject_ids is not None:
        available_subjects = [item for item in available_subjects if item.id in division_subject_ids]
        subject_ids = [item_id for item_id in subject_ids if item_id in division_subject_ids]
    if user.role == "animateur_pedagogique":
        available_subjects = [item for item in available_subjects if item.id in (animator_visible_subject_ids or set())]
        subject_ids = [item_id for item_id in subject_ids if item_id in (animator_visible_subject_ids or set())]
    orientation_mode = user.role in ("conseiller_orientation", "chef_orientation")
    if orientation_mode:
        available_subjects = [item for item in available_subjects if (item.name or "").strip().casefold() == "orientation scolaire"]
        allowed_subject_ids = {item.id for item in available_subjects}
        subject_ids = [item for item in subject_ids if item in allowed_subject_ids]
    if any(item_id not in {item.id for item in available_subjects} for item_id in subject_ids):
        abort(403)
    courses_q = Course.query.join(SchoolClass)
    if user.role == "chef_travaux":
        courses_q = courses_q.join(Subject, Course.subject_id == Subject.id).filter(Subject.category == "Enseignements Professionnels Pratiques")
    elif crm_mode:
        courses_q = _crm_subject_filter(courses_q.join(Subject, Course.subject_id == Subject.id))
    if scoped_class_ids is not None:
        courses_q = courses_q.filter(Course.class_id.in_(scoped_class_ids))
    if department_id:
        courses_q = courses_q.filter(SchoolClass.department_id == department_id)
    if class_ids:
        courses_q = courses_q.filter(Course.class_id.in_(class_ids))
    if orientation_mode:
        courses_q = courses_q.filter(Course.subject_id.in_(allowed_subject_ids))
    elif subject_ids:
        courses_q = courses_q.filter(Course.subject_id.in_(subject_ids))
    if division_subject_ids is not None:
        courses_q = courses_q.filter(Course.subject_id.in_(division_subject_ids))
    if user.role == "animateur_pedagogique":
        courses_q = courses_q.filter(Course.subject_id.in_(animator_visible_subject_ids or [-1]))
    if course_id:
        courses_q = courses_q.filter(Course.id == course_id)
    scoped_courses = courses_q.order_by(SchoolClass.name).all()
    if course_id and not scoped_courses:
        abort(403)
    rows, totals, missing, custom_types = _compute_indicators(
        user, term, department_id=department_id, class_ids=class_ids, subject_ids=subject_ids, course_id=course_id,
        date_from=date_from, date_to=date_to, division_name=division_name
    )
    assessments_q = PlannedAssessment.query.join(Course).join(SchoolClass).filter(PlannedAssessment.term == term)
    if user.role == "chef_travaux":
        # Le bloc des évaluations n’est pas présenté à ce rôle : éviter toute lecture de données.
        assessments_q = assessments_q.filter(db.false())
        assessments_q = assessments_q.join(Subject, Course.subject_id == Subject.id).filter(Subject.category == "Enseignements Professionnels Pratiques")
    if scoped_class_ids is not None:
        assessments_q = assessments_q.filter(Course.class_id.in_(scoped_class_ids))
    if department_id:
        assessments_q = assessments_q.filter(SchoolClass.department_id == department_id)
    if class_ids:
        assessments_q = assessments_q.filter(Course.class_id.in_(class_ids))
    if user.role == "animateur_pedagogique":
        assessments_q = assessments_q.filter(Course.subject_id.in_(animator_subject_ids or [-1]))
    if subject_ids:
        assessments_q = assessments_q.filter(Course.subject_id.in_(subject_ids))
    if course_id:
        assessments_q = assessments_q.filter(Course.id == course_id)
    if sequence:
        assessments_q = assessments_q.filter(PlannedAssessment.sequence == sequence)
    if assessment_id:
        assessments_q = assessments_q.filter(PlannedAssessment.id == assessment_id)
    assessments = assessments_q.order_by(PlannedAssessment.scheduled_date).all()
    assessment_pairs = {(assessment.course_id, assessment.term, assessment.sequence) for assessment in assessments}
    grades_by_assessment = {}
    if assessment_pairs:
        assessment_grades = (Grade.query.filter(Grade.type == "Évaluation",
                                                 db.or_(*(
                                                     db.and_(Grade.course_id == course_id, Grade.term == assessment_term,
                                                             Grade.sequence == assessment_sequence)
                                                     for course_id, assessment_term, assessment_sequence in assessment_pairs
                                                 ))).all())
        for grade in assessment_grades:
            grades_by_assessment.setdefault((grade.course_id, grade.term, grade.sequence), []).append(grade)
    evaluation_rows = []
    for assessment in assessments:
        grades = grades_by_assessment.get((assessment.course_id, assessment.term, assessment.sequence), [])
        values = [grade.value / grade.max_value * 20 if grade.max_value else grade.value for grade in grades]
        evaluation_rows.append({
            "assessment": assessment, "expected": len(assessment.course.school_class.students),
            "submitted": len({grade.student_id for grade in grades}),
            "average": round(sum(values) / len(values), 1) if values else None,
            "success_rate": round(sum(value >= 10 for value in values) / len(values) * 100) if values else None,
        })
    evaluation_totals = {
        "planned": len(evaluation_rows), "expected": sum(row["expected"] for row in evaluation_rows),
        "submitted": sum(row["submitted"] for row in evaluation_rows),
    }
    averages = [row["average"] for row in evaluation_rows if row["average"] is not None]
    evaluation_totals["average"] = round(sum(averages) / len(averages), 1) if averages else None
    evaluation_totals["submission_rate"] = round(evaluation_totals["submitted"] / evaluation_totals["expected"] * 100) if evaluation_totals["expected"] else 0
    available_assessments_q = PlannedAssessment.query.join(Course).join(SchoolClass).filter(PlannedAssessment.term == term)
    if user.role == "chef_travaux":
        available_assessments_q = available_assessments_q.filter(db.false())
        available_assessments_q = available_assessments_q.join(Subject, Course.subject_id == Subject.id).filter(Subject.category == "Enseignements Professionnels Pratiques")
    if scoped_class_ids is not None:
        available_assessments_q = available_assessments_q.filter(Course.class_id.in_(scoped_class_ids))
    if department_id:
        available_assessments_q = available_assessments_q.filter(SchoolClass.department_id == department_id)
    if class_ids:
        available_assessments_q = available_assessments_q.filter(Course.class_id.in_(class_ids))
    if user.role == "animateur_pedagogique":
        available_assessments_q = available_assessments_q.filter(Course.subject_id.in_(animator_subject_ids or [-1]))
    if subject_ids:
        available_assessments_q = available_assessments_q.filter(Course.subject_id.in_(subject_ids))
    if course_id:
        available_assessments_q = available_assessments_q.filter(Course.id == course_id)
    if sequence:
        available_assessments_q = available_assessments_q.filter(PlannedAssessment.sequence == sequence)
    available_assessments = available_assessments_q.order_by(PlannedAssessment.scheduled_date).all()
    by_dept = None
    if view == "departement":
        by_dept = {}
        for r in rows:
            d = r["course"].school_class.department
            key = d.id if d else None
            entry = by_dept.setdefault(key, {"department": d, "hours_due": 0, "hours_done": 0,
                                              "lessons_planned": 0, "lessons_done": 0,
                                              "digital_lessons_planned": 0, "digital_lessons_done": 0,
                                              "tp_planned": 0, "tp_done": 0,
                                              "digital_tp_planned": 0, "digital_tp_done": 0})
            for f in ["hours_due", "hours_done", "lessons_planned", "lessons_done",
                      "digital_lessons_planned", "digital_lessons_done",
                      "tp_planned", "tp_done", "digital_tp_planned", "digital_tp_done"]:
                entry[f] += getattr(r["ind"], f)
        for entry in by_dept.values():
            entry["pct_hours"] = _pct(entry["hours_done"], entry["hours_due"])
            entry["pct_lessons"] = _pct(entry["lessons_done"], entry["lessons_planned"])
            entry["pct_digital_lessons"] = _pct(entry["digital_lessons_done"], entry["digital_lessons_planned"])
            entry["pct_tp"] = _pct(entry["tp_done"], entry["tp_planned"])
            entry["pct_digital_tp"] = _pct(entry["digital_tp_done"], entry["digital_tp_planned"])
        by_dept = sorted(by_dept.values(), key=lambda e: e["department"].name if e["department"] else "")

    return render_template("censeur_indicators.html", rows=rows, totals=totals, term=term, terms=TERMS,
                            hours_due_options=PEDAGOGICAL_HOURS_DUE_OPTIONS,
                            missing=missing, view=view, by_dept=by_dept, custom_types=custom_types,
                            sequence=sequence, valid_sequences=valid_sequences, class_id=class_id, class_ids=class_ids,
                            course_id=course_id, assessment_id=assessment_id, scoped_classes=scoped_classes,
                            scoped_courses=scoped_courses, available_subjects=available_subjects,
                            subject_ids=subject_ids, available_assessments=available_assessments,
                            evaluation_rows=evaluation_rows, evaluation_totals=evaluation_totals,
                            department_id=department_id, available_departments=available_departments, orientation_mode=orientation_mode,
                            date_from=date_from, date_to=date_to, crm_mode=crm_mode,
                            division_name=division_name, available_divisions=available_divisions)


@app.route("/animateur-pedagogique/indicateurs")
@roles_required("animateur_pedagogique")
def animateur_pedagogical_indicators():
    """Vue dédiée de l’Animateur, avec le périmètre automatique de ses divisions."""
    return censeur_indicators()


@app.route("/censeur/indicateurs/export.xlsx")
@roles_required("censeur", "chef_orientation", "chef_travaux", "censeur_crm", "chef_crm", "conseiller_orientation", "directeur", "animateur_pedagogique")
def censeur_indicators_export():
    from flask import send_file
    from excel_utils import indicators_workbook
    user = User.query.get(session["user_id"])
    crm_mode = user.role in ("censeur_crm", "chef_crm")
    term = request.args.get("term", TERMS[0])
    def _export_date(name):
        raw = request.args.get(name, "").strip()
        try:
            return date.fromisoformat(raw) if raw else None
        except ValueError:
            return None
    date_from = _export_date("date_from")
    date_to = _export_date("date_to")
    department_id = request.args.get("department_id", type=int)
    class_id = request.args.get("class_id", type=int)
    class_ids = list(dict.fromkeys(request.args.getlist("class_ids", type=int)))
    if class_id and class_id not in class_ids:
        class_ids.append(class_id)
    subject_ids = list(dict.fromkeys(request.args.getlist("subject_ids", type=int)))
    division_name = request.args.get("division_name", "").strip()
    course_id = request.args.get("course_id", type=int)
    animator_teacher = None
    animator_subject_ids = None
    if user.role == "animateur_pedagogique":
        animator_teacher, _, animator_subject_ids = _animator_indicator_scope(user)
        subject_ids = [item_id for item_id in subject_ids if item_id in animator_subject_ids]
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation", "chef_travaux") else None
    if department_id:
        department = Department.query.get_or_404(department_id)
        if scoped_dept_ids is not None and department.id not in scoped_dept_ids:
            abort(403)
    divisions_q = PedagogicalAnimator.query.with_entities(PedagogicalAnimator.division).distinct()
    if user.role == "animateur_pedagogique" and animator_teacher:
        divisions_q = divisions_q.filter(PedagogicalAnimator.teacher_id == animator_teacher.id)
    if user.section_id:
        divisions_q = divisions_q.filter(PedagogicalAnimator.section_id == user.section_id)
    available_divisions = {item[0] for item in divisions_q.all()}
    if division_name and division_name not in available_divisions:
        abort(403)
    if user.role == "animateur_pedagogique" and len(available_divisions) >= 2 and not division_name:
        division_name = sorted(available_divisions, key=str.casefold)[0]
    rows, totals, missing, custom_types = _compute_indicators(
        user, term, department_id=department_id, class_ids=class_ids, subject_ids=subject_ids, course_id=course_id,
        date_from=date_from, date_to=date_to, division_name=division_name
    )
    wb_io = indicators_workbook(rows, totals, term, custom_types,
                                include_gender=user.role not in ("chef_orientation", "chef_travaux", "censeur_crm", "chef_crm"),
                                practical_only=user.role == "chef_travaux",
                                digital_lessons_only=crm_mode)
    filename = f"LTT_indicateurs_{term}.xlsx".replace(" ", "_")
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name=filename)


@app.route("/censeur/indicateurs/<int:course_id>/modifier", methods=["POST"])
@roles_required("censeur", "chef_orientation", "chef_travaux", "conseiller_orientation", "directeur")
def censeur_indicator_edit(course_id):
    from models import TeacherIndicator, Course
    user = User.query.get(session["user_id"])
    course = Course.query.get_or_404(course_id)
    teacher = course.teacher
    if user.role == "chef_travaux" and (course.subject.category or "") != "Enseignements Professionnels Pratiques":
        abort(403)
    if user.role in ("conseiller_orientation", "chef_orientation") and (course.subject.name or "").strip().casefold() != "orientation scolaire":
        abort(403)
    if user.role == "conseiller_orientation" and course.teacher_id != getattr(user.teacher_profile, "id", None):
        abort(403)
    if user.role in ("directeur", "censeur", "censeur_crm") and course.teacher.user.role == "conseiller_orientation":
        abort(403)
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation", "chef_travaux") else None
    if scoped_dept_ids is not None and teacher.department_id not in scoped_dept_ids:
        abort(403)
    term = request.form.get("term", TERMS[0])
    ind = TeacherIndicator.query.filter_by(course_id=course.id, term=term).first()
    if not ind:
        ind = TeacherIndicator(teacher_id=teacher.id, course_id=course.id, term=term)
        db.session.add(ind)
    planned_fields = ["hours_due", "lessons_planned", "digital_lessons_planned", "tp_planned", "digital_tp_planned"]
    done_fields = ["hours_done", "lessons_done", "digital_lessons_done", "tp_done", "digital_tp_done"]
    if user.role == "chef_travaux":
        planned_fields = ["tp_planned", "digital_tp_planned"]
        done_fields = ["tp_done", "digital_tp_done"]
    if user.role in ("conseiller_orientation", "chef_orientation"):
        planned_fields = ["hours_due", "lessons_planned", "tp_planned"]
        done_fields = ["hours_done", "lessons_done", "tp_done"]
    if "hours_due" in planned_fields:
        submitted_hours_due = request.form.get("hours_due", type=int)
        current_hours_due = ind.hours_due if ind.id else None
        if not _pedagogical_hours_due_allowed(submitted_hours_due, current=current_hours_due):
            db.session.rollback()
            flash("Les heures dues doivent être choisies parmi les valeurs proposées dans la liste.", "danger")
            return redirect(url_for("censeur_indicators", term=term))
    values = {field: request.form.get(field, 0, type=int) for field in planned_fields + done_fields}
    if user.role in ("conseiller_orientation", "chef_orientation"):
        ind.observations = request.form.get("observations", "").strip()
    for field, value in values.items():
        setattr(ind, field, value)
    db.session.commit()
    flash(f"Indicateurs de {teacher.user.full_name} ({course.school_class.name} — {course.subject.name}) enregistrés.", "success")
    return redirect(url_for("censeur_indicators", term=term))


def _council_minutes_dataset(school_class, term):
    """Construit le PV à partir des mêmes moyennes trimestrielles que le bulletin."""
    from collections import defaultdict
    from models import Grade

    students = sorted(
        school_class.students,
        key=lambda item: ((item.first_name or "").strip().casefold(), (item.last_name or "").strip().casefold(), item.id),
    )
    all_courses = sorted(
        scheduled_courses_for_class(school_class.id),
        key=lambda item: (
            (item.subject.category or "").casefold(),
            (item.subject.name or "").strip().casefold(),
        ),
    )
    courses = []
    seen_subjects = set()
    for course in all_courses:
        if (course.subject.name or "").strip().casefold() == "orientation scolaire":
            continue
        subject_key = ((course.subject.name or "").strip().casefold(), course.subject.category or "")
        if subject_key in seen_subjects:
            continue
        seen_subjects.add(subject_key)
        courses.append(course)
    grouped = defaultdict(list)
    for course in courses:
        grouped[course.subject.category or "Enseignements Généraux"].append(course)

    subject_groups = []
    subject_meta = {}
    for category in ("Enseignements Généraux", "Enseignements Professionnels Théoriques",
                     "Enseignements Professionnels Pratiques", "Enseignements Divers"):
        category_courses = sorted(grouped.get(category, []), key=lambda item: (item.subject.name or "").strip().casefold())
        if not category_courses:
            continue
        subjects = []
        for course in category_courses:
            meta = {"course_id": course.id, "label": course.subject.name, "course": course}
            subjects.append(meta)
            subject_meta[course.id] = meta
        subject_groups.append({"name": category, "subjects": subjects})

    student_ids = [student.id for student in students]
    course_ids = list(subject_meta)
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    grade_rows = (Grade.query.filter(Grade.student_id.in_(student_ids), Grade.course_id.in_(course_ids),
                                     Grade.term == term).all()
                  if student_ids and course_ids else [])
    devoir_values = defaultdict(list)
    latest_evaluations = {}
    for grade in grade_rows:
        key = (grade.student_id, grade.course_id)
        if grade.type == "Devoir":
            devoir_values[key].append(grade.value / (grade.max_value or 20) * 20)
        elif grade.type == "Évaluation" and grade.sequence in (seq_a, seq_b):
            eval_key = (grade.student_id, grade.course_id, grade.sequence)
            previous = latest_evaluations.get(eval_key)
            if previous is None or (grade.date or date.min) >= (previous.date or date.min):
                latest_evaluations[eval_key] = grade

    raw_rows = []
    for student in students:
        values = {}
        points = 0.0
        coefficient_total = 0
        for course_id, meta in subject_meta.items():
            key = (student.id, course_id)
            trim_values = devoir_values.get(key, [])
            notes_trim = round(sum(trim_values) / len(trim_values), 2) if trim_values else None
            eval_a = latest_evaluations.get((student.id, course_id, seq_a))
            eval_b = latest_evaluations.get((student.id, course_id, seq_b))
            eval_values = [grade.value / (grade.max_value or 20) * 20 for grade in (eval_a, eval_b) if grade]
            display_values = [notes_trim] if notes_trim is not None else eval_values
            values[course_id] = round(sum(display_values) / len(display_values), 2) if display_values else None
            official_values = ([notes_trim] if notes_trim is not None else []) + eval_values
            if official_values:
                average = round(sum(official_values) / len(official_values), 2)
                coefficient = (meta["course"].subject.coefficient or 0) if "course" in meta else 0
                points += average * coefficient
                coefficient_total += coefficient
        raw_rows.append({
            "student": student,
            "data": {},
            "subjects": values,
            "general_average": round(points / coefficient_total, 2) if coefficient_total else None,
            "coefficient": coefficient_total,
        })
    ranked = sorted(
        [row for row in raw_rows if row["general_average"] is not None],
        key=lambda row: (-row["general_average"], row["student"].last_name.casefold(), row["student"].first_name.casefold()),
    )
    ranks = {row["student"].id: index for index, row in enumerate(ranked, 1)}
    for row in raw_rows:
        # Une moyenne trimestrielle strictement inférieure à 3/20 ne reçoit
        # pas de rang : le PV affiche explicitement « NC ».
        average = row["general_average"]
        row["rank"] = "NC" if average is not None and average < 3 else ranks.get(row["student"].id)

    # Les non-classés (< 3/20) ne participent ni à la moyenne générale de la
    # classe ni aux extrêmes affichés dans le PV.
    general_values = [row["general_average"] for row in raw_rows
                      if row["general_average"] is not None and row["general_average"] >= 3]
    class_general_average = round(sum(general_values) / len(general_values), 2) if general_values else None
    class_highest_average = round(max(general_values), 2) if general_values else None
    class_lowest_average = round(min(general_values), 2) if general_values else None

    for course_id, meta in subject_meta.items():
        numbers = [row["subjects"].get(course_id) for row in raw_rows]
        numbers = [value for value in numbers if value is not None and value >= 3]
        meta["average"] = round(sum(numbers) / len(numbers), 2) if numbers else None
        meta["maximum"] = round(max(numbers), 2) if numbers else None
        meta["minimum"] = round(min(numbers), 2) if numbers else None
    return {"students": raw_rows, "subject_groups": subject_groups,
            "class_general_average": class_general_average,
            "class_highest_average": class_highest_average,
            "class_lowest_average": class_lowest_average}


@app.route("/censeur/proces-verbaux")
@roles_required("censeur", "censeur_crm", "directeur")
def censeur_proces_verbaux():
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role == "censeur" else None
    classes_q = SchoolClass.query.order_by(SchoolClass.level, SchoolClass.name)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    classes = sort_classes_by_level(classes_q.all())
    class_id = request.args.get("class_id", type=int)
    if class_id and class_id not in {item.id for item in classes}:
        abort(403)
    term = request.args.get("term", TERMS[0])
    if term not in TERMS:
        term = TERMS[0]
    dataset = None
    selected_class = None
    if class_id:
        selected_class = SchoolClass.query.get_or_404(class_id)
        dataset = _council_minutes_dataset(selected_class, term)
    return render_template("censeur_proces_verbaux.html", classes=classes, class_id=class_id, term=term,
                           terms=TERMS, selected_class=selected_class, **(dataset or {}))


@app.route("/censeur/proces-verbaux/classe/<int:class_id>.xlsx")
@roles_required("censeur", "censeur_crm", "directeur")
def censeur_proces_verbaux_excel(class_id):
    from flask import send_file
    from excel_utils import council_minutes_workbook
    user = User.query.get(session["user_id"])
    scoped_class_ids = user_scoped_class_ids(user) if user.role == "censeur" else None
    if scoped_class_ids is not None and class_id not in scoped_class_ids:
        abort(403)
    school_class = SchoolClass.query.get_or_404(class_id)
    term = request.args.get("term", TERMS[0])
    if term not in TERMS:
        term = TERMS[0]
    dataset = _council_minutes_dataset(school_class, term)
    workbook = council_minutes_workbook(school_class, term, dataset, get_current_school_year())
    filename = f"Proces_verbal_{school_class.name}_{term}.xlsx".replace(" ", "_")
    return send_file(workbook, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


@app.route("/censeur/conseil-de-classe/statistiques")
@roles_required("censeur", "censeur_crm", "directeur")
def censeur_council_stats():
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    sequence = request.args.get("sequence", type=int)
    if sequence not in TERM_SEQUENCES.get(term, ()):
        sequence = None
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation") else None
    subject_category = None
    department_id = request.args.get("department_id", type=int)
    division_name = request.args.get("division_name", "").strip()
    departments_q = Department.query.order_by(Department.name)
    if scoped_dept_ids is not None:
        departments_q = departments_q.filter(Department.id.in_(scoped_dept_ids))
    available_departments = departments_q.all()
    if department_id and department_id not in {item.id for item in available_departments}:
        abort(403)
    divisions_q = PedagogicalAnimator.query.with_entities(PedagogicalAnimator.division).distinct()
    if user.section_id:
        divisions_q = divisions_q.filter(PedagogicalAnimator.section_id == user.section_id)
    available_divisions = [item[0] for item in divisions_q.order_by(db.func.lower(PedagogicalAnimator.division)).all()]
    if division_name and division_name not in available_divisions:
        division_name = ""
    division_subject_ids = None
    if division_name:
        assignments_q = PedagogicalAnimator.query.filter(PedagogicalAnimator.division == division_name)
        if user.section_id:
            assignments_q = assignments_q.filter(PedagogicalAnimator.section_id == user.section_id)
        division_subject_ids = {subject.id for assignment in assignments_q.options(
            selectinload(PedagogicalAnimator.subjects)
        ).all() for subject in assignment.subjects}
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    if department_id:
        classes_q = classes_q.filter(SchoolClass.department_id == department_id)
    available_classes = sort_classes_by_level(classes_q.all())
    class_id = request.args.get("class_id", type=int)
    class_ids = list(dict.fromkeys(request.args.getlist("class_ids", type=int)))
    if class_id and class_id not in class_ids:
        class_ids.append(class_id)
    subject_ids = list(dict.fromkeys(request.args.getlist("subject_ids", type=int)))
    course_id = request.args.get("course_id", type=int)
    if any(item_id not in {item.id for item in available_classes} for item_id in class_ids):
        abort(403)
    subjects_q = Subject.query.order_by(Subject.name)
    if scoped_dept_ids is not None:
        subjects_q = subjects_q.filter(Subject.department_id.in_(scoped_dept_ids))
    if department_id:
        subjects_q = subjects_q.filter(Subject.department_id == department_id)
    if class_ids:
        subjects_q = subjects_q.join(Course).filter(Course.class_id.in_(class_ids)).distinct()
    available_subjects = subjects_q.all()
    if division_subject_ids is not None:
        available_subjects = [item for item in available_subjects if item.id in division_subject_ids]
        subject_ids = [item_id for item_id in subject_ids if item_id in division_subject_ids]
    if any(item_id not in {item.id for item in available_subjects} for item_id in subject_ids):
        abort(403)
    courses_q = Course.query.join(SchoolClass)
    if scoped_class_ids is not None:
        courses_q = courses_q.filter(Course.class_id.in_(scoped_class_ids))
    if department_id:
        courses_q = courses_q.filter(SchoolClass.department_id == department_id)
    if class_ids:
        courses_q = courses_q.filter(Course.class_id.in_(class_ids))
    if division_subject_ids is not None:
        courses_q = courses_q.filter(Course.subject_id.in_(division_subject_ids or [-1]))
    subject_courses = courses_q.all()
    subject_class_ids = {}
    for item in subject_courses:
        subject_class_ids.setdefault(item.subject_id, set()).add(item.class_id)
    if subject_ids:
        courses_q = courses_q.filter(Course.subject_id.in_(subject_ids))
    available_courses = courses_q.order_by(SchoolClass.name).all()
    if course_id:
        selected_course = next((item for item in available_courses if item.id == course_id), None)
        if not selected_course:
            abort(403)
        class_id = selected_course.class_id
    classes = [item for item in available_classes if not class_ids or item.id in class_ids]
    stats_subject_ids = subject_ids or (sorted(division_subject_ids) if division_subject_ids is not None else None)
    stats = council_statistics(classes, term, subject_category=subject_category, sequence=sequence,
                               course_id=course_id, subject_ids=stats_subject_ids)
    return render_template("censeur_council_stats.html", stats=stats, term=term, terms=TERMS,
                           sequence=sequence, valid_sequences=TERM_SEQUENCES.get(term, ()),
                           class_id=class_id, class_ids=class_ids, course_id=course_id,
                           available_classes=available_classes, available_courses=available_courses,
                           department_id=department_id, available_departments=available_departments,
                           division_name=division_name, available_divisions=available_divisions,
                           subject_ids=subject_ids, available_subjects=available_subjects,
                           subject_class_ids={key: sorted(value) for key, value in subject_class_ids.items()})


@app.route("/censeur/conseil-de-classe/statistiques/export.xlsx")
@roles_required("censeur", "censeur_crm", "directeur")
def censeur_council_stats_export():
    from flask import send_file
    from excel_utils import council_stats_workbook
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    sequence = request.args.get("sequence", type=int)
    if sequence not in TERM_SEQUENCES.get(term, ()):
        sequence = None
    scoped_class_ids = user_scoped_class_ids(user) if user.role in ("censeur", "chef_orientation") else None
    scoped_dept_ids = user_scoped_department_ids(user) if user.role in ("censeur", "chef_orientation") else None
    subject_category = None
    department_id = request.args.get("department_id", type=int)
    division_name = request.args.get("division_name", "").strip()
    departments_q = Department.query.order_by(Department.name)
    if scoped_dept_ids is not None:
        departments_q = departments_q.filter(Department.id.in_(scoped_dept_ids))
    available_departments = departments_q.all()
    if department_id and department_id not in {item.id for item in available_departments}:
        abort(403)
    divisions_q = PedagogicalAnimator.query.with_entities(PedagogicalAnimator.division).distinct()
    if user.section_id:
        divisions_q = divisions_q.filter(PedagogicalAnimator.section_id == user.section_id)
    available_divisions = [item[0] for item in divisions_q.order_by(db.func.lower(PedagogicalAnimator.division)).all()]
    if division_name and division_name not in available_divisions:
        division_name = ""
    division_subject_ids = None
    if division_name:
        assignments_q = PedagogicalAnimator.query.filter(PedagogicalAnimator.division == division_name)
        if user.section_id:
            assignments_q = assignments_q.filter(PedagogicalAnimator.section_id == user.section_id)
        division_subject_ids = {subject.id for assignment in assignments_q.options(
            selectinload(PedagogicalAnimator.subjects)
        ).all() for subject in assignment.subjects}
    classes_q = SchoolClass.query.join(Department).order_by(Department.name, SchoolClass.level)
    if scoped_class_ids is not None:
        classes_q = classes_q.filter(SchoolClass.id.in_(scoped_class_ids))
    if department_id:
        classes_q = classes_q.filter(SchoolClass.department_id == department_id)
    available_classes = sort_classes_by_level(classes_q.all())
    class_id = request.args.get("class_id", type=int)
    class_ids = list(dict.fromkeys(request.args.getlist("class_ids", type=int)))
    if class_id and class_id not in class_ids:
        class_ids.append(class_id)
    subject_ids = list(dict.fromkeys(request.args.getlist("subject_ids", type=int)))
    course_id = request.args.get("course_id", type=int)
    if any(item_id not in {item.id for item in available_classes} for item_id in class_ids):
        abort(403)
    subjects_q = Subject.query.order_by(Subject.name)
    if scoped_dept_ids is not None:
        subjects_q = subjects_q.filter(Subject.department_id.in_(scoped_dept_ids))
    if department_id:
        subjects_q = subjects_q.filter(Subject.department_id == department_id)
    if class_ids:
        subjects_q = subjects_q.join(Course).filter(Course.class_id.in_(class_ids)).distinct()
    available_subjects = subjects_q.all()
    if division_subject_ids is not None:
        available_subjects = [item for item in available_subjects if item.id in division_subject_ids]
        subject_ids = [item_id for item_id in subject_ids if item_id in division_subject_ids]
    if any(item_id not in {item.id for item in available_subjects} for item_id in subject_ids):
        abort(403)
    courses_q = Course.query.join(SchoolClass)
    if scoped_class_ids is not None:
        courses_q = courses_q.filter(Course.class_id.in_(scoped_class_ids))
    if department_id:
        courses_q = courses_q.filter(SchoolClass.department_id == department_id)
    if class_ids:
        courses_q = courses_q.filter(Course.class_id.in_(class_ids))
    if division_subject_ids is not None:
        courses_q = courses_q.filter(Course.subject_id.in_(division_subject_ids or [-1]))
    if subject_ids:
        courses_q = courses_q.filter(Course.subject_id.in_(subject_ids))
    available_courses = courses_q.all()
    if course_id:
        selected_course = next((item for item in available_courses if item.id == course_id), None)
        if not selected_course:
            abort(403)
        class_id = selected_course.class_id
    classes = [item for item in available_classes if not class_ids or item.id in class_ids]
    stats_subject_ids = subject_ids or (sorted(division_subject_ids) if division_subject_ids is not None else None)
    stats = council_statistics(classes, term, subject_category=subject_category, sequence=sequence,
                               course_id=course_id, subject_ids=stats_subject_ids)
    wb_io = council_stats_workbook(stats, term)
    suffix = f"_sequence_{sequence}" if sequence else ""
    if department_id:
        suffix += f"_departement_{department_id}"
    if division_name:
        suffix += f"_division_{division_name}"
    if course_id:
        suffix += f"_cours_{course_id}"
    filename = f"LTT_fiche_statistique_{term}{suffix}.xlsx".replace(" ", "_")
    return send_file(wb_io, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      as_attachment=True, download_name=filename)


@app.route("/censeur/indicateurs/types/nouveau", methods=["POST"])
@roles_required("censeur", "chef_orientation", "directeur")
def censeur_indicator_type_new():
    from models import CustomIndicatorType
    user = User.query.get(session["user_id"])
    label = request.form.get("label", "").strip()
    unit_planned = request.form.get("unit_planned", "Prévu").strip() or "Prévu"
    unit_done = request.form.get("unit_done", "Fait").strip() or "Fait"
    if not label:
        flash("Le libellé de l'indicateur est obligatoire.", "warning")
        return redirect(url_for("censeur_indicators"))
    it = CustomIndicatorType(label=label, unit_planned=unit_planned, unit_done=unit_done,
                              section_id=user.section_id if user.role in ("censeur", "chef_orientation") else None,
                              created_by_id=user.id)
    db.session.add(it)
    db.session.commit()
    flash(f"Indicateur « {label} » créé — il apparaîtra chez les enseignants concernés.", "success")
    return redirect(url_for("censeur_indicators"))


@app.route("/censeur/indicateurs/types/<int:type_id>/supprimer")
@roles_required("censeur", "chef_orientation", "directeur")
def censeur_indicator_type_delete(type_id):
    from models import CustomIndicatorType
    user = User.query.get(session["user_id"])
    it = CustomIndicatorType.query.get_or_404(type_id)
    if user.role == "censeur" and it.section_id != user.section_id:
        abort(403)
    label = it.label
    db.session.delete(it)
    db.session.commit()
    flash(f"Indicateur « {label} » supprimé.", "info")
    return redirect(url_for("censeur_indicators"))


# ---------------------------------------------------------------------------
# Relevés des notes — consultation synchronisée et correction par le Censeur
# ---------------------------------------------------------------------------
def _censeur_accessible_classes(user):
    scoped_ids = user_scoped_class_ids(user)
    query = SchoolClass.query.order_by(SchoolClass.level, SchoolClass.name)
    if scoped_ids is not None:
        query = query.filter(SchoolClass.id.in_(scoped_ids))
    return query.all()


@app.route("/censeur/releves-notes")
@roles_required("censeur")
def censeur_grade_reports():
    user = User.query.get(session["user_id"])
    classes = _censeur_accessible_classes(user)
    class_id = request.args.get("class_id", type=int)
    subject_id = request.args.get("subject_id", type=int)
    term = request.args.get("term", "")
    if term not in TERMS:
        term = ""
    school_class = next((item for item in classes if item.id == class_id), None) if class_id else None
    if class_id and school_class is None:
        abort(403)
    courses = []
    available_subjects = []
    students = []
    rows = []
    if school_class:
        # La source des matières du relevé est la même que celle de l'emploi du
        # temps : un cours doit posséder au moins un créneau programmé. Cela
        # évite d'afficher dans le relevé une matière retirée de l'emploi du
        # temps ou une ancienne affectation, tout en conservant les notes déjà
        # enregistrées sur le cours sélectionné.
        scheduled_course_ids = {course_id for (course_id,) in
                                db.session.query(ScheduleEntry.course_id).join(Course)
                                .filter(Course.class_id == school_class.id).distinct().all()}
        courses_query = Course.query.filter(Course.class_id == school_class.id)
        if scheduled_course_ids:
            courses_query = courses_query.filter(Course.id.in_(scheduled_course_ids))
        else:
            courses_query = courses_query.filter(Course.id == -1)
        courses_query = courses_query.join(Subject).filter(
            db.func.lower(Subject.name) != "orientation scolaire"
        )
        available_subject_rows = (Subject.query.join(Course)
                                  .filter(Course.id.in_(scheduled_course_ids or [-1]))
                                  .filter(db.func.lower(Subject.name) != "orientation scolaire")
                                  .order_by(Subject.category, Subject.name).all())
        available_subjects_by_id = {}
        for subject in available_subject_rows:
            available_subjects_by_id.setdefault(subject.id, subject)
        available_subjects = list(available_subjects_by_id.values())
        valid_subject_ids = {subject.id for subject in available_subjects}
        if subject_id and subject_id not in valid_subject_ids:
            abort(403)
        courses_query = courses_query
        if subject_id:
            courses_query = courses_query.filter(Course.subject_id == subject_id)
        courses = (courses_query
                   .order_by(Subject.category, Subject.name).all())
        students = sorted(school_class.students, key=lambda student: (
            (student.first_name or "").strip().casefold(),
            (student.last_name or "").strip().casefold(), student.id,
        ))
        if term:
            seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
            student_ids = [student.id for student in students]
            course_ids = [course.id for course in courses]
            all_grades = (Grade.query.filter(Grade.student_id.in_(student_ids), Grade.course_id.in_(course_ids), Grade.term == term)
                          .order_by(Grade.date.desc(), Grade.id.desc()).all()) if student_ids and course_ids else []
            evaluation_by_key = {}
            devoir_values = {}
            for grade in all_grades:
                normalized = grade.value / (grade.max_value or 20) * 20
                if grade.type == "Évaluation" and grade.sequence in (seq_a, seq_b):
                    evaluation_by_key.setdefault((grade.student_id, grade.course_id, grade.sequence), grade)
                elif grade.type == "Devoir":
                    devoir_values.setdefault((grade.student_id, grade.course_id), []).append(normalized)
            for course in courses:
                subject_name_key = (course.subject.name or "").strip().casefold()
                display_category = course.subject.category or "Enseignements Généraux"
                if subject_name_key in {"santé et sécurité", "sante et securite", "qhse", "gso"}:
                    display_category = "Enseignements Professionnels Théoriques"
                for student in students:
                    grade_a = evaluation_by_key.get((student.id, course.id, seq_a))
                    grade_b = evaluation_by_key.get((student.id, course.id, seq_b))
                    note_trim_values = devoir_values.get((student.id, course.id), [])
                    note_trim = round(sum(note_trim_values) / len(note_trim_values), 2) if note_trim_values else None
                    eval_a = round(grade_a.value / (grade_a.max_value or 20) * 20, 2) if grade_a else None
                    eval_b = round(grade_b.value / (grade_b.max_value or 20) * 20, 2) if grade_b else None
                    available_values = [value for value in (note_trim, eval_a, eval_b) if value is not None]
                    average = round(sum(available_values) / len(available_values), 2) if available_values else None
                    rows.append({
                        "student": student, "course": course, "grade_a": grade_a,
                        "grade_b": grade_b, "average": average, "note_trim": note_trim,
                        "eval_a": eval_a, "eval_b": eval_b, "display_category": display_category,
                    })
    return render_template("censeur_releves_notes.html", classes=classes, class_id=class_id,
                           subject_id=subject_id, available_subjects=available_subjects,
                           school_class=school_class, courses=courses, students=students,
                           rows=rows, term=term, terms=TERMS,
                           sequence_labels=TERM_SEQUENCES.get(term, (1, 2)))


@app.route("/censeur/releves-notes/<int:course_id>/<int:student_id>/modifier", methods=["POST"])
@roles_required("censeur")
def censeur_grade_report_edit(course_id, student_id):
    user = User.query.get(session["user_id"])
    course = Course.query.get_or_404(course_id)
    if course.school_class.id not in {item.id for item in _censeur_accessible_classes(user)}:
        abort(403)
    Student.query.filter_by(id=student_id, class_id=course.class_id).first_or_404()
    term = request.form.get("term", TERMS[0])
    if term not in TERMS:
        abort(400)
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    changed = 0
    for field, sequence in (("evaluation_a", seq_a), ("evaluation_b", seq_b)):
        raw = request.form.get(field, "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if not 0 <= value <= 20:
            flash("Une note doit être comprise entre 0 et 20.", "danger")
            continue
        grade = Grade.query.filter_by(student_id=student_id, course_id=course.id,
                                      term=term, type="Évaluation", sequence=sequence).first()
        if grade is None:
            grade = Grade(value=value, max_value=20, type="Évaluation", sequence=sequence,
                          term=term, date=date.today(), student_id=student_id, course_id=course.id)
            db.session.add(grade)
        else:
            grade.value = value
            grade.max_value = grade.max_value or 20
            grade.date = date.today()
        changed += 1
    if changed:
        from models import ActivityLog
        db.session.add(ActivityLog(
            user_id=session["user_id"],
            description=f"Correction censeur de {changed} note(s) — {course.subject.name} / {course.school_class.name}",
            category="pédagogique",
        ))
        db.session.commit()
        flash(f"{changed} note(s) mises à jour par le Censeur.", "success")
    return redirect(url_for("censeur_grade_reports", class_id=course.class_id, term=term))


# Classement des élèves du Censeur

def _student_ranking_divisions(user):
    query = PedagogicalAnimator.query.with_entities(PedagogicalAnimator.division).filter(
        PedagogicalAnimator.division.isnot(None), PedagogicalAnimator.division != ""
    )
    if user.section_id:
        query = query.filter(PedagogicalAnimator.section_id == user.section_id)
    values = query.order_by(db.func.lower(PedagogicalAnimator.division)).all()
    return list(dict.fromkeys(value for (value,) in values))


def _student_ranking_rows(user, term, division_name=""):
    scoped_class_ids = user_scoped_class_ids(user)
    students_query = Student.query
    if scoped_class_ids is not None:
        class_ids = list(scoped_class_ids)
        if not class_ids:
            return []
        students_query = students_query.filter(Student.class_id.in_(class_ids))
    else:
        class_ids = None
    students = (students_query
                .options(joinedload(Student.school_class).joinedload(SchoolClass.department))
                .order_by(Student.last_name, Student.first_name).all())
    student_ids = [student.id for student in students]
    if not student_ids:
        return []

    courses_query = Course.query.join(Subject, Course.subject_id == Subject.id)
    if class_ids is not None:
        courses_query = courses_query.filter(Course.class_id.in_(class_ids))
    if user.role == "censeur" and user.section_id:
        courses_query = courses_query.filter(Subject.category.in_(
            ("Enseignements Professionnels Théoriques", "Enseignements Professionnels Pratiques")
        ))
    if division_name:
        assignments_query = PedagogicalAnimator.query.filter(PedagogicalAnimator.division == division_name)
        if user.section_id:
            assignments_query = assignments_query.filter(PedagogicalAnimator.section_id == user.section_id)
        assignments = assignments_query.options(selectinload(PedagogicalAnimator.subjects)).all()
        selected_subject_ids = {subject.id for assignment in assignments for subject in assignment.subjects}
        if not selected_subject_ids:
            return []
        courses_query = courses_query.filter(Course.subject_id.in_(selected_subject_ids))
    courses = courses_query.options(joinedload(Course.subject)).all()
    courses_by_id = {course.id: course for course in courses}
    if not courses_by_id:
        return []

    grades = Grade.query.filter(Grade.student_id.in_(student_ids), Grade.term == term).all()
    course_values = {}
    for grade in grades:
        if grade.course_id not in courses_by_id or not grade.max_value:
            continue
        course_values.setdefault((grade.student_id, grade.course_id), []).append(
            grade.value / grade.max_value * 20
        )

    averages = {}
    for student in students:
        weighted_points = 0.0
        total_coefficients = 0.0
        for course in courses:
            values = course_values.get((student.id, course.id))
            if not values:
                continue
            coefficient = course.subject.coefficient or 0
            if coefficient <= 0:
                continue
            weighted_points += (sum(values) / len(values)) * coefficient
            total_coefficients += coefficient
        if total_coefficients:
            averages[student.id] = round(weighted_points / total_coefficients, 2)

    ordered = sorted(
        (student for student in students if student.id in averages),
        key=lambda student: (-averages[student.id], (student.last_name or "").casefold(),
                             (student.first_name or "").casefold(), student.id),
    )
    rows = []
    for index, student in enumerate(ordered, start=1):
        rank_label = (f"1{'ère' if (student.sex or '').casefold() in {'f', 'féminin'} else 'er'}"
                      if index == 1 else f"{index}e")
        rows.append({"student": student, "school_class": student.school_class,
                     "average": averages[student.id], "rank": index, "rank_label": rank_label,
                     "division_name": division_name})
    return rows


@app.route("/censeur/classement-eleves")
@roles_required("censeur")
def censeur_student_ranking():
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    if term not in TERMS:
        term = TERMS[0]
    available_divisions = _student_ranking_divisions(user)
    division_name = request.args.get("division_name", "").strip()
    if division_name not in available_divisions:
        division_name = ""
    rows = _student_ranking_rows(user, term, division_name)
    return render_template("censeur_student_ranking.html", rows=rows, term=term, terms=TERMS,
                           division_name=division_name, available_divisions=available_divisions,
                           school_year=get_current_school_year())


@app.route("/censeur/classement-eleves/export.xlsx")
@roles_required("censeur")
def censeur_student_ranking_export():
    from flask import send_file
    from excel_utils import student_ranking_workbook
    user = User.query.get(session["user_id"])
    term = request.args.get("term", TERMS[0])
    if term not in TERMS:
        term = TERMS[0]
    available_divisions = _student_ranking_divisions(user)
    division_name = request.args.get("division_name", "").strip()
    if division_name not in available_divisions:
        division_name = ""
    rows = _student_ranking_rows(user, term, division_name)
    workbook = student_ranking_workbook(rows, term, division_name, get_current_school_year())
    suffix = f"_{division_name}" if division_name else ""
    filename = f"Classement_eleves_{term}{suffix}.xlsx".replace(" ", "_")
    return send_file(workbook, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)
