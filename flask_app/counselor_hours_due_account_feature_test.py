from pathlib import Path

ROOT = Path(__file__).parent
routes = (ROOT / "directeur_routes.py").read_text(encoding="utf-8")
new = (ROOT / "templates" / "dir_user_new.html").read_text(encoding="utf-8")
users = (ROOT / "templates" / "dir_users.html").read_text(encoding="utf-8")

assert 'role in ("enseignant", "conseiller_orientation")' in routes
assert "ACCOUNT_HOURS_DUE_OPTIONS = (30, 60, 90, 120, 150)" in routes
assert "_account_hours_due_value" in routes
assert 'u.role in ("enseignant", "conseiller_orientation")' in routes
assert "counselorHoursFields" in new
assert "role === 'conseiller_orientation'" in new
assert 'name="hours_due_enseignant"' in new
assert 'name="hours_due"' in new
assert "hours_due_options" in new
assert "u.role in ['enseignant','conseiller_orientation']" in users
assert 'name="hours_due"' in users
assert "hours_due_options" in users

print("COUNSELOR_HOURS_DUE_ACCOUNT_FEATURE_TEST_OK")
