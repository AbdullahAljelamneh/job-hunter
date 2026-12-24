"""AI scoring of the shortlist, and the connection to the AI model that the CV agents share.

Two providers:
- "claude" (default): Claude Code installed on this computer, signed in to the user's own Claude plan. No API
  key and no extra bill; it counts toward the plan's usage limits.
- "openrouter": a key from OPENROUTER_API_KEY or data/openrouter.json (git-ignored), billed per use.
The app never switches to the paid provider by itself. With neither set up, everything else still works.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from .models import SearchProfile

CONFIG_PATH = Path("data/openrouter.json")
API_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
DEFAULT_CLAUDE_MODEL = "sonnet"
CLAUDE_TIMEOUT = 300
DEFAULT_TOP_N = 20
DESCRIPTION_CHARS = 3000  # far enough to reach the requirements, where the years of experience are
DEFAULT_TAILOR_TOP = 3  # best matches per search that get a tailored CV


class AIRankError(RuntimeError):
    pass


def load_config() -> dict:
    config = {"provider": "claude", "claude_model": DEFAULT_CLAUDE_MODEL, "api_key": "", "model": DEFAULT_MODEL, "top_n": DEFAULT_TOP_N, "enabled": True,
              "tailor_top": DEFAULT_TAILOR_TOP}
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                config.update({k: v for k, v in saved.items() if k in config})
        except (OSError, json.JSONDecodeError):
            pass
    env_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if env_key:
        config["api_key"] = env_key
    return config


def save_config(api_key: str | None = None, model: str | None = None, top_n: int | None = None,
                enabled: bool | None = None, tailor_top: int | None = None,
                provider: str | None = None, claude_model: str | None = None) -> None:
    current = {}
    if CONFIG_PATH.exists():
        try:
            current = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            current = {}
    if api_key is not None:
        current["api_key"] = api_key.strip()
    if model is not None:
        current["model"] = model.strip() or DEFAULT_MODEL
    if top_n is not None:
        current["top_n"] = int(top_n)
    if enabled is not None:
        current["enabled"] = bool(enabled)
    if tailor_top is not None:
        current["tailor_top"] = int(tailor_top)
    if provider is not None:
        current["provider"] = provider
    if claude_model is not None:
        current["claude_model"] = claude_model.strip() or DEFAULT_CLAUDE_MODEL
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(current, indent=2), encoding="utf-8")


def is_ready(config: dict | None = None) -> bool:
    config = config or load_config()
    has_model = bool(find_claude()) if uses_claude(config) else bool(config.get("api_key"))
    return has_model and bool(config.get("enabled", True))


def uses_claude(config: dict) -> bool:
    return config.get("provider", "claude") != "openrouter"


def active_model(config: dict) -> str:
    if uses_claude(config):
        return config.get("claude_model") or DEFAULT_CLAUDE_MODEL
    return config.get("model") or DEFAULT_MODEL


def sender(config: dict):
    """The function that sends a chat payload to the chosen provider."""
    return _claude_post if uses_claude(config) else _post


def find_claude() -> str:
    """Path of the Claude Code program, or "" when it is not installed."""
    places = [shutil.which("claude"), Path.home() / ".local/bin/claude.exe", Path.home() / ".local/bin/claude"]
    if os.getenv("APPDATA"):
        places.append(Path(os.environ["APPDATA"]) / "npm" / "claude.cmd")
    return next((str(p) for p in places if p and Path(p).is_file()), "")


def _claude_post(payload: dict, _api_key: str = "") -> dict:
    """One question to Claude Code, answered in the same shape as an OpenRouter reply.

    Job postings are untrusted text, so Claude gets no tools, no connectors and an empty folder: all it can
    do is answer."""
    program = find_claude()
    if not program:
        raise AIRankError("Claude Code is not installed on this computer.")
    system = "\n\n".join(m["content"] for m in payload["messages"] if m["role"] == "system")
    question = "\n\n".join(m["content"] for m in payload["messages"] if m["role"] != "system")
    # An API key in the environment would be billed instead of the plan, and settings inherited from a
    # surrounding Claude Code session do not belong to this call.
    keep = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CONFIG_DIR"}
    env = {k: v for k, v in os.environ.items()
           if k.upper() in keep or not k.upper().startswith(("ANTHROPIC_", "CLAUDE"))}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        rules = Path(folder) / "rules.md"
        rules.write_text(system, encoding="utf-8")
        command = [program, "-p", "--model", payload["model"], "--system-prompt-file", str(rules), "--tools", "",
                   "--strict-mcp-config", "--safe-mode", "--no-session-persistence", "--output-format", "json"]
        try:
            done = subprocess.run(command, input=question, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=CLAUDE_TIMEOUT, cwd=folder, env=env, check=False,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise AIRankError(f"Claude did not answer within {CLAUDE_TIMEOUT // 60} minutes.") from exc
        except OSError as exc:
            raise AIRankError(f"Could not start Claude Code: {exc}") from exc
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        reply = None
    if not isinstance(reply, dict) or reply.get("is_error") or done.returncode:
        said = reply.get("result") if isinstance(reply, dict) else (done.stderr or done.stdout)
        raise AIRankError(f"Claude Code: {str(said or 'no answer').strip()[:300]}")
    return {"choices": [{"message": {"content": reply.get("result") or ""}}], "usage": {}}


def _feedback_summary(feedback: list[dict], limit: int = 30) -> str:
    lines = []
    for item in feedback[:limit]:
        snap = item.get("snapshot") or {}
        mark = "LIKED" if item.get("label", 0) > 0 else "DISLIKED"
        reason = f" because: {item['reason']}" if item.get("reason") else ""
        lines.append(f"- {mark}: {snap.get('title', '')} at {snap.get('company', '')} ({snap.get('location', '')}){reason}")
    return "\n".join(lines) or "(no ratings yet)"


def _background(profile: SearchProfile) -> str:
    parts = []
    if profile.degree:
        parts.append(f"Highest degree: {profile.degree} (no PhD)" if profile.degree.casefold() != "phd"
                     else "Highest degree: PhD")
    if profile.years_experience is not None:
        parts.append(f"about {profile.years_experience:g} year(s) of professional ML experience")
    if not parts:
        return ""
    return ("Background: " + "; ".join(parts) + ". Roles that require or prefer a PhD, or ask for clearly "
            "more years than this, are a poor fit.\n")


def build_messages(profile: SearchProfile, jobs: list[dict], feedback: list[dict]) -> list[dict]:
    system = (
        "You are a job-matching assistant for one candidate. Score how well each job fits the candidate "
        "from 0 to 100, using their target roles, skills, location priority and, most importantly, the "
        "pattern in jobs they liked and disliked before. Be strict: a generic match with no relevant "
        "skills should score below 50. Reply with JSON only: "
        '{"results": [{"id": "<job id>", "fit": <0-100>, "why": "<max 12 words>"}]}'
    )
    profile_text = (
        f"Target roles: {', '.join(profile.target_roles)}\n"
        f"Skills: {', '.join(profile.skills)}\n"
        f"Industries: {', '.join(profile.industries)}\n"
        f"{_background(profile)}"
        "Seniority: junior to mid-level only; senior, staff, lead or 5+ years roles are a poor fit. "
        "Location: candidate lives in Jordan. Prefer 1) remote open worldwide, 2) Jordan, 3) Gulf, "
        "4) Europe only when visa or relocation support is offered. Onsite roles in the US, Asia or other "
        "places needing a hard-to-get work visa, remote roles restricted to a country the candidate cannot "
        "work from (US-only etc.), and roles the posting calls hybrid are a poor fit."
    )
    job_lines = []
    for index, row in enumerate(jobs):
        description = re.sub(r"\s+", " ", row.get("description") or "")[:DESCRIPTION_CHARS]
        job_lines.append(
            f"[{index}] {row.get('title', '')} | {row.get('company', '')} | {row.get('location', '') or 'location not listed'}"
            f" | {row.get('salary', '') or ''}\n{description}"
        )
    user = (
        f"CANDIDATE PROFILE\n{profile_text}\n\nPAST RATINGS (most recent first)\n{_feedback_summary(feedback)}\n\n"
        f"JOBS (id in brackets)\n" + "\n\n".join(job_lines)
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _post(payload: dict, api_key: str) -> dict:
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Title": "Job Finder Agent",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise AIRankError(f"OpenRouter HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise AIRankError(f"Could not reach OpenRouter: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise AIRankError("OpenRouter returned invalid JSON.") from exc


RESULT_ITEM = re.compile(r'\{[^{}]*?"id"\s*:\s*"?\[?(\d+)\]?"?[^{}]*?"fit"\s*:\s*"?(\d+(?:\.\d+)?)"?[^{}]*?\}', re.DOTALL)
WHY_FIELD = re.compile(r'"why"\s*:\s*"((?:[^"\\]|\\.)*)"')


def parse_results(text: str, count: int) -> dict[int, tuple[float, str]]:
    """Read {"results": [...]} from the reply. If the reply was cut off or wrapped in prose, keep every
    complete {"id", "fit", "why"} object that can still be read."""
    out: dict[int, tuple[float, str]] = {}
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    data = None
    if match:
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            data = None
    if isinstance(data, dict):
        for item in data.get("results") or []:
            try:
                index = int(str(item.get("id")).strip("[] "))
                fit = float(item.get("fit"))
            except (TypeError, ValueError, AttributeError):
                continue
            if 0 <= index < count:
                out[index] = (max(0.0, min(100.0, fit)), str(item.get("why") or "")[:200])
    else:
        for found in RESULT_ITEM.finditer(text or ""):
            index, fit = int(found.group(1)), float(found.group(2))
            why = WHY_FIELD.search(found.group(0))
            if 0 <= index < count:
                out[index] = (max(0.0, min(100.0, fit)), (why.group(1) if why else "")[:200])
    if not out:
        snippet = re.sub(r"\s+", " ", text or "")[:160]
        raise AIRankError(f"Could not read the AI reply: {snippet!r}")
    return out


def rank(profile: SearchProfile, jobs: list[dict], feedback: list[dict], config: dict | None = None,
         post=None) -> tuple[dict[int, tuple[float, str]], dict]:
    """Return {job index: (fit 0-100, reason)} and usage info. Raises AIRankError on failure."""
    config = config or load_config()
    if not jobs:
        return {}, {}
    payload = {
        "model": active_model(config),
        "messages": build_messages(profile, jobs, feedback),
        "temperature": 0,
        "max_tokens": 400 + 100 * len(jobs),
        "response_format": {"type": "json_object"},
        "usage": {"include": True},
    }
    reply = (post or sender(config))(payload, config.get("api_key", ""))
    try:
        text = reply["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise AIRankError(f"Unexpected AI reply: {str(reply)[:200]}") from exc
    usage = reply.get("usage") or {}
    return parse_results(text, len(jobs)), usage
