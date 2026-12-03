from pathlib import Path

ROOT = Path(__file__).resolve().parent
routes = (ROOT / "censeur_routes.py").read_text(encoding="utf-8")
listing = (ROOT / "templates" / "censeur_bulletins.html").read_text(encoding="utf-8")
template = (ROOT / "templates" / "pdf" / "class_competency_bulletins_pdf.html").read_text(encoding="utf-8")

# L’ancien endpoint et l’ancien template doivent rester présents.
assert 'def censeur_bulletins_class_pdf(class_id):' in routes
assert '"pdf/class_bulletins_pdf.html"' in routes
# Le nouveau modèle possède sa route et son template indépendants.
assert 'def censeur_bulletins_competences_pdf(class_id):' in routes
assert '"pdf/class_competency_bulletins_pdf.html"' in routes
assert 'censeur_bulletins_competences_pdf' in listing
assert 'BULLETIN DE COMPÉTENCES' in template
assert 'MODULES DES COMPÉTENCES PARTICULIÈRES' in routes
assert 'MODULES DES COMPÉTENCES GÉNÉRALES' in routes
assert 'MODULES DES ENSEIGNEMENTS GÉNÉRAUX' in routes
assert 'MODULES DES ENSEIGNEMENTS COMPLÉMENTAIRES' in routes
assert 'Enseignements Divers' in routes
assert 'final_score = round(uea + integrale, 1)' in routes
assert '"credit": coefficient' in routes
assert 'return "E", "Excellent", "S"' in routes
assert 'return "-", "Non Acquise - A Reprendre", "E"' in routes
assert 'class="title-table"' in template and 'class="meta-table"' in template
assert 'class="photo-cell"' in template
assert "font-family: 'Inter'" in template
assert 'table-layout: auto' in template
assert 'word-wrap: break-word' in template
assert 'section_name' in template
assert 'term_number' in template and 'term_number' in routes
assert 'Moyenne Générale des notes pondérées' in template
assert 'DÉCISION DU CONSEIL DE CLASSE' in template
assert '(Signature)' not in template
assert 'Signature &amp; Cachet' not in template
assert 'font-weight: bold' in template and 'font-style: italic' in template
assert "L'ÉPREUVE<br>INTÉGRATION" in template
assert 'white-space: nowrap' in template and 'final-low' in template
assert 'row.final < 70' in template
assert 'box-sizing: content-box' in template and 'width: 60pt' in template and 'height: 60pt' in template
assert 'border: 0' in template

print("COMPETENCY_BULLETIN_FEATURE_TEST_OK")
