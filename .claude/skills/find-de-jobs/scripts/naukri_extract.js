// Run on a Naukri search results page (after it has loaded) with the browser's
// javascript tool. Read-only with respect to Naukri: it only reads the job cards on
// screen and stores them in this tab's sessionStorage under "nk_jobs" (deduped by
// id), so many pages can be collected while each call returns only a short summary.
//
// When done paging, export once in the compact pipe format (fewest tokens):
//     JSON.parse(sessionStorage.getItem("nk_jobs")||"[]").map(j=>[j.id,j.title,j.company,
//       j.company_url.replace('https://www.naukri.com/',''),j.rating,j.experience,j.location,j.posted,
//       j.url.replace('https://www.naukri.com/job-listings-',''),j.created,j.company_site].join(' | ')).join('\n')
// save that text to a .txt file, run `jobs.py ingest-naukri <file>`, then clear with:
//     sessionStorage.removeItem("nk_jobs")
//
// INCLUDE/EXCLUDE mirror config.json's title lists. They are a pre-filter to keep
// the export small, and jobs.py applies the full filters (incl. experience) again.
(() => {
  const INCLUDE = ["data", "etl", "spark", "databricks", "snowflake", "pipeline", "analytics engineer", "bigquery", "airflow", "lakehouse", "elt"];
  const EXCLUDE = ["intern", "trainee", "fresher", "trainer", "faculty", "teacher", "data entry", "sales", "scientist", "analyst",
                   "director", "head of", "vice president", "principal", "manager", "data structures", "java", "full stack", "frontend", "tester", "test engineer", "qa "];
  const t = (el) => (el ? el.innerText.trim() : "");
  const keyword = new URL(location.href).pathname.replace(/^\/|-jobs.*$/g, "").replace(/-/g, " ");
  const cards = [...document.querySelectorAll(".srp-jobtuple-wrapper")];
  const store = JSON.parse(sessionStorage.getItem("nk_jobs") || "[]");
  const seen = new Set(store.map((j) => j.id));
  let kept = 0, dup = 0;
  for (const w of cards) {
    const a = w.querySelector("a.title");
    const title = a ? a.title || t(a) : "";
    const tl = title.toLowerCase();
    if (!INCLUDE.some((x) => tl.includes(x)) || EXCLUDE.some((x) => tl.includes(x))) continue;
    if (seen.has(w.dataset.jobId)) { dup++; continue; }
    // Naukri's own card data (React props): exact refresh time + whether Apply goes to the company site.
    const fk = Object.keys(w).find((k) => k.startsWith("__reactFiber"));
    const tup = (fk && (w[fk]?.return?.memoizedProps?.tuple || w[fk]?.memoizedProps?.tuple)) || {};
    const comp = w.querySelector("a.comp-name");
    const rating = t(w.querySelector(".rating .main-2"));
    const reviews = t(w.querySelector(".review")).replace(/\D/g, "");
    store.push({
      id: w.dataset.jobId,
      title,
      url: a.href.split("?")[0],
      company: comp ? comp.title || t(comp) : "",
      company_url: comp ? comp.href.split("?")[0] : "",
      rating: rating ? `${rating} (${reviews || 0} reviews)` : "",
      experience: t(w.querySelector(".expwdth")),
      location: t(w.querySelector(".locWdth")),
      posted: t(w.querySelector(".job-post-day")),
      created: tup.createdDate ? new Date(tup.createdDate).toISOString().slice(0, 16) : "",
      company_site: tup.companyApplyJob ? "Y" : "",
      keyword,
    });
    seen.add(w.dataset.jobId);
    kept++;
  }
  sessionStorage.setItem("nk_jobs", JSON.stringify(store));
  const range = [...document.querySelectorAll("span,div")].find((e) => /^\d+ - \d+ of \d+$/.test((e.innerText || "").trim()));
  const days = [...document.querySelectorAll(".job-post-day")].map(t);
  return { page: location.pathname, range: range ? range.innerText.trim() : "", cards: cards.length, kept, dup,
           newest: days[0] || "", oldest: days[days.length - 1] || "", total_collected: store.length };
})();
