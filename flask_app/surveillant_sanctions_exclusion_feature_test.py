from pathlib import Path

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
    assert "Nb sanctions" not in template
    assert "last_sanction" not in template
    assert "Type de sanction" in excel
    assert "Nb sanctions" not in excel
    assert "Dernière sanction" not in excel
    surveillant_block = base.split("current_user.role == 'surveillant_general'", 1)[1].split("{% endif %}", 1)[0]
    assert "Élèves (sanctions/récompenses)" not in surveillant_block


if __name__ == "__main__":
    test_exclusion_types()
    test_sanctioned_students_views_use_bulletin_exclusion_type()
    print("SURVEILLANT_SANCTIONS_EXCLUSION_FEATURE_TEST_OK")
