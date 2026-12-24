---
name: tailor-cv
description: Tailor the user's CV to a specific job posting and have a second agent review it for truth and ATS safety. Use whenever a job is found, recommended or reported to the user, and when they ask for a CV for a posting.
---

# Tailor a CV to a job posting

Two agents and one checker. The tailor writes, `cv_builder.py` checks facts and layout, and a separate reviewer approves. Do this for every job you report, without being asked.

Run both agents on Sonnet (`model: "sonnet"` in the Agent tool), because both need judgement. Use Haiku only for a simple side task, such as copying a posting's text to a file.

In this repository the script is `job_finder/cv_builder.py`, `tailor.md` and `reviewer.md` are in `job_finder/cv_rules/`, the facts are in `data/cv/master.json` and output goes to `CVs/`. All CV data is private: never commit it or paste it into a public place.

1. **Save the posting** as plain text, from the real page. If you cannot read the full posting, say so and skip the CV. Do not tailor from a title or a summary.
2. **Tailor.** Run `python job_finder/cv_builder.py show --master <master> --profile <ai_engineer or medical_imaging_ml>`. Start an agent with the rules in `tailor.md`, that output and the posting. Save its JSON as `draft.json`.
3. **Check.** Run `... check --master <master> --draft draft.json --job posting.txt`. Send any `problems`, and any keyword under `add` that matters, back to the tailor. Repeat until there are none.
4. **Review.** Start a second, separate agent with the rules in `reviewer.md`, the `show` output, the draft and the posting. Save its JSON as `review.json`. If it says `fix`, send the issues to the tailor, then check and review again. Stop after two review rounds. `unsupported` points hold the CV back; `weak` and `ats` wording points that are left become suggestions in the notes.
5. **Build.** Run `... build --master <master> --draft draft.json --job posting.txt --review review.json --company <c> --title <t> --url <u> --out <folder>`. It writes the .docx, named after the person, company and role, straight into that folder, and a note in its `notes/` subfolder.
6. **Report** next to the job: the file, whether it is ready or needs a read, and the gaps the posting asks for that the CV does not have.

Never edit the master CV to make a draft pass. Only the user adds facts to it.
