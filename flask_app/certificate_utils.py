"""Génération des certificats de scolarité à partir du modèle officiel importé."""
from __future__ import annotations

import re
import subprocess
import tempfile
from datetime import date
from io import BytesIO
from pathlib import Path
from html import escape
import logging
from zipfile import ZIP_DEFLATED, ZipFile
from xml.etree import ElementTree as ET

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = BASE_DIR / "templates" / "documents" / "CERTIFICATDESCOLARITE.docx"
PDF_TEMPLATE_PATH = BASE_DIR / "templates" / "documents" / "CERTIFICATDESCOLARITE.pdf"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}
ET.register_namespace("w", W_NS)
LOGGER = logging.getLogger(__name__)


def _replace_paragraph_text(root, predicate, replacement: str) -> bool:
    """Remplace le texte d’un paragraphe en conservant sa mise en page Word."""
    for paragraph in root.findall(".//w:p", NS):
        text_nodes = paragraph.findall(".//w:t", NS)
        current = "".join(node.text or "" for node in text_nodes)
        if not predicate(current):
            continue
        if not text_nodes:
            return False
        text_nodes[0].text = replacement
        for node in text_nodes[1:]:
            node.text = ""
        return True
    return False


def _date_text(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else "________________"


def _parents_text(student) -> tuple[str, str]:
    parents = list(getattr(student, "parents", []) or [])
    names = [getattr(getattr(parent, "user", None), "full_name", "") for parent in parents]
    names = [name.strip() for name in names if name and name.strip()]
    return (names + ["________________", "________________"])[:2]


def _fallback_pdf(student, school_year: str, principal_name: str = "", certificate_number: str = "") -> BytesIO:
    """Produit un certificat lisible si le convertisseur DOCX n’est pas disponible."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    father_or_mother, second_parent = _parents_text(student)
    class_name = getattr(getattr(student, "school_class", None), "name", None) or "________________"
    full_name = " ".join(part for part in (
        (getattr(student, "first_name", "") or "").strip(),
        (getattr(student, "last_name", "") or "").strip(),
    ) if part) or "________________"
    year_text = str(school_year or "")
    year_start, _, year_end = year_text.partition("-")
    year_label = f"{year_start}/{year_end}" if year_start and year_end else year_text or "202___/202__"
    principal = str(principal_name or "").strip() or "_____________________________"
    reference = str(certificate_number or "").strip() or "______"
    birth_date = _date_text(getattr(student, "dob", None))
    birth_place = getattr(student, "birth_place", None) or "________________"
    buffer = BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=2 * cm, leftMargin=2 * cm,
                                 topMargin=1.6 * cm, bottomMargin=1.6 * cm)
    styles = getSampleStyleSheet()
    body = ParagraphStyle("CertificateBody", parent=styles["Normal"], fontName="Helvetica",
                          fontSize=12, leading=20, alignment=4, spaceAfter=10)
    centered = ParagraphStyle("CertificateCentered", parent=body, alignment=1)
    # Les valeurs utilisateur doivent être échappées avant insertion dans Paragraph (mini-HTML).
    safe = lambda value: escape(str(value), quote=False)
    story = [
        Paragraph("<b>LYCÉE TECHNIQUE DE TIBATI</b>", centered),
        Paragraph("CERTIFICAT DE SCOLARITÉ", ParagraphStyle("CertificateTitle", parent=centered,
                  fontName="Helvetica-Bold", fontSize=15, leading=24, spaceBefore=18, spaceAfter=18)),
        Paragraph(f"N°{safe(reference)}/CS/H48.02/LT-TIB.", centered),
        Spacer(1, 12),
        Paragraph(f"Je soussigné, <b>{safe(principal)}</b>, Proviseur du Lycée Technique de Tibati,", body),
        Paragraph(f"certifie que l’élève : <b>{safe(full_name)}</b>", body),
        Paragraph(f"Matricule : <b>{safe(getattr(student, 'matricule', '') or '________________')}</b>", body),
        Paragraph(f"Né(e) le <b>{safe(birth_date)}</b> à <b>{safe(birth_place)}</b>", body),
        Paragraph(f"Fils (Fille) de <b>{safe(father_or_mother)}</b> et de <b>{safe(second_parent)}</b>", body),
        Paragraph(f"Est régulièrement élève dans mon établissement scolaire en classe de <b>{safe(class_name)}</b>.", body),
        Paragraph(f"Année scolaire : <b>{safe(year_label)}</b>", body),
        Spacer(1, 18),
        Paragraph(f"Tibati, le {date.today().strftime('%d/%m/%Y')}", centered),
        Spacer(1, 18),
        Paragraph("<b>LE PROVISEUR</b>", centered),
    ]
    document.build(story)
    buffer.seek(0)
    return buffer


def _draw_fitted(canvas, text: str, x: float, y: float, max_width: float, size: float = 11,
                 font: str = "Helvetica") -> None:
    """Écrit une valeur dans une ligne du modèle sans la faire déborder."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    value = str(text or "")
    current_size = size
    while current_size > 6 and stringWidth(value, font, current_size) > max_width:
        current_size -= 0.5
    canvas.setFont(font, current_size)
    canvas.drawString(x, y, value)


def _render_imported_pdf(student, school_year: str, principal_name: str = "",
                          certificate_number: str = "") -> BytesIO:
    """Remplit le PDF officiel importé en conservant son fond et sa mise en page."""
    if not PDF_TEMPLATE_PATH.is_file():
        raise FileNotFoundError(f"Modèle PDF absent : {PDF_TEMPLATE_PATH}")
    from reportlab.pdfgen import canvas
    from reportlab.lib.colors import white
    from pypdf import PdfReader, PdfWriter

    father_or_mother, second_parent = _parents_text(student)
    class_name = getattr(getattr(student, "school_class", None), "name", None) or ""
    full_name = " ".join(part for part in (
        (getattr(student, "first_name", "") or "").strip(),
        (getattr(student, "last_name", "") or "").strip(),
    ) if part)
    year_text = str(school_year or "")
    start, separator, end = year_text.partition("-")
    year_label = f"{start}/{end}" if separator else year_text
    if not year_label:
        year_label = "202___/202__"
    reference = str(certificate_number or "")
    principal = str(principal_name or "").strip()
    birth_place = str(getattr(student, "birth_place", None) or "")
    matricule = str(getattr(student, "matricule", None) or "")
    birth_date = _date_text(getattr(student, "dob", None))
    buffer = BytesIO()
    overlay = canvas.Canvas(buffer, pagesize=(595.276, 841.89))
    # Zones blanches limitées aux pointillés du nouveau modèle, puis valeurs variables.
    fields = [
        (reference, 181, 549, 60, 10),              # numéro
        (principal, 140, 503, 190, 10),             # proviseur
        (full_name, 113, 464, 440, 11),             # élève
        (matricule, 104, 432, 450, 10),             # matricule
        (birth_date, 96, 398, 230, 10),             # date de naissance
        (birth_place, 333, 398, 212, 10),            # lieu de naissance
        (father_or_mother, 123, 370, 215, 10),       # parent 1
        (second_parent, 340, 370, 210, 10),          # parent 2
        (class_name, 473, 336, 80, 10),              # classe
        (year_label, 130, 303, 92, 10),              # année scolaire
    ]
    for value, x, y, width, size in fields:
        if value:
            overlay.setFillColor(white)
            overlay.rect(x - 1, y - 2, width + 2, size + 4, stroke=0, fill=1)
            overlay.setFillColorRGB(0, 0, 0)
            _draw_fitted(overlay, value, x, y, width, size)
    overlay.setFillColor(white)
    overlay.rect(405, 202, 57, 12, stroke=0, fill=1)
    overlay.setFillColorRGB(0, 0, 0)
    _draw_fitted(overlay, date.today().strftime("%d/%m/%Y"), 407, 205, 52, 9)
    overlay.save()
    buffer.seek(0)
    background = PdfReader(str(PDF_TEMPLATE_PATH))
    foreground = PdfReader(buffer)
    page = background.pages[0]
    page.merge_page(foreground.pages[0])
    writer = PdfWriter()
    writer.add_page(page)
    result = BytesIO()
    writer.write(result)
    result.seek(0)
    return result


def _render_docx(student, school_year: str, principal_name: str, certificate_number: str = "") -> bytes:
    if not TEMPLATE_PATH.is_file():
        raise FileNotFoundError(f"Modèle absent : {TEMPLATE_PATH}")
    school_year_text = str(school_year or "")
    year_start, _, year_end = school_year_text.partition("-")
    year_label = f"{year_start}/{year_end}" if year_start and year_end else school_year or "202___/202__"
    father_or_mother, second_parent = _parents_text(student)
    class_name = getattr(getattr(student, "school_class", None), "name", None) or "________________"
    first_name = (getattr(student, "first_name", "") or "").strip()
    last_name = (getattr(student, "last_name", "") or "").strip()
    full_name = " ".join(part for part in (first_name, last_name) if part) or "________________"
    principal = str(principal_name or "").strip() or "_____________________________"
    reference = str(certificate_number or "").strip() or "______"
    replacements = [
        (lambda text: text.startswith("N°") and "/CS/" in text,
         f"N°{reference}/CS/H48.02/LT-TIB."),
        (lambda text: text.startswith("Je soussigné"),
         f"Je soussigné, {principal}, Proviseur du Lycée Technique de Tibati"),
        (lambda text: text.startswith("Certifie que l’élève"),
         f"Certifie que l’élève : {full_name}"),
        (lambda text: text.startswith("Matricule"),
         f"Matricule : {getattr(student, 'matricule', '') or '________________'}"),
        (lambda text: text.startswith("Né (e) le"),
         f"Né (e) le {_date_text(getattr(student, 'dob', None))} à {getattr(student, 'birth_place', None) or '________________'}"),
        (lambda text: text.startswith("Fils (Fille) de"),
         f"Fils (Fille) de {father_or_mother} et de {second_parent}"),
        (lambda text: text.startswith("Est (a été)"),
         f"Est (a été) régulièrement élève dans mon établissement scolaire en classe de {class_name}"),
        (lambda text: text.startswith("Année scolaire"), f"Année scolaire {year_label}"),
        (lambda text: text.startswith("Tibati, le"), f"Tibati, le {date.today().strftime('%d/%m/%Y')}"),
    ]
    with ZipFile(TEMPLATE_PATH, "r") as source:
        document_xml = source.read("word/document.xml")
        root = ET.fromstring(document_xml)
        for predicate, replacement in replacements:
            _replace_paragraph_text(root, predicate, replacement)
        updated_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        with tempfile.TemporaryDirectory(prefix="ltt-cert-docx-") as workdir:
            docx_path = Path(workdir) / "certificat.docx"
            pdf_dir = Path(workdir) / "pdf"
            libreoffice_profile = Path(workdir) / "libreoffice-profile"
            pdf_dir.mkdir()
            libreoffice_profile.mkdir()
            with ZipFile(docx_path, "w", ZIP_DEFLATED) as target:
                for info in source.infolist():
                    target.writestr(info, updated_xml if info.filename == "word/document.xml" else source.read(info.filename))
            result = subprocess.run(
                ["libreoffice", f"-env:UserInstallation={libreoffice_profile.as_uri()}",
                 "--headless", "--norestore", "--nofirststartwizard", "--convert-to",
                 "pdf:writer_pdf_Export", "--outdir", str(pdf_dir), str(docx_path)],
                check=False, capture_output=True, text=True, timeout=45,
            )
            pdf_path = pdf_dir / "certificat.pdf"
            if result.returncode != 0 or not pdf_path.is_file():
                raise RuntimeError(f"Conversion du certificat impossible : {result.stderr or result.stdout}")
            return pdf_path.read_bytes()


def render_schooling_certificate(student, school_year: str, principal_name: str = "") -> BytesIO:
    """Retourne le certificat PDF prêt à être envoyé par Flask."""
    try:
        return _render_imported_pdf(student, school_year, principal_name)
    except Exception as exc:
        LOGGER.exception("Remplissage du nouveau modèle PDF impossible; essai DOCX historique: %s", exc)
        try:
            output = BytesIO(_render_docx(student, school_year, principal_name))
            output.seek(0)
            return output
        except Exception as docx_exc:
            LOGGER.exception("Conversion du certificat DOCX impossible; utilisation du PDF de secours: %s", docx_exc)
            return _fallback_pdf(student, school_year, principal_name)
