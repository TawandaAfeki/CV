import re
import html
from typing import Iterable

import httpx
from app.config import ADZUNA_APP_ID, ADZUNA_APP_KEY

STOPWORDS = {
    "and", "or", "the", "a", "an", "of", "for", "to", "in", "with", "senior",
    "junior", "lead", "principal", "staff", "i", "ii", "iii", "analyst", "specialist",
    "manager", "associate", "consultant", "engineer", "developer"
}
REMOTE_TERMS = ("remote", "work from home", "distributed", "anywhere")
GLOBAL_TERMS = ("worldwide", "anywhere", "global", "all countries", "africa", "south africa")


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-zA-Z][a-zA-Z0-9+#.]{1,}", (text or "").lower()))


def _clean_list(values: Iterable[str] | None) -> list[str]:
    return [str(v).strip() for v in (values or []) if str(v).strip()]


def _is_remote(job: dict) -> bool:
    value = f"{job.get('work_arrangement', '')} {job.get('location', '')} {job.get('description', '')[:1200]}".lower()
    return any(term in value for term in REMOTE_TERMS)


def _location_is_eligible(job: dict, preferred_locations: list[str]) -> bool:
    """Reject clearly incompatible non-remote locations, but don't claim unknown remote eligibility."""
    if not preferred_locations:
        return True
    location = (job.get("location") or "").lower().strip()
    wanted = [x.lower() for x in preferred_locations]
    if any(x in location for x in wanted):
        return True
    if _is_remote(job):
        # Remote listings with explicit global/African/SA eligibility are acceptable.
        if any(term in location for term in GLOBAL_TERMS):
            return True
        # Generic 'Remote' listings do not specify candidate restrictions. Keep them, but don't
        # treat them as confirmed location matches in the ranking score.
        if location in {"remote", "anywhere", "worldwide", "global"}:
            return True
        # A remote listing that names a different country/region is likely restricted there.
        return False
    # On-site/hybrid jobs in a clearly different location should not be shown as local matches.
    return False


def _arrangement_is_eligible(job: dict, preferred: list[str]) -> bool:
    if not preferred:
        return True
    arrangement = (job.get("work_arrangement") or "").lower()
    if not arrangement:
        # Don't reject an unknown arrangement based on missing source metadata.
        return True
    return any(p.lower() in arrangement for p in preferred)


def _employment_is_eligible(job: dict, preferred: list[str]) -> bool:
    if not preferred:
        return True
    kind = (job.get("employment_type") or "").lower()
    if not kind:
        return True
    aliases = {
        "permanent": ("permanent", "full-time", "full time", "employee"),
        "contract": ("contract", "contractor", "freelance", "temporary"),
        "part-time": ("part-time", "part time"),
        "internship": ("intern", "internship"),
    }
    return any(any(alias in kind for alias in aliases.get(p.lower(), (p.lower(),))) for p in preferred)


def filter_jobs(jobs: list[dict], prefs: dict) -> list[dict]:
    locations = _clean_list(prefs.get("locations"))
    arrangements = _clean_list(prefs.get("work_arrangements"))
    employment_types = _clean_list(prefs.get("employment_types"))
    return [j for j in jobs if _location_is_eligible(j, locations)
            and _arrangement_is_eligible(j, arrangements)
            and _employment_is_eligible(j, employment_types)]


def score_job(job: dict, profile: dict, prefs: dict):
    """Conservative explainable score. Missing data cannot create a high score."""
    job_text = html.unescape(re.sub(r"<[^>]+>", " ", job.get("description", "")))
    job_words = tokens(f"{job.get('title', '')} {job_text}")
    target_titles = _clean_list(prefs.get("job_titles"))
    profile_skills = _clean_list(profile.get("skills"))
    profile_text = " ".join([
        profile.get("headline", ""), profile.get("professional_summary", ""),
        " ".join(profile_skills),
        " ".join(_clean_list(profile.get("certifications"))),
    ])
    profile_words = tokens(profile_text)

    # Require meaningful title overlap. Generic seniority and role words are ignored.
    title_words = tokens(job.get("title", "")) - STOPWORDS
    target_sets = [tokens(t) - STOPWORDS for t in target_titles]
    title_ratios = [len(title_words & target) / max(1, len(target)) for target in target_sets if target]
    title_fit = max(title_ratios, default=0.0)

    matched = [s for s in profile_skills if tokens(s) and tokens(s).issubset(job_words)]
    missing = [s for s in profile_skills if s not in matched]
    skill_fit = len(matched) / max(1, len(profile_skills)) if profile_skills else 0.0
    profile_fit = len((profile_words - STOPWORDS) & (job_words - STOPWORDS)) / max(1, len(profile_words - STOPWORDS)) if profile_words else 0.0

    # Location fit is deliberately not awarded for an unspecified generic remote listing.
    locs = [x.lower() for x in _clean_list(prefs.get("locations"))]
    location = (job.get("location") or "").lower()
    location_fit = 1.0 if not locs or any(x in location for x in locs) else 0.5 if _is_remote(job) and any(t in location for t in GLOBAL_TERMS) else 0.0

    score = 45 * min(title_fit, 1.0) + 35 * skill_fit + 15 * min(profile_fit, 1.0) + 5 * location_fit
    score = round(min(100.0, score), 1)
    # A weak title fit must not masquerade as a strong role match.
    if title_fit < 0.34:
        score = min(score, 49.0)
    elif title_fit < 0.5:
        score = min(score, 64.0)
    return score, matched[:20], missing[:20]


async def collect_jobs(prefs: dict) -> list[dict]:
    titles = _clean_list(prefs.get("job_titles")) or ["Data Analyst"]
    locations = _clean_list(prefs.get("locations")) or ["South Africa"]
    jobs: list[dict] = []
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        if ADZUNA_APP_ID and ADZUNA_APP_KEY:
            for title in titles[:5]:
                for location in locations[:3]:
                    try:
                        r = await client.get(
                            "https://api.adzuna.com/v1/api/jobs/za/search/1",
                            params={"app_id": ADZUNA_APP_ID, "app_key": ADZUNA_APP_KEY,
                                    "results_per_page": 50, "what": title, "where": location},
                        )
                        r.raise_for_status()
                        for x in r.json().get("results", []):
                            jobs.append({"source": "Adzuna", "external_id": str(x.get("id", "")),
                                "title": x.get("title", ""), "company": (x.get("company") or {}).get("display_name", ""),
                                "location": (x.get("location") or {}).get("display_name", ""),
                                "description": x.get("description", ""), "url": x.get("redirect_url", ""),
                                "work_arrangement": "", "employment_type": x.get("contract_type", "") or x.get("contract_time", "")})
                    except httpx.HTTPError:
                        continue
        # These APIs are global remote sources. Their candidate-location restrictions are
        # filtered after collection rather than assuming every remote role accepts everyone.
        try:
            r = await client.get("https://remotive.com/api/remote-jobs", params={"search": titles[0]})
            r.raise_for_status()
            for x in r.json().get("jobs", [])[:60]:
                jobs.append({"source": "Remotive", "external_id": str(x.get("id", "")),
                    "title": x.get("title", ""), "company": x.get("company_name", ""),
                    "location": x.get("candidate_required_location", "Remote"), "description": x.get("description", ""),
                    "url": x.get("url", ""), "work_arrangement": "Remote", "employment_type": x.get("job_type", "")})
        except httpx.HTTPError:
            pass
        try:
            r = await client.get("https://jobicy.com/api/v2/remote-jobs", params={"count": 50, "tag": titles[0]})
            r.raise_for_status()
            for x in r.json().get("jobs", []):
                jobs.append({"source": "Jobicy", "external_id": str(x.get("id", "")),
                    "title": x.get("jobTitle", ""), "company": x.get("companyName", ""),
                    "location": x.get("jobGeo", "Remote"), "description": x.get("jobDescription", ""),
                    "url": x.get("url", ""), "work_arrangement": "Remote", "employment_type": x.get("jobType", "")})
        except httpx.HTTPError:
            pass
    unique = []
    seen = set()
    for job in jobs:
        key = (job["source"], job["external_id"] or job["url"])
        if job["url"] and key not in seen:
            seen.add(key)
            unique.append(job)
    return filter_jobs(unique, prefs)
