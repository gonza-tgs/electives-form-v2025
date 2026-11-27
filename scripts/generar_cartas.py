# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf>=4"]
# ///
"""Genera las cartas de electividad y compromiso en un solo PDF, una carta por hoja.

Lee el CSV de resultados del proceso (una fila por estudiante, ver COLUMNAS) y rellena
template/template_cartas_electividad.docx. Solo se genera carta a quienes se inscribieron.
Las cartas quedan ordenadas por curso (Blue antes que Green) y apellido.

Uso:
    uv run scripts/generar_cartas.py --csv data/resultados_2027/inscripciones_2027.csv

Requiere LibreOffice (soffice) para convertir a PDF.
"""

import argparse
import csv
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter

COLUMNAS = [
    "process_year", "class_id", "run", "apellidos", "nombres",
    "electivo_1", "electivo_2", "electivo_3", "formacion_general",
]

# class_id -> (curso con la nomenclatura del colegio, nivel al que postula, orden en el PDF).
# Debe coincidir con el CASE de validar_e_inscribir_electivos.
CURSOS = {
    2: ("2° Medio Blue", "3°", 1),
    1: ("2° Medio Green", "3°", 2),
    4: ("3° Medio Blue", "4°", 3),
    3: ("3° Medio Green", "4°", 4),
}

RAIZ = Path(__file__).resolve().parent.parent


def sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower()


def leer_inscritos(ruta: Path) -> list[dict]:
    with ruta.open(encoding="utf-8", newline="") as f:
        filas = list(csv.DictReader(f))
    faltan = set(COLUMNAS) - set(filas[0] if filas else {})
    if faltan:
        sys.exit(f"Al CSV le faltan columnas: {', '.join(sorted(faltan))}")
    inscritos = []
    for f in filas:
        elegidos = [f["electivo_1"], f["electivo_2"], f["electivo_3"], f["formacion_general"]]
        if not any(elegidos):
            continue  # no inscrito: va solo en el Excel
        if not all(elegidos):
            sys.exit(f"Inscripción incompleta para RUN {f['run']}")
        if int(f["class_id"]) not in CURSOS:
            sys.exit(f"Curso desconocido (class_id {f['class_id']}) para RUN {f['run']}")
        inscritos.append(f)
    inscritos.sort(key=lambda f: (CURSOS[int(f["class_id"])][2], sin_tildes(f["apellidos"]), sin_tildes(f["nombres"])))
    return inscritos


def unir_marcadores(xml: str) -> str:
    """Word parte los marcadores en varios runs al editar ({{ | nombre | }}).
    Se quitan las etiquetas entre {{ y }}, así el marcador queda en el primer run con su formato."""
    return re.sub(r"\{\{(.*?)\}\}", lambda m: "{{" + re.sub(r"<[^>]+>", "", m.group(1)) + "}}", xml, flags=re.S)


def rellenar(template_xml: str, f: dict) -> str:
    curso, nivel, _ = CURSOS[int(f["class_id"])]
    valores = {
        "nombre_estudiante": f"{f['nombres']} {f['apellidos']}",
        "curso_actual": curso,
        "nivel_destino": nivel,
        "anio": f["process_year"],
        "electivo_formacion_diferenciada": f["formacion_general"],
        "electivo_1": f["electivo_1"],
        "electivo_2": f["electivo_2"],
        "electivo_3": f["electivo_3"],
    }
    xml = template_xml
    for clave, valor in valores.items():
        xml = xml.replace("{{" + clave + "}}", escape(valor.strip()))
    if "{{" in xml:
        sys.exit("Quedó un marcador sin reemplazar en el template")
    return xml


def escribir_docx(template: Path, xml: str, destino: Path) -> None:
    with zipfile.ZipFile(template) as zi, zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            datos = xml.encode("utf-8") if item.filename == "word/document.xml" else zi.read(item.filename)
            zo.writestr(item, datos)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", type=Path, required=True)
    p.add_argument("--template", type=Path, default=RAIZ / "template" / "template_cartas_electividad.docx")
    p.add_argument("--salida", type=Path, help="por defecto data/cartas_electividad_<año>.pdf")
    a = p.parse_args()

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        sys.exit("No se encontró LibreOffice (soffice)")

    inscritos = leer_inscritos(a.csv)
    if not inscritos:
        sys.exit("No hay inscritos en el CSV")
    anio = inscritos[0]["process_year"]
    salida = a.salida or RAIZ / "data" / f"cartas_electividad_{anio}.pdf"

    with zipfile.ZipFile(a.template) as z:
        template_xml = unir_marcadores(z.read("word/document.xml").decode("utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        docx = []
        for i, f in enumerate(inscritos, 1):
            ruta = tmp / f"{i:04d}.docx"
            escribir_docx(a.template, rellenar(template_xml, f), ruta)
            docx.append(ruta)

        # Perfil propio para que funcione aunque haya un LibreOffice abierto.
        subprocess.run(
            [soffice, f"-env:UserInstallation=file://{tmp / 'perfil'}", "--headless",
             "--convert-to", "pdf", "--outdir", str(tmp), *map(str, docx)],
            check=True, stdout=subprocess.DEVNULL,
        )

        escritor = PdfWriter()
        for ruta, f in zip(docx, inscritos):
            pdf = PdfReader(ruta.with_suffix(".pdf"))
            if len(pdf.pages) != 1:
                sys.exit(f"La carta de {f['nombres']} {f['apellidos']} ocupa {len(pdf.pages)} páginas")
            escritor.add_page(pdf.pages[0])
        salida.parent.mkdir(parents=True, exist_ok=True)
        with salida.open("wb") as out:
            escritor.write(out)

    por_curso = {}
    for f in inscritos:
        por_curso[CURSOS[int(f["class_id"])][0]] = por_curso.get(CURSOS[int(f["class_id"])][0], 0) + 1
    print(f"{len(inscritos)} cartas en {salida}")
    for curso, n in por_curso.items():
        print(f"  {curso}: {n}")


if __name__ == "__main__":
    main()
