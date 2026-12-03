// Run on a single Naukri job page (naukri.com/job-listings-...). Read-only.
// Returns one job object with full description, applicant count and industry,
// in the same shape `jobs.py ingest-naukri` accepts (wrap it in a list).
(() => {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const stat = (label) => {
    const el = qa('[class*="jhc__stat"]').find((e) => e.innerText.trim().startsWith(label));
    return el ? el.innerText.replace(label, "").replace(":", "").trim() : "";
  };
  const detail = (label) => {
    const el = qa('[class*="other-details"] [class*="details"], [class*="styles_details"]').find((e) => e.innerText.trim().startsWith(label));
    return el ? el.innerText.replace(label, "").replace(":", "").trim() : "";
  };
  const id = (location.pathname.match(/-(\d{9,})$/) || [])[1] || "";
  const compA = qa('a[href*="-jobs-careers-"]')[0];
  const ratingTxt = qa('a[href*="ambitionbox.com/reviews"]').map((e) => e.innerText).join(" ").replace(/\s+/g, " ");
  const rm = ratingTxt.match(/([\d.]+)\D*?([\d,]+)\s*Reviews/i);
  return {
    id,
    url: location.href.split("?")[0],
    title: (q("h1") || {}).innerText || "",
    company: compA ? compA.innerText.replace(/Careers/i, "").trim() : "",
    company_url: compA ? compA.href.split("?")[0] : "",
    rating: rm ? `${rm[1]} (${rm[2].replace(/,/g, "")} reviews)` : "",
    experience: (q('[class*="jhc__exp__"]') || {}).innerText || "",
    salary: (q('[class*="jhc__salary"]') || {}).innerText || "",
    location: (q('[class*="jhc__location"]') || {}).innerText || "",
    posted: stat("Posted"),
    applicants: stat("Applicants"),
    openings: stat("Openings"),
    industry: detail("Industry Type"),
    employment_type: detail("Employment Type"),
    description: ((q('[class*="dang-inner-html"]') || {}).innerText || "").trim(),
  };
})();
