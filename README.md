# Job Finder Agent

A local-first job search assistant for AI and ML roles. It gathers listings from many public sources, scores them against your profile, learns from your 👍 / 👎, and shows at most five matches per search.

![Job Finder showing ranked matches](docs/screenshot.png)

*The companies and jobs in this screenshot are made up.*

## Features

- **Many sources, one list.** 16 job feeds and boards, plus a starter list of more than 500 company career boards. Duplicate listings are merged.
- **Explained scores.** Each match shows which titles, skills and location rules produced its score.
- **Learns from feedback.** Every rating, and any note you add, moves similar jobs up or down by up to 25 points. This runs locally and needs no AI service.
- **Optional AI re-rank.** Claude re-scores the shortlist and gives a short reason, through [Claude Code](https://claude.com/claude-code) and your own Claude plan, with no API key. [OpenRouter](https://openrouter.ai/) works too. Results are cached, so an unchanged search is not scored twice.
- **Tailors your CV.** For the top matches, one AI agent rewrites your CV for the posting and a second one reviews it. Code checks every claim against your real CV, so nothing is invented, and saves an ATS-safe Word file.
- **Tracks your applications.** An Excel sheet lists each job you were given, its CV, its status and any reply.
- **Cleans up after itself.** Each search first deletes listings older than 60 days. Jobs you saved or rated are kept.
- **Realistic filtering.** Drops stale posts, roles that are too senior, and remote jobs limited to countries you can't work from.
- **Private by default.** Your profile, ratings, API key and job history stay in a git-ignored `data/` folder.

It does not apply to jobs or send messages for you.

## How it works

```mermaid
flowchart TD
    A[Job feeds and<br>startup boards] --> C[(SQLite)]
    B[Company<br>career boards] --> C
    C --> D[Rule score<br>role, skills, location]
    D --> E[Learned adjustment<br>from your ratings]
    E --> F{AI set up?}
    F -- yes --> G[LLM re-rank<br>of the top 20]
    F -- no --> H[Top 5 matches]
    G --> H
    H -- 👍 / 👎 --> E
```

With the AI step on, the final score is 40% rules and learning, 60% AI fit.

| File | Role |
| --- | --- |
| `job_finder/app.py` | Streamlit interface |
| `job_finder/search.py` | Runs a search from fetching to final list |
| `job_finder/sources.py` | Adapters for feeds and career boards |
| `job_finder/matching.py` | Rule-based scoring and filters |
| `job_finder/learning.py` | Learns feature weights from ratings |
| `job_finder/ai_rank.py` | Optional LLM re-rank |
| `job_finder/cv_agents.py` | CV tailor and reviewer agents |
| `job_finder/cv_rules/` | The rules both agents follow |
| `job_finder/cv_builder.py` | CV fact check, ATS check and Word output |
| `job_finder/job_tracker.py` | Excel job tracker |
| `job_finder/storage.py` | SQLite storage |

## Getting started

You need Python 3.10 or newer. Run these commands from the project folder.

**1. Create your profile**

```powershell
mkdir data
copy profiles.example.json data\profiles.json
```

Edit `data/profiles.json` with your own roles, skills, degree and years of experience. Skills can also be changed in the app.

**2. Start the app**

On Windows, double-click `run.bat`. It creates a virtual environment, installs the requirements and opens the app. To do it by hand:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m streamlit run job_finder/app.py
```

**3. Search**

Pick your profile and positions in the sidebar, then press **Find jobs**.

**4. Turn on AI (optional)**

Install [Claude Code](https://claude.com/claude-code), run `claude` once and sign in. The app finds it and uses Sonnet. Its use counts toward your Claude plan's limits. To pay per use instead, choose OpenRouter under **Settings → AI** and add a key, or set the `OPENROUTER_API_KEY` environment variable. When AI is on, your profile, recent ratings and the shortlisted jobs are sent to the model you chose.

**5. Turn on CV tailoring (optional)**

```powershell
mkdir data\cv
copy master_cv.example.json data\cv\master.json
```

Put every true fact from your CV in `data/cv/master.json`. With the AI step on, each search then writes a tailored CV for the top 3 matches to `CVs/`, named after the company and role. A note in `CVs/notes/` lists what the posting asks for and your CV lacks. Change the number, or set it to 0, under **Settings → AI**. Your CV text is sent to the model without your name and contact details. `data/` and `CVs/` are git-ignored.

The same workflow is available to Claude Code as the `tailor-cv` skill in `.claude/skills/`.

## Tracking applications

`CVs/Job_Tracker.xlsx` has one row per job: when it was found, company, role, location, status, date you applied, reply, link and CV. Change the status in Excel, or use the command:

```powershell
python job_finder\job_tracker.py add --company "Acme" --title "ML Engineer" --location "Remote" --url "https://example.com/job"
python job_finder\job_tracker.py set --company "Acme" --status Applied
```

The Claude Code skill `track-jobs` in `.claude/skills/` does this for every job Claude reports, and can check your email for replies if you connect it. The app itself does not add its matches to the sheet.

## Adapting it

The location rules are written for a junior to mid-level candidate based in Jordan: worldwide remote and Jordan first, then the Gulf, then Europe. To change that, edit the location rules in `job_finder/matching.py` and the prompt in `job_finder/ai_rank.py`.

You can add company boards in the app or import a CSV that follows `companies.example.csv`. Supported platforms are Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee, Personio and Teamtailor.

## Tests

The tests run offline with fake responses:

```powershell
python tests\test_ats_adapters.py .
python tests\test_cleanup.py .
python tests\test_cv.py .
python tests\test_learning.py .
python tests\test_new_sources.py .
python tests\test_ranking.py .
python tests\test_tracker.py .
```

`tests/live_check.py` calls the real sources, and `tests/live_ai_check.py` runs a real search that uses the AI you set up.

## Source terms

This is a personal project and is not affiliated with any of the sites it reads. Some sites limit automated access. Y Combinator's [terms](https://www.ycombinator.com/legal/), for example, prohibit scraping. Check each site's terms before using its adapter, and remove any you don't have permission to use from `PUBLIC_FEEDS` in `job_finder/sources.py`.
