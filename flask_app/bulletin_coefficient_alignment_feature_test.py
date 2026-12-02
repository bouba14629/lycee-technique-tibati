from pathlib import Path

ROOT = Path(__file__).resolve().parent
term = (ROOT / "templates" / "pdf" / "_bulletin_body.html").read_text(encoding="utf-8")
annual = (ROOT / "templates" / "pdf" / "_annual_bulletin_body.html").read_text(encoding="utf-8")

assert '<td class="number-cell">{{ cat.total_coef }}</td>' in term
assert 'width="18%"><strong>{{ data.overall_coef }}</strong>' in term
assert 'Frais de Scolarité :</strong> {{ \'Payé\' if student.school_fees_paid else \'Non Payé\' }}' in term
assert "'Oui' if student.school_fees_paid" not in term
assert '<td class="center">{{ category.total_coef }}</td>' in annual
assert '<td class="center">{{ data.overall_coef }}</td>' in annual

print("BULLETIN_COEFFICIENT_ALIGNMENT_FEATURE_TEST_OK")
