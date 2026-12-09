from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from openpyxl.utils import get_column_letter

NAVY = "0B2545"
GOLD = "C9A227"
CREAM = "F8F5EC"

thin = Side(style="thin", color="D9D0B0")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)


def _header(ws, row, cols, title):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=cols)
    cell = ws.cell(row=row, column=1, value=title)
    cell.font = Font(bold=True, size=13, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor=NAVY)
    cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[row].height = 22


def equipment_inventory_workbook(rows):
    """Construit l'export Excel de l'inventaire agrégé par désignation."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Équipements"
    headers = ["Département", "Désignation de l'équipement", "Nombre opérationnel", "Nombre en panne", "Nombre en maintenance", "Total"]
    widths = [28, 38, 22, 18, 24, 12]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    _header(ws, 1, len(headers), "INVENTAIRE DES ÉQUIPEMENTS")
    for column, label in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=column, value=label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    for row_index, row in enumerate(rows, start=4):
        values = [row.get("departement", "Commun"), row["designation"], row["operationnel"], row["panne"], row["maintenance"], row.get("total", row["operationnel"] + row["panne"] + row["maintenance"])]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=column, value=value)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="left" if column in (1, 2) else "center", vertical="center")
    if not rows:
        ws.merge_cells(start_row=4, start_column=1, end_row=4, end_column=len(headers))
        empty = ws.cell(row=4, column=1, value="Aucun équipement ne correspond aux filtres sélectionnés.")
        empty.alignment = Alignment(horizontal="center")
        empty.font = Font(italic=True, color="666666")
    ws.freeze_panes = "A4"
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def bulletin_workbook(student, data, term):
    wb = Workbook()
    ws = wb.active
    ws.title = "Bulletin"
    for i, w in enumerate([28, 12, 12, 12, 10, 12, 8, 30], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    _header(ws, 1, 8, "LYCÉE TECHNIQUE DE TIBATI")
    from utils import get_current_school_year
    ws.cell(row=2, column=1, value=f"Bulletin — {term} — Année scolaire {get_current_school_year()}").font = Font(italic=True, size=10)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=8)

    r = 4
    meta = [
        ("Élève", student.full_name), ("Matricule", student.matricule),
        ("Classe", student.school_class.name if student.school_class else "—"),
        ("Redoublant", "Oui" if student.is_repeater else "Non"),
    ]
    for label, val in meta:
        ws.cell(row=r, column=1, value=label).font = Font(bold=True, size=9, color="6B7688")
        ws.cell(row=r, column=2, value=val).font = Font(size=10)
        r += 1
    r += 1

    headers = ["Matière", "Notes Trim.", f"Éval.{data.get('term_seq_a', '')}", f"Éval.{data.get('term_seq_b', '')}", "Coef.", "Notes×Coef.", "Rang", "Appréciation"]
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=9, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER
        c.alignment = Alignment(horizontal="center")
    r += 1

    for cat in data["categories"]:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
        cc = ws.cell(row=r, column=1, value=cat["name"].upper())
        cc.font = Font(bold=True, size=9.5, color=NAVY)
        cc.fill = PatternFill("solid", fgColor="EFE9D8")
        r += 1
        for row in cat["rows"]:
            vals = [row["course"].subject.name, row["notes_trim"] if row["notes_trim"] is not None else "En attente", row["eval_a"], row["eval_b"],
                    row["coef"], row["points"], row["rank"], row["appreciation"]]
            for i, v in enumerate(vals, start=1):
                c = ws.cell(row=r, column=i, value=v)
                c.border = BORDER
                c.font = Font(size=9.5)
            r += 1
        ws.cell(row=r, column=1, value=f"Total {cat['name']}").font = Font(bold=True, size=9, italic=True)
        ws.cell(row=r, column=5, value=cat["total_coef"]).font = Font(bold=True, size=9)
        ws.cell(row=r, column=6, value=cat["total_points"]).font = Font(bold=True, size=9)
        moyenne = cat["moyenne"] if cat["moyenne"] is not None else "—"
        attente = f" — {cat['pending_count']} matière(s) en attente" if cat.get("pending_count") else ""
        ws.cell(row=r, column=8, value=f"Moyenne : {moyenne}/20{attente}").font = Font(bold=True, size=9)
        r += 2

    ws.cell(row=r, column=1, value="MOYENNE GÉNÉRALE").font = Font(bold=True, size=12, color=NAVY)
    overall_avg_display = data['overall_avg'] if data['overall_avg'] is not None else '—'
    ws.cell(row=r, column=6, value=f"{overall_avg_display}/20").font = Font(bold=True, size=13, color=NAVY)
    r += 1
    rank_display = data['rank'] if data['rank'] is not None else '—'
    ws.cell(row=r, column=1, value=f"Rang : {rank_display} sur {data['class_size']}").font = Font(size=10)
    r += 2

    ws.cell(row=r, column=1, value="Absences justifiées (h)").font = Font(size=9, bold=True)
    ws.cell(row=r, column=2, value=data["absences_justified_hours"])
    ws.cell(row=r, column=3, value="Absences non justifiées (h)").font = Font(size=9, bold=True)
    ws.cell(row=r, column=4, value=data["absences_non_justified_hours"])
    r += 1
    ws.cell(row=r, column=1, value="Retards").font = Font(size=9, bold=True)
    ws.cell(row=r, column=2, value=data["retards"])

    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def council_minutes_workbook(school_class, term, dataset, school_year):
    """Export Excel du PV avec en-têtes groupés et matières propres à la classe."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Procès-verbal"
    groups = dataset.get("subject_groups", [])
    subjects = [subject for group in groups for subject in group.get("subjects", [])]
    total_cols = 5 + len(subjects) + 1
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    title = ws.cell(1, 1, "PROCÈS-VERBAL DU CONSEIL DE CLASSE")
    title.font = Font(bold=True, size=16, color="FFFFFF")
    title.fill = PatternFill("solid", fgColor=NAVY)
    title.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
    class_average = dataset.get("class_general_average")
    class_average_label = class_average if class_average is not None else "—"
    subtitle = ws.cell(2, 1, f"{school_class.name.upper()} — {term.upper()} — ANNÉE SCOLAIRE {school_year} — MOYENNE GÉNÉRALE DE LA CLASSE : {class_average_label}/20")
    subtitle.font = Font(bold=True, size=11, color=NAVY)
    subtitle.alignment = Alignment(horizontal="center")

    fixed_headers = ["Noms et Prénoms", "Date de naissance", "Lieu de naissance", "Rang", "Moyenne"]
    for col, label in enumerate(fixed_headers, 1):
        ws.merge_cells(start_row=4, start_column=col, end_row=5, end_column=col)
        cell = ws.cell(4, col, label)
        cell.font = Font(bold=True, size=10, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    current_col = 6
    for group in groups:
        count = len(group.get("subjects", []))
        if not count:
            continue
        ws.merge_cells(start_row=4, start_column=current_col, end_row=4, end_column=current_col + count - 1)
        group_cell = ws.cell(4, current_col, group.get("name", "").upper())
        group_cell.font = Font(bold=True, size=9, color="FFFFFF")
        group_cell.fill = PatternFill("solid", fgColor=NAVY)
        group_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        group_cell.border = BORDER
        for subject in group["subjects"]:
            cell = ws.cell(5, current_col, subject.get("label", ""))
            cell.font = Font(bold=True, size=9, color=NAVY)
            cell.fill = PatternFill("solid", fgColor="D3D3D3")
            cell.alignment = Alignment(horizontal="center", vertical="center", text_rotation=45, wrap_text=True)
            cell.border = BORDER
            current_col += 1
    decision = ws.cell(4, total_cols, "Décision du conseil")
    ws.merge_cells(start_row=4, start_column=total_cols, end_row=5, end_column=total_cols)
    decision.font = Font(bold=True, size=9, color="FFFFFF")
    decision.fill = PatternFill("solid", fgColor=NAVY)
    decision.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    decision.border = BORDER
    ws.row_dimensions[4].height = 30
    ws.row_dimensions[5].height = 70

    for row_index, row in enumerate(dataset.get("students", []), 6):
        values = [f"{row['student'].first_name.upper()} {row['student'].last_name.upper()}",
                  row["student"].dob.strftime("%d/%m/%Y") if row["student"].dob else "—",
                  row["student"].birth_place or "—", row.get("rank") or "—",
                  row.get("general_average") if row.get("general_average") is not None else "—"]
        values.extend(row.get("subjects", {}).get(subject["course_id"]) if row.get("subjects", {}).get(subject["course_id"]) is not None else "—" for subject in subjects)
        values.append("")
        for col, value in enumerate(values, 1):
            cell = ws.cell(row_index, col, value)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="left" if col == 1 else "center", vertical="center")
            cell.font = Font(size=9, bold=(col in (1, 3)))
        if row.get("general_average") is not None and row["general_average"] < 3:
            ws.cell(row_index, 5).fill = PatternFill("solid", fgColor="D3D3D3")
            ws.cell(row_index, 5).font = Font(size=9, bold=True, color="666666")

    summary_start = 6 + len(dataset.get("students", []))
    general_stats = (
        ("Moyenne Générale de la classe", dataset.get("class_general_average")),
        ("Plus grande moyenne de la classe", dataset.get("class_highest_average")),
        ("Plus petite moyenne de la classe", dataset.get("class_lowest_average")),
    )
    for offset, (label, general_value) in enumerate(general_stats):
        row_index = summary_start + offset
        ws.merge_cells(start_row=row_index, start_column=1, end_row=row_index, end_column=4)
        ws.cell(row_index, 1, label).font = Font(bold=True, size=9)
        ws.cell(row_index, 5, general_value if general_value is not None else "—")
        ws.cell(row_index, 5).alignment = Alignment(horizontal="center")
        for col in range(1, total_cols + 1):
            ws.cell(row_index, col).fill = PatternFill("solid", fgColor="F2F2F2")
            ws.cell(row_index, col).border = BORDER
        for col, subject in enumerate(subjects, 6):
            value = subject.get(("average", "maximum", "minimum")[offset])
            ws.cell(row_index, col, value if value is not None else "—")
            ws.cell(row_index, col).alignment = Alignment(horizontal="center")

    widths = {1: 30, 2: 9, 3: 15, total_cols: 18}
    for col in range(4, total_cols):
        widths[col] = 11
    for col, width in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "E6"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:5"
    ws.print_area = f"A1:{get_column_letter(total_cols)}{summary_start + 2}"
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def users_workbook(users, title, role_filter=""):
    wb = Workbook()
    ws = wb.active
    ws.title = "Utilisateurs"
    widths = [24, 18, 16, 26, 20, 12]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    _header(ws, 1, len(widths), title)
    r = 3
    headers = ["Nom complet", "Identifiant", "Rôle", "Email", "Téléphone", "Statut"]
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=9.5, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER
    r += 1
    for u in users:
        vals = [u.full_name, u.username, u.role_label, u.email or "", u.phone or "",
                "Actif" if u.active else "Désactivé"]
        for i, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BORDER
            c.font = Font(size=9.5)
        r += 1
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def council_stats_workbook(stats, term):
    """Reproduit le modèle officiel 'FICHE STATISTIQUE DES RESULTATS DU TRIMESTRE' (Inscrits/Évalués/
    Moyenne≥10/%Réussite/Nbre TH/Encouragement/Félicitations/Moyenne générale/Forte-Faible moyenne/Observations)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Fiche statistique"
    widths = [18] + [7] * 24 + [9] + [7] * 4 + [24]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    _header(ws, 1, len(widths), f"FICHE STATISTIQUE DES RÉSULTATS — {term}")

    r = 3
    groups = [("CODE", 1, 1), ("INSCRITS", 2, 4), ("ÉVALUÉS", 5, 7), ("NON CLASSÉS (< 3)", 8, 10),
              ("MOYENNE ≥10", 11, 13), ("% RÉUSSITE", 14, 16), ("NBRE TH", 17, 19),
              ("ENCOURAGEMENT", 20, 22), ("FÉLICITATIONS", 23, 25), ("MOY. GÉN.", 26, 26),
              ("FORTE MOY.", 27, 28), ("FAIBLE MOY.", 29, 30), ("OBSERVATIONS", 31, 31)]
    for label, c1, c2 in groups:
        if c2 > c1:
            ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
        cell = ws.cell(row=r, column=c1, value=label)
        cell.font = Font(bold=True, size=8.5, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.alignment = Alignment(horizontal="center")
    r += 1
    headers = [""] + ["F", "G", "T"] * 8 + [""] + ["F", "G"] * 2 + [""]
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=8)
        c.border = BORDER
        c.alignment = Alignment(horizontal="center")
    r += 1

    def write_row(label, row, bold=False):
        nonlocal r
        vals = [label,
                row["inscrits"]["F"], row["inscrits"]["G"], row["inscrits"]["T"],
                row["evalues"]["F"], row["evalues"]["G"], row["evalues"]["T"],
                row["non_classes"]["F"], row["non_classes"]["G"], row["non_classes"]["T"],
                row["reussite"]["F"], row["reussite"]["G"], row["reussite"]["T"],
                row["pct"]["F"], row["pct"]["G"], row["pct"]["T"],
                row["th"]["F"], row["th"]["G"], row["th"]["T"],
                row["encouragement"]["F"], row["encouragement"]["G"], row["encouragement"]["T"],
                row["felicitations"]["F"], row["felicitations"]["G"], row["felicitations"]["T"],
                row["moyenne_generale"],
                row["forte_moyenne"]["F"], row["forte_moyenne"]["G"],
                row["faible_moyenne"]["F"], row["faible_moyenne"]["G"],
                row["observation"]]
        for i, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BORDER
            c.font = Font(bold=bold, size=8.5)
            if bold:
                c.fill = PatternFill("solid", fgColor=CREAM)
        r += 1

    if stats["cycle1"]:
        ws.cell(row=r, column=1, value="PREMIER CYCLE").font = Font(bold=True, size=9, color="FFFFFF")
        ws.cell(row=r, column=1).fill = PatternFill("solid", fgColor=NAVY)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(widths))
        r += 1
        for row in stats["cycle1"]:
            write_row(row['class'].code or 'Sans code', row)
        write_row("TOTAL 1", stats["total_cycle1"], bold=True)
    if stats["cycle2"]:
        ws.cell(row=r, column=1, value="SECOND CYCLE").font = Font(bold=True, size=9, color="FFFFFF")
        ws.cell(row=r, column=1).fill = PatternFill("solid", fgColor=NAVY)
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(widths))
        r += 1
        for row in stats["cycle2"]:
            write_row(row['class'].code or 'Sans code', row)
        write_row("TOTAL 2", stats["total_cycle2"], bold=True)
    if stats["total_general"]:
        write_row("TOTAL GÉNÉRAL", stats["total_general"], bold=True)

    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def indicators_workbook(rows, totals, term, custom_types=None, include_gender=True, practical_only=False, digital_lessons_only=False):
    """Reproduit fidèlement le modèle 'SYNTHÈSE - INDICATEURS PÉDAGOGIQUES' fourni par l'établissement :
    couverture des heures, des programmes (dont digital) et des travaux pratiques (dont digitalisés) —
    plus, le cas échéant, les indicateurs personnalisés créés par le Censeur, en colonnes supplémentaires."""
    custom_types = custom_types or []
    wb = Workbook()
    ws = wb.active
    ws.title = "Indicateurs"
    widths = [24, 14, 20, 12]
    if digital_lessons_only:
        widths += [8, 8, 7] * 4
    else:
        widths += [8, 9, 7, 9, 9, 7] if practical_only else [8, 8, 7, 9, 8, 7, 9, 8, 7, 8, 9, 7, 9, 9, 7]
    if include_gender:
        widths += [8, 8, 8, 8, 8, 8, 10, 10, 10, 10, 10, 10]
    widths += [9, 9, 7] * len(custom_types) + [32]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    _header(ws, 1, len(widths), f"SYNTHÈSE — INDICATEURS PÉDAGOGIQUES — {term}")

    r = 3
    # groupes de colonnes
    groups = [
        ("ENSEIGNANT", 1, 1),
        ("CODE / CLASSE", 2, 2),
        ("MATIÈRE", 3, 3),
        ("DATE", 4, 4),
    ]
    if digital_lessons_only:
        groups += [("COUVERTURE DES HEURES", 5, 7),
                   ("COUVERTURE DES PROGRAMMES", 8, 10),
                   ("LEÇONS DIGITALISÉES", 11, 13),
                   ("TP DIGITALISÉS", 14, 16)]
        col = 17
    elif practical_only:
        groups += [("TRAVAUX PRATIQUES", 5, 7), ("TP DIGITALISÉS", 8, 10)]
        col = 11
    else:
        groups += [("COUVERTURE DES HEURES", 5, 7), ("COUVERTURE DES PROGRAMMES", 8, 10),
                   ("LEÇONS DIGITALISÉES", 11, 13), ("TRAVAUX PRATIQUES", 14, 16),
                   ("TP DIGITALISÉS", 17, 19)]
        col = 20
    if include_gender:
        groups += [("EFFECTIF PAR GENRE", col, col + 2),
                   ("MOYENNES ≥ 10 PAR GENRE", col + 3, col + 5),
                   ("TAUX DE RÉUSSITE PAR GENRE", col + 6, col + 8),
                   ("MOYENNE GÉNÉRALE PAR GENRE", col + 9, col + 11)]
        col += 12
    for ct in custom_types:
        groups.append((ct.label.upper(), col, col + 2))
        col += 3
    groups.append(("OBSERVATIONS", col, col))
    for label, c1, c2 in groups:
        if c2 > c1:
            ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
        cell = ws.cell(row=r, column=c1, value=label)
        cell.font = Font(bold=True, size=9.5, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.alignment = Alignment(horizontal="center")
    r += 1
    headers = ["Enseignant", "Code / Classe", "Matière", "Date"]
    headers += (["Dues", "Faites", "%", "Prévues", "Faites", "%", "Prévues", "Faites", "%", "Prévus", "Réalisés", "%"] if digital_lessons_only else (["Prévus", "Réalisés", "%", "Prévus", "Réalisés", "%"] if practical_only else
                 ["Dues", "Faites", "%", "Prévues", "Faites", "%", "Prévues", "Faites", "%",
                  "Prévus", "Réalisés", "%", "Prévus", "Réalisés", "%"]))
    if include_gender:
        headers += ["Filles", "Garçons", "Total",
                    "Filles", "Garçons", "Total",
                    "Filles", "Garçons", "Total",
                    "Filles", "Garçons", "Total"]
    for ct in custom_types:
        headers += [ct.unit_planned, ct.unit_done, "%"]
    headers.append("Observations")
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=9)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER
        c.alignment = Alignment(horizontal="center")
    r += 1
    for row in rows:
        ind = row["ind"]
        updated_at = getattr(ind, "updated_at", None)
        vals = [row['teacher'].user.full_name, row['course'].school_class.code or "", row['course'].subject.name,
                updated_at.strftime("%d/%m/%Y") if updated_at else ""]
        vals += ([ind.hours_due, ind.hours_done, row["pct_hours"], ind.lessons_planned, ind.lessons_done, row["pct_lessons"], ind.digital_lessons_planned, ind.digital_lessons_done, row["pct_digital_lessons"], ind.digital_tp_planned, ind.digital_tp_done, row["pct_digital_tp"]] if digital_lessons_only else
                 ([ind.tp_planned, ind.tp_done, row["pct_tp"], ind.digital_tp_planned, ind.digital_tp_done, row["pct_digital_tp"]]
                 if practical_only else
                 [ind.hours_due, ind.hours_done, row["pct_hours"], ind.lessons_planned, ind.lessons_done, row["pct_lessons"],
                  ind.digital_lessons_planned, ind.digital_lessons_done, row["pct_digital_lessons"], ind.tp_planned, ind.tp_done,
                  row["pct_tp"], ind.digital_tp_planned, ind.digital_tp_done, row["pct_digital_tp"]]))
        if include_gender:
            vals += [row.get("gender_metrics", {}).get("counts", {}).get("Filles"),
                     row.get("gender_metrics", {}).get("counts", {}).get("Garçons"),
                     row.get("gender_metrics", {}).get("counts", {}).get("Total"),
                     row.get("gender_metrics", {}).get("successful", {}).get("Filles"),
                     row.get("gender_metrics", {}).get("successful", {}).get("Garçons"),
                     row.get("gender_metrics", {}).get("successful", {}).get("Total"),
                     row.get("gender_metrics", {}).get("rates", {}).get("Filles"),
                     row.get("gender_metrics", {}).get("rates", {}).get("Garçons"),
                     row.get("gender_metrics", {}).get("rates", {}).get("Total"),
                     row.get("gender_metrics", {}).get("averages", {}).get("Filles"),
                     row.get("gender_metrics", {}).get("averages", {}).get("Garçons"),
                     row.get("gender_metrics", {}).get("averages", {}).get("Total")]
        for ct in custom_types:
            cv = row.get("custom", {}).get(ct.id)
            vals += [cv.planned if cv else None, cv.done if cv else None, cv.pct if cv else None]
        vals.append(getattr(ind, "observations", "") or "")
        for i, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BORDER
            c.font = Font(size=9)
        r += 1
    # ligne total
    total_vals = ["TOTAL", "", "", ""]
    total_vals += ([totals["hours_due"], totals["hours_done"], totals["pct_hours"], totals["lessons_planned"], totals["lessons_done"], totals["pct_lessons"], totals["digital_lessons_planned"], totals["digital_lessons_done"], totals["pct_digital_lessons"], totals["digital_tp_planned"], totals["digital_tp_done"], totals["pct_digital_tp"]] if digital_lessons_only else
                   ([totals["tp_planned"], totals["tp_done"], totals["pct_tp"], totals["digital_tp_planned"], totals["digital_tp_done"], totals["pct_digital_tp"]]
                   if practical_only else
                   [totals["hours_due"], totals["hours_done"], totals["pct_hours"], totals["lessons_planned"], totals["lessons_done"], totals["pct_lessons"],
                    totals["digital_lessons_planned"], totals["digital_lessons_done"], totals["pct_digital_lessons"], totals["tp_planned"], totals["tp_done"],
                    totals["pct_tp"], totals["digital_tp_planned"], totals["digital_tp_done"], totals["pct_digital_tp"]]))
    if include_gender:
        gender_counts = totals.get("gender_counts", {})
        total_vals += [gender_counts.get("Filles", 0), gender_counts.get("Garçons", 0), gender_counts.get("Total", 0),
                       "—", "—", "—", "—", "—", "—", "—", "—", "—"]
    total_vals += ["", "", ""] * len(custom_types)
    total_vals.append("")
    for i, v in enumerate(total_vals, start=1):
        c = ws.cell(row=r, column=i, value=v)
        c.font = Font(bold=True, size=9.5)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER

    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def sanctions_workbook(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Sanctions"
    widths = [24, 14, 16, 14, 30]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    _header(ws, 1, len(widths), "LYCÉE TECHNIQUE DE TIBATI — ÉLÈVES SANCTIONNÉS")
    r = 3
    headers = ["Nom complet", "Matricule", "Classe", "Heures d'absence", "Type de sanction"]
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=9.5, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER
    r += 1
    for row in rows:
        s = row["student"]
        vals = [s.full_name, s.matricule, s.school_class.name if s.school_class else "",
                row["absence_hours"], row["sanction_type"]]
        for i, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BORDER
            c.font = Font(size=9.5)
        r += 1
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def absence_hours_workbook(school_class, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Absences"
    widths = [16, 28, 18, 18, 32]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _header(ws, 1, len(widths), f"LYCÉE TECHNIQUE DE TIBATI — ABSENCES — {school_class.name}")
    headers = ["Matricule", "Nom complet", "Nombre d'absences", "Heures cumulées", "Dernières absences"]
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=i, value=header)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
    for row_index, row in enumerate(rows, start=4):
        recent = ", ".join(record.date.strftime("%d/%m/%Y") for record in row["records"][:3])
        values = [row["student"].matricule, row["student"].full_name, row["count"], row["hours"], recent]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=col, value=value)
            cell.border = BORDER
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output



def absence_justification_workbook(rows, title="Absences à justifier"):
    wb = Workbook()
    ws = wb.active
    ws.title = "À justifier"
    widths = [16, 30, 24, 18, 16, 42]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _header(ws, 1, len(widths), f"LYCÉE TECHNIQUE DE TIBATI — {title.upper()}")
    headers = ["Matricule", "Élève", "Classe", "Heures cumulées", "Nombre", "Motif(s)"]
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=i, value=header)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
    for row_index, row in enumerate(rows, start=4):
        student = row["student"]
        values = [student.matricule, student.full_name, student.school_class.name if student.school_class else "—",
                  row.get("hours", 0), row.get("count", 0), row.get("reasons", "—")]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=col, value=value)
            cell.border = BORDER
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output
def daily_absences_workbook(rows, title="Absences quotidiennes"):
    wb = Workbook()
    ws = wb.active
    ws.title = "Absences quotidiennes"
    widths = [30, 22, 18, 16, 14, 28, 28]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _header(ws, 1, len(widths), f"LYCÉE TECHNIQUE DE TIBATI — {title.upper()}")
    headers = ["ELEVE", "CLASSE", "HEURES D'ABSENCES", "TYPE", "DATE", "ENSEIGNANTS", "MATIERES"]
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=i, value=header)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
    for row_index, row in enumerate(rows, start=4):
        values = [row["student"].full_name, row["class_name"], row["hours"], row["type"], row["date"], row["teacher"], row["subject"]]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=col, value=value)
            cell.border = BORDER
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def teacher_presence_workbook(teacher, rows, date_from="", date_to=""):
    """Export des appels rattachés aux cours de l'enseignant et aux filtres choisis."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Présences"
    widths = [14, 30, 22, 28, 14, 10, 10, 12, 14, 32]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _header(ws, 1, len(widths), "LYCÉE TECHNIQUE DE TIBATI — PRÉSENCES DE L'ENSEIGNANT")
    ws.cell(2, 1, f"Enseignant : {teacher.user.formal_name if teacher and teacher.user else ''}")
    ws.cell(2, 4, f"Période : {date_from or '—'} au {date_to or '—'}")
    headers = ["Date", "Élève", "Classe", "Matière", "Type", "Début", "Fin", "Heures", "Justifiée", "Motif"]
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=i, value=header)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row_index, row in enumerate(rows, start=5):
        attendance = row["attendance"]
        student = attendance.student
        course = attendance.course
        values = [attendance.date.strftime("%d/%m/%Y") if attendance.date else "",
                  student.full_name,
                  (course.school_class.code or course.school_class.name) if course and course.school_class else "—",
                  course.subject.name if course and course.subject else "—",
                  attendance.type or "", attendance.start_time or "", attendance.end_time or "",
                  round(row["hours"], 2), "Oui" if attendance.justified else "Non", attendance.reason or ""]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=col, value=value)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:J{max(4, ws.max_row)}"
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def students_workbook(students, title, class_counts=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Élèves"
    class_counts = class_counts or {}
    widths = [14, 24, 8, 16, 22, 24, 16, 12, 18, 30, 24]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    _header(ws, 1, len(widths), title)
    r = 3
    headers = ["Matricule", "Nom complet", "Sexe", "Date naissance", "Lieu de naissance",
               "Date et Lieu de naissance", "Classe", "Effectif global de la classe", "Statut", "Adresse", "Parent(s)"]
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=r, column=i, value=h)
        c.font = Font(bold=True, size=9.5, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.border = BORDER
    r += 1
    for s in students:
        birth_date = s.dob.strftime("%d/%m/%Y") if s.dob else ""
        birth_place = s.birth_place or ""
        date_and_place = " — ".join(part for part in (birth_date, birth_place) if part)
        vals = [s.matricule, s.full_name, s.sex or "", birth_date, birth_place, date_and_place,
                s.school_class.name if s.school_class else "", class_counts.get(s.class_id, 0), s.status, s.address or "",
                ", ".join(p.user.full_name for p in s.parents)]
        for i, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BORDER
            c.font = Font(size=9.5)
        r += 1
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def class_schedule_workbook(school_class, grid, days, slots):
    wb = Workbook()
    ws = wb.active
    ws.title = "Emploi du temps"
    ncols = len(slots) + 1
    ws.column_dimensions["A"].width = 12
    for i in range(2, ncols + 1):
        ws.column_dimensions[get_column_letter(i)].width = 20

    _header(ws, 1, ncols, f"LYCÉE TECHNIQUE DE TIBATI — EMPLOI DU TEMPS — {school_class.name}")
    r = 3
    ws.cell(row=r, column=1, value="Jour").font = Font(bold=True, color=NAVY)
    for i, (start, end) in enumerate(slots, start=2):
        c = ws.cell(row=r, column=i, value=f"{start} – {end}")
        c.font = Font(bold=True, size=9, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.alignment = Alignment(horizontal="center")
        c.border = BORDER
    r += 1

    for day in days:
        ws.cell(row=r, column=1, value=day).font = Font(bold=True, size=10)
        ws.cell(row=r, column=1).border = BORDER
        entries_by_slot = {(e.start_time, e.end_time): e for e in grid.get(day, [])}
        for i, slot in enumerate(slots, start=2):
            e = entries_by_slot.get(slot)
            c = ws.cell(row=r, column=i)
            if e:
                c.value = f"{e.course.subject.name}\n{e.course.teacher.user.full_name}\n{e.room.name if e.room else 'Salle non définie'}"
            c.border = BORDER
            c.alignment = Alignment(wrap_text=True, vertical="center")
            c.font = Font(size=8.5)
        ws.row_dimensions[r].height = 40
        r += 1

    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def teacher_schedule_workbook(teacher, grid, days, slots, planned_slots=None, extra_hours=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Emploi du temps"
    ncols = len(slots) + 1
    ws.column_dimensions["A"].width = 12
    for i in range(2, ncols + 1):
        ws.column_dimensions[get_column_letter(i)].width = 20

    _header(ws, 1, ncols, f"LYCÉE TECHNIQUE DE TIBATI — EMPLOI DU TEMPS INDIVIDUEL")
    planning_summary = f"Heures faites : {planned_slots if planned_slots is not None else 0} — Heures supplémentaires : {extra_hours if extra_hours is not None else 0}"
    department_label = teacher.department.name if teacher.department else (teacher.specialty or "Enseignements généraux")
    ws.cell(row=2, column=1, value=f"Professeur : {teacher.user.full_name} — Département : {department_label} — {planning_summary}").font = Font(italic=True, size=10)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)

    r = 4
    ws.cell(row=r, column=1, value="Jour").font = Font(bold=True, color=NAVY)
    for i, (start, end) in enumerate(slots, start=2):
        c = ws.cell(row=r, column=i, value=f"{start} – {end}")
        c.font = Font(bold=True, size=9, color=NAVY)
        c.fill = PatternFill("solid", fgColor=CREAM)
        c.alignment = Alignment(horizontal="center")
        c.border = BORDER
    r += 1

    for day in days:
        ws.cell(row=r, column=1, value=day).font = Font(bold=True, size=10)
        ws.cell(row=r, column=1).border = BORDER
        entries_by_slot = {(e.start_time, e.end_time): e for e in grid.get(day, [])}
        for i, slot in enumerate(slots, start=2):
            e = entries_by_slot.get(slot)
            c = ws.cell(row=r, column=i)
            if e:
                c.value = f"{e.course.subject.name}\n{e.course.school_class.code or e.course.school_class.name}\n{e.room.name if e.room else 'Salle non définie'}"
            c.border = BORDER
            c.alignment = Alignment(wrap_text=True, vertical="center")
            c.font = Font(size=8.5)
        ws.row_dimensions[r].height = 40
        r += 1

    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def honor_roll_register_workbook(rows, term, school_year):
    wb = Workbook()
    ws = wb.active
    ws.title = "Tableaux d’honneur"
    for index, width in enumerate([7, 32, 12, 18, 22, 18, 18, 14, 12, 12], start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    _header(ws, 1, 10, "LYCÉE TECHNIQUE DE TIBATI — REGISTRE DES TABLEAUX D’HONNEUR")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=10)
    subtitle = ws.cell(row=2, column=1, value=f"{term} — Année scolaire {school_year} — Moyennes de 12/20 à 20/20")
    subtitle.font = Font(italic=True, size=10)
    subtitle.alignment = Alignment(horizontal="center")
    headers = ["N°", "Nom et prénom", "Sexe", "Date de naissance", "Lieu de naissance", "Matricule", "Classe", "Moyenne /20", "Rang", "Effectif"]
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=column, value=header)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row_number, item in enumerate(rows, start=5):
        school_class = item["school_class"]
        student = item["student"]
        values = [row_number - 4, student.full_name, item.get("sex") or student.sex or "—",
                  student.dob.strftime("%d/%m/%Y") if student.dob else "—", student.birth_place or "—",
                  student.matricule, school_class.name, item["average"], item["rank_label"], item["class_size"]]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_number, column=column, value=value)
            cell.border = BORDER
            cell.alignment = Alignment(vertical="center")
            if column == 8:
                cell.number_format = "0.00"
                cell.font = Font(bold=True, color=NAVY)
    if not rows:
        ws.merge_cells(start_row=5, start_column=1, end_row=5, end_column=10)
        ws.cell(row=5, column=1, value="Aucun élève admissible pour ce trimestre.").alignment = Alignment(horizontal="center")
    ws.freeze_panes = "A5"
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def demographics_workbook(demographics, title="Effectifs par genre"):
    wb = Workbook()
    ws = wb.active
    ws.title = "Effectifs par genre"
    widths = [28, 22, 12, 12, 16, 12]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _header(ws, 1, len(widths), title)
    headers = ["Classe", "Indicateur", "Filles", "Garçons", "Non renseigné", "Total"]
    for i, value in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=i, value=value)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=CREAM)
        cell.border = BORDER
    row_no = 4
    for item in [{"name": "Toutes les classes", **demographics}] + demographics.get("classes", []):
        for label, key in (("Élèves inscrits", "effectifs"), ("Redoublants", "redoublants"), ("Non redoublants", "non_redoublants")):
            values = item.get(key, {})
            vals = [item.get("name", "—"), label, values.get("Filles", 0), values.get("Garçons", 0), values.get("Non renseigné", 0), sum(values.values())]
            for col, value in enumerate(vals, start=1):
                cell = ws.cell(row=row_no, column=col, value=value)
                cell.border = BORDER
            row_no += 1
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def tuition_students_workbook(students, filters=None):
    """Export Excel des élèves ayant payé les frais avec leur périmètre scolaire."""
    filters = filters or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Frais de scolarité"
    headers = ["Prénom", "Nom", "Matricule", "Section", "Département", "Classe", "Statut"]
    widths = [22, 22, 18, 28, 30, 24, 18]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    _header(ws, 1, len(headers), "ÉLÈVES AYANT PAYÉ LES FRAIS DE SCOLARITÉ")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    ws.cell(row=2, column=1, value=(f"Section : {filters.get('section', 'Toutes')} — "
                                    f"Département : {filters.get('department', 'Tous')} — "
                                    f"Classe : {filters.get('class', 'Toutes')}"))
    ws.cell(row=2, column=1).font = Font(italic=True, color="666666")
    for column, label in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=column, value=label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    for row_index, student in enumerate(students, start=5):
        department = student.school_class.department if student.school_class else None
        section = department.section if department else None
        values = [student.first_name or "", student.last_name or "", student.matricule or "",
                  section.name if section else "—", department.name if department else "—",
                  student.school_class.name if student.school_class else "—", "Payé"]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_index, column=column, value=value)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="left" if column in (1, 2, 4, 5, 6) else "center", vertical="center")
    if not students:
        ws.merge_cells(start_row=5, start_column=1, end_row=5, end_column=len(headers))
        empty = ws.cell(row=5, column=1, value="Aucun élève payé ne correspond aux filtres sélectionnés.")
        empty.font = Font(italic=True, color="666666")
        empty.alignment = Alignment(horizontal="center")
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:{get_column_letter(len(headers))}{max(4, 4 + len(students))}"
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io


def student_ranking_workbook(rows, term, division_name, school_year):
    """Construit l'export Excel du classement des élèves."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Classement des élèves"
    headers = ["N°", "Rang", "Nom et prénom", "Sexe", "Matricule", "Classe", "Division pédagogique", "Moyenne /20"]
    widths = [8, 10, 34, 10, 18, 26, 30, 15]
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    _header(ws, 1, len(headers), "LYCÉE TECHNIQUE DE TIBATI — CLASSEMENT DES ÉLÈVES")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    subtitle = ws.cell(row=2, column=1, value=f"{term} — {division_name or 'Toutes les divisions pédagogiques'} — Année scolaire {school_year}")
    subtitle.font = Font(italic=True, size=10)
    subtitle.alignment = Alignment(horizontal="center")
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=column, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
    for row_number, item in enumerate(rows, start=5):
        values = [row_number - 4, item["rank_label"], item["student"].full_name,
                  item["student"].sex or "—", item["student"].matricule,
                  item["school_class"].name, item.get("division_name") or "Toutes les divisions",
                  item["average"]]
        for column, value in enumerate(values, start=1):
            cell = ws.cell(row=row_number, column=column, value=value)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="center" if column in (1, 2, 4, 8) else "left", vertical="center")
            if column == 8:
                cell.number_format = "0.00"
                cell.font = Font(bold=True, color=NAVY)
    if not rows:
        ws.merge_cells(start_row=5, start_column=1, end_row=5, end_column=len(headers))
        ws.cell(row=5, column=1, value="Aucun élève avec une note enregistrée pour les filtres sélectionnés.").alignment = Alignment(horizontal="center")
    ws.freeze_panes = "A5"
    wb_io = BytesIO()
    wb.save(wb_io)
    wb_io.seek(0)
    return wb_io
