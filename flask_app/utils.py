from functools import wraps
import math
from datetime import datetime, date, timedelta
import secrets
from flask import session, redirect, url_for, flash, abort
from models import db, Grade, Course, Student, ScheduleEntry, Notification, BulletinWorkAppreciation

DAYS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi"]
TERMS = ["Trimestre 1", "Trimestre 2", "Trimestre 3"]
TERM_ORDINALS = {"Trimestre 1": "PREMIER", "Trimestre 2": "DEUXIÈME", "Trimestre 3": "TROISIÈME"}
TERM_SEQUENCES = {"Trimestre 1": (1, 2), "Trimestre 2": (3, 4), "Trimestre 3": (5, 6)}


def format_rank_label(rank, sex=None):
    """Formate uniquement l'affichage d'un rang, sans modifier sa valeur numérique.

    Le suffixe historique ``e`` est conservé pour les rangs supérieurs à 1.
    Les valeurs textuelles telles que ``NC`` sont retournées telles quelles.
    """
    if rank is None or rank == "":
        return None
    if isinstance(rank, str) and not rank.strip().isdigit():
        return rank
    try:
        numeric_rank = int(rank)
    except (TypeError, ValueError):
        return str(rank)
    if numeric_rank == 1:
        return "1ère" if str(sex or "").strip().casefold() in {"f", "féminin", "feminin"} else "1er"
    return f"{numeric_rank}e"


def floor_hours(value):
    """Convertit une durée positive en entier naturel par arrondi inférieur."""
    try:
        return max(0, math.floor(float(value or 0)))
    except (TypeError, ValueError):
        return 0

ROLE_PASSWORD_CODES = {
    "directeur": "DIR", "censeur": "CEN", "censeur_crm": "CRM",
    "surveillant_general": "SVG", "conseiller_orientation": "COP",
    "chef_travaux": "CDT", "chef_crm": "CCR", "intendant": "INT", "chef_apps": "APP", "enseignant": "ENS",
    "parent": "PAR", "eleve": "ELV",
}


def generate_account_password(full_name, role):
    """Construit un mot de passe non prédictible, identifiable par rôle et sûr à remettre une seule fois."""
    initials = "".join(part[0].upper() for part in full_name.split() if part)[:3] or "LTT"
    code = ROLE_PASSWORD_CODES.get(role, "LTT")
    return f"Ltt-{code}-{initials}{secrets.token_urlsafe(7)}!"
# Grille horaire officielle du LTT (9 créneaux/jour, avec récréations après le créneau 3 et la pause déjeuner après le 6)
OFFICIAL_PERIODS = [
    ("07:30", "08:20"), ("08:20", "09:10"), ("09:10", "10:00"),
    ("10:15", "11:05"), ("11:05", "11:55"), ("11:55", "12:45"),
    ("13:30", "14:20"), ("14:20", "15:10"), ("15:10", "16:00"),
]


def schedule_extra_hours(hours_done, hours_due):
    """Retourne les heures supplémentaires affichables sans jamais produire une valeur négative."""
    try:
        done = float(hours_done or 0)
        due = float(hours_due or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, done - due)


def delete_student_with_dependencies(student, delete_user=True):
    """Supprime un élève et toutes les données directement rattachées.

    Les comptes parents sont conservés ; seule leur association avec l'élève
    est retirée. Toutes les rubriques qui interrogent les élèves (notes,
    absences, sanctions, récompenses, appréciations et correspondance) cessent
    ainsi immédiatement d'afficher l'élève supprimé.
    """
    for parent in list(student.parents):
        student.parents.remove(parent)
    for item in list(student.grades):
        db.session.delete(item)
    for item in list(student.bulletin_work_appreciations):
        db.session.delete(item)
    for item in list(student.attendances):
        db.session.delete(item)
    for item in list(student.sanctions):
        db.session.delete(item)
    for item in list(student.rewards):
        db.session.delete(item)
    for item in list(student.correspondence_entries):
        for receipt in list(item.receipts):
            db.session.delete(receipt)
        db.session.delete(item)
    user = student.user
    db.session.delete(student)
    if delete_user and user:
        db.session.delete(user)


def current_school_year_label(today=None):
    """Retourne l'année scolaire officielle au format AAAA-AAAA.

    La période commence le 1er juillet et se termine le 30 juin suivant.
    """
    today = today or date.today()
    start_year = today.year if today.month >= 7 else today.year - 1
    return f"{start_year}-{start_year + 1}"


def get_current_school_year():
    """Année scolaire actuelle, paramétrable par le Proviseur (page /directeur/parametres) —
    à utiliser partout où l'année scolaire doit s'afficher, plutôt qu'une valeur codée en dur."""
    from models import AppSetting
    setting = AppSetting.query.first()
    if not setting:
        setting = AppSetting(current_school_year=current_school_year_label())
        db.session.add(setting)
        db.session.commit()
    return setting.current_school_year


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if "user_id" not in session:
            return redirect(url_for("login", next=1))
        return f(*a, **kw)
    return wrapper


def roles_required(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **kw):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("role") not in roles:
                abort(403)
            return f(*a, **kw)
        return wrapper
    return deco


def notify(user_id, text, link=None):
    db.session.add(Notification(user_id=user_id, text=text, link=link))


def student_average(student_id, course_id=None, term=None):
    q = Grade.query.filter_by(student_id=student_id)
    if course_id:
        q = q.filter_by(course_id=course_id)
    if term:
        q = q.filter_by(term=term)
    grades = q.all()
    if not grades:
        return None
    total = sum(g.value / g.max_value * 20 for g in grades)
    return round(total / len(grades), 2)


def subject_averages(student_id, term=None):
    """Retourne liste (course, moyenne, coefficient) pour un élève."""
    student = Student.query.get(student_id)
    if not student or not student.class_id:
        return []
    courses = (Course.query.filter_by(class_id=student.class_id)
               .join(ScheduleEntry)
               .distinct()
               .all())
    result = []
    for c in courses:
        if "orientation scolaire" in (c.subject.name or "").casefold():
            continue
        avg = student_average(student_id, course_id=c.id, term=term)
        if avg is not None:
            result.append({"course": c, "average": avg, "coef": c.subject.coefficient})
    category_order = {"Enseignements Généraux": 0, "Enseignements Professionnels Théoriques": 1,
                      "Enseignements Professionnels Pratiques": 2, "Enseignements Divers": 3}
    return sorted(result, key=lambda row: (category_order.get(row["course"].subject.category, 99),
                                           row["course"].subject.name.casefold()))


def general_average(student_id, term=None):
    rows = subject_averages(student_id, term=term)
    if not rows:
        return None
    tot_points = sum(r["average"] * r["coef"] for r in rows)
    tot_coef = sum(r["coef"] for r in rows)
    return round(tot_points / tot_coef, 2) if tot_coef else None


def _notes_trim(student_id, course_id, term):
    """Note trimestrielle (continue) : calculée AUTOMATIQUEMENT comme la moyenne de toutes les petites
    notes de devoir/interrogation saisies par l'enseignant au fil du trimestre — l'enseignant ne saisit
    jamais directement une "note trimestrielle", il ajoute des notes de contrôle continu et le système
    en fait la moyenne lui-même."""
    grades = Grade.query.filter_by(student_id=student_id, course_id=course_id, term=term, type="Devoir").all()
    if not grades:
        return None
    vals = [g.value / g.max_value * 20 for g in grades]
    return round(sum(vals) / len(vals), 2)


def _sequence_value(student_id, course_id, term, which):
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    seq_num = seq_a if which == "a" else seq_b
    g = (Grade.query.filter_by(student_id=student_id, course_id=course_id, term=term,
                                type="Évaluation", sequence=seq_num)
         .order_by(Grade.date.desc()).first())
    if not g:
        return None
    return round(g.value / g.max_value * 20, 2)


def course_average(student_id, course_id, term):
    """Moyenne officielle d'une matière : moyenne de (Notes Trim., Éval.3, Éval.4)."""
    nt = _notes_trim(student_id, course_id, term)
    ea = _sequence_value(student_id, course_id, term, "a")
    eb = _sequence_value(student_id, course_id, term, "b")
    vals = [v for v in (nt, ea, eb) if v is not None]
    if not vals:
        return None, nt, ea, eb
    return round(sum(vals) / len(vals), 2), nt, ea, eb


def prefill_course_average_cache(cache, student_ids, course_ids, term):
    """Précharge les moyennes matières d’un groupe d’élèves en une lecture SQL."""
    course_cache = cache.setdefault("course_averages", {})
    student_ids = list(dict.fromkeys(student_ids or []))
    course_ids = list(dict.fromkeys(course_ids or []))
    if not student_ids or not course_ids:
        return course_cache
    grades = (Grade.query.filter(Grade.student_id.in_(student_ids), Grade.course_id.in_(course_ids), Grade.term == term)
              .order_by(Grade.date.desc(), Grade.id.desc()).all())
    devoirs, evaluations = {}, {}
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    for grade in grades:
        value = round(grade.value / (grade.max_value or 20) * 20, 2)
        key = (grade.student_id, grade.course_id)
        if grade.type == "Devoir":
            devoirs.setdefault(key, []).append(value)
        elif grade.type == "Évaluation" and grade.sequence in (seq_a, seq_b):
            evaluations.setdefault((grade.student_id, grade.course_id, grade.sequence), value)
    for student_id in student_ids:
        for course_id in course_ids:
            key = (student_id, course_id)
            nt_values = devoirs.get(key, [])
            nt = round(sum(nt_values) / len(nt_values), 2) if nt_values else None
            ea = evaluations.get((student_id, course_id, seq_a))
            eb = evaluations.get((student_id, course_id, seq_b))
            values = [value for value in (nt, ea, eb) if value is not None]
            course_cache.setdefault((student_id, course_id, term),
                                    (round(sum(values) / len(values), 2) if values else None, nt, ea, eb))
    return course_cache


def _notes_trim_display(nt, ea, eb):
    """Valeur affichée dans la colonne 'Notes Trim.' du bulletin : la vraie moyenne des notes continues
    si l'enseignant en a saisi, sinon la moyenne des évaluations disponibles (Éval.1/Éval.2) — cette
    substitution ne change JAMAIS la moyenne générale de la matière (mathématiquement identique dans ce
    cas précis), elle évite seulement d'afficher un tiret trompeur quand l'enseignant n'a saisi que les
    deux évaluations, sans jamais utiliser le contrôle continu séparé."""
    if nt is not None:
        return nt
    vals = [v for v in (ea, eb) if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def appreciation_code(avg):
    if avg is None:
        return ""
    if avg >= 16:
        return "Compétences très bien acquises (A)"
    if avg >= 14:
        return "Compétences bien acquises (B+)"
    if avg >= 12:
        return "Compétences bien acquises (B)"
    if avg >= 10:
        return "Compétences moyennement acquises (C)"
    return "Compétences non acquises (D)"


def automatic_work_appreciation(categories):
    """Produit l’appréciation de travail selon les moyennes d’enseignement disponibles."""
    teaching_averages = [category.get("moyenne") for category in categories if category.get("moyenne") is not None]
    if not teaching_averages:
        return ""
    if all(average < 10 for average in teaching_averages):
        return "Un effort s’impose en tout."
    if any(average < 10 for average in teaching_averages):
        return "Un effort s’impose en cet enseignement."
    return ""


def competency_marks(average):
    """Retourne les cases de compétences correspondant à une moyenne sur 20."""
    marks = {key: False for key in (
        "tableau_honneur", "felicitations", "encouragements", "assez_bon_travail",
        "bon_travail", "travail_passable", "travail_insuffisant")}
    if average is None:
        return marks
    if average >= 16:
        marks["tableau_honneur"] = True
        marks["encouragements"] = True
        marks["felicitations"] = True
        marks["assez_bon_travail"] = True
    elif average >= 14:
        marks["tableau_honneur"] = True
        marks["encouragements"] = True
        marks["travail_passable"] = True
    elif average >= 12:
        marks["tableau_honneur"] = True
        marks["travail_passable"] = True
    elif average >= 10:
        marks["bon_travail"] = True
    else:
        marks["travail_insuffisant"] = True
    return marks


def scheduled_courses_for_class(class_id):
    """Cours matière/enseignant réellement présents dans l'emploi du temps."""
    if not class_id:
        return []
    courses = (Course.query.filter(Course.class_id == class_id)
               .join(ScheduleEntry)
               .distinct()
               .order_by(Course.id)
               .all())
    return sorted(courses, key=lambda course: ((course.subject.name or "").casefold(), course.id))


def bulletin_data(student, term=None, _cache=None):
    """Calcule toutes les données du bulletin officiel : matières groupées par catégorie,
    totaux, rang par matière et général, profil de classe, discipline et mentions."""
    from models import Subject, SUBJECT_CATEGORIES, Sanction, Attendance
    term = term or TERMS[0]
    cache = _cache if _cache is not None else {}
    course_average_cache = cache.setdefault("course_averages", {})

    def cached_course_average(student_id, course_id):
        key = (student_id, course_id, term)
        if key not in course_average_cache:
            course_average_cache[key] = course_average(student_id, course_id, term)
        return course_average_cache[key]

    if not student.class_id:
        return None
    courses = [course for course in scheduled_courses_for_class(student.class_id)
               if "orientation scolaire" not in (course.subject.name or "").casefold()]
    classmates = student.school_class.students

    # moyenne + rang par matière, groupés par catégorie
    categories = []
    overall_points, overall_coef = 0.0, 0
    eval_a_points, eval_a_coef = 0.0, 0
    eval_b_points, eval_b_coef = 0.0, 0
    for cat in SUBJECT_CATEGORIES:
        cat_courses = [c for c in courses if c.subject.category == cat]
        if not cat_courses:
            continue
        rows = []
        cat_points, cat_coef, pending_count = 0.0, 0, 0
        for c in cat_courses:
            avg, nt, ea, eb = cached_course_average(student.id, c.id)
            coef = c.subject.coefficient
            if ea is not None:
                eval_a_points += ea * coef
                eval_a_coef += coef
            if eb is not None:
                eval_b_points += eb * coef
                eval_b_coef += coef
            if avg is None:
                rows.append({"course": c, "notes_trim": None, "eval_a": ea, "eval_b": eb, "coef": coef,
                             "points": None, "average": None, "rank": None, "class_size": 0,
                             "rank_label": None,
                             "pending": True, "appreciation": "Notes en attente"})
                pending_count += 1
                continue
            points = round(avg * coef, 2)
            # rang de l'élève dans la classe pour cette matière
            peer_avgs = []
            for peer in classmates:
                pavg, _, _, _ = cached_course_average(peer.id, c.id)
                if pavg is not None:
                    peer_avgs.append((peer.id, pavg))
            peer_avgs.sort(key=lambda x: -x[1])
            rank = next((i + 1 for i, (pid, _) in enumerate(peer_avgs) if pid == student.id), None)
            rows.append({"course": c, "notes_trim": _notes_trim_display(nt, ea, eb), "eval_a": ea, "eval_b": eb, "coef": coef,
                          "points": points, "average": avg, "rank": rank, "class_size": len(peer_avgs),
                          "rank_label": format_rank_label(rank, student.sex),
                          "pending": False, "appreciation": appreciation_code(avg)})
            cat_points += points
            cat_coef += coef
        if rows:
            categories.append({"name": cat, "rows": rows, "total_points": round(cat_points, 2),
                                "total_coef": cat_coef,
                                "pending_count": pending_count,
                                "moyenne": round(cat_points / cat_coef, 2) if cat_coef else None})
            overall_points += cat_points
            overall_coef += cat_coef

    overall_avg = round(overall_points / overall_coef, 2) if overall_coef else None
    overall_eval_a_avg = round(eval_a_points / eval_a_coef, 2) if eval_a_coef else None
    overall_eval_b_avg = round(eval_b_points / eval_b_coef, 2) if eval_b_coef else None

    # Profil partagé entre les bulletins de la même classe : sans ce cache,
    # chaque élève recalculait inutilement les moyennes de tous ses camarades.
    class_profile_cache = cache.setdefault("class_profiles", {})
    class_profile_key = (student.class_id, term)
    if class_profile_key not in class_profile_cache:
        raw_class_avgs = []
        class_eval_a_vals, class_eval_b_vals = [], []
        for peer in classmates:
            p_points, p_coef = 0.0, 0
            pa_points, pa_coef = 0.0, 0
            pb_points, pb_coef = 0.0, 0
            for c in courses:
                pavg, p_nt, p_ea, p_eb = cached_course_average(peer.id, c.id)
                if pavg is not None:
                    p_points += pavg * c.subject.coefficient
                    p_coef += c.subject.coefficient
                if p_ea is not None:
                    pa_points += p_ea * c.subject.coefficient
                    pa_coef += c.subject.coefficient
                if p_eb is not None:
                    pb_points += p_eb * c.subject.coefficient
                    pb_coef += c.subject.coefficient
            if p_coef:
                raw_class_avgs.append((peer.id, round(p_points / p_coef, 2)))
            if pa_coef:
                class_eval_a_vals.append(pa_points / pa_coef)
            if pb_coef:
                class_eval_b_vals.append(pb_points / pb_coef)
        class_profile_cache[class_profile_key] = (raw_class_avgs, class_eval_a_vals, class_eval_b_vals)
    class_avgs, class_eval_a_vals, class_eval_b_vals = class_profile_cache[class_profile_key]
    non_classed_count = sum(1 for _student_id, average in class_avgs if average < 3)
    class_avgs = [item for item in class_avgs if item[1] >= 3]
    class_avgs.sort(key=lambda x: -x[1])
    rank = next((i + 1 for i, (pid, _) in enumerate(class_avgs) if pid == student.id), None)
    class_size = len(class_avgs)
    class_avg = round(sum(a for _, a in class_avgs) / class_size, 2) if class_size else None
    highest_avg = class_avgs[0][1] if class_avgs else None
    lowest_avg = class_avgs[-1][1] if class_avgs else None
    nb_above_10 = sum(1 for _, a in class_avgs if a >= 10)
    success_rate = round(nb_above_10 / class_size * 100, 1) if class_size else None
    class_eval_a_avg = round(sum(class_eval_a_vals) / len(class_eval_a_vals), 2) if class_eval_a_vals else None
    class_eval_b_avg = round(sum(class_eval_b_vals) / len(class_eval_b_vals), 2) if class_eval_b_vals else None

    # discipline
    absences = Attendance.query.filter_by(student_id=student.id, type="Absence").all()
    retards = Attendance.query.filter_by(student_id=student.id, type="Retard").count()
    just_days = sum(1 for a in absences if a.justified)
    non_just_days = sum(1 for a in absences if not a.justified)

    def _hours(records):
        total = 0.0
        for a in records:
            try:
                h1, m1 = map(int, a.start_time.split(":"))
                h2, m2 = map(int, a.end_time.split(":"))
                total += max(0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
            except Exception:
                pass
        return round(total, 2)

    just_hours = _hours([a for a in absences if a.justified])
    non_just_hours = _hours([a for a in absences if not a.justified])

    sanctions = Sanction.query.filter_by(student_id=student.id).all()
    total_absence_hours = just_hours + non_just_hours
    avert_conduite = any("avert" in s.type.lower() for s in sanctions)
    blame_conduite = any("blâme" in s.type.lower() or "blame" in s.type.lower() for s in sanctions)
    exclusions = [s for s in sanctions if "exclusion" in s.type.lower()]
    conduct_exclusion_label = None
    if 6 <= total_absence_hours <= 9:
        avert_conduite = True
    elif 10 <= total_absence_hours <= 15:
        blame_conduite = True
    elif 16 <= total_absence_hours <= 20:
        conduct_exclusion_label = "03 jours"
    elif 21 <= total_absence_hours <= 25:
        conduct_exclusion_label = "05 jours"
    elif 26 <= total_absence_hours <= 30:
        conduct_exclusion_label = "08 jours"
    elif total_absence_hours > 30:
        conduct_exclusion_label = "Définitive"

    # Compétences cochées selon la moyenne du trimestre.
    work_marks = competency_marks(overall_avg)

    saved_appreciation = BulletinWorkAppreciation.query.filter_by(student_id=student.id, term=term).first()
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    return {
        "term": term, "term_seq_a": seq_a, "term_seq_b": seq_b, "categories": categories,
        "overall_points": round(overall_points, 2),
        "overall_coef": overall_coef, "overall_avg": overall_avg, "rank": rank,
        "rank_label": format_rank_label(rank, student.sex), "class_size": class_size,
        "class_avg": class_avg, "highest_avg": highest_avg, "lowest_avg": lowest_avg,
        "non_classed_count": non_classed_count,
        "nb_above_10": nb_above_10, "success_rate": success_rate,
        "overall_eval_a_avg": overall_eval_a_avg, "overall_eval_b_avg": overall_eval_b_avg,
        "class_eval_a_avg": class_eval_a_avg, "class_eval_b_avg": class_eval_b_avg,
        "absences_justified_hours": just_hours, "absences_justified_days": just_days,
        "absences_non_justified_hours": non_just_hours, "absences_non_justified_days": non_just_days,
        "retards": retards, "avert_conduite": avert_conduite, "blame_conduite": blame_conduite,
        "exclusions": exclusions, "conduct_exclusion_label": conduct_exclusion_label, "work_marks": work_marks,
        "automatic_work_appreciation": "",
        "work_appreciation": saved_appreciation.content if saved_appreciation else "",
        "official_work_appreciation": appreciation_code(overall_avg),
    }


def schedule_group_labels(entries):
    """Retourne les codes de classes à afficher dans un emploi du temps individuel."""
    labels = {}
    grouped = {}
    for entry in entries:
        if entry.group_key:
            grouped.setdefault(entry.group_key, []).append(entry)
        else:
            school_class = entry.course.school_class
            labels[entry.id] = school_class.code or school_class.name
    for grouped_entries in grouped.values():
        classes = [entry.course.school_class for entry in grouped_entries]
        label = " + ".join(sorted({cls.code or cls.name for cls in classes}))
        for entry in grouped_entries:
            labels[entry.id] = label
    return labels


def annual_bulletin_data(student, _cache=None):
    """Calcule le bulletin annuel sur les trois trimestres sans modifier le bulletin trimestriel."""
    from models import SUBJECT_CATEGORIES, Attendance, Sanction, SchoolClass, CouncilDecisionCriterion, OrientationAssignment
    if not student.class_id:
        return None
    cache = _cache if _cache is not None else {}
    grade_values_cache = cache.setdefault("annual_grade_values", {})

    def cached_grade_values(student_id, course_id, term):
        key = (student_id, course_id, term)
        if key not in grade_values_cache:
            grade_values_cache[key] = [g.value / (g.max_value or 20) * 20 for g in Grade.query.filter_by(
                student_id=student_id, course_id=course_id, term=term).all()]
        return grade_values_cache[key]

    terms = TERMS[:3]
    annual_courses_cache = cache.setdefault("annual_courses", {})
    if student.class_id not in annual_courses_cache:
        annual_courses_cache[student.class_id] = [
            course for course in scheduled_courses_for_class(student.class_id)
            if "orientation scolaire" not in (course.subject.name or "").casefold()
        ]
    courses = annual_courses_cache[student.class_id]
    categories, points_total, coef_total = [], 0.0, 0
    term_points, term_coefs = [0.0, 0.0, 0.0], [0, 0, 0]
    for category in SUBJECT_CATEGORIES:
        rows, pending_count = [], 0
        for course in courses:
            if course.subject.category != category:
                continue
            term_values = []
            for term in terms:
                values = cached_grade_values(student.id, course.id, term)
                term_values.append(round(sum(values) / len(values), 2) if values else None)
            known = [value for value in term_values if value is not None]
            annual = round(sum(known) / len(known), 2) if known else None
            coef = course.subject.coefficient or 1
            points = round(annual * coef, 2) if annual is not None else None
            if annual is None:
                pending_count += 1
            for index, value in enumerate(term_values):
                if value is not None:
                    term_points[index] += value * coef
                    term_coefs[index] += coef
            rank = None
            if annual is not None:
                peer_annuals = []
                for peer in student.school_class.students:
                    peer_terms = []
                    for term in terms:
                        peer_values = cached_grade_values(peer.id, course.id, term)
                        if peer_values:
                            peer_terms.append(sum(peer_values) / len(peer_values))
                    if peer_terms:
                        peer_annuals.append(sum(peer_terms) / len(peer_terms))
                rank = 1 + sum(1 for peer_annual in peer_annuals if peer_annual > annual)
            rows.append({"course": course, "teacher": course.teacher, "terms": term_values, "annual": annual,
                         "coef": coef, "points": points, "rank": rank,
                         "rank_label": format_rank_label(rank, student.sex),
                         "pending": annual is None,
                         "appreciation": appreciation_code(annual) if annual is not None else "Notes en attente"})
            if points is not None:
                points_total += points
                coef_total += coef
        if rows:
            cat_points = round(sum(row["points"] or 0 for row in rows), 2)
            cat_coef = sum(row["coef"] for row in rows if row["annual"] is not None)
            categories.append({"name": category, "rows": rows, "total_points": cat_points, "total_coef": cat_coef,
                               "pending_count": pending_count,
                               "average": round(cat_points / cat_coef, 2) if cat_coef else None})
    overall_avg = round(points_total / coef_total, 2) if coef_total else None

    def peer_annual_average(peer):
        peer_points, peer_coefs = 0.0, 0
        for course in courses:
            values_by_term = []
            for item_term in terms:
                values = cached_grade_values(peer.id, course.id, item_term)
                if values:
                    values_by_term.append(sum(values) / len(values))
            if values_by_term:
                coefficient = course.subject.coefficient or 1
                peer_points += (sum(values_by_term) / len(values_by_term)) * coefficient
                peer_coefs += coefficient
        return round(peer_points / peer_coefs, 2) if peer_coefs else None

    class_averages = [peer_annual_average(peer) for peer in student.school_class.students]
    class_averages = [value for value in class_averages if value is not None and value >= 3]
    annual_nb_above_10 = sum(1 for value in class_averages if value >= 10)
    annual_success_rate = round(annual_nb_above_10 / len(class_averages) * 100, 1) if class_averages else None
    class_rank = (1 + sum(1 for value in class_averages if value > overall_avg)
                  if overall_avg is not None and overall_avg >= 3 else None)
    # Le bulletin annuel reprend la discipline, mais les heures imprimées sont
    # des entiers par défaut (sans changer les valeurs ni la formule des notes).
    absences = Attendance.query.filter_by(student_id=student.id, type="Absence").all()
    retards = Attendance.query.filter_by(student_id=student.id, type="Retard").count()
    just_days = sum(1 for absence in absences if absence.justified)
    non_just_days = sum(1 for absence in absences if not absence.justified)

    def _absence_hours(records):
        total = 0.0
        for absence in records:
            try:
                h1, m1 = map(int, (absence.start_time or "").split(":"))
                h2, m2 = map(int, (absence.end_time or "").split(":"))
                total += max(0, (h2 * 60 + m2 - h1 * 60 - m1) / 60)
            except (AttributeError, TypeError, ValueError):
                pass
        return total

    just_hours = _absence_hours([absence for absence in absences if absence.justified])
    non_just_hours = _absence_hours([absence for absence in absences if not absence.justified])
    total_absence_hours = just_hours + non_just_hours
    sanctions = Sanction.query.filter_by(student_id=student.id).all()
    avert_conduite = any("avert" in (sanction.type or "").lower() for sanction in sanctions)
    blame_conduite = any("blâme" in (sanction.type or "").lower() or "blame" in (sanction.type or "").lower()
                         for sanction in sanctions)
    exclusions = [sanction for sanction in sanctions if "exclusion" in (sanction.type or "").lower()]
    conduct_exclusion_label = None
    if 6 <= total_absence_hours <= 9:
        avert_conduite = True
    elif 10 <= total_absence_hours <= 15:
        blame_conduite = True
    elif 16 <= total_absence_hours <= 20:
        conduct_exclusion_label = "03 jours"
    elif 21 <= total_absence_hours <= 25:
        conduct_exclusion_label = "05 jours"
    elif 26 <= total_absence_hours <= 30:
        conduct_exclusion_label = "08 jours"
    elif total_absence_hours > 30:
        conduct_exclusion_label = "Définitive"

    # Décision annuelle automatique : ces indicateurs sont préparés une seule
    # fois ici afin que le modèle HTML et le générateur vectoriel restent
    # parfaitement synchronisés.
    sanction_text = " ".join(
        f"{sanction.type or ''} {sanction.description or ''}" for sanction in sanctions
    ).casefold()
    discipline_definitive = conduct_exclusion_label == "Définitive" or any(
        marker in sanction_text for marker in ("exclusion définitive", "exclusion definitive", "exclu définitivement", "exclu definitivement")
    )
    rank_is_nc = overall_avg is not None and overall_avg < 3
    criteria_cache = cache.setdefault("council_criteria", {})
    level = student.school_class.level
    if level not in criteria_cache:
        criteria_cache[level] = CouncilDecisionCriterion.query.filter_by(level=level).first()
    criterion = criteria_cache[level]
    def criterion_matches(value, minimum, maximum):
        if value is None or (minimum is None and maximum is None):
            return False
        return ((minimum is None or value >= minimum) and (maximum is None or value <= maximum))

    admission_configured = criterion and (criterion.admission_min is not None or criterion.admission_max is not None)
    repeat_configured = criterion and (criterion.repeat_min is not None or criterion.repeat_max is not None)
    exclusion_configured = criterion and (criterion.exclusion_min is not None or criterion.exclusion_max is not None)
    # La reprise paramétrée concerne uniquement les niveaux 1A, 2A, 3A et
    # Seconde. Le seuil enregistré dans les Paramètres généraux ne doit donc
    # pas cocher cette reprise pour les autres niveaux.
    special_repeat_level = student.school_class.level in REPEAT_IF_FAILURE_LEVELS
    final_repeat_level = student.school_class.level in {"4A", "P", "Tle"}
    exclusion_range_matches = (
        criterion_matches(overall_avg, criterion.exclusion_min, criterion.exclusion_max)
        if exclusion_configured else (overall_avg is not None and overall_avg < 6)
    )
    excluded = (
        not bool(student.school_fees_paid)
        or rank_is_nc
        or bool(student.is_repeater)
        or discipline_definitive
        or exclusion_range_matches
    )
    repeat_range_matches = (
        criterion_matches(overall_avg, criterion.repeat_min, criterion.repeat_max)
        if repeat_configured else (overall_avg is not None and 6 <= overall_avg <= 8.99)
    )
    # Une moyenne située dans la plage de reprise enregistrée doit produire
    # la décision de reprise, même si un ancien motif secondaire avait marqué
    # l'élève comme exclu. La classe actuelle est ensuite fournie par
    # ``repeat_class_name`` au bulletin individuel et au bulletin groupé.
    repeat_if_failure = bool(special_repeat_level and repeat_range_matches)
    # En 4A, Première et Terminale, un élève non exclu ne passe pas dans une
    # classe supérieure : le bulletin annuel indique uniquement la reprise de
    # sa classe actuelle, avec la mention « si échec ».
    if final_repeat_level and not excluded:
        repeat_if_failure = True
    if repeat_if_failure:
        excluded = False
    next_class_name = None
    current_level_index = LEVEL_ORDER.index(student.school_class.level) if student.school_class.level in LEVEL_ORDER else -1
    if current_level_index >= 0 and current_level_index + 1 < len(LEVEL_ORDER):
        next_level = LEVEL_ORDER[current_level_index + 1]
        candidates = SchoolClass.query.filter_by(
            department_id=student.school_class.department_id, level=next_level
        ).order_by(SchoolClass.name).all()
        matching = [item for item in candidates if item.specialty == student.school_class.specialty]
        next_class_name = (matching or candidates)[0].name if (matching or candidates) else None
    decision_marks = {
        "admitted": (
            criterion_matches(overall_avg, criterion.admission_min, criterion.admission_max)
            if admission_configured else overall_avg is not None and overall_avg >= 9
        ) and not excluded and not repeat_if_failure,
        "excluded": excluded,
        "competencies_not_acquired": exclusion_range_matches,
        "conduct": discipline_definitive,
        "cannot_triplicate": bool(student.is_repeater),
        "resigning": rank_is_nc,
        "insolvency": not bool(student.school_fees_paid),
        "repeat_if_failure": repeat_if_failure,
    }
    # Toute case de motif cochée implique nécessairement la décision globale
    # « Exclu(e) pour ». Cela protège les deux rendus annuels contre une
    # divergence future entre le calcul du motif et celui de la case principale.
    exclusion_reasons = ("competencies_not_acquired", "insolvency", "resigning",
                         "cannot_triplicate", "conduct")
    if any(decision_marks.get(reason) for reason in exclusion_reasons):
        decision_marks["excluded"] = True
        decision_marks["admitted"] = False
        decision_marks["repeat_if_failure"] = False
    orientation_cache = cache.setdefault("orientation_assignments", {})
    if student.id not in orientation_cache:
        orientation_cache[student.id] = OrientationAssignment.query.filter_by(
            student_id=student.id, school_year=get_current_school_year()
        ).first()
    orientation_assignment = orientation_cache[student.id]
    if decision_marks["admitted"] and orientation_assignment and orientation_assignment.target_class:
        next_class_name = orientation_assignment.target_class.name

    return {"terms": terms, "categories": categories, "overall_points": round(points_total, 2),
            "overall_coef": coef_total, "overall_avg": overall_avg,
            "term_averages": [round(term_points[index] / term_coefs[index], 2) if term_coefs[index] else None for index in range(3)],
            "class_size": len(student.school_class.students),
            "class_avg": round(sum(class_averages) / len(class_averages), 2) if class_averages else None,
            "class_high": max(class_averages) if class_averages else None,
            "class_low": min(class_averages) if class_averages else None,
            "annual_nb_above_10": annual_nb_above_10,
            "annual_success_rate": annual_success_rate,
            "rank": class_rank if overall_avg is not None else None,
            "rank_label": "NC" if rank_is_nc else format_rank_label(class_rank, student.sex),
            "decision_marks": decision_marks, "next_class_name": next_class_name,
            "repeat_class_name": student.school_class.name if repeat_if_failure else None,
            "repeat_failure_note": " si échec" if final_repeat_level and repeat_if_failure else "",
            "work_marks": competency_marks(overall_avg),
            "official_work_appreciation": appreciation_code(overall_avg),
            "absences_justified_hours": floor_hours(just_hours), "absences_justified_days": just_days,
            "absences_non_justified_hours": floor_hours(non_just_hours), "absences_non_justified_days": non_just_days,
            "total_absence_hours": floor_hours(total_absence_hours),
            "absences_total_hours": floor_hours(total_absence_hours),
            "total_absence_days": just_days + non_just_days, "retards": retards,
            "avert_conduite": avert_conduite, "blame_conduite": blame_conduite,
            "exclusions": exclusions, "conduct_exclusion_label": conduct_exclusion_label}


def build_official_grid(entries, days=None):
    """Projette une liste de créneaux sur la grille officielle à 9 périodes.

    Les anciens créneaux pouvaient couvrir plusieurs périodes (par exemple 07:30–09:30).
    On les affiche dans chaque colonne qu'ils recouvrent, plutôt que de les ignorer faute
    de correspondance exacte avec un horaire officiel.
    """
    days = days or DAYS[:5]
    grid = {d: [None] * len(OFFICIAL_PERIODS) for d in days}
    labels = schedule_group_labels(entries)
    for e in entries:
        e.display_class_label = labels.get(e.id, e.course.school_class.code or e.course.school_class.name)
        if e.day not in grid:
            continue
        for i, (start, end) in enumerate(OFFICIAL_PERIODS):
            if e.start_time < end and start < e.end_time:
                grid[e.day][i] = e
    return grid


def filled_official_slots(grid):
    """Compte les cellules non vides réellement affichées dans une grille officielle."""
    return sum(1 for day_slots in grid.values() for entry in day_slots if entry is not None)


def check_schedule_conflict(day, start, end, room_id=None, teacher_id=None, class_id=None, exclude_id=None, group_key=None):
    """Renvoie une liste de messages de conflit (salle/enseignant/classe) pour un créneau donné.
    group_key : si fourni, les créneaux partageant le même group_key (cours en tronc commun réunissant
    plusieurs classes) ne sont jamais considérés comme en conflit de salle/enseignant entre eux."""
    conflicts = []
    q = ScheduleEntry.query.filter(ScheduleEntry.day == day)
    if exclude_id:
        q = q.filter(ScheduleEntry.id != exclude_id)
    entries = q.all()

    def overlap(s1, e1, s2, e2):
        return s1 < e2 and s2 < e1

    for e in entries:
        if not overlap(start, end, e.start_time, e.end_time):
            continue
        if group_key and e.group_key == group_key:
            continue  # même groupe de tronc commun : le partage de salle/enseignant est volontaire
        if room_id and e.room_id == room_id:
            conflicts.append(f"Salle déjà occupée le {day} de {e.start_time} à {e.end_time}")
        if teacher_id and e.course.teacher_id == teacher_id:
            conflicts.append(f"Enseignant déjà en cours le {day} de {e.start_time} à {e.end_time}")
        if class_id and e.course.class_id == class_id:
            conflicts.append(f"Classe déjà en cours le {day} de {e.start_time} à {e.end_time}")
    return conflicts


def parse_date(s, default=None):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return default


def section_department_ids(section_id):
    """Liste des id de départements appartenant à une section donnée."""
    from models import Department
    return [d.id for d in Department.query.filter_by(section_id=section_id).all()]


def user_scoped_department_ids(user):
    """Départements accessibles à un compte scopé par section (Censeur/Surveillant Général/Chef des Travaux).
    Renvoie None si le compte n'est pas limité à une section (portée transversale, ex. Censeur Enseignements Généraux)."""
    if user.role in ("censeur", "chef_orientation", "surveillant_general", "chef_travaux") and user.section_id:
        return section_department_ids(user.section_id)
    return None


def user_scoped_class_ids(user):
    """Classes accessibles à un compte scopé par section. None = pas de restriction."""
    from models import SchoolClass
    dept_ids = user_scoped_department_ids(user)
    if dept_ids is None:
        return None
    return [c.id for c in SchoolClass.query.filter(SchoolClass.department_id.in_(dept_ids)).all()]


def dashboard_rates(class_ids=None, subject_ids=None, teacher_id=None):
    """Indicateurs globaux (taux) pour les jauges du tableau de bord, éventuellement limités
    à une liste de classes (portée d'un Censeur/Surveillant Général)."""
    from models import Grade, Student, Attendance, Teacher, Course, User

    student_q = Student.query
    if class_ids is not None:
        student_q = student_q.filter(Student.class_id.in_(class_ids))
    student_ids = [student_id for (student_id,) in student_q.with_entities(Student.id).all()]
    total_students = len(student_ids) or 1

    grade_q = Grade.query
    if class_ids is not None:
        grade_q = grade_q.filter(Grade.student_id.in_(student_ids))
    if subject_ids or teacher_id is not None:
        grade_q = grade_q.join(Course)
        if subject_ids:
            grade_q = grade_q.filter(Course.subject_id.in_(subject_ids))
        if teacher_id is not None:
            grade_q = grade_q.filter(Course.teacher_id == teacher_id)
    grades = grade_q.with_entities(Grade.value, Grade.max_value).all()
    if grades:
        passing = sum(1 for value, max_value in grades if max_value and (value / max_value * 20) >= 10)
        success_rate = round(passing / len(grades) * 100)
    else:
        success_rate = 0

    att_q = Attendance.query
    if class_ids is not None:
        att_q = att_q.filter(Attendance.student_id.in_(student_ids))
    if subject_ids or teacher_id is not None:
        att_q = att_q.join(Course)
        if subject_ids:
            att_q = att_q.filter(Course.subject_id.in_(subject_ids))
        if teacher_id is not None:
            att_q = att_q.filter(Course.teacher_id == teacher_id)
    absence_students = {student_id for (student_id,) in
                        att_q.filter(Attendance.type == "Absence").with_entities(Attendance.student_id).distinct().all()}
    retard_students = {student_id for (student_id,) in
                       att_q.filter(Attendance.type == "Retard").with_entities(Attendance.student_id).distinct().all()}
    absence_rate = round(len(absence_students) / total_students * 100)
    attendance_rate = 100 - absence_rate
    retard_rate = round(len(retard_students) / total_students * 100)

    teacher_q = Teacher.query
    if class_ids is not None or subject_ids or teacher_id is not None:
        teacher_q = teacher_q.join(Course)
        if class_ids is not None:
            teacher_q = teacher_q.filter(Course.class_id.in_(class_ids))
        if subject_ids:
            teacher_q = teacher_q.filter(Course.subject_id.in_(subject_ids))
        if teacher_id is not None:
            teacher_q = teacher_q.filter(Course.teacher_id == teacher_id)
        teacher_q = teacher_q.distinct()
    teacher_rows = teacher_q.join(User, Teacher.user_id == User.id).with_entities(User.active).all()
    active_rate = round(sum(1 for (active,) in teacher_rows if active) / (len(teacher_rows) or 1) * 100)

    return {
        "success_rate": success_rate,
        "absence_rate": absence_rate,
        "attendance_rate": attendance_rate,
        "retard_rate": retard_rate,
        "active_rate": active_rate,
    }


def department_success_rates(dept_ids=None):
    """% d'élèves avec moyenne >= 10 (simple, toutes notes confondues), par filière — pour le graphique."""
    from models import Department, Grade, Student, SchoolClass

    q = Department.query
    if dept_ids is not None:
        q = q.filter(Department.id.in_(dept_ids))
    depts = q.order_by(Department.code).all()
    department_ids = [d.id for d in depts]
    student_rows = (Student.query.with_entities(Student.id, Student.class_id, SchoolClass.department_id)
                    .join(SchoolClass).filter(SchoolClass.department_id.in_(department_ids)).all()) if department_ids else []
    student_department = {student_id: department_id for student_id, _class_id, department_id in student_rows}
    grade_rows = (Grade.query.with_entities(Grade.student_id, Grade.value, Grade.max_value)
                  .filter(Grade.student_id.in_(list(student_department)))
                  .all()) if student_department else []
    per_student = {}
    for student_id, value, max_value in grade_rows:
        per_student.setdefault(student_id, []).append(value / max_value * 20 if max_value else 0)
    by_department = {}
    for student_id, values in per_student.items():
        department_id = student_department.get(student_id)
        if department_id is not None:
            by_department.setdefault(department_id, []).append(sum(values) / len(values))
    return [(department.code, round(sum(averages_value >= 10 for averages_value in by_department.get(department.id, [])) /
                                    len(by_department.get(department.id, [])) * 100)
             if by_department.get(department.id) else 0) for department in depts]


def evolution_series(class_ids=None, term=None):
    """Moyenne (Notes Trim. / Éval.A / Éval.B / Générale) sur le périmètre donné — pour le graphique d'évolution."""
    from models import Grade, Student
    term = term or TERMS[0]
    student_q = Student.query
    if class_ids is not None:
        student_q = student_q.filter(Student.class_id.in_(class_ids))
    student_ids = [s.id for s in student_q.all()]
    if not student_ids:
        return {"labels": ["Continu", "Éval.1", "Éval.2", "Générale"], "values": [0, 0, 0, 0]}

    def avg_for(gtype, seq=None):
        q = Grade.query.filter(Grade.student_id.in_(student_ids), Grade.term == term, Grade.type == gtype)
        if seq is not None:
            q = q.filter(Grade.sequence == seq)
        vals = [(g.value / g.max_value * 20 if g.max_value else 0) for g in q.all()]
        return round(sum(vals) / len(vals), 1) if vals else 0

    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    v_trim = avg_for("Devoir")
    v_a = avg_for("Évaluation", seq_a)
    v_b = avg_for("Évaluation", seq_b)
    present = [v for v in (v_trim, v_a, v_b) if v]
    v_general = round(sum(present) / len(present), 1) if present else 0
    return {"labels": ["Continu", f"Éval.{seq_a}", f"Éval.{seq_b}", "Générale"],
            "values": [v_trim, v_a, v_b, v_general]}


def dashboard_alerts(class_ids=None, department_ids=None):
    """Liste d'alertes contextuelles pour le panneau 'Alertes & Notifications' du tableau de bord."""
    from models import Student, Attendance, Course, PlannedAssessment, ScheduleEntry, SchoolClass, Grade
    alerts = []
    absence_threshold = 3
    absence_window_start = date.today() - timedelta(days=30)

    student_q = Student.query
    if class_ids is not None:
        student_q = student_q.filter(Student.class_id.in_(class_ids))
    student_ids = [s.id for s in student_q.all()]

    if student_ids:
        att_counts = {}
        for a in Attendance.query.filter(Attendance.student_id.in_(student_ids), Attendance.type == "Absence",
                                         Attendance.date >= absence_window_start).all():
            att_counts[a.student_id] = att_counts.get(a.student_id, 0) + 1
        many_absences = sum(1 for c in att_counts.values() if c >= absence_threshold)
        if many_absences:
            alerts.append(("danger", "bi-exclamation-octagon-fill", "Absences",
                            f"{many_absences} élève(s) atteignent {absence_threshold} absences ou plus sur les 30 derniers jours", "censeur_absences"))
        late_threshold = 3
        late_counts = {}
        for attendance in Attendance.query.filter(Attendance.student_id.in_(student_ids), Attendance.type == "Retard",
                                                  Attendance.date >= absence_window_start).all():
            late_counts[attendance.student_id] = late_counts.get(attendance.student_id, 0) + 1
        repeated_late = sum(1 for count in late_counts.values() if count >= late_threshold)
        if repeated_late:
            alerts.append(("warning", "bi-clock-history", "Retards répétés",
                           f"{repeated_late} élève(s) atteignent {late_threshold} retards ou plus sur les 30 derniers jours", "late_arrivals"))

    course_q = Course.query
    class_q = SchoolClass.query
    if department_ids is not None:
        course_q = course_q.join(SchoolClass).filter(SchoolClass.department_id.in_(department_ids))
        class_q = class_q.filter(SchoolClass.department_id.in_(department_ids))
    courses = course_q.all()
    course_ids = [course.id for course in courses]
    graded_course_ids = {course_id for (course_id,) in
                         db.session.query(Grade.course_id).filter(Grade.course_id.in_(course_ids)).distinct().all()} if course_ids else set()
    courses_without_grades = len(set(course_ids) - graded_course_ids)
    if courses_without_grades:
        alerts.append(("warning", "bi-journal-x", "Évaluations",
                        f"{courses_without_grades} cours sans aucune note saisie", "censeur_indicators"))

    assessment_q = PlannedAssessment.query.join(Course).join(SchoolClass)
    if class_ids is not None:
        assessment_q = assessment_q.filter(Course.class_id.in_(class_ids))
    elif department_ids is not None:
        assessment_q = assessment_q.filter(SchoolClass.department_id.in_(department_ids))
    overdue_assessments = assessment_q.filter(PlannedAssessment.scheduled_date <= date.today(),
                                               PlannedAssessment.status != "Saisie complète").count()
    if overdue_assessments:
        alerts.append(("danger", "bi-clipboard2-x-fill", "Évaluations à finaliser",
                       f"{overdue_assessments} évaluation(s) arrivée(s) à échéance sans saisie complète", "evaluation_plan"))

    class_ids = [school_class.id for school_class in class_q.all()]
    scheduled_class_ids = {class_id for (class_id,) in
                           db.session.query(Course.class_id).join(ScheduleEntry)
                           .filter(Course.class_id.in_(class_ids)).distinct().all()} if class_ids else set()
    classes_without_edt = len(set(class_ids) - scheduled_class_ids)
    if classes_without_edt:
        alerts.append(("info", "bi-calendar2-x-fill", "Emplois du temps",
                        f"{classes_without_edt} classe(s) sans emploi du temps", "censeur_schedule"))

    if not alerts:
        alerts.append(("success", "bi-check-circle-fill", "Tout est à jour",
                        "Aucune alerte particulière pour le moment", None))
    return alerts


def recent_activity_feed(class_ids=None, department_ids=None, limit=6):
    """Fil d'activité récente (notes saisies, absences, inscriptions) pour le tableau de bord."""
    from models import Grade, Student, Course, SchoolClass
    events = []

    grade_q = Grade.query.order_by(Grade.date.desc())
    if class_ids is not None:
        grade_q = grade_q.join(Student).filter(Student.class_id.in_(class_ids))
    for g in grade_q.limit(5).all():
        events.append((g.date, "bi-journal-check", f"Note saisie — {g.course.subject.name} / {g.course.school_class.name}"))

    student_q = Student.query.order_by(Student.enrolled_on.desc())
    if class_ids is not None:
        student_q = student_q.filter(Student.class_id.in_(class_ids))
    for s in student_q.limit(5).all():
        events.append((s.enrolled_on.date() if hasattr(s.enrolled_on, "date") else s.enrolled_on,
                        "bi-person-plus-fill", f"Élève inscrit : {s.full_name} ({s.school_class.name if s.school_class else '—'})"))

    events.sort(key=lambda e: e[0] or datetime.min.date(), reverse=True)
    return events[:limit]


def equipment_rates(room_ids, department_ids=None):
    """Taux du parc et des TP pour le tableau de bord Chef des Travaux.

    Les taux TP sont calculés à partir des indicateurs réellement enregistrés
    par les enseignants dans TeacherIndicator, sur le même périmètre de
    départements que le compte Chef des Travaux.
    """
    from models import Room, Equipment, MaintenanceRequest, TeacherIndicator, Course, SchoolClass
    rooms = Room.query.filter(Room.id.in_(room_ids)).all() if room_ids else []
    equipments = Equipment.query.filter(Equipment.room_id.in_(room_ids)).all() if room_ids else []
    total_eq = len(equipments) or 1
    operational = sum(1 for e in equipments if e.status == "Opérationnel")
    maint = MaintenanceRequest.query.filter(MaintenanceRequest.room_id.in_(room_ids)).all() if room_ids else []
    resolved = sum(1 for m in maint if m.status == "Résolue")
    total_maint = len(maint) or 1
    indicator_q = (TeacherIndicator.query
                   .join(Course, TeacherIndicator.course_id == Course.id)
                   .join(SchoolClass, Course.class_id == SchoolClass.id))
    if department_ids is not None:
        indicator_q = indicator_q.filter(SchoolClass.department_id.in_(department_ids)) if department_ids else indicator_q.filter(db.false())
    indicators = indicator_q.all()
    tp_planned = sum(int(getattr(indicator, "tp_planned", 0) or 0) for indicator in indicators)
    tp_done = sum(int(getattr(indicator, "tp_done", 0) or 0) for indicator in indicators)
    digital_tp_planned = sum(int(getattr(indicator, "digital_tp_planned", 0) or 0) for indicator in indicators)
    digital_tp_done = sum(int(getattr(indicator, "digital_tp_done", 0) or 0) for indicator in indicators)

    def completion_rate(done, planned):
        return round(done / planned * 100) if planned else 0

    return {
        "success_rate": round(operational / total_eq * 100),
        "absence_rate": round((total_eq - operational) / total_eq * 100),
        "attendance_rate": completion_rate(tp_done, tp_planned),
        "digital_tp_rate": completion_rate(digital_tp_done, digital_tp_planned),
        "retard_rate": round(resolved / total_maint * 100),
        "active_rate": round(len(rooms) and 100 or 0),
    }


def _observation_label(pct):
    """Appréciation du taux de réussite d'une classe — seuils calibrés sur le modèle réel fourni par l'établissement."""
    if pct is None:
        return ""
    if pct < 33.33:
        return "Faible taux de réussite"
    if pct < 60:
        return "Taux de réussite moyen"
    return "Bon taux de réussite"


def _fast_overall_averages(cls, term, subject_category=None, sequence=None, course_id=None, subject_ids=None):
    """Calcule la moyenne générale de chaque élève d'une classe en 1 seule requête groupée
    (même formule officielle que bulletin_data, mais bien plus rapide sur un grand nombre d'élèves —
    nécessaire pour les statistiques de conseil de classe qui portent sur toute la classe/l'établissement).
    Si subject_category est fourni, seules les matières de cette catégorie entrent dans le calcul
    (utilisé par le Censeur Enseignements Généraux, dont la fiche ne doit concerner que ses propres matières)."""
    from models import Course, Grade
    seq_a, seq_b = TERM_SEQUENCES.get(term, (1, 2))
    courses_q = Course.query.filter_by(class_id=cls.id)
    if course_id is not None:
        courses_q = courses_q.filter(Course.id == course_id)
    elif subject_ids:
        courses_q = courses_q.filter(Course.subject_id.in_(subject_ids))
    if subject_category:
        courses_q = courses_q.join(Course.subject).filter_by(category=subject_category)
    courses = courses_q.all()
    course_coef = {c.id: c.subject.coefficient for c in courses}
    student_ids = [s.id for s in cls.students]
    if not course_coef or not student_ids:
        return {sid: None for sid in student_ids}

    grades_q = Grade.query.filter(Grade.course_id.in_(list(course_coef.keys())), Grade.term == term,
                                  Grade.student_id.in_(student_ids))
    if sequence is not None:
        grades_q = grades_q.filter(Grade.type == "Évaluation", Grade.sequence == sequence)
    grades = grades_q.all()
    # Évaluations A/B : une seule valeur (la plus récente, upsert) — Notes Trim : moyenne de TOUTES les notes "Devoir"
    latest_eval = {}
    devoir_vals = {}
    for g in grades:
        if g.type == "Devoir":
            devoir_vals.setdefault((g.student_id, g.course_id), []).append(g.value / g.max_value * 20)
        else:
            key = (g.student_id, g.course_id, g.type, g.sequence)
            prev = latest_eval.get(key)
            if prev is None or (g.date or date.min) >= (prev.date or date.min):
                latest_eval[key] = g

    result = {}
    for sid in student_ids:
        points, coef_sum = 0.0, 0
        for cid, coef in course_coef.items():
            vals = []
            if sequence is None:
                dv = devoir_vals.get((sid, cid))
                if dv:
                    vals.append(sum(dv) / len(dv))
                for g in (latest_eval.get((sid, cid, "Évaluation", seq_a)),
                          latest_eval.get((sid, cid, "Évaluation", seq_b))):
                    if g:
                        vals.append(g.value / g.max_value * 20)
            else:
                g = latest_eval.get((sid, cid, "Évaluation", sequence))
                if g:
                    vals.append(g.value / g.max_value * 20)
            if vals:
                points += (sum(vals) / len(vals)) * coef
                coef_sum += coef
        result[sid] = round(points / coef_sum, 2) if coef_sum else None
    return result


def class_statistics(cls, term, subject_category=None, sequence=None, course_id=None, subject_ids=None):
    """Fiche statistique d'une classe pour le conseil de classe (inspirée du modèle officiel fourni) :
    effectifs, moyennes, taux de réussite, mentions — ventilés par sexe (F/G) et total (T)."""
    def split(students, key):
        f = [s for s in students if s.sex == "F"]
        g = [s for s in students if s.sex == "M"]
        return {"F": key(f), "G": key(g), "T": key(students)}

    students = cls.students
    inscrits = split(students, len)

    avg_by_id = _fast_overall_averages(cls, term, subject_category=subject_category,
                                       sequence=sequence, course_id=course_id, subject_ids=subject_ids)

    def mark(avg, name):
        if avg is None:
            return False
        if name == "tableau_honneur":
            return avg >= 12
        if name == "felicitations":
            return avg >= 16
        if name == "encouragements":
            return avg >= 14
        return False

    # Les élèves sous 3/20 sont « non classés » et ne doivent pas figurer
    # dans le dénominateur des élèves évalués : évalués = inscrits - non classés.
    non_classes_students = [s for s in students if avg_by_id[s.id] is not None and avg_by_id[s.id] < 3]
    non_classes = split(non_classes_students, len)
    evalues_students = [s for s in students if s not in non_classes_students]
    evalues = split(evalues_students, len)
    reussite_students = [s for s in evalues_students if avg_by_id[s.id] is not None and avg_by_id[s.id] >= 10]
    reussite = split(reussite_students, len)

    def pct_reussite(sex_students, sex_evalues):
        return round(len(sex_students) / len(sex_evalues) * 100, 2) if sex_evalues else None

    pct = {
        "F": pct_reussite([s for s in reussite_students if s.sex == "F"], [s for s in evalues_students if s.sex == "F"]),
        "G": pct_reussite([s for s in reussite_students if s.sex == "M"], [s for s in evalues_students if s.sex == "M"]),
        "T": pct_reussite(reussite_students, evalues_students),
    }

    th_students = [s for s in evalues_students if mark(avg_by_id[s.id], "tableau_honneur")]
    enc_students = [s for s in evalues_students if mark(avg_by_id[s.id], "encouragements")]
    fel_students = [s for s in evalues_students if mark(avg_by_id[s.id], "felicitations")]
    th = split(th_students, len)
    enc = split(enc_students, len)
    fel = split(fel_students, len)

    avgs = [avg_by_id[s.id] for s in evalues_students if avg_by_id[s.id] is not None]
    moyenne_generale = round(sum(avgs) / len(avgs), 2) if avgs else None

    def extreme(sex, pick_max):
        vals = [avg_by_id[s.id] for s in evalues_students if s.sex == sex and avg_by_id[s.id] is not None]
        if not vals:
            return None
        return round(max(vals) if pick_max else min(vals), 2)

    forte_moyenne = {"F": extreme("F", True), "G": extreme("M", True)}
    faible_moyenne = {"F": extreme("F", False), "G": extreme("M", False)}

    return {
        "class": cls, "inscrits": inscrits, "evalues": evalues, "non_classes": non_classes,
        "reussite": reussite, "pct": pct,
        "th": th, "encouragement": enc, "felicitations": fel,
        "moyenne_generale": moyenne_generale, "forte_moyenne": forte_moyenne, "faible_moyenne": faible_moyenne,
        "observation": _observation_label(pct["T"]), "_avgs_by_id": avg_by_id,
    }


LEVEL_ORDER = ["1A", "2A", "3A", "4A", "2nde", "P", "Tle"]
REPEAT_IF_FAILURE_LEVELS = frozenset(("1A", "2A", "3A", "2nde"))


def sort_classes_by_level(classes):
    """Trie une liste de classes par niveau (toutes les 1A ensemble, puis les 2A, etc.),
    puis par nom de filière au sein d'un même niveau."""
    def key(c):
        idx = LEVEL_ORDER.index(c.level) if c.level in LEVEL_ORDER else len(LEVEL_ORDER)
        return (idx, c.department.name if c.department else "")
    return sorted(classes, key=key)


def is_second_cycle(level):
    return level in ("2nde", "P", "Tle")


def council_statistics(classes, term, subject_category=None, sequence=None, course_id=None, subject_ids=None):
    """Regroupe class_statistics() sur un ensemble de classes, avec sous-totaux par cycle et total général —
    reproduit la structure du modèle officiel (FICHE STATISTIQUE DES RESULTATS DU TRIMESTRE)."""
    rows = [class_statistics(c, term, subject_category=subject_category, sequence=sequence,
                             course_id=course_id, subject_ids=subject_ids) for c in classes]
    cycle1 = [r for r in rows if not is_second_cycle(r["class"].level)]
    cycle2 = [r for r in rows if is_second_cycle(r["class"].level)]

    def aggregate(group):
        def sum_key(key1, key2):
            return {sx: sum(r[key1][sx] for r in group) for sx in ("F", "G", "T")}
        inscrits = sum_key("inscrits", None)
        evalues = sum_key("evalues", None)
        non_classes = sum_key("non_classes", None)
        reussite = sum_key("reussite", None)
        th = sum_key("th", None)
        enc = sum_key("encouragement", None)
        fel = sum_key("felicitations", None)
        pct = {sx: (round(reussite[sx] / evalues[sx] * 100, 2) if evalues[sx] else None) for sx in ("F", "G", "T")}
        all_avgs = []
        for r in group:
            all_avgs.extend(v for v in r["_avgs_by_id"].values() if v is not None and v >= 3)
        moyenne_generale = round(sum(all_avgs) / len(all_avgs), 2) if all_avgs else None
        forte = {"F": max([r["forte_moyenne"]["F"] for r in group if r["forte_moyenne"]["F"] is not None], default=None),
                 "G": max([r["forte_moyenne"]["G"] for r in group if r["forte_moyenne"]["G"] is not None], default=None)}
        faible = {"F": min([r["faible_moyenne"]["F"] for r in group if r["faible_moyenne"]["F"] is not None], default=None),
                  "G": min([r["faible_moyenne"]["G"] for r in group if r["faible_moyenne"]["G"] is not None], default=None)}
        return {"inscrits": inscrits, "evalues": evalues, "non_classes": non_classes,
                "reussite": reussite, "pct": pct,
                "th": th, "encouragement": enc, "felicitations": fel, "moyenne_generale": moyenne_generale,
                "forte_moyenne": forte, "faible_moyenne": faible, "observation": _observation_label(pct["T"])}

    return {
        "rows": rows, "cycle1": cycle1, "cycle2": cycle2,
        "total_cycle1": aggregate(cycle1) if cycle1 else None,
        "total_cycle2": aggregate(cycle2) if cycle2 else None,
        "total_general": aggregate(rows) if rows else None,
    }
