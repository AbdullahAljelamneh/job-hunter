"""Fact guard, ATS check and Word output for tailored CVs. No AI and no network in this file.

data/cv/master.json (git-ignored) holds every true fact about the user. A tailored CV is a small "draft"
that may only choose, reorder and reword those facts: names, employers, dates and degrees are always copied
from the master file, and every reworded bullet names the master bullet it came from so it can be checked.

Command line (used by the tailor-cv skill):
    python job_finder/cv_builder.py show  --master M --profile ai_engineer
    python job_finder/cv_builder.py check --master M --draft D --job posting.txt
    python job_finder/cv_builder.py build --master M --draft D --job posting.txt --review R \
        --company C --title T --url U --out tailored_cvs
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

MASTER_PATH = Path("data/cv/master.json")
OUTPUT_DIR = Path("tailored_cvs")
MAX_WORDS = 550  # about one page in this layout
# Words that raise a claim. Allowed only where the user's own text already uses them.
INFLATED = ("led", "leading", "lead", "managed", "headed", "spearheaded", "architected", "owned", "expert", "expertise",
            "senior", "principal", "production", "deployed", "at scale", "years", "extensive", "proven", "award",
            "certified", "master's", "phd")
# Long forms that postings use for the short names in a CV. Listed one by one so nothing else slips through.
LONG_FORMS = {"retrieval augmented generation": "RAG", "large language model": "LLM", "model context protocol": "MCP",
              "machine learning": "ML"}
# What a tool is, for postings that ask for the kind of tool. True of the tool itself, whoever uses it.
KINDS = {"vector database": ("ChromaDB", "Pinecone", "FAISS", "Weaviate", "Qdrant"),
         "embeddings": ("sentence-transformers", "multilingual-e5")}
HEADINGS = ("SUMMARY", "EXPERIENCE", "PROJECTS", "SKILLS", "EDUCATION", "ADDITIONAL EXPERIENCE")


class CVError(ValueError):
    pass


def load_master(path: str | Path = MASTER_PATH) -> dict:
    try:
        master = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CVError(f"Could not read the master CV at {path}: {exc}") from exc
    if not isinstance(master, dict) or not master.get("name") or not master.get("bases"):
        raise CVError(f"{path} is not a master CV: it needs at least 'name' and 'bases'.")
    return master


# ---------- facts ----------

def _entries(master: dict) -> list[dict]:
    return [*master.get("experience", []), *master.get("projects", []), *master.get("additional_experience", [])]


def bullet_index(master: dict) -> dict[str, dict]:
    """bullet id -> {"text", "entry"}"""
    return {b["id"]: {"text": b["text"], "entry": entry["id"]}
            for entry in _entries(master) for b in entry.get("bullets", [])}


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _norm(text: str) -> str:
    text = str(text).casefold().replace("–", "-").replace("—", "-").replace("’", "'")
    return " " + re.sub(r"\s+", " ", re.sub(r"[^\w+#.'-]+", " ", text)) + " "


def _has(term: str, text: str) -> bool:
    """Whole-word match that ignores case, plural s and hyphen or space differences."""
    words = [w for w in re.split(r"[\s\-/]+", _norm(term).strip(" .")) if w]
    if not words:
        return False
    pattern = r"[\s\-./]*".join(re.escape(w[:-1] if len(w) > 3 and w.endswith("s") else w) for w in words)
    return re.search(rf"(?<![\w+#]){pattern}(?:s|es)?(?![\w+#])", _norm(text)) is not None


def _forms(keyword: str) -> list[str]:
    """Every way to say a posting's term: "Retrieval-Augmented Generation (RAG)" is also either half alone."""
    match = re.fullmatch(r"\s*(.+?)\s*\(([^()]+)\)\s*", keyword)
    forms = [keyword, *(match.groups() if match else ())]
    for long, short in LONG_FORMS.items():
        if any(_has(long, f) or _has(short, f) and _norm(f).strip(" s") == short.casefold() for f in forms[:]):
            forms += [long, short]
    return list(dict.fromkeys(forms))


def _shorten(text: str, facts: str) -> str:
    """Swap spelled-out names for the short name the facts use, so spelling RAG out is not seen as a new claim."""
    for long, short in LONG_FORMS.items():
        if _has(short, facts):
            text = re.sub(r"[\s-]+".join(long.split()) + "s?", short, text, flags=re.IGNORECASE)
    return text


def _numbers(text: str) -> set[str]:
    return {n.strip(".,").replace(",", "") for n in re.findall(r"\d[\d.,]*", text)}


def _proper_terms(text: str) -> list[str]:
    """Names of tools and organisations: anything with a capital or digit that does not start a sentence."""
    found = []
    for match in re.finditer(r"[A-Za-z][\w+#.'-]*", text):
        word = match.group(0).rstrip(".'-")
        starts_sentence = re.search(r"(?:^|[.:;!?|]\s*)$", text[:match.start()].rstrip(" ") + (" " if match.start() else "")) \
            or not text[:match.start()].strip() or text[:match.start()].rstrip()[-1:] in ".:;!?|"
        mixed = any(c.isupper() for c in word[1:]) or any(c.isdigit() for c in word)
        if mixed or (word[0].isupper() and not starts_sentence):
            found.append(word)
    return found


def _known(term: str, facts: str) -> bool:
    if _has(term, facts):
        return True
    if any(_has(kind, term) and len(term.split()) == len(kind.split()) and any(_has(t, facts) for t in tools)
           for kind, tools in KINDS.items()):
        return True
    parts = [p for p in re.split(r"[\s\-/.]+", term) if p]
    return bool(parts) and all(_has(p, facts) or _same_word_family(p, facts) for p in parts)


def _same_word_family(word: str, facts: str) -> bool:
    """"classification" is fair when the CV says "classifier". Plain words only: names must match exactly."""
    if not word.isalpha() or not word.islower() or len(word) < 6:
        return False
    stem = word[:max(5, -(-len(word) * 11 // 20))]
    return re.search(rf"(?<![\w]){re.escape(stem)}", _norm(facts)) is not None


def _claim_problems(where: str, text: str, evidence: str, corpus: str, keywords: list[str]) -> list[dict]:
    """evidence = the source text the numbers must come from; corpus = every fact in the master CV."""
    problems = []
    text = _shorten(text, corpus)

    def add(problem):
        problems.append({"where": where, "kind": "unsupported", "problem": problem})

    extra = _numbers(text) - _numbers(evidence)
    if extra:
        add(f"number not in the source: {', '.join(sorted(extra))}")
    unknown = {w for w in _proper_terms(text) if not _known(w, corpus)}
    unknown |= {k for k in keywords if any(_has(f, text) for f in _forms(k))
                and not any(_known(f, corpus) for f in _forms(k))}
    if unknown:
        add(f"not anywhere in the real CV: {', '.join(sorted(unknown))}")
    raised = [w for w in INFLATED if _has(w, text) and not _has(w, evidence)]
    if raised:
        add(f"claims more than the source says: {', '.join(raised)}")
    return problems


def guard(draft: dict, master: dict) -> list[dict]:
    """Problems that make a draft untrue or unusable. An empty list means it passed."""
    corpus = " \n ".join(_strings(master))
    index = bullet_index(master)
    keywords = [str(k) for k in draft.get("keywords") or []]
    problems = []

    def bad(where, problem):
        problems.append({"where": where, "kind": "structure", "problem": problem})

    for name in ("headline", "summary"):
        text = str(draft.get(name) or "")
        if not text.strip():
            bad(name, "missing")
        problems += _claim_problems(name, text, corpus, corpus, keywords)

    entries = {e["id"] for e in _entries(master)}
    for entry_id, bullets in (draft.get("bullets") or {}).items():
        if entry_id not in entries:
            bad(f"bullets.{entry_id}", "no such job or project in the master CV")
            continue
        for number, bullet in enumerate(bullets):
            where = f"bullets.{entry_id}[{number}]"
            sources = bullet.get("source") or []
            sources = [sources] if isinstance(sources, str) else sources
            if not sources or any(s not in index or index[s]["entry"] != entry_id for s in sources):
                bad(where, f"source must be bullet ids of {entry_id}, got {sources}")
                continue
            problems += _claim_problems(where, str(bullet.get("text") or ""),
                                        " ".join(index[s]["text"] for s in sources), corpus, keywords)
    for entry in master.get("experience", []):
        if not (draft.get("bullets") or {}).get(entry["id"]):
            bad(f"bullets.{entry['id']}", "this job has no bullets left")

    project_ids = {p["id"] for p in master.get("projects", [])}
    for project in draft.get("projects") or []:
        if project not in project_ids:
            bad("projects", f"no such project: {project}")

    allowed = {_norm(s) for s in _strings(master.get("skills") or {})}
    for group in draft.get("skills") or []:
        for item in group.get("items") or []:
            if _norm(item) not in allowed:
                problems.append({"where": f"skills.{group.get('group')}", "kind": "unsupported",
                                 "problem": f"skill not in the master CV: {item}"})
    if not draft.get("skills"):
        bad("skills", "missing")
    return problems


def repair(draft: dict, master: dict, problems: list[dict]) -> dict:
    """Put the user's own wording back wherever a problem was found, so the result is always true."""
    fixed = json.loads(json.dumps(draft))
    base = base_draft(master, fixed.get("base"))
    index = bullet_index(master)
    places = {p.get("where", "") for p in problems}
    for name in ("headline", "summary"):
        if name in places or not str(fixed.get(name) or "").strip():
            fixed[name] = base[name]
    entries = {e["id"] for e in _entries(master)}
    fixed["bullets"] = {k: v for k, v in (fixed.get("bullets") or {}).items() if k in entries and isinstance(v, list)}
    for entry_id, bullets in fixed["bullets"].items():
        used, kept = set(), []
        for number, bullet in enumerate(bullets):
            if f"bullets.{entry_id}[{number}]" in places:
                sources = bullet.get("source") or []
                sources = [sources] if isinstance(sources, str) else sources
                fresh = [s for s in sources if s in index and index[s]["entry"] == entry_id and s not in used]
                kept += [{"source": [s], "text": index[s]["text"]} for s in fresh]
                used.update(fresh)
            else:
                kept.append(bullet)
                used.update([bullet["source"]] if isinstance(bullet["source"], str) else bullet["source"])
        fixed["bullets"][entry_id] = kept
    for entry in master.get("experience", []):
        if not fixed["bullets"].get(entry["id"]):
            fixed["bullets"][entry["id"]] = base["bullets"].get(entry["id"], [])
    known = {p["id"] for p in master.get("projects", [])}
    fixed["projects"] = [p for p in fixed.get("projects") or [] if p in known]
    skills = []
    for group in fixed.get("skills") or []:
        items = list(dict.fromkeys(s for i in group.get("items") or [] if (s := _real_skill(i, master))))
        if items:
            skills.append({"group": group.get("group", "Skills"), "items": items})
    fixed["skills"] = skills or base["skills"]
    return fixed


def _real_skill(item: str, master: dict) -> str:
    """The master CV's own spelling of a skill, also when the AI reworded it. Empty if the user lacks it."""
    def core(text):
        return _norm(_shorten(text.split("(")[0], " ".join(LONG_FORMS.values()))).strip(" s")

    skills = _strings(master.get("skills") or {})
    exact = [s for s in skills if _norm(s) == _norm(item)]
    return next(iter(exact or [s for s in skills if core(item) and core(item) in [core(s), *map(core, s.split("/"))]]), "")


def base_draft(master: dict, profile_id: str | None = None) -> dict:
    """The user's own CV for a profile, in draft form. It is the starting point and the fallback."""
    bases = master["bases"]
    profile_id = profile_id if profile_id in bases else next(iter(bases))
    base = bases[profile_id]
    index = bullet_index(master)
    return {
        "base": profile_id,
        "headline": base["headline"],
        "summary": base["summary"],
        "bullets": {entry: [{"source": [b], "text": index[b]["text"]} for b in ids]
                    for entry, ids in base["bullets"].items()},
        "projects": list(base.get("projects", [])),
        "skills": [{"group": g, "items": list(master["skills"][g])} for g in base["skill_groups"]],
        "keywords": [],
    }


# ---------- keywords ----------

def draft_text(draft: dict, master: dict) -> str:
    return "\n".join(text for _, text in _lines(draft, master))


def keyword_report(draft: dict, master: dict, posting: str) -> dict:
    """Which of the posting's terms the CV shows, which it could show, and which the user really lacks."""
    text, corpus = draft_text(draft, master), " \n ".join(_strings(master))
    report = {"covered": [], "add": [], "gaps": [], "not_in_posting": []}
    for keyword in dict.fromkeys(str(k).strip() for k in draft.get("keywords") or [] if str(k).strip()):
        forms = _forms(keyword)
        if not any(_has(f, posting) for f in forms):
            report["not_in_posting"].append(keyword)
        elif any(_has(f, text) for f in forms):
            report["covered"].append(keyword)
        elif any(_known(f, corpus) for f in forms):
            report["add"].append(keyword)
        else:
            report["gaps"].append(keyword)
    return report


# ---------- Word output ----------

def _lines(draft: dict, master: dict) -> list[tuple[str, str]]:
    """The whole CV in reading order as (kind, text). Everything drawn in the Word file comes from here."""
    out = [("name", master["name"]), ("headline", draft["headline"])]
    out += [("contact", line) for line in master.get("contact", [])]

    def entry_lines(entry, chosen=None):
        place = " | ".join(x for x in (entry.get("company"), entry.get("location")) if x)
        head = ", ".join(x for x in (entry["title"], place) if x)
        yield "entry", f"{head}\t{entry.get('dates', '')}".rstrip("\t")
        if entry.get("link"):
            yield "link", entry["link"]
        for bullet in (chosen if chosen is not None else entry.get("bullets", [])):
            yield "bullet", bullet["text"]

    bullets = draft.get("bullets") or {}
    out += [("heading", "SUMMARY"), ("text", draft["summary"]), ("heading", "EXPERIENCE")]
    for entry in master.get("experience", []):
        out += entry_lines(entry, bullets.get(entry["id"]))
    projects = {p["id"]: p for p in master.get("projects", [])}
    if draft.get("projects"):
        out.append(("heading", "PROJECTS"))
        for project in draft["projects"]:
            out += entry_lines(projects[project], bullets.get(project))
    out.append(("heading", "SKILLS"))
    out += [("skill", f"{g['group']}: {', '.join(g['items'])}") for g in draft["skills"]]
    if master.get("languages"):
        out.append(("skill", f"Languages: {', '.join(master['languages'])}"))
    out.append(("heading", "EDUCATION"))
    for item in master.get("education", []):
        out.append(("entry", f"{item['degree']}, {item['school']}\t{item.get('dates', '')}"))
        if item.get("detail"):
            out.append(("text", item["detail"]))
    if master.get("additional_experience"):
        out.append(("heading", "ADDITIONAL EXPERIENCE"))
        for entry in master["additional_experience"]:
            out += entry_lines(entry, bullets.get(entry["id"]))
    return [(kind, re.sub(r"[ \n]+", " ", text).strip()) for kind, text in out]


def write_docx(draft: dict, master: dict, path: str | Path) -> None:
    """Single column, real Word headings and bullets, contact details in the body. No tables or images."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(1.6)
    section.top_margin = section.bottom_margin = Cm(1.3)
    width = section.page_width - section.left_margin - section.right_margin
    doc.core_properties.author = master["name"]
    doc.core_properties.title = f"{master['name']} - CV"
    doc.core_properties.comments = ""

    def style(name, size, bold=False):
        item = doc.styles[name]
        item.font.name, item.font.size, item.font.bold = "Calibri", Pt(size), bold
        item.font.color.rgb = RGBColor(0, 0, 0)
        fonts = item.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{attr}"), None)
        for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
            fonts.set(qn(f"w:{attr}"), "Calibri")
        item.paragraph_format.space_before = item.paragraph_format.space_after = Pt(0)
        item.paragraph_format.line_spacing = 1.0
        return item

    style("Normal", 10)
    style("List Bullet", 10).paragraph_format.space_after = Pt(1)
    heading = style("Heading 1", 11, True)
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(6), Pt(2)
    border = OxmlElement("w:pBdr")
    line = OxmlElement("w:bottom")
    for key, value in (("val", "single"), ("sz", "6"), ("space", "1"), ("color", "000000")):
        line.set(qn(f"w:{key}"), value)
    border.append(line)
    # The schema fixes the order of paragraph properties: borders come before spacing.
    heading.element.get_or_add_pPr().insert_element_before(
        border, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:outlineLvl")

    titles = sorted([e["title"] for e in _entries(master)] + [e["degree"] for e in master.get("education", [])],
                    key=len, reverse=True)
    for kind, text in _lines(draft, master):
        if kind == "heading":
            doc.add_heading(text, level=1)
            continue
        para = doc.add_paragraph(style="List Bullet" if kind == "bullet" else None)
        if kind in {"name", "headline", "contact"}:
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if kind == "name":
            run = para.add_run(text)
            run.bold, run.font.size = True, Pt(18)
        elif kind == "entry":
            para.paragraph_format.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
            para.paragraph_format.keep_with_next = True
            title = next((t for t in titles if text.startswith(t)), "")
            para.add_run(title).bold = True
            para.add_run(text[len(title):])
        elif kind == "skill":
            group, _, rest = text.partition(":")
            para.add_run(group + ":").bold = True
            para.add_run(rest)
        else:
            run = para.add_run(text)
            run.italic = kind == "link"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))


def ats_check(path: str | Path, draft: dict, master: dict) -> list[str]:
    """Reopen the finished file the way an applicant tracking system would and list anything it could trip on."""
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document(str(path))
    body = doc.element.body
    problems = []
    if doc.tables:
        problems.append("contains a table")
    if any(True for tag in ("w:drawing", "w:pict", "w:txbxContent") for _ in body.iter(qn(tag))):
        problems.append("contains an image, shape or text box")
    if any(int(c.get(qn("w:num")) or 1) > 1 for c in body.iter(qn("w:cols"))):
        problems.append("uses more than one column")
    if any(p.text.strip() for s in doc.sections for part in (s.header, s.footer) for p in part.paragraphs):
        problems.append("has text in the header or footer, which many systems skip")
    read = [p.text for p in doc.paragraphs]
    text = "\n".join(read)
    if read != [line for _, line in _lines(draft, master)]:
        problems.append("text read back from the file differs from the CV")
    found = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
    if any(h not in HEADINGS for h in found) or not {"EXPERIENCE", "SKILLS", "EDUCATION"} <= set(found):
        problems.append(f"non-standard or missing headings: {found}")
    if not re.search(r"[\w.+-]+@[\w-]+\.\w+", text) or not re.search(r"\+?\d[\d\s()-]{7,}\d", text):
        problems.append("email or phone missing from the body")
    odd = sorted({c for c in text if ord(c) > 0x2BFF or 0x2190 <= ord(c) <= 0x2BFF or c == "\ufffd"})
    if odd:
        problems.append(f"characters that may not parse: {' '.join(odd)}")
    if len(text.split()) > MAX_WORDS:
        problems.append(f"{len(text.split())} words, likely over one page (aim for {MAX_WORDS} or fewer)")
    return problems


def write_pdf(docx_path: Path) -> tuple[Path | None, int]:
    """(pdf, pages) when LibreOffice is installed, else (None, 0)."""
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        return None, 0
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([office, f"-env:UserInstallation={Path(profile).as_uri()}", "--headless", "--convert-to", "pdf",
                        "--outdir", str(docx_path.parent), str(docx_path)], capture_output=True, timeout=120, check=False)
    pdf = docx_path.with_suffix(".pdf")
    if not pdf.exists():
        return None, 0
    return pdf, len(re.findall(rb"/Type\s*/Page(?![s\w])", pdf.read_bytes()))


def _file_part(text: str, limit: int = 60) -> str:
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text)).strip(" .")[:limit].strip(" .") or "job"


def cv_file_name(name: str, job: dict) -> str:
    """Person, company and role, so a downloaded CV shows which job it is for."""
    role = re.split(r"[(\[|,:–—]| - ", job.get("title") or "")[0]
    parts = [_file_part(name), "CV", _file_part(job.get("company") or "", 30), _file_part(role, 40) if role.strip() else ""]
    return re.sub(r"[\s_]+", "_", "_".join(p for p in parts if p)).strip("_.") + ".docx"


def save_cv(draft: dict, master: dict, posting: str, job: dict, review: dict,
            out_dir: str | Path = OUTPUT_DIR) -> dict:
    """Write the Word file and notes.md. `review` is the reviewer's {"verdict", "issues"}."""
    left = guard(draft, master)
    if left:
        raise CVError("The draft still has problems: " + "; ".join(f"{p['where']}: {p['problem']}" for p in left))
    folder = Path(out_dir) / _file_part(f"{date.today().isoformat()} {_file_part(job.get('company', ''), 40)} - "
                                        f"{job.get('title', '')}", 110)
    path = folder / cv_file_name(master["name"], job)
    write_docx(draft, master, path)
    ats = ats_check(path, draft, master)
    pdf, pages = write_pdf(path)
    if pages > 1:
        ats.append(f"{pages} pages instead of one")
    keywords = keyword_report(draft, master, posting)
    issues = review.get("issues") or []
    # Only a doubt about the truth or a layout problem holds a CV back. Wording ideas never run out, so they
    # are listed as suggestions.
    doubts = [i for i in issues if i.get("kind") not in {"weak", "ats"}]
    ideas = [i for i in issues if i not in doubts]
    reviewed = not doubts and (review.get("verdict") == "pass" or bool(ideas))
    ready = not ats and reviewed
    status = "Ready to send" if ready else "Read it before sending"
    notes = [f"# {job.get('title', '')} at {job.get('company', '')}", "", job.get("url") or "", "",
             f"**{status}**", "",
             f"- Fact check: every bullet traces to your real CV",
             f"- ATS check: {'passed' if not ats else '; '.join(ats)}",
             f"- Reviewer: {'approved' if reviewed else 'not approved, see below'}",
             f"- Posting's keywords your CV shows: {', '.join(keywords['covered']) or 'none'}",
             f"- Asked for, but not in your CV (left out, not invented): {', '.join(keywords['gaps']) or 'none'}"]
    if keywords["add"]:
        notes.append(f"- You have these but this version leaves them out: {', '.join(keywords['add'])}")
    for heading, items in (("Check these before sending", doubts), ("Optional improvements", ideas)):
        if items:
            notes += ["", f"## {heading}"] + [f"- {i.get('where', '')}: {i.get('problem', '')}" for i in items]
    (folder / "notes.md").write_text("\n".join(notes) + "\n", encoding="utf-8")
    return {"path": str(path), "pdf": str(pdf) if pdf else "", "pages": pages, "ready": ready, "status": status,
            "ats": ats, "keywords": keywords, "issues": issues}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "check", "build"])
    parser.add_argument("--master", default=str(MASTER_PATH))
    for name in ("profile", "draft", "job", "review", "company", "title", "url"):
        parser.add_argument(f"--{name}", default="")
    parser.add_argument("--out", default=str(OUTPUT_DIR))
    args = parser.parse_args(argv)
    try:
        master = load_master(args.master)
        if args.command == "show":
            facts = {k: v for k, v in master.items() if k not in {"contact", "bases"}}
            result = {"facts": facts, "starting_draft": base_draft(master, args.profile)}
            print(json.dumps(result, indent=1, ensure_ascii=False))
            return 0
        draft = json.loads(Path(args.draft).read_text(encoding="utf-8"))
        posting = Path(args.job).read_text(encoding="utf-8")
        if args.command == "check":
            problems = guard(draft, master)
            words = 0 if problems else len(draft_text(draft, master).split())
            print(json.dumps({"problems": problems, "keywords": {} if problems else keyword_report(draft, master, posting),
                              "words": words, "max_words": MAX_WORDS}, indent=1, ensure_ascii=False))
            return 1 if problems else 0
        review = json.loads(Path(args.review).read_text(encoding="utf-8"))
        result = save_cv(draft, master, posting, {"company": args.company, "title": args.title, "url": args.url},
                         review, args.out)
        print(json.dumps(result, indent=1, ensure_ascii=False))
        return 0
    except (CVError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
