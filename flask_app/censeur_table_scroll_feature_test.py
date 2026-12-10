from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _template(name):
    return (ROOT / "templates" / name).read_text(encoding="utf-8")


def test_council_stats_has_both_scrollbars_and_sticky_header():
    template = _template("censeur_council_stats.html")
    assert "class=\"council-stats-scroll\"" in template
    assert "overflow:auto" in template
    assert "max-height:68vh" in template
    assert "position:sticky" in template
    assert "thead tr:first-child th" in template
    assert "thead tr:nth-child(2) th" in template
    assert "tbody td:first-child" in template
    assert "min-width:110px" in template
    for label in ("Code", "Inscrits", "Évalués", "NON CLASSÉS", "Moyenne ≥10", "% Réussite", "Nbre TH", "Encouragement", "Félicitations", "Moy. Générale", "Forte Moyenne", "Faible Moyenne", "Observations"):
        assert label in template


def test_indicators_all_views_have_scroll_container_and_two_header_rows():
    template = _template("censeur_indicators.html")
    assert template.count("class=\"pedagogical-indicators-scroll\"") == 3
    assert template.count("<thead>") >= 3
    assert "overflow:auto" in template
    assert "max-height:68vh" in template
    assert "position:sticky" in template
    assert "thead tr:nth-child(2) th" in template
    assert "thead tr:first-child th:nth-child(1)" in template
    assert "thead tr:first-child th:nth-child(2)" in template
    assert "thead tr:first-child th:nth-child(3)" in template
    assert "tbody td:nth-child(-n+3)" in template
    for label in ("Enseignant", "Code / Classe", "Matière", "Date", "Couverture des heures", "Couverture des programmes", "Leçons digitalisées", "Travaux pratiques", "TP digitalisés", "Effectif par genre", "Moyennes ≥ 10 par genre", "Taux de réussite par genre", "Moyenne générale par genre"):
        assert label in template
    assert template.index("Effectif par genre") < template.index("Moyennes ≥ 10 par genre")
    for label in ("Dues", "Faites", "Prévues", "Réalisés", "Filles", "Garçons", "Total"):
        assert label in template


def test_hours_due_options_are_available_in_teacher_and_censeur_forms():
    teacher_template = _template("teacher_indicators.html")
    assert '<select name="hours_due"' in teacher_template
    expected = (22, 25, 30, 44, 50, 60, 66, 75, 88, 90, 100, 110, 120, 125, 132, 150, 154, 176, 180, 190, 198, 210)
    routes = (ROOT / "enseignant_routes.py").read_text(encoding="utf-8")
    assert "ALLOWED_HOURS_DUE = " in routes
    assert all(str(value) in routes for value in expected)
    assert "for value in allowed_hours_due" in teacher_template
    assert '<select name="hours_due"' in template
    assert "hours_due_options" in template


def test_sequence_filters_are_presented_as_evaluations():
    indicators = _template("censeur_indicators.html")
    stats = _template("censeur_council_stats.html")
    for template in (indicators, stats):
        assert 'name="sequence"' in template
        assert 'onchange="this.form.submit()"' in template
        assert "Toutes les évaluations" in template or "Synthèse trimestrielle" in template
        assert "Évaluation {{ seq }}" in template
    assert 'name="assessment_id"' in indicators
    assert 'name="assessment_id" class="form-select" style="max-width:260px;" onchange="this.form.submit()"' in indicators
