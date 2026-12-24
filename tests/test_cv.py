"""Offline tests for the CV tailor: python tests/test_cv.py . (fake AI replies, made-up person)"""

import copy
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from job_finder import cv_agents, cv_builder as cv  # noqa: E402
from job_finder.storage import Store  # noqa: E402

MASTER = ROOT / "master_cv.example.json"
master = cv.load_master(MASTER)
base = cv.base_draft(master, "ai_engineer")
POSTING = ("We need an ML Engineer for image classification with PyTorch, FastAPI and Kubernetes. " * 8).strip()
CONFIG = {"api_key": "test", "enabled": True, "tailor_top": 1, "model": "m"}


def changed(**parts):
    return {**copy.deepcopy(base), **parts}


def bullet(text, source="acme.model"):
    draft = copy.deepcopy(base)
    draft["bullets"]["acme"][0] = {"source": [source], "text": text}
    return draft


def said(draft):
    return " | ".join(p["problem"] for p in cv.guard(draft, master))


def test_guard():
    assert cv.guard(base, master) == []
    assert cv.guard(bullet("Trained a PyTorch classifier to 0.91 AUC on 5,000 images."), master) == []
    assert "0.95" in said(bullet("Built a PyTorch classifier with 0.95 AUC."))
    assert "Kubernetes" in said(bullet("Built an image classifier in PyTorch on Kubernetes."))
    assert "led" in said(bullet("Led the image classifier work in PyTorch."))
    assert "years" in said(changed(summary="ML engineer with many years at Acme."))
    assert "source must be" in said(bullet("Built a chatbot.", source="bot.rag"))
    assert "Rust" in said(changed(skills=[{"group": "Backend", "items": ["Python", "Rust"]}]))
    # lower-case tools are caught through the posting's keywords; related word forms are fine
    assert "terraform" in said({**bullet("Built an image classifier with terraform."), "keywords": ["terraform"]})
    assert cv.guard({**bullet("Built image classification in PyTorch."), "keywords": ["classification"]}, master) == []


def test_repair_and_keywords():
    draft = bullet("Led a Kubernetes platform with 0.99 AUC.")
    fixed = cv.repair(draft, master, cv.guard(draft, master))
    assert fixed["bullets"]["acme"][0]["text"] == base["bullets"]["acme"][0]["text"] and cv.guard(fixed, master) == []
    broken = {"base": "x", "bullets": {"nope": [], "acme": []}, "skills": [{"group": "g", "items": ["Rust"]}]}
    assert cv.guard(cv.repair(broken, master, cv.guard(broken, master)), master) == []
    report = cv.keyword_report({**base, "keywords": ["PyTorch", "Kubernetes", "classification", "Haskell"]}, master, POSTING)
    assert report == {"covered": ["PyTorch"], "add": ["classification"], "gaps": ["Kubernetes"],
                      "not_in_posting": ["Haskell"]}, report


def test_long_forms_and_reworded_skills():
    m = copy.deepcopy(master)
    m["skills"]["LLMs"] = ["RAG (ChromaDB)", "Tool calling"]
    draft = cv.base_draft(m, "ai_engineer")
    draft["skills"] = [{"group": "LLMs", "items": ["Retrieval-Augmented Generation (RAG)", "Tool calling", "Rust"]}]
    fixed = cv.repair(draft, m, cv.guard(draft, m))
    assert fixed["skills"] == [{"group": "LLMs", "items": ["RAG (ChromaDB)", "Tool calling"]}], fixed["skills"]
    m["skills"]["LLMs"].append("PostgreSQL / SQL")
    assert cv._real_skill("PostgreSQL", m) == "PostgreSQL / SQL" and not cv._real_skill("MySQL", m)
    long = "Retrieval-Augmented Generation (RAG)"
    draft = {**cv.base_draft(m, "ai_engineer"), "keywords": [long, "Large Language Models (LLMs)", "LangChain"]}
    report = cv.keyword_report(draft, m, "Experience with Retrieval-Augmented Generation, LLMs and LangChain.")
    assert report["covered"] == [long] and report["gaps"] == ["Large Language Models (LLMs)", "LangChain"], report
    draft["summary"] = "ML engineer at Acme building Retrieval-Augmented Generation (RAG) chatbots."
    assert cv.guard(draft, m) == [], cv.guard(draft, m)
    draft["summary"] = "ML engineer at Acme building Large Language Models."
    assert cv.guard(draft, m), "a long form the facts do not cover is still a new claim"


def test_word_file():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "cv.docx"
        cv.write_docx(base, master, path)
        assert cv.ats_check(path, base, master) == []
        from docx import Document
        doc = Document(str(path))
        doc.add_table(1, 1)
        doc.sections[0].header.paragraphs[0].text = "hidden"
        doc.save(str(path))
        found = " ".join(cv.ats_check(path, base, master))
        assert "table" in found and "header" in found


def replies(*items):
    queue, seen = list(items), []

    def post(payload, _key):
        seen.append(payload)
        return {"choices": [{"message": {"content": json.dumps(queue.pop(0))}}], "usage": {"cost": 0.001}}
    return post, seen


JOB = {"dedupe_key": "j1", "title": "ML Engineer: Vision", "company": "A/B Co", "description": POSTING, "url": "https://x.y"}
PASS = {"verdict": "pass", "issues": []}


def test_agents():
    with tempfile.TemporaryDirectory() as folder:
        paths = {"master_path": MASTER, "out_dir": Path(folder) / "out"}
        post, seen = replies(base, PASS)
        done = cv_agents.tailor_cv(JOB, "ai_engineer", CONFIG, post, **paths)
        assert done["ready"] and Path(done["path"]).exists() and done["cost"] == 0.002, done
        sent = json.dumps(seen)
        assert "sam@example.com" not in sent and "Sam Example" not in sent, "contact details must stay local"

        # The tailor insists on an invented tool, and the reviewer doubts the summary: both go back to real text.
        lie = bullet("Built an image classifier on Kubernetes.")
        lie["summary"] = "ML engineer at Acme who builds everything alone."
        doubt = {"verdict": "fix", "issues": [{"where": "summary", "kind": "unsupported", "problem": "alone"}]}
        post, seen = replies(lie, doubt, lie, doubt, lie, doubt)
        done = cv_agents.tailor_cv(JOB, "ai_engineer", CONFIG, post, **paths)
        from docx import Document
        text = "\n".join(p.text for p in Document(done["path"]).paragraphs)
        assert "Kubernetes" not in text and "alone" not in text and master["bases"]["ai_engineer"]["summary"] in text
        assert "Kubernetes" in json.dumps(json.loads(seen[2]["messages"][1]["content"])["problems"])

        # Junk replies never crash a search, and each job is tailored once.
        store = Store(Path(folder) / "t.sqlite3")
        post, _ = replies({"bullets": [], "skills": "x"}, PASS, {"bullets": {"acme": [{"source": 3}]}}, PASS)
        first = cv_agents.tailor_top(store, [JOB], "ai_engineer", config=CONFIG, post=post, **paths)
        assert first and not first[0].get("error"), first
        assert cv_agents.tailor_top(store, [JOB, {**JOB, "dedupe_key": "j2"}], "ai_engineer", config=CONFIG, post=post, **paths) == []
        short = cv_agents.tailor_top(store, [{**JOB, "dedupe_key": "j3", "description": "x"}], "ai_engineer",
                                     config=CONFIG, post=post, **paths)
        assert "no full job text" in short[0]["error"]
        assert cv_agents.tailor_top(store, [JOB], "ai_engineer", config={**CONFIG, "tailor_top": 0}, post=post, **paths) == []
        store.connect().close()


if __name__ == "__main__":
    test_guard()
    test_repair_and_keywords()
    test_long_forms_and_reworded_skills()
    test_word_file()
    test_agents()
    print("CV tailor tests passed")
