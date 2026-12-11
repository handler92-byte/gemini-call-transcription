#!/usr/bin/env python3
"""Turn the transcript markdown files (*__READABLE.md, *__VERBATIM.md) into .docx.

    python -I md_to_docx.py <output folder> [--rtl]

--rtl  : right-to-left paragraphs (Hebrew / Yiddish / Arabic transcripts). Sets w:bidi on every
         paragraph at its schema position and mirrors bold into w:bCs, so Word opens the file
         right-to-left without a manual fix.
"""
import re, sys
from pathlib import Path
from docx import Document
from docx.shared import Pt
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

LABEL_RE = re.compile(r"^(?:(\[\d\d:\d\d\])\s*)?([^\[\]:*]{1,40}):\s*(\[\d\d:\d\d\])?\s*(.*)$")
VERB_RE = re.compile(r"^\*\*(\[[\d:]+-[\d:]+\])\s+([^*]+?):\*\*\s*(.*)$")

def set_rtl(par):
    pPr = par._p.get_or_add_pPr()
    if pPr.find(qn("w:bidi")) is None:
        bidi = OxmlElement("w:bidi")
        pPr.insert_element_before(bidi, "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind",
                                  "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap",
                                  "w:jc", "w:textDirection", "w:textAlignment", "w:textboxTightWrap",
                                  "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr",
                                  "w:pPrChange")
    for r in par.runs:
        rPr = r._r.get_or_add_rPr()
        if r.bold and rPr.find(qn("w:bCs")) is None:
            rPr.append(OxmlElement("w:bCs"))
        if r.italic and rPr.find(qn("w:iCs")) is None:
            rPr.append(OxmlElement("w:iCs"))

def add_runs(par, text):
    for p in re.split(r"(\*\*[^*]+\*\*)", text):
        if not p: continue
        if p.startswith("**") and p.endswith("**"):
            r = par.add_run(p[2:-2]); r.bold = True
        else:
            par.add_run(p)

def convert(md_path: Path, docx_path: Path, title: str, rtl: bool):
    doc = Document()
    st = doc.styles["Normal"]; st.font.name = "Calibri"; st.font.size = Pt(11)
    paras = []
    first = True
    for line in md_path.read_text(encoding="utf-8").splitlines():
        s = line.rstrip()
        if not s or s.startswith("---"):
            continue
        if s.startswith("# "):
            paras.append(doc.add_heading(title, level=1)); first = False; continue
        if s.startswith("## "):
            paras.append(doc.add_heading(s[3:], level=2)); continue
        if s.startswith("- "):
            par = doc.add_paragraph(style="List Bullet"); add_runs(par, s[2:]); paras.append(par); continue
        m = VERB_RE.match(s)          # **[00:00-00:05] Name:** text
        if m:
            par = doc.add_paragraph()
            r = par.add_run(m.group(2) + ":"); r.bold = True
            r2 = par.add_run(" " + m.group(1)); r2.italic = True
            par.add_run(" " + m.group(3)); par.paragraph_format.space_after = Pt(6)
            paras.append(par); continue
        m = LABEL_RE.match(s)         # [00:00] Name: text   or   Name: [00:00] text
        if m and not first:
            par = doc.add_paragraph()
            r = par.add_run(m.group(2).strip() + ":"); r.bold = True
            ts = m.group(1) or m.group(3)
            if ts:
                r2 = par.add_run(" " + ts); r2.italic = True
            par.add_run(" " + m.group(4)); par.paragraph_format.space_after = Pt(6)
            paras.append(par); continue
        par = doc.add_paragraph(); add_runs(par, s)
        par.paragraph_format.space_after = Pt(6)
        if first and par.runs:
            par.runs[0].italic = True
        first = False
        paras.append(par)
    if rtl:
        for p in paras:
            set_rtl(p)
    doc.save(docx_path)

if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    rtl = "--rtl" in sys.argv
    if not args:
        sys.exit(__doc__)
    folder = Path(args[0])
    files = sorted(folder.glob("*__READABLE.md")) + sorted(folder.glob("*__VERBATIM.md"))
    if not files:
        sys.exit(f"no *__READABLE.md / *__VERBATIM.md in {folder}")
    for md in files:
        kind = "Readable transcript" if "READABLE" in md.name else "Verbatim transcript"
        stem = md.name.split("__")[0]
        out = folder / md.name.replace(".md", ".docx")
        convert(md, out, f"{kind} -- {stem}", rtl)
        print("wrote", out.name)
