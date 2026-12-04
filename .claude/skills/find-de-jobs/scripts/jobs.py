"""
Job tracker for fresh Data Engineering roles (LinkedIn + Naukri).

Subcommands (run from the project root so jobs.csv lands there):

  fetch            Pull LinkedIn public (logged-out) search results, newest first,
                   fetch details, filter by experience, score legitimacy, upsert CSV.
                     python jobs.py fetch --window 24h
  ingest-naukri    Merge Naukri jobs extracted in the browser (JSON file produced
                   by naukri_extract.js / naukri_detail.js) into the CSV.
                     python jobs.py ingest-naukri path/to/naukri.json
  mark-applied     Record that YOU have applied, and capture your applicant
                   position. LinkedIn: the count is fetched live. Naukri: pass the
                   count read from the job page with --applicants.
                     python jobs.py mark-applied li_<job_id>
                     python jobs.py mark-applied nk_<job_id> --applicants "Less than 10"
  stats            Summary of how early you have been applying.

No login is used for LinkedIn and requests are paced. Naukri is only read via the
user's normal browser session (its API demands a captcha, which we never bypass).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

SKILL_DIR = Path(__file__).resolve().parent.parent  # resolves links, so this is the real skill folder
PROJECT_ROOT = SKILL_DIR.parents[2]                 # <project>/.claude/skills/find-de-jobs -> <project>
LI_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LI_DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
WINDOWS = {"1h": 3600, "6h": 21600, "12h": 43200, "24h": 86400, "3d": 259200, "7d": 604800}

SCRIPT_COLS = [
    "job_id", "source", "title", "company", "company_url", "company_rating", "location",
    "workplace", "experience_required", "posted_at_est", "posted_relative", "first_seen",
    "last_seen", "applicants", "seniority", "employment_type", "industries", "salary",
    "skills_tags", "search_keyword", "job_url", "original_posted_date", "apply_type",
    "company_apply_url", "posted_by", "posted_by_profile", "contact_email", "contact_phone", "legit_score", "legit_verdict", "legit_flags",
    "description",
]
# Never overwritten by fetch/ingest; only by mark-applied or by hand.
USER_COLS = [
    "status", "applied_at", "applicants_at_apply", "apply_position", "hours_after_posting",
    "earliness", "notes",
]
ALL_COLS = SCRIPT_COLS + USER_COLS
NOW = lambda: datetime.now().strftime("%Y-%m-%d %H:%M")  # noqa: E731


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def clean(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()


def load_cfg(path: str | None) -> dict:
    p = Path(path) if path else SKILL_DIR / "config.json"
    if not path and not p.exists():
        p = SKILL_DIR / "config.example.json"
        log("config.json not found - using config.example.json (copy it to config.json and edit).")
    return json.loads(p.read_text(encoding="utf-8"))


def csv_path_from(cfg, override=None) -> Path:
    """--csv is relative to the current folder; config's csv_path is relative to the
    project that owns this skill. The skill can then be linked as a user-level skill
    and run from any folder (e.g. by a job-pipeline skill) without scattering jobs.csv files."""
    if override:
        return Path(override).resolve()
    p = Path(cfg.get("csv_path", "jobs.csv"))
    return p if p.is_absolute() else PROJECT_ROOT / p


# ------------------------------------------------------------------ CSV
def load_csv(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = {}
        for r in csv.DictReader(f):
            if not r.get("job_id"):
                continue
            # migrate rows from the first version (bare LinkedIn ids)
            if r["job_id"].isdigit():
                r["job_id"], r["source"] = "li_" + r["job_id"], "linkedin"
            rows[r["job_id"]] = r
        return rows


def save_csv(path: Path, rows: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows.values(), key=lambda r: (r.get("posted_at_est") or r.get("first_seen") or ""), reverse=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=ALL_COLS, extrasaction="ignore")
        w.writeheader()
        for r in ordered:
            w.writerow({k: r.get(k, "") for k in ALL_COLS})
    try:
        tmp.replace(path)
    except PermissionError:
        sys.exit(f"Could not write {path} — close it in Excel and re-run.")


def upsert(existing: dict, job: dict) -> bool:
    """Merge script-owned fields; keep user-owned fields. Returns True if new."""
    old = existing.get(job["job_id"], {})
    merged = {**old, **{k: v for k, v in job.items() if k in SCRIPT_COLS and v not in ("", None)}}
    merged["legit_flags"] = job.get("legit_flags", "")
    merged["first_seen"] = old.get("first_seen") or NOW()
    merged["last_seen"] = NOW()
    if not old.get("posted_at_est") and job.get("posted_at_est"):
        merged["posted_at_est"] = job["posted_at_est"]
    elif old.get("posted_at_est"):
        merged["posted_at_est"] = old["posted_at_est"]  # first estimate is the most accurate
    if not old:
        merged["status"] = "new"
    existing[job["job_id"]] = merged
    return not old


# ------------------------------------------------------------------ time parsing
def rel_to_timedelta(text: str) -> timedelta | None:
    t = (text or "").lower()
    if "just now" in t or "today" in t:
        return timedelta(0)
    if "few hours" in t:
        return timedelta(hours=3)
    m = re.search(r"(\d+)\+?\s*(second|minute|hour|day|week|month)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return {"second": timedelta(seconds=n), "minute": timedelta(minutes=n), "hour": timedelta(hours=n),
            "day": timedelta(days=n), "week": timedelta(weeks=n), "month": timedelta(days=30 * n)}[unit]


def est_posted(rel: str) -> str:
    d = rel_to_timedelta(rel)
    return (datetime.now() - d).strftime("%Y-%m-%d %H:%M") if d is not None else ""


def utc_to_local(iso: str) -> str:
    """'2026-12-03T05:28' (UTC) -> local 'YYYY-MM-DD HH:MM'."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso[:16]).replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def naukri_id_date(job_id: str) -> str:
    """Naukri job ids start with the ORIGINAL posting date as DDMMYY (e.g. 150126... = 2026-01-15).
    Refreshed jobs keep the old id, so this exposes reposts."""
    m = re.match(r"(?:nk_)?(\d{2})(\d{2})(\d{2})\d{6}$", job_id or "")
    if not m:
        return ""
    try:
        return datetime(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1))).strftime("%Y-%m-%d")
    except ValueError:
        return ""


# ------------------------------------------------------------------ experience filter
EXP_RANGE = re.compile(r"(\d{1,2})\s*(?:\+\s*)?(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years|yrs|yr)", re.I)
EXP_MIN = re.compile(r"(?:minimum|min\.?|at least|atleast)?\s*(\d{1,2})\s*\+?\s*(?:\+|plus)?\s*(?:years|yrs)", re.I)


def parse_experience(text: str) -> tuple[int | None, int | None]:
    """Best-effort (min, max) years from a posting. Uses the first explicit range,
    else the largest 'N+ years' mention near 'experience'."""
    if not text:
        return None, None
    m = EXP_RANGE.search(text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b <= 40:
            return a, b
    mins = []
    for m in EXP_MIN.finditer(text):
        window = text[max(0, m.start() - 60): m.end() + 60].lower()
        if "experience" in window or "exp" in window:
            n = int(m.group(1))
            if n <= 25:
                mins.append(n)
    return (max(mins), None) if mins else (None, None)


def experience_ok(lo, hi, cfg) -> bool:
    e = cfg.get("experience", {})
    if lo is not None and lo > e.get("max_min_years", 6):
        return False
    if hi is not None and hi < e.get("min_max_years", 3):
        return False
    return True


# ------------------------------------------------------------------ legitimacy
AGENCY_NAME_RE = re.compile(
    r"\b(staffing|recruit\w*|talent|manpower|placement\w*|hr\s+(services|solutions)|"
    r"consultan(cy|cies|ts)|consulting\s+services|headhunt\w*|workforce|outsourc\w*|resourcing|hiring\s+partner)\b", re.I)
DESC_RED_FLAGS = {
    r"\b(c2c|corp[\s-]*to[\s-]*corp|c2h|contract[\s-]*to[\s-]*hire)\b": "contract/C2C language",
    r"\b(our|for (a|an|one of our|our)|leading|reputed|top|mnc)\s+(mnc\s+)?client\b": "hiring 'for a client'",
    r"\bpayroll\s*:": "payroll of a third party",
    r"\bon behalf of\b": "hiring on behalf of someone",
    r"\bthird[\s-]*party\b": "third-party mention",
    r"\badd relevant profiles\b|\bsubmit profiles\b|\bvendors?\b": "vendor/sourcing language",
    r"\b(whats\s*app|telegram)\b": "WhatsApp/Telegram contact",
    r"[\w.+-]+@(gmail|yahoo|hotmail|outlook|rediffmail)\.com": "free-mail contact address",
    r"(?<![\d.])(\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)": "phone number in posting",
    r"\b(registration|training|processing|security)\s+(fee|charge|deposit)\b": "asks for a fee",
    r"\b(share|send|forward|mail)\s+(your\s+)?(updated\s+)?(cv|resume|profile)s?\s+(to|at|on)\b": "send-CV-to-email instruction",
    r"\bbench\b": "bench/sales language",
    r"\bmultiple (clients|openings across)\b": "multiple clients",
    r"\burgent(ly)?\s+(hiring|requirement|opening)\b": "urgent-hiring wording",
    r"\bface\s*to\s*face\b.*\b(drive|interview)\b|\bwalk[\s-]*in\b": "mass hiring drive / walk-in",
}


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\d.])(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


def extract_contacts(job: dict) -> None:
    """Only contact details the posting itself publishes (no lookups or guessing)."""
    desc = job.get("description", "") or ""
    emails = sorted({e.rstrip(".") for e in EMAIL_RE.findall(desc)})
    phones = sorted({re.sub(r"[\s-]", "", p) for p in PHONE_RE.findall(desc)})
    if emails:
        job["contact_email"] = "; ".join(emails)
    if phones:
        job["contact_phone"] = "; ".join(phones)


def score_legitimacy(job: dict, cfg) -> None:
    extract_contacts(job)
    flags, score = [], 70
    company = job.get("company", "")
    cl = company.lower()
    desc = job.get("description", "") or ""
    allow = [x.lower() for x in cfg.get("company_allowlist", []) if x]
    block = [x.lower() for x in cfg.get("company_blocklist", []) if x]

    if any(b in cl for b in block):
        flags.append("company on your blocklist"); score -= 60
    if any(a in cl for a in allow):
        flags.append("company on your allowlist"); score += 25
    if re.search(r"staffing|recruit", job.get("industries", "") or "", re.I):
        flags.append("industry = Staffing/Recruitment"); score -= 35
    if AGENCY_NAME_RE.search(company) or AGENCY_NAME_RE.search(job.get("company_url", "").replace("-", " ")):
        flags.append("agency-style company name"); score -= 25
    if not job.get("company_url"):
        flags.append("no company page linked"); score -= 20
    rating = job.get("company_rating", "")
    if job.get("source") == "naukri":
        m = re.search(r"\(([\d,]+) reviews\)", rating)
        reviews = int(m.group(1).replace(",", "")) if m else 0
        if reviews >= 500:
            score += 10
        elif reviews < 20:
            flags.append("few/no AmbitionBox reviews"); score -= 10
    if desc:
        for pat, label in DESC_RED_FLAGS.items():
            if re.search(pat, desc, re.I):
                flags.append(label); score -= 10
        if len(desc) < 600 and job.get("source") == "linkedin":
            flags.append("very short description"); score -= 10
    else:
        flags.append("description not fetched")
    n, kind = parse_applicants(job.get("applicants", ""))
    age = rel_to_timedelta(job.get("posted_relative", ""))
    age = timedelta(days=9) if age is None else age
    if job.get("source") == "naukri":
        orig = job.get("original_posted_date") or naukri_id_date(job.get("job_id", ""))
        seen = (job.get("posted_at_est") or NOW())[:10]
        if orig and (datetime.strptime(seen, "%Y-%m-%d") - datetime.strptime(orig, "%Y-%m-%d")).days > 3:
            flags.append(f"refreshed repost - first posted {orig}")
    elif n is not None and kind != "at_most" and n >= 200 and age <= timedelta(hours=6):
        flags.append(f"'{job['applicants']}' yet posted '{job['posted_relative']}' - likely a repost")

    score = max(0, min(100, score))
    job["legit_score"] = score
    job["legit_verdict"] = "likely_legit" if score >= 65 else ("verify" if score >= 40 else "likely_agency_or_spam")
    job["legit_flags"] = "; ".join(flags)


def title_ok(title: str, cfg) -> bool:
    t = title.lower()
    inc = [x.lower() for x in cfg.get("title_must_include_any", [])]
    exc = [x.lower() for x in cfg.get("title_exclude_any", [])]
    return (not inc or any(w in t for w in inc)) and not any(w in t for w in exc)


def blocked(company: str, cfg) -> bool:
    return cfg.get("drop_blocklisted", True) and any(
        b and b.lower() in company.lower() for b in cfg.get("company_blocklist", []))


# ------------------------------------------------------------------ LinkedIn
class RateLimited(Exception):
    pass


def http_get(session, url, cfg) -> str | None:
    for attempt in range(3):
        try:
            r = session.get(url, headers=HEADERS, timeout=20)
        except requests.RequestException as e:
            log(f"  network error {e!r}; retrying"); time.sleep(5 * (attempt + 1)); continue
        if r.status_code == 200:
            return r.text
        if r.status_code == 429:
            log(f"  429 rate-limited; waiting {30 * (attempt + 1)}s"); time.sleep(30 * (attempt + 1)); continue
        if r.status_code in (400, 404, 410):
            return None
        log(f"  HTTP {r.status_code}"); time.sleep(5)
    raise RateLimited(url)


def pause(cfg):
    lo, hi = cfg.get("delay_seconds", [1.5, 3.5])
    time.sleep(random.uniform(lo, hi))


def li_search(session, cfg, keyword, loc_spec, window_s, max_pages):
    if isinstance(loc_spec, str):
        loc_spec = {"location": loc_spec}
    params = {"keywords": keyword, "location": loc_spec["location"], "f_TPR": f"r{window_s}", "sortBy": "DD"}
    li = cfg.get("linkedin", {})
    for key, param in (("experience_levels", "f_E"), ("workplace_types", "f_WT"), ("job_types", "f_JT")):
        val = loc_spec.get(key, li.get(key))
        if val:
            params[param] = ",".join(str(x) for x in val)
    for page in range(max_pages):
        params["start"] = page * 25
        html = http_get(session, f"{LI_SEARCH}?{urlencode(params)}", cfg)
        pause(cfg)
        if not html or not html.strip():
            break
        cards = BeautifulSoup(html, "html.parser").select("div.base-search-card, div.job-search-card")
        if not cards:
            break
        for c in cards:
            urn = c.get("data-entity-urn", "")
            jid = urn.rsplit(":", 1)[-1] if urn else ""
            if not jid:
                continue
            sel = lambda s: c.select_one(s)  # noqa: E731
            comp_a = sel("h4.base-search-card__subtitle a")
            t = sel("time")
            rel = clean(t.get_text()) if t else ""
            yield {
                "job_id": f"li_{jid}", "source": "linkedin",
                "title": clean(sel("h3.base-search-card__title").get_text()) if sel("h3.base-search-card__title") else "",
                "company": clean(sel("h4.base-search-card__subtitle").get_text()) if sel("h4.base-search-card__subtitle") else "",
                "company_url": comp_a.get("href", "").split("?")[0] if comp_a else "",
                "location": clean(sel(".job-search-card__location").get_text()) if sel(".job-search-card__location") else "",
                "posted_relative": rel, "posted_at_est": est_posted(rel),
                "salary": clean(sel(".job-search-card__salary-info").get_text()) if sel(".job-search-card__salary-info") else "",
                "job_url": f"https://www.linkedin.com/jobs/view/{jid}/", "search_keyword": keyword,
                "_age": d if (d := rel_to_timedelta(rel)) is not None else timedelta(days=99),
            }
        if len(cards) < 10:
            break


def li_details(session, cfg, li_id: str) -> dict:
    html = http_get(session, LI_DETAIL.format(job_id=li_id.removeprefix("li_")), cfg)
    pause(cfg)
    if not html:
        return {}
    s = BeautifulSoup(html, "html.parser")
    out = {}
    desc = s.select_one(".description__text .show-more-less-html__markup") or s.select_one(".description__text")
    if desc:
        for el in desc.find_all(["br", "li", "p"]):
            el.insert_before("\n")
        out["description"] = re.sub(r"\n\s*\n+", "\n", desc.get_text()).strip()
    app = s.select_one(".num-applicants__caption") or s.select_one(".num-applicants__figure")
    out["applicants"] = clean(app.get_text()) if app else ""
    for item in s.select(".description__job-criteria-item"):
        h = clean(item.select_one("h3").get_text()).lower() if item.select_one("h3") else ""
        v = clean(item.select_one("span").get_text()) if item.select_one("span") else ""
        k = {"seniority level": "seniority", "employment type": "employment_type", "industries": "industries"}.get(h)
        if k:
            out[k] = v
    comp = s.select_one(".topcard__org-name-link")
    if comp and comp.get("href"):
        out["company_url"] = comp["href"].split("?")[0]
    sal = s.select_one(".compensation__salary")
    if sal:
        out["salary"] = clean(sal.get_text())
    poster = s.select_one(".message-the-recruiter")
    if poster:
        name = poster.select_one(".base-main-card__title")
        sub = poster.select_one(".base-main-card__subtitle")
        link = poster.select_one("a.base-card__full-link")
        out["posted_by"] = clean(name.get_text()) + (f" ({clean(sub.get_text())})" if sub else "") if name else ""
        out["posted_by_profile"] = link["href"].split("?")[0] if link and link.get("href") else ""
    rel = s.select_one(".posted-time-ago__text")
    if rel:
        out["posted_relative"] = clean(rel.get_text())
    return out


def cmd_fetch(args):
    cfg = load_cfg(args.config)
    window = args.window or cfg.get("time_window", "24h")
    max_pages = args.max_pages or cfg.get("max_pages_per_search", 3)
    path = csv_path_from(cfg, args.csv)
    existing = load_csv(path)
    session = requests.Session()
    found, stopped, dropped = {}, False, {"title": 0, "experience": 0, "blocklist": 0}

    try:
        for kw in cfg["keywords"]:
            for loc in cfg["linkedin"]["locations"]:
                log(f"search: '{kw}' in {loc if isinstance(loc, str) else loc['location']} (last {window})")
                for card in li_search(session, cfg, kw, loc, WINDOWS[window], max_pages):
                    if card["job_id"] in found:
                        continue
                    if not title_ok(card["title"], cfg):
                        dropped["title"] += 1; continue
                    if blocked(card["company"], cfg):
                        dropped["blocklist"] += 1; continue
                    found[card["job_id"]] = card
    except RateLimited:
        stopped = True
        log("Rate limited during search; continuing with what was collected.")

    queue = sorted(found.values(), key=lambda j: j["_age"])
    kept, new_ids = [], []
    for i, job in enumerate(queue, 1):
        old = existing.get(job["job_id"], {})
        if old.get("description"):
            for k in ("description", "applicants", "seniority", "employment_type", "industries"):
                job.setdefault(k, old.get(k, ""))
        elif not args.no_details and not stopped:
            log(f"details {i}/{len(queue)}: {job['title']} @ {job['company']}")
            try:
                for k, v in li_details(session, cfg, job["job_id"]).items():
                    if v:
                        job[k] = v
            except RateLimited:
                stopped = True
                log("Rate limited while fetching details; saving progress.")
        lo, hi = parse_experience(job.get("description", ""))
        if lo is not None:
            job["experience_required"] = f"{lo}-{hi} yrs" if hi is not None else f"{lo}+ yrs"
        if not experience_ok(lo, hi, cfg):
            dropped["experience"] += 1
            continue
        score_legitimacy(job, cfg)
        if upsert(existing, job):
            new_ids.append(job["job_id"])
        kept.append(job)

    save_csv(path, existing)
    print_summary(path, existing, new_ids, extra={"window": window, "matched": len(kept),
                                                   "dropped": dropped, "stopped_early_rate_limit": stopped})


def cmd_fill_details(args):
    """Fetch missing LinkedIn details (freshest first) without re-searching.
    Rows that turn out to be outside the experience band are removed (unless the
    user has already set a status other than 'new')."""
    cfg = load_cfg(args.config)
    path = csv_path_from(cfg, args.csv)
    rows = load_csv(path)
    refreshed: set[str] = set()

    def next_jobs():
        if args.shortlist:  # (re)fetch the current LinkedIn top-N until all of them are fresh
            while len(refreshed) < args.limit:
                top, _ = shortlist(list(rows.values()), "linkedin", args.shortlist)
                pending = [r for r in top if r["job_id"] not in refreshed and r["job_id"] in rows]
                if not pending:
                    return
                yield pending[0]
        else:
            yield from sorted([r for r in rows.values() if r.get("source") == "linkedin" and not r.get("description")],
                              key=lambda r: r.get("posted_at_est", ""), reverse=True)[: args.limit]

    session, done, removed = requests.Session(), 0, []
    for r in next_jobs():
        refreshed.add(r["job_id"])
        log(f"details: {r['title']} @ {r['company']}")
        try:
            det = li_details(session, cfg, r["job_id"])
        except RateLimited:
            log("Rate limited; saving progress.")
            break
        r.update({k: v for k, v in det.items() if v})
        done += 1
        lo, hi = parse_experience(r.get("description", ""))
        if lo is not None:
            r["experience_required"] = f"{lo}-{hi} yrs" if hi is not None else f"{lo}+ yrs"
        if not experience_ok(lo, hi, cfg) and r.get("status", "new") == "new":
            removed.append(f"{r['title']} @ {r['company']} ({r['experience_required']})")
            del rows[r["job_id"]]
            continue
        score_legitimacy(r, cfg)
        if done % 10 == 0:
            save_csv(path, rows)
    save_csv(path, rows)
    left = sum(1 for r in rows.values() if r.get("source") == "linkedin" and not r.get("description"))
    print(json.dumps({"filled": done, "removed_for_experience": removed, "still_missing": left}, indent=2, ensure_ascii=False))


def cmd_rescore(args):
    """Re-apply config (blocklist, scoring) to every row. Blocklisted rows still at
    status 'new' are removed."""
    cfg = load_cfg(args.config)
    path = csv_path_from(cfg, args.csv)
    rows = load_csv(path)
    removed = []
    for jid, r in list(rows.items()):
        if blocked(r.get("company", ""), cfg) and r.get("status", "new") == "new":
            removed.append(f"{r['title']} @ {r['company']}")
            del rows[jid]
            continue
        score_legitimacy(r, cfg)
    save_csv(path, rows)
    print(json.dumps({"rescored": len(rows), "removed_blocklisted": removed}, indent=2, ensure_ascii=False))


# ------------------------------------------------------------------ Naukri
def cmd_ingest_naukri(args):
    cfg = load_cfg(args.config)
    path = csv_path_from(cfg, args.csv)
    existing = load_csv(path)
    text = Path(args.json_file).read_text(encoding="utf-8-sig")
    if text.lstrip().startswith(("[", "{")):
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("jobs", [data])
    else:  # compact pipe export: id | title | company | company slug | rating | exp | location | posted | url slug
        data = []
        for line in text.splitlines():
            p = [x.strip() for x in line.split(" | ")]
            if len(p) < 9:
                continue
            data.append({"id": p[0], "title": p[1], "company": p[2],
                         "company_url": "https://www.naukri.com/" + p[3], "rating": p[4],
                         "experience": p[5], "location": p[6], "posted": p[7],
                         "url": "https://www.naukri.com/job-listings-" + p[8],
                         "created": p[9] if len(p) > 9 else "",
                         "company_site": p[10] if len(p) > 10 else ""})
    new_ids, dropped = [], {"title": 0, "experience": 0, "blocklist": 0}
    for raw in data:
        jid = "nk_" + str(raw["id"]).removeprefix("nk_")
        old = existing.get(jid, {})
        job = {
            "job_id": jid, "source": "naukri",
            "title": clean(raw.get("title")) or old.get("title", ""),
            "company": clean(raw.get("company")) or old.get("company", ""),
            "company_url": raw.get("company_url", "") or old.get("company_url", ""),
            "company_rating": clean(raw.get("rating")),
            "location": clean(raw.get("location")) or old.get("location", ""),
            "experience_required": clean(raw.get("experience")) or old.get("experience_required", ""),
            "posted_relative": clean(raw.get("posted")),
            "applicants": clean(raw.get("applicants")),
            "salary": clean(raw.get("salary")),
            "skills_tags": clean(raw.get("tags")),
            "industries": clean(raw.get("industry")),
            "job_url": raw.get("url", "") or old.get("job_url", ""),
            "search_keyword": raw.get("keyword", ""),
            "description": (raw.get("description") or "").strip() or old.get("description", ""),
        }
        job["posted_at_est"] = utc_to_local(raw.get("created", "")) or est_posted(job["posted_relative"])
        job["original_posted_date"] = naukri_id_date(jid)
        if raw.get("company_site") or raw.get("company_apply_url"):
            job["apply_type"] = "company site"
        elif raw.get("created") or raw.get("company_site") == "":
            job["apply_type"] = job.get("apply_type") or old.get("apply_type") or "naukri"
        job["company_apply_url"] = raw.get("company_apply_url", "") or old.get("company_apply_url", "")
        if not job["company_rating"]:
            job["company_rating"] = old.get("company_rating", "")
        if not title_ok(job["title"], cfg):
            dropped["title"] += 1; continue
        if blocked(job["company"], cfg):
            dropped["blocklist"] += 1; continue
        lo, hi = parse_experience(job["experience_required"] or job["description"])
        if not experience_ok(lo, hi, cfg):
            dropped["experience"] += 1; continue
        score_legitimacy(job, cfg)
        if upsert(existing, job):
            new_ids.append(jid)
    save_csv(path, existing)
    print_summary(path, existing, new_ids, extra={"ingested": len(data), "dropped": dropped})


# ------------------------------------------------------------------ apply position
def parse_applicants(text: str) -> tuple[int | None, str]:
    """Return (number, kind) where kind is exact | at_most | more_than."""
    t = (text or "").lower().replace(",", "")
    m = re.search(r"(?:first|less than|fewer than|under)\s*(\d+)", t)
    if m:
        return int(m.group(1)), "at_most"
    m = re.search(r"(?:over|more than)\s*(\d+)|(\d+)\s*\+", t)
    if m:
        return int(m.group(1) or m.group(2)), "more_than"
    m = re.search(r"(\d+)", t)
    if m:
        return int(m.group(1)), "exact"
    return None, ""


BANDS = ["0-10", "10-50", "50-100", "100+"]


def earliness_label(n, kind) -> str:
    """Applicant band the user landed in, read AFTER they applied (so the count includes them).
    exact 46 -> 10-50 | 'less than 10' -> 0-10 | 'first 25' (LinkedIn) -> 10-50 (could be lower)
    '50+' (Naukri, shown until it reaches 100+) -> 50-100 | '100+' / 'over 200' -> 100+"""
    if n is None:
        return "unknown"
    if kind == "more_than":
        return "100+" if n >= 100 else ("50-100" if n >= 50 else "10-50")
    if n <= 10:
        return "0-10"
    if n <= 50:
        return "10-50"
    if n <= 100:
        return "50-100"
    return "100+"


def cmd_mark_applied(args):
    cfg = load_cfg(args.config)
    path = csv_path_from(cfg, args.csv)
    rows = load_csv(path)
    jid = args.job_id if args.job_id[:3] in ("li_", "nk_") else (
        f"li_{args.job_id}" if f"li_{args.job_id}" in rows else f"nk_{args.job_id}")
    if jid not in rows:
        sys.exit(f"{args.job_id} is not in {path}")
    r = rows[jid]
    applicants = args.applicants
    if applicants is None and r.get("source") == "linkedin":
        applicants = li_details(requests.Session(), cfg, jid).get("applicants", "")
    if not applicants:
        sys.exit("No applicant count. For Naukri, read 'Applicants:' on the job page and pass --applicants.")
    n, kind = parse_applicants(applicants)
    applied_at = args.applied_at or NOW()
    r["status"] = "applied"
    r["applied_at"] = applied_at
    r["applicants_at_apply"] = applicants
    r["apply_position"] = {"exact": f"#{n}", "at_most": f"≤{n}", "more_than": f">{n}"}.get(kind, "?")
    r["earliness"] = earliness_label(n, kind)
    if r.get("posted_at_est"):
        try:
            h = (datetime.strptime(applied_at, "%Y-%m-%d %H:%M")
                 - datetime.strptime(r["posted_at_est"], "%Y-%m-%d %H:%M")).total_seconds() / 3600
            r["hours_after_posting"] = f"{max(h, 0):.1f}"
        except ValueError:
            pass
    save_csv(path, rows)
    print(json.dumps({k: r.get(k, "") for k in ("job_id", "title", "company", "applied_at", "applicants_at_apply",
                                                  "apply_position", "earliness", "hours_after_posting")},
                     indent=2, ensure_ascii=False))


def cmd_set_status(args):
    """Update status (and optionally append a note) for one or more jobs, e.g. when a
    pipeline picks them (to_apply), starts one (in_progress) or skips one (skipped)."""
    cfg = load_cfg(args.config)
    path = csv_path_from(cfg, args.csv)
    rows = load_csv(path)
    done, missing = [], []
    for raw in args.job_ids:
        jid = raw if raw[:3] in ("li_", "nk_") else (f"li_{raw}" if f"li_{raw}" in rows else f"nk_{raw}")
        if jid not in rows:
            missing.append(raw)
            continue
        if rows[jid].get("status") == "applied" and args.status != "applied" and not args.force:
            missing.append(f"{raw} (already applied; use --force)")
            continue
        rows[jid]["status"] = args.status
        if args.note:
            rows[jid]["notes"] = "; ".join(x for x in (rows[jid].get("notes", ""), args.note) if x)
        done.append(jid)
    save_csv(path, rows)
    print(json.dumps({"updated": done, "not_updated": missing, "status": args.status}, indent=2))


def cmd_stats(args):
    cfg = load_cfg(args.config)
    rows = [r for r in load_csv(csv_path_from(cfg, args.csv)).values() if r.get("status") == "applied"]
    if not rows:
        print("No applications recorded yet."); return
    for r in rows:  # recompute so older rows use the current bands
        r["earliness"] = earliness_label(*parse_applicants(r.get("applicants_at_apply", "")))
    total = len(rows)
    counts = {b: sum(1 for r in rows if r["earliness"] == b) for b in BANDS + ["unknown"]}
    hours = sorted(float(r["hours_after_posting"]) for r in rows if r.get("hours_after_posting"))

    print(f"WHERE YOU STOOD WHEN YOU APPLIED  ({total} application{'s' if total != 1 else ''})\n")
    print("Applicants at apply time   Jobs   Share")
    for b in BANDS + (["unknown"] if counts["unknown"] else []):
        c = counts[b]
        bar = "#" * round(20 * c / total)
        print(f"  {b:<24} {c:>4}   {100 * c / total:>4.0f}%  {bar}")
    early = counts["0-10"] + counts["10-50"]
    print(f"\nAmong the first 50 applicants: {early} of {total} ({100 * early / total:.0f}%)")
    if hours:
        print(f"Median time from posting to your application: {hours[len(hours) // 2]:.1f} h")
    print("\nAll applications (newest first):")
    print(f"  {'applied':<17} {'band':<7} {'count seen':<22} {'role @ company'}")
    for r in sorted(rows, key=lambda r: r.get("applied_at", ""), reverse=True):
        print(f"  {r.get('applied_at', ''):<17} {r['earliness']:<7} {r.get('applicants_at_apply', '')[:22]:<22} "
              f"{r.get('title', '')[:40]} @ {r.get('company', '')[:25]}  [{r.get('source', '')}]")


# ------------------------------------------------------------------ shortlist workbook
SHEET_COLS = [
    ("Rank", None, 6), ("Posting date", "_posting_date", 13), ("First posted", "_first_posted", 13),
    ("Posted (est. time)", "posted_at_est", 17), ("Posted", "posted_relative", 13),
    ("Title", "title", 38), ("Company", "company", 24), ("Location", "location", 24),
    ("Experience", "experience_required", 11), ("Applicants", "applicants", 18),
    ("Verdict", "legit_verdict", 14), ("Score", "legit_score", 7), ("Flags", "legit_flags", 40),
    ("Posted by", "posted_by", 24), ("Poster profile", "posted_by_profile", 30),
    ("Contact email", "contact_email", 26), ("Contact phone", "contact_phone", 16),
    ("Job link", "job_url", 40), ("Company apply link", "company_apply_url", 30),
    ("Status", "status", 10), ("Applied at", "applied_at", 16), ("Your band", "earliness", 10),
    ("Description", "description", 80),
]


def shortlist(rows, source, top):
    """Freshest, legitimate, not-reposted jobs first. Applied jobs are always kept on the sheet."""
    def ok(r):
        return (r.get("source") == source and r.get("legit_verdict") not in ("likely_agency_or_spam", "agency/spam")
                and r.get("status", "new") in ("new", "to_apply", "")
                and "repost" not in r.get("legit_flags", ""))
    cands = sorted((r for r in rows if ok(r)),
                   key=lambda r: (r.get("posted_at_est", ""), bool(r.get("description")), int(r.get("legit_score") or 0)),
                   reverse=True)
    applied = [r for r in rows if r.get("source") == source and r.get("status") not in ("new", "to_apply", "")]
    picked, per_company = [], {}
    for r in cands:  # at most 2 per company so one employer can't fill the list
        key = r.get("company", "").strip().lower()
        if per_company.get(key, 0) < 2:
            picked.append(r)
            per_company[key] = per_company.get(key, 0) + 1
        if len(picked) == top:
            break
    return picked, applied


def cmd_export(args):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    cfg = load_cfg(args.config)
    rows = list(load_csv(csv_path_from(cfg, args.csv)).values())
    out = Path(args.out) if args.out else csv_path_from(cfg, args.csv).with_name("jobs_shortlist.xlsx")
    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F4E78")
    sep_fill = PatternFill("solid", fgColor="D9E1F2")
    summary = {}
    for source, name in (("linkedin", "LinkedIn"), ("naukri", "Naukri")):
        top, applied = shortlist(rows, source, args.top)
        summary[name] = {"shortlisted": len(top), "applied_or_closed": len(applied)}
        ws = wb.create_sheet(name)
        ws.append([c[0] for c in SHEET_COLS])
        for i, (_, _, w) in enumerate(SHEET_COLS, 1):
            cell = ws.cell(row=1, column=i)
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), head_fill
            ws.column_dimensions[cell.column_letter].width = w
        ws.freeze_panes = "E2"

        def add(r, rank):
            r = dict(r)
            # Posting date: LinkedIn card date (or estimate); Naukri latest (re)post time.
            r["_posting_date"] = (r.get("posted_date") or r.get("posted_at_est", ""))[:10]
            # First posted: Naukri ids encode the original date; differs when the job was refreshed.
            r["_first_posted"] = r.get("original_posted_date") or naukri_id_date(r.get("job_id", "")) or r["_posting_date"]
            vals = [rank] + [(r.get(k, "") or "")[:1500] if k == "description" else r.get(k, "") for _, k, _ in SHEET_COLS[1:]]
            ws.append(vals)
            for i, (_, k, _) in enumerate(SHEET_COLS, 1):
                c = ws.cell(row=ws.max_row, column=i)
                c.alignment = Alignment(vertical="top", wrap_text=k in ("description", "legit_flags", "title"))
                if k in ("job_url", "posted_by_profile", "company_apply_url") and str(c.value).startswith("http"):
                    c.hyperlink, c.font = c.value, Font(color="0563C1", underline="single")

        for n, r in enumerate(top, 1):
            add(r, n)
        if applied:
            ws.append([])
            ws.append(["Applied / closed"])
            ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
            for c in range(1, len(SHEET_COLS) + 1):
                ws.cell(row=ws.max_row, column=c).fill = sep_fill
            for r in sorted(applied, key=lambda r: r.get("applied_at", ""), reverse=True):
                add(r, "")
        ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(SHEET_COLS)).column_letter}{1 + len(top)}"
    try:
        wb.save(out)
    except PermissionError:
        sys.exit(f"Could not write {out} - close it in Excel and re-run.")
    print(json.dumps({"workbook": str(out), **summary}, indent=2))


# ------------------------------------------------------------------ output
def print_summary(path, rows, new_ids, extra):
    out = {"csv": str(path), **extra, "new_this_run": len(new_ids), "total_in_csv": len(rows),
           "new_jobs": [{k: rows[j].get(k, "") for k in (
               "job_id", "source", "title", "company", "location", "experience_required", "posted_relative",
               "applicants", "legit_score", "legit_verdict", "legit_flags", "job_url")} for j in new_ids]}
    print(json.dumps(out, indent=2, ensure_ascii=False))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--csv")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--window", choices=list(WINDOWS))
    f.add_argument("--max-pages", type=int)
    f.add_argument("--no-details", action="store_true")
    fd = sub.add_parser("fill-details")
    fd.add_argument("--limit", type=int, default=60)
    fd.add_argument("--shortlist", type=int, help="refresh details (poster, applicants) for the LinkedIn top-N instead")
    sub.add_parser("rescore")
    n = sub.add_parser("ingest-naukri")
    n.add_argument("json_file")
    m = sub.add_parser("mark-applied")
    m.add_argument("job_id")
    m.add_argument("--applicants", help="applicant count text as shown on the job page, read AFTER applying")
    m.add_argument("--applied-at", help="'YYYY-MM-DD HH:MM' if you applied earlier than now")
    ss = sub.add_parser("set-status")
    ss.add_argument("status", choices=["new", "to_apply", "in_progress", "skipped", "applied", "interviewing", "rejected", "offer", "withdrawn"])
    ss.add_argument("job_ids", nargs="+")
    ss.add_argument("--note")
    ss.add_argument("--force", action="store_true")
    sub.add_parser("stats")
    ex = sub.add_parser("export")
    ex.add_argument("--top", type=int, default=15)
    ex.add_argument("--out")
    args = ap.parse_args()
    {"fetch": cmd_fetch, "fill-details": cmd_fill_details, "rescore": cmd_rescore, "ingest-naukri": cmd_ingest_naukri, "mark-applied": cmd_mark_applied, "export": cmd_export, "set-status": cmd_set_status,
     "stats": cmd_stats}[args.cmd](args)


if __name__ == "__main__":
    main()
