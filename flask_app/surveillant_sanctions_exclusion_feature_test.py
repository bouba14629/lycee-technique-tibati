from pathlib import Path
from types import SimpleNamespace

import censeur_routes
from censeur_routes import _normalize_exclusion_type

ROOT = Path(__file__).resolve().parent


def test_exclusion_types():
    expected = {
        "Exclusion définitive": "Exclusion définitive",
        "03 jours": "Exclusion de 03 jours",
        "4 jours": "Exclusion de 04 jours",
        "Exclusion temporaire de 5 jours": "Exclusion de 05 jours",
        "08 jours": "Exclusion de 08 jours",
        "10 jours": "Exclusion de 10 jours",
        "Avertissement": None,
    }
    for value, result in expected.items():
        assert _normalize_exclusion_type(value) == result


def test_sanctioned_students_views_use_bulletin_exclusion_type():
    route = (ROOT / "censeur_routes.py").read_text(encoding="utf-8")
    template = (ROOT / "templates" / "surveillant_sanctions.html").read_text(encoding="utf-8")
    excel = (ROOT / "excel_utils.py").read_text(encoding="utf-8")
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert "annual_bulletin_data" in route
    assert "_student_exclusion_types" in route
    assert "Type de sanction" in template
    assert "<th>Matricule</th>" in template
    assert 'name="class_id"' in template
    assert "selected_class_id" in template
    assert "class_id=selected_class_id" in template
    assert 'name="exclusion_type"' in template
    for label in (
        "Exclusion définitive", "Exclusion de 03 jours", "Exclusion de 04 jours",
        "Exclusion de 05 jours", "Exclusion de 08 jours", "Exclusion de 10 jours",
    ):
        assert label in route
    assert "exclusion_type_options" in template
    assert "selected_exclusion_type" in template
    assert "exclusion_type=selected_exclusion_type" in template
    assert "exclusion_type=exclusion_type" in route
    assert "exclusion_type=None" in route
    assert "exclusion_type and exclusion_type not in exclusion_types" in route
    assert "Nb sanctions" not in template
    assert "last_sanction" not in template
    assert "Type de sanction" in excel
    assert "Nb sanctions" not in excel
    assert "Dernière sanction" not in excel
    assert "class_id=None" in route
    assert "available_classes" in route
    assert "available_classes = SchoolClass.query.order_by" in route
    assert "available_class_ids = {item.id for item in SchoolClass.query.with_entities(SchoolClass.id).all()}" in route
    assert "class_counts" in route
    assert "total_class_count=len(all_rows)" in route
    assert "selected_class_id is none" in template
    assert "class_counts.get(item.id, 0)" in template
    assert "total_class_count" in template
    assert 'href="{{ url_for(\'surveillant_sanctions\') }}"' in template
    surveillant_block = base.split("current_user.role == 'surveillant_general'", 1)[1].split("{% endif %}", 1)[0]
    assert "Élèves (sanctions/récompenses)" not in surveillant_block


def test_type_filter_keeps_students_with_the_selected_exclusion():
    student_with_two_types = SimpleNamespace(
        attendances=[],
        sanctions=[SimpleNamespace(date=None, type="Exclusion définitive", description="Exclusion de 03 jours")],
    )
    student_with_other_type = SimpleNamespace(
        attendances=[],
        sanctions=[SimpleNamespace(date=None, type="Exclusion de 10 jours", description="")],
    )
    original_query = censeur_routes._sanctioned_students_query
    censeur_routes._sanctioned_students_query = lambda *args, **kwargs: [
        student_with_two_types, student_with_other_type
    ]
    try:
        rows = censeur_routes._sanction_rows(None, "", None, None, exclusion_type="Exclusion de 03 jours")
    finally:
        censeur_routes._sanctioned_students_query = original_query
    assert rows == [{
        "student": student_with_two_types,
        "absence_hours": 0.0,
        "sanction_type": "Exclusion définitive / Exclusion de 03 jours",
    }]


if __name__ == "__main__":
    test_exclusion_types()
    test_sanctioned_students_views_use_bulletin_exclusion_type()
    test_type_filter_keeps_students_with_the_selected_exclusion()
    print("SURVEILLANT_SANCTIONS_EXCLUSION_FEATURE_TEST_OK")
