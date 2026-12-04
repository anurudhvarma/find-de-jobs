---
name: find-de-jobs
description: Find the newest Data Engineering job postings on LinkedIn and Naukri (posted within the last hour to 7 days) that match the user's configured experience band, screen out consultancy/staffing-agency and spam postings, keep a running CSV tracker (jobs.csv), and record the user's applicant position when they apply. Use when the user asks to find, refresh or list new data engineering jobs, check LinkedIn/Naukri, update the job tracker, says they applied to a job, or asks how early they applied.
---

# Find fresh Data Engineering jobs (LinkedIn + Naukri)

Goal: surface **legitimate** data engineering roles that fit the user's **experience band** as soon as they are posted, so the user can apply early. Keep every job in `jobs.csv` in the project root, and record how early the user applied.

## Files (all inside this skill folder)

- `scripts/jobs.py` — one script with subcommands: `fetch` (LinkedIn), `fill-details`, `ingest-naukri`, `rescore`, `set-status`, `mark-applied`, `stats`, `export`. It can run from any folder: `jobs.csv` and `jobs_shortlist.xlsx` always live in the project that owns this skill. This lets the skill be linked as a user-level skill and driven by other skills (e.g. a job-pipeline skill).
- `scripts/naukri_extract.js` — read-only snippet for a Naukri **search results** page.
- `scripts/naukri_detail.js` — read-only snippet for a single Naukri **job** page (full description and applicant count).
- `config.json` (git-ignored; copy from `config.example.json`) — keywords, locations, experience band, title include/exclude words, allow/blocklists, Naukri search URLs.
- `candidate_profile.md` — the user's experience and stack, used to judge fit.

**Filtering policy (set by the user):** filter by role type (title words) and **years of experience** only. **Never drop a job because of a skills or tech-stack mismatch.** Mention gaps instead ("BigQuery: new for you").

## 1. LinkedIn (script, no login)

```
python .claude/skills/find-de-jobs/scripts/jobs.py fetch --window 24h
```
Windows: `1h`, `6h`, `12h`, `24h`, `3d`, `7d` (use `7d` for a first or backfill run, in the background). The script searches newest first, fetches each job's description and applicant count, drops jobs outside the experience band, scores legitimacy, and prints JSON of the **new** jobs. If `stopped_early_rate_limit` is true, tell the user and don't retry straight away. Jobs saved without details can be completed later, without searching again, freshest first:
```
python .claude/skills/find-de-jobs/scripts/jobs.py fill-details --limit 60
```
This also removes rows outside the experience band (only rows still at `status=new`).

## 2. Naukri (built-in browser, read-only)

Naukri's API requires a captcha. **Never try to bypass it.** Read Naukri only through the built-in browser (the user is signed in there), and **never click Apply or change anything on their account**.

1. Clear the store first: `sessionStorage.removeItem("nk_jobs")` (run it on any naukri.com page).
2. For each URL in `config.naukri.search_urls` × `config.naukri.keywords`, fill `{kw}` (spaces → hyphens) and `{days}` (1 for daily checks, 7 for backfill), then navigate. Use `browser_batch` with navigate + javascript pairs, and prefix the snippet with `await new Promise(r=>setTimeout(r,2500));` so the cards have loaded.
3. Run the contents of `scripts/naukri_extract.js`. It saves matching cards into sessionStorage and returns only a summary (`kept`, `newest`, `oldest`, `total_collected`). Page 2+ adds `-2`, `-3` after the slug (`data-engineer-jobs-in-<city>-2?...`). Stop paging when `oldest` is past the window or after `max_pages_per_search`.
4. Export once with the one-liner in the snippet's header (compact ` | ` lines), write that text to the scratchpad as `naukri_<date>.txt`, then run:
   ```
   python .claude/skills/find-de-jobs/scripts/jobs.py ingest-naukri <scratchpad>/naukri_<date>.txt
   ```
   **Don't run `ingest-naukri` while a LinkedIn `fetch` is still running.** Both rewrite `jobs.csv`, so the last one to finish would overwrite the other's rows.
5. Search cards carry no description. For each **new** Naukri job that survives the filters and looks promising, open its `job_url`, run `naukri_detail.js`, and ingest the results the same way. This fills in the full description, applicants, industry and rating, and re-scores legitimacy.

`jobPostType=1` already hides Naukri's "Consultant Jobs", but agencies still post as "companies". Watch for "MNC Client", "Payroll: <agency>", "add relevant profiles" and face-to-face drives (the script flags these).

## 3. Verify legitimacy (you, after the script)

`legit_score` / `legit_verdict` / `legit_flags` are heuristics. For new jobs with verdict `likely_legit` or `verify`:
- Is the hiring company the **actual employer**? Unnamed "MNC client", "payroll of X" or vendor language means an agency.
- Use web search to check that the company's own careers site lists the role (or similar), that it has a real website and LinkedIn page, and that there are no scam reports. On Naukri, an AmbitionBox rating with many reviews is a good sign.
- Red flags: any fee, WhatsApp/Telegram or free-mail contacts, "send CV to" a personal email, salary far above market, a vague company identity.

Update the row: set `legit_verdict` to `verified` or `agency/spam`, with a one-line reason in `notes`. Add repeat agencies to `company_blocklist` and genuine repeat employers to `company_allowlist` in `config.json`.

## 4. Report

Show a table, newest first: source, title, company, posted, experience asked, applicants, verdict, link. Lead with **verified jobs posted in the last few hours with few applicants**; those are "apply now". Say how many were dropped (title, experience, agency) and how many are LinkedIn vs Naukri. Note stack gaps briefly; they never disqualify a job.

## 5. Recording an application and the user's applicant position

Do this **only after the user says they have actually submitted the application.** Never before, and never on their behalf.

- LinkedIn: `python .claude/skills/find-de-jobs/scripts/jobs.py mark-applied li_<id>` fetches the live applicant count.
- Naukri: open the job page in the built-in browser, run `naukri_detail.js`, take `applicants`, then
  `python .claude/skills/find-de-jobs/scripts/jobs.py mark-applied nk_<id> --applicants "<text>"`.
- If they applied earlier than now, add `--applied-at "YYYY-MM-DD HH:MM"`.

This sets `status=applied`, `applied_at`, `applicants_at_apply`, `apply_position` (`#46`, `≤25`, `>100`), `hours_after_posting` and the applicant band in `earliness`: **0-10, 10-50, 50-100, 100+**. The count is read after applying, so it includes the user. Never skip or filter jobs because they already have many applicants. The band is only for the user's own information.

When the user asks where they stand, run `python .claude/skills/find-de-jobs/scripts/jobs.py stats` and show its summary as is: a count per band, the share applied within the first 50, the median hours after posting, and a list of applications.

Band mapping for rounded counts: Naukri "Less than 10" → 0-10; "10+" → 10-50; "50+" → 50-100; "100+" → 100+. LinkedIn "Be among the first 25" → 10-50 (could be lower); "Over 200" → 100+.

Caveats to mention when relevant: LinkedIn's count for jobs that apply on the company's site counts clicks on Apply, not submitted applications. Platforms also round counts ("Over 200", "50+"), so the position is a bound in those cases, not an exact rank.

## 6. Shortlist workbook (LinkedIn and Naukri sheets)

```
python .claude/skills/find-de-jobs/scripts/jobs.py fill-details --shortlist 15 --limit 40
python .claude/skills/find-de-jobs/scripts/jobs.py export --top 15
```
The first command re-reads the current LinkedIn top 15 for the poster and live applicant counts. The second writes `jobs_shortlist.xlsx` with a **LinkedIn** and a **Naukri** sheet: the top N each (freshest first, legitimate, not reposted, max 2 per company), followed by an "Applied / closed" section. Columns:
- `Posting date`; `First posted` (Naukri's original date from the job ID, so refreshed reposts stand out)
- Poster name and profile (LinkedIn, when public)
- Contact email and phone (**only** if written in the posting; never look up or guess private contact details)
- Clickable links, your status and your applicant band

The workbook is regenerated from `jobs.csv`, so the user's edits belong in the CSV. If either file is open in Excel, writing fails; ask the user to close it.

## 7. Status updates from other skills

`python .../jobs.py set-status <status> <job_id…> [--note "..."]` with statuses `to_apply`, `in_progress`, `skipped`, `interviewing`, `rejected`, `offer` or `withdrawn`. It won't overwrite an `applied` row unless `--force` is given. A pipeline uses it when the user picks a job, starts applying, or skips one. Recording an application always goes through `mark-applied`, so the band is captured.

## CSV

Keyed by `job_id` (`li_…` / `nk_…`). The script refreshes its own columns each run. It never overwrites `status`, `applied_at`, `applicants_at_apply`, `apply_position`, `hours_after_posting`, `earliness` or `notes`, except via `mark-applied`. New rows start as `status=new`. Other statuses: `to_apply`, `skipped`, `interview`, `rejected`. If the CSV is open in Excel, the script can't write it; ask the user to close it.

## Limits to be honest about

- LinkedIn is read through public logged-out pages. Their terms discourage automated access, so run only a few times a day. Results can differ slightly from what the user sees when signed in.
- Naukri times are coarse ("Just now", "Few hours ago", "1 day ago"), so `posted_at_est` is approximate.
- "Posted X ago" can be a **repost**. Naukri recruiters "refresh" postings, so "Just now" can sit next to "100+" applicants. The script flags 100+ applicants within 1 hour, or 200+ within 6 hours, as likely reposts. Rank those below genuinely new posts.
- After editing `company_blocklist` or scoring rules, run `jobs.py rescore` to apply them to existing rows. Blocklisted rows still at `status=new` are removed.
