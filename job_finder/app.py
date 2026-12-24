import csv
import io
import json
from pathlib import Path
from urllib.parse import urlparse

import streamlit as st

from job_finder import ai_rank, cv_agents
from job_finder.learning import job_snapshot, learn, top_features
from job_finder.matching import format_posted, parse_json_field
from job_finder.models import CompanySeed, SearchProfile
from job_finder.profiles import load_profiles, profile_defaults
from job_finder.roles import DEFAULT_POSITIONS, ROLE_FAMILIES, expand_positions
from job_finder.search import run_search
from job_finder.sources import PUBLIC_FEEDS, SOURCE_SHORTCUTS, startup_news
from job_finder.storage import utc_now
from job_finder.storage import Store


st.set_page_config(page_title="Job Finder Agent", page_icon="🔎", layout="wide")
store = Store()
PROFILE_CATALOG = load_profiles()


def _split_terms(value: str) -> list[str]:
    return [item.strip() for item in value.replace("\n", ",").split(",") if item.strip()]


def _load_profile(profile_id: str) -> dict:
    return store.get_setting(f"profile:{profile_id}", profile_defaults(profile_id, PROFILE_CATALOG))


def _company_from_csv(row: dict) -> CompanySeed:
    return CompanySeed(
        name=(row.get("name") or "").strip(),
        platform=(row.get("platform") or "").strip().casefold(),
        slug=(row.get("slug") or "").strip(),
        website=(row.get("website") or "").strip(),
    )


def _safe_url(value: str) -> str:
    parsed = urlparse(value or "")
    return value if parsed.scheme in {"http", "https"} and parsed.netloc else ""


def _rate(row: dict, profile_id: str, label: int, reason: str) -> None:
    store.add_feedback(row["dedupe_key"], profile_id, label, reason, job_snapshot(row))
    store.set_job_state(row["dedupe_key"], "saved" if label > 0 else "dismissed")


def _render_cv(key: str, profile_id: str) -> None:
    cv = store.get_setting(cv_agents.setting_key(key, profile_id))
    if not cv:
        return
    if cv.get("error"):
        st.caption(f"No tailored CV: {cv['error']}")
        return
    path = Path(cv["path"])
    if not path.exists():
        return
    cols = st.columns([2, 3])
    cols[0].download_button("Tailored CV (Word)", path.read_bytes(), file_name=path.name, key=f"cv-{key}",
                            use_container_width=True)
    gaps = cv.get("keywords", {}).get("gaps", [])
    cols[1].caption(("✓ Reviewed, ready to send, details in CVs/notes" if cv.get("ready") else "⚠️ Read it before sending, see CVs/notes")
                    + (f" · not in your CV: {', '.join(gaps[:5])}" if gaps else ""))


def _render_job(row: dict, section: str, profile_id: str = "") -> None:
    sources = parse_json_field(row, "source_names_json", [])
    roles = parse_json_field(row, "matched_roles_json", [])
    skills = parse_json_field(row, "matched_skills_json", [])
    notes = parse_json_field(row, "match_notes_json", [])
    key = row["dedupe_key"]
    score = int(row.get("score", 0) or 0)
    badge = {"worldwide_remote": ":green[🌍 Worldwide remote]", "jordan": ":green[📍 Jordan]",
             "gulf": ":blue[📍 Gulf]", "europe": ":blue[📍 Europe]",
             "remote_unverified": ":orange[Remote, countries unclear]",
             "remote_restricted": ":red[Remote, restricted region]",
             "other": ":gray[Outside your regions]"}.get(row.get("location_bucket", "other"), "")
    url = _safe_url(row.get("apply_url", "")) or _safe_url(row.get("url", ""))
    with st.container(border=True):
        top = st.columns([6, 1])
        top[0].markdown(f"#### {row['title']}")
        top[0].caption(f"**{row['company']}** · {row.get('location') or 'Location not listed'} · "
                       f"{format_posted(row.get('published_at', ''))}")
        color = "green" if score >= 70 else "orange" if score >= 50 else "red"
        top[1].markdown(f"### :{color}[{score}]")
        line = badge
        if row.get("salary"):
            line += f" · 💰 {row['salary']}"
        st.markdown(line)
        if skills:
            st.caption("Your skills in it: " + ", ".join(skills[:8]))

        _render_cv(key, profile_id)

        if section == "search":
            actions = st.columns([2, 1, 1, 1])
            if url:
                actions[0].link_button("Open job ↗", url, type="primary", use_container_width=True)
            if actions[1].button("👍", key=f"up-{key}", use_container_width=True,
                                 help="Save it. Similar jobs rank higher next time."):
                _rate(row, profile_id, 1, st.session_state.get(f"why-{key}", ""))
                st.rerun()
            if actions[2].button("👎", key=f"down-{key}", use_container_width=True,
                                 help="Hide it. Similar jobs rank lower next time."):
                _rate(row, profile_id, -1, st.session_state.get(f"why-{key}", ""))
                st.rerun()
            with actions[3].popover("ⓘ", use_container_width=True, help="Why it matched, and add a note"):
                for note in notes:
                    st.write(f"- {note}")
                st.caption("Found through: " + ", ".join(sources or [row["source"]]))
                st.text_input("Note for 👍/👎 (optional)", key=f"why-{key}",
                              placeholder="e.g. too senior, US only")
        elif section == "saved":
            actions = st.columns([2, 1])
            if url:
                actions[0].link_button("Open job ↗", url, type="primary", use_container_width=True)
            if actions[1].button("Remove", key=f"unsave-{key}", use_container_width=True):
                _rate(row, profile_id, -1, "")
                st.rerun()


def _build_profile(profile_id: str, settings: dict) -> SearchProfile:
    return SearchProfile(
        profile_id=profile_id,
        name=settings["name"],
        target_roles=expand_positions(settings.get("positions", []))
        + [t for t in _split_terms(settings.get("target_roles_text", "")) if t],
        skills=_split_terms(settings.get("skills_text", ", ".join(settings.get("skills", [])))),
        industries=_split_terms(settings.get("industries_text", ", ".join(settings.get("industries", [])))),
        excluded_terms=_split_terms(settings.get("excluded_terms_text", ", ".join(settings.get("excluded_terms", [])))),
        location_priority=[
            "worldwide_remote", "jordan", "gulf", "europe",
            "remote_unverified", "remote_restricted", "other",
        ],
        min_score=float(settings.get("min_score", 40)),
        # From the CV in data/profiles.json; a profile saved before these existed falls back to it.
        degree=str(settings.get("degree") or PROFILE_CATALOG.get(profile_id, {}).get("degree") or ""),
        years_experience=_years(settings.get("years_experience", PROFILE_CATALOG.get(profile_id, {}).get("years_experience"))),
    )


def _years(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def render_sidebar() -> tuple[str, dict, SearchProfile]:
    options = list(PROFILE_CATALOG.keys())
    selected_id = st.sidebar.selectbox(
        "Your CV",
        options,
        format_func=lambda value: PROFILE_CATALOG[value]["name"],
    )
    settings = _load_profile(selected_id)
    settings["name"] = PROFILE_CATALOG[selected_id]["name"]
    min_score = st.sidebar.slider(
        "Only show matches above", 0, 90, int(settings.get("min_score", 40)), 5,
        help="Lower it to see more jobs, raise it to see fewer, closer matches.",
    )
    positions = st.sidebar.multiselect(
        "Positions", list(ROLE_FAMILIES),
        default=[p for p in settings.get("positions", DEFAULT_POSITIONS.get(selected_id, [])) if p in ROLE_FAMILIES],
        key=f"positions-{selected_id}",
        help="Each position also searches the other names employers use for it. Skills come from your CV.",
    )
    settings["positions"] = positions
    with st.sidebar.expander("Advanced (extra titles, skills)"):
        roles = st.text_area("Extra job titles (optional)", value=", ".join(settings.get("extra_titles", [])),
                             height=68, key=f"roles-{selected_id}")
        skills = st.text_area("Skills", value=", ".join(settings.get("skills", [])),
                              height=120, key=f"skills-{selected_id}")
        industries = st.text_area("Industries", value=", ".join(settings.get("industries", [])),
                                  height=68, key=f"industries-{selected_id}")
        exclusions = st.text_area("Hide jobs that mention", value=", ".join(settings.get("excluded_terms", [])),
                                  height=68, key=f"excl-{selected_id}", placeholder="e.g. senior staff, clearance")
    settings["target_roles_text"] = roles
    settings["skills_text"] = skills
    settings["industries_text"] = industries
    settings["excluded_terms_text"] = exclusions
    settings["min_score"] = min_score
    if st.sidebar.button("Save", use_container_width=True):
        settings["extra_titles"] = _split_terms(roles)
        settings["skills"] = _split_terms(skills)
        settings["industries"] = _split_terms(industries)
        settings["excluded_terms"] = _split_terms(exclusions)
        store.set_setting(f"profile:{selected_id}", settings)
        st.sidebar.success("Saved.")
    st.sidebar.caption("Ranked: worldwide remote → Jordan → Gulf → Europe.")
    return selected_id, settings, _build_profile(selected_id, settings)


# Every board is revisited about once a day by rotation, so a fixed batch per search is plenty.
COMPANY_BOARDS_PER_SEARCH = 250


def render_search(profile: SearchProfile) -> None:
    st.title("🔎 Job Finder")
    if st.button("Find jobs", type="primary", use_container_width=True):
        with st.status("Searching job boards… about two minutes at most.", expanded=True) as status:
            line = st.empty()
            summary = run_search(store, profile, company_batch_size=COMPANY_BOARDS_PER_SEARCH, max_results=5,
                                 progress=lambda text: line.write(text))
            for cv in cv_agents.tailor_top(store, store.run_jobs(summary["run_id"]), profile.profile_id,
                                           progress=lambda text: line.write(text)):
                if cv.get("error"):
                    st.caption(f"CV skipped: {cv['error']}")
            status.update(label="Search finished", state="complete")
        st.session_state["last_run_id"] = summary["run_id"]
        st.session_state["last_run_summary"] = summary

    summary = st.session_state.get("last_run_summary")
    run_id = st.session_state.get("last_run_id")
    if not run_id:
        runs = store.list_runs(limit=1)
        if runs:
            run_id = runs[0]["id"]
            summary = {
                "sources": json.loads(runs[0]["source_status_json"] or "[]"),
                "errors": json.loads(runs[0]["errors_json"] or "[]"),
                "new_jobs": runs[0]["fetched_jobs"],
            }

    if run_id:
        jobs = store.run_jobs(run_id)
        if summary:
            failed = sum(1 for item in summary.get("sources", []) if item.get("status") == "error")
            st.caption(f"{len(jobs)} matches · {summary.get('new_jobs', 0)} new listings checked"
                       + (f" · ⚠️ {failed} source(s) failed, see Settings" if failed else ""))
        if not jobs:
            st.info("No good matches this time. Try lowering “Only show matches above” in the sidebar.")
        for row in jobs:
            _render_job(row, "search", profile.profile_id)
    else:
        st.info("Pick your CV on the left, then press **Find jobs**.")


def render_sources(summary_sources: list[dict]) -> None:
    st.subheader("Where jobs come from")
    st.write("Searched automatically: " + ", ".join(sorted(name for name, _f, _i in PUBLIC_FEEDS)) + ".")
    if summary_sources:
        st.caption("Last search:")
        for item in summary_sources:
            icon = "⚠️" if item["status"] == "error" else "✓"
            st.write(f"{icon} **{item['source']}** · {item['detail']}")
    with st.expander("More job sites to check by hand"):
        for label, url, status in SOURCE_SHORTCUTS:
            st.markdown(f"- [{label}]({url}) · {status}")
    render_startup_news()


def render_startup_news() -> None:
    with st.expander("Startups that just raised or launched", expanded=False):
        st.write("Funding and launch news, not job listings. Startups that just raised usually hire next: open their careers page and add their Greenhouse, Lever or Ashby board under Company boards.")
        cached = store.get_setting("startup_news", {})
        if st.button("Refresh startup news"):
            items, errors = startup_news()
            cached = {"fetched_at": utc_now(), "items": items, "errors": errors}
            store.set_setting("startup_news", cached)
        if not cached:
            st.caption("Not fetched yet.")
            return
        st.caption(f"Last refreshed {cached.get('fetched_at', '')[:16].replace('T', ' ')} UTC.")
        for error in cached.get("errors", []):
            st.warning(error)
        for item in cached.get("items", []):
            url = _safe_url(item.get("url", ""))
            title = f"[{item['title']}]({url})" if url else item["title"]
            st.markdown(f"- **{item['source']}** · {title}")
            if item.get("summary"):
                st.caption(item["summary"])


def render_saved(profile_id: str) -> None:
    st.subheader("Saved jobs")
    jobs = store.jobs_by_state("saved")
    if not jobs:
        st.info("Save a recommendation to keep it here.")
    for row in jobs:
        _render_job(row, "saved", profile_id)


def render_company_boards() -> None:
    st.subheader("Company career boards")
    st.write("Add company board slugs to search direct employer listings. The agent checks the least recently searched boards first and revisits each about once a day.")
    st.caption("Greenhouse: the token in boards.greenhouse.io/{token}. Lever: the site name in jobs.lever.co/{site}. Ashby: the name in jobs.ashbyhq.com/{board}.")

    with st.form("add-company"):
        cols = st.columns([2, 1, 2, 2])
        name = cols[0].text_input("Company name")
        platform = cols[1].selectbox("Hiring system", ["greenhouse", "lever", "ashby", "workable", "smartrecruiters", "recruitee", "personio", "teamtailor"])
        slug = cols[2].text_input("Board slug")
        website = cols[3].text_input("Company website (optional)")
        add = st.form_submit_button("Add board")
    if add:
        if not name.strip() or not slug.strip():
            st.error("Enter a company name and board slug.")
        else:
            try:
                store.upsert_company(CompanySeed(name, platform, slug, website))
                st.success(f"Added {name} ({platform}).")
            except ValueError as exc:
                st.error(str(exc))

    st.subheader("Import a batch")
    st.write("Upload a CSV with columns: `name,platform,slug,website`. You can start from the blank template in the project folder.")
    uploaded = st.file_uploader("Company-board CSV", type=["csv"])
    if uploaded is not None and st.button("Import company boards"):
        try:
            rows = csv.DictReader(io.StringIO(uploaded.getvalue().decode("utf-8-sig")))
            seeds = [_company_from_csv(row) for row in rows]
            seeds = [seed for seed in seeds if seed.name and seed.slug]
            added = store.import_companies(seeds)
            st.success(f"Imported {len(seeds)} rows; {added} were new boards.")
        except (UnicodeDecodeError, csv.Error, ValueError) as exc:
            st.error(f"Could not import that CSV: {exc}")

    companies = store.list_companies()
    st.subheader(f"Tracked boards ({len(companies)})")
    if companies:
        st.dataframe(
            [{"Company": c["name"], "Platform": c["platform"], "Board slug": c["slug"], "Last checked": c["last_checked"] or "Never"} for c in companies],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No direct company boards yet. Public job feeds are active; add boards here to search employer career systems directly.")


def _feature_label(feature: str) -> str:
    kind, value = feature.split(":", 1)
    return {"title": "Title has", "company": "Company", "loc": "Location", "src": "Source", "skill": "Skill",
            "level": "Seniority", "why": "Your note", "work": "Work mode"}.get(kind, kind) + f": {value}"


def render_learning(profile: SearchProfile) -> None:
    st.subheader("What it learned from your 👍/👎")
    feedback = store.list_feedback(profile.profile_id)
    model = learn(feedback)
    likes = sum(1 for f in feedback if f["label"] > 0)
    cols = st.columns(3)
    cols[0].metric("Ratings for this profile", len(feedback))
    cols[1].metric("👍 Good fit", likes)
    cols[2].metric("👎 Not for me", len(feedback) - likes)
    st.write("Every 👍 or 👎 on a job teaches the agent. It learns which title words, companies, seniority levels, "
             "locations, skills and words from your notes you like or avoid, and moves similar jobs up or down by up to "
             "25 points. A handful of consistent ratings is enough for a pattern to count.")
    liked, disliked = top_features(model)
    left, right = st.columns(2)
    with left:
        st.subheader("Pushes jobs up")
        for feat, weight in liked or []:
            st.write(f"- {_feature_label(feat)} ({weight:+.2f})")
        if not liked:
            st.caption("Rate a few jobs 👍 to see patterns here.")
    with right:
        st.subheader("Pushes jobs down")
        for feat, weight in disliked or []:
            st.write(f"- {_feature_label(feat)} ({weight:+.2f})")
        if not disliked:
            st.caption("Rate a few jobs 👎 to see patterns here.")

    with st.expander(f"Your ratings ({len(feedback)})", expanded=False):
        for item in feedback[:200]:
            snap = item["snapshot"]
            row = st.columns([6, 1])
            mark = "👍" if item["label"] > 0 else "👎"
            reason = f" — “{item['reason']}”" if item["reason"] else ""
            row[0].write(f"{mark} **{snap.get('title', '')}** · {snap.get('company', '')}{reason}")
            if row[1].button("Undo", key=f"undo-{item['id']}"):
                store.remove_feedback(item["dedupe_key"], profile.profile_id)
                store.set_job_state(item["dedupe_key"], "unseen")
                st.rerun()



def render_ai_settings() -> None:
    config = ai_rank.load_config()
    st.write("AI scores the top jobs of each search and tailors your CV for the best ones. The final score is 40% rules "
             "and learning, 60% AI. Scores are cached until your ratings or profile change. Without AI, everything "
             "else keeps working.")
    if ai_rank.is_ready(config):
        source = "your Claude plan" if ai_rank.uses_claude(config) else "OpenRouter"
        st.success(f"AI is on · {ai_rank.active_model(config)} through {source}")
    elif ai_rank.uses_claude(config) and not ai_rank.find_claude():
        st.info("AI is off: Claude Code is not installed on this computer. Install it from claude.com/claude-code, "
                "run `claude` once and sign in.")
    else:
        st.info("AI is off.")
    with st.form("ai-settings"):
        providers = {"claude": "My Claude plan (Claude Code, no extra bill)", "openrouter": "OpenRouter (API key, paid per use)"}
        provider = st.radio("AI model from", list(providers), format_func=providers.get,
                            index=0 if ai_rank.uses_claude(config) else 1)
        models = list(dict.fromkeys(["sonnet", "opus", "haiku", config.get("claude_model") or ai_rank.DEFAULT_CLAUDE_MODEL]))
        claude_model = st.selectbox("Claude model", models, index=models.index(config.get("claude_model") or "sonnet"),
                                    help="Used with your Claude plan. Each search counts toward the plan's usage limits.")
        top_n = st.slider("Jobs sent to the AI per search", 5, 40, int(config.get("top_n", ai_rank.DEFAULT_TOP_N)), 5)
        tailor_top = st.slider("Matches that get a tailored CV per search", 0, 5,
                               int(config.get("tailor_top", ai_rank.DEFAULT_TAILOR_TOP)),
                               help="Needs data/cv/master.json. Your CV, without name and contact details, is sent to "
                                    "the model. Files are saved in the CVs folder. 0 turns it off.")
        enabled = st.checkbox("Use AI", value=bool(config.get("enabled", True)))
        with st.expander("OpenRouter only"):
            key = st.text_input("OpenRouter API key", type="password", placeholder="sk-or-...",
                                help="Saved only on this computer in data/openrouter.json (git-ignored). "
                                     "Leave empty to keep the current key.")
            model_name = st.text_input("OpenRouter model", value=config.get("model", ai_rank.DEFAULT_MODEL))
        cols = st.columns(2)
        save = cols[0].form_submit_button("Save AI settings", use_container_width=True)
        remove = cols[1].form_submit_button("Remove saved OpenRouter key", use_container_width=True)
    if save:
        ai_rank.save_config(api_key=key if key.strip() else None, model=model_name, top_n=top_n, enabled=enabled,
                            tailor_top=tailor_top, provider=provider, claude_model=claude_model)
        st.success("Saved. The next search will use these settings.")
        st.rerun()
    if remove:
        ai_rank.save_config(api_key="")
        st.success("Saved key removed.")
        st.rerun()


def render_history() -> None:
    st.subheader("Search history")
    runs = store.list_runs()
    if not runs:
        st.info("Search runs will appear here.")
        return
    for run in runs:
        with st.expander(f"Run #{run['id']} · {run['started_at']} · {run['profile_id']}"):
            st.write(f"Company boards checked: {run['companies_checked']}")
            st.write(f"New listings collected: {run['fetched_jobs']}")
            st.write(f"Recommendations: {run['recommendations']}")
            for item in json.loads(run["source_status_json"] or "[]"):
                st.write(f"- {item['source']}: {item['status']} — {item['detail']}")
            for error in json.loads(run["errors_json"] or "[]"):
                st.warning(error)


def render_settings(profile: SearchProfile) -> None:
    runs = store.list_runs(limit=1)
    last_sources = json.loads(runs[0]["source_status_json"] or "[]") if runs else []
    learning, ai, sources, boards, history = st.tabs(
        ["Learning", "AI", "Sources", "Company boards", "History"]
    )
    with learning:
        render_learning(profile)
    with ai:
        render_ai_settings()
    with sources:
        render_sources(last_sources)
    with boards:
        render_company_boards()
    with history:
        render_history()


def main() -> None:
    profile_id, _settings, profile = render_sidebar()
    matches_tab, saved_tab, settings_tab = st.tabs(["Matches", "Saved", "Settings"])
    with matches_tab:
        render_search(profile)
    with saved_tab:
        render_saved(profile_id)
    with settings_tab:
        render_settings(profile)


if __name__ == "__main__":
    main()
