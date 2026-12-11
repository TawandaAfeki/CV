import html
import logging
import re
from typing import Iterable

import httpx
from app.config import ADZUNA_APP_ID, ADZUNA_APP_KEY

logger = logging.getLogger(__name__)

# These are grammatical filler words only. Occupational words are deliberately retained.
STOPWORDS = {
    "and", "or", "the", "a", "an", "of", "for", "to", "in", "with", "at",
    "by", "from", "on", "as", "is", "are", "be", "this", "that", "you",
    "your", "our", "their", "we", "will", "can", "may", "must", "should",
    "including", "such", "other", "all", "any", "per", "etc",
}
REMOTE_TERMS = ("remote", "work from home", "distributed", "anywhere")
GLOBAL_TERMS = (
    "worldwide", "anywhere", "global", "all countries", "africa",
    "south africa", "emea",
)
LOCAL_TERMS = ("south africa", "johannesburg", "gauteng", "cape town", "durban", "pretoria")

def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z0-9+#.]{1,}", (text or "").lower()))

def _clean_list(values: Iterable[str] | None) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        values = values.splitlines()
    return [str(v).strip() for v in values if str(v).strip()]

def _normalise(value):
    if isinstance(value, list):
        value = " ".join(str(item) for item in value if item)
    elif value is None:
        value = ""
    else:
        value = str(value)

    return re.sub(r"\s+", " ", value.lower()).strip()

def _job_text(job: dict) -> str:
    description = html.unescape(
        re.sub(r"<[^>]+>", " ", job.get("description", "") or "")
    )

    fields = (
        "title",
        "company",
        "location",
        "work_arrangement",
        "employment_type",
        "industry",
        "category",
    )

    parts = [str(job.get(k) or "") for k in fields]
    parts.append(description)

    return " ".join(parts)

def _is_remote(job: dict) -> bool:
    value = _normalise(
        f"{job.get('work_arrangement', '')} {job.get('location', '')} "
        f"{(job.get('description') or '')[:1600]}"
    )
    return any(term in value for term in REMOTE_TERMS)

def _location_is_eligible(job: dict, preferred_locations: list[str]) -> bool:
    """Reject only clearly incompatible location restrictions; unknown remote scope stays reviewable."""
    if not preferred_locations:
        return True
    location = _normalise(job.get("location") or "")
    wanted = [_normalise(x) for x in preferred_locations]
    if any(x and (x in location or location in x) for x in wanted):
        return True
    if _is_remote(job):
        if any(term in location for term in GLOBAL_TERMS):
            return True
        # Generic remote listings do not state candidate-country eligibility.
        if location in {"remote", "anywhere", "worldwide", "global", "not specified"} or not location:
            return True
        # If the source gives a specific different country/region, don't assume eligibility.
        if any(term in location for term in ("usa", "united states", "canada", "uk", "united kingdom", "europe", "asia", "australia")):
            return False
        # Ambiguous regions or labels are retained rather than silently excluded.
        return True
    return False

def _arrangement_is_eligible(job: dict, preferred: list[str]) -> bool:
    if not preferred:
        return True
    arrangement = _normalise(job.get("work_arrangement") or "")
    if not arrangement:
        # Missing source metadata is unknown, not proof of a mismatch.
        return True
    aliases = {
        "remote": ("remote", "work from home", "distributed"),
        "hybrid": ("hybrid",),
        "on-site": ("on-site", "onsite", "office based", "office-based"),
        "onsite": ("on-site", "onsite", "office based", "office-based"),
    }
    return any(
        any(term in arrangement for term in aliases.get(_normalise(p), (_normalise(p),)))
        for p in preferred
    )

def _employment_is_eligible(job: dict, preferred: list[str]) -> bool:
    if not preferred:
        return True
    kind = _normalise(job.get("employment_type") or "")
    if not kind:
        return True
    aliases = {
        "permanent": ("permanent", "full-time", "full time", "employee"),
        "full-time": ("full-time", "full time", "permanent"),
        "contract": ("contract", "contractor", "temporary"),
        "freelance": ("freelance", "contractor"),
        "part-time": ("part-time", "part time"),
        "internship": ("intern", "internship"),
    }
    return any(
        any(alias in kind for alias in aliases.get(_normalise(p), (_normalise(p),)))
        for p in preferred
    )

def _salary_is_eligible(job: dict, prefs: dict) -> bool:
    minimum = prefs.get("min_salary")
    if minimum in (None, ""):
        return True
    try:
        minimum = float(minimum)
    except (TypeError, ValueError):
        return True
    salary_min = job.get("salary_min")
    salary_max = job.get("salary_max")
    currency = _normalise(job.get("salary_currency") or "")
    wanted_currency = _normalise(prefs.get("currency") or "ZAR")
    # Never compare values in different or unknown currencies.
    if not currency or currency != wanted_currency:
        return True
    try:
        ceiling = float(salary_max if salary_max not in (None, "") else salary_min)
    except (TypeError, ValueError):
        return True
    return ceiling >= minimum

def filter_jobs(jobs: list[dict], prefs: dict) -> list[dict]:
    locations = _clean_list(prefs.get("locations"))
    arrangements = _clean_list(prefs.get("work_arrangements"))
    employment_types = _clean_list(prefs.get("employment_types"))
    return [
        job for job in jobs
        if _location_is_eligible(job, locations)
        and _arrangement_is_eligible(job, arrangements)
        and _employment_is_eligible(job, employment_types)
        and _salary_is_eligible(job, prefs)
    ]

def _title_fit(job_title: str, target_titles: list[str]) -> float:
    job_tokens = tokens(job_title) - STOPWORDS
    if not job_tokens or not target_titles:
        return 0.0
    best = 0.0
    for target in target_titles:
        target_tokens = tokens(target) - STOPWORDS
        if not target_tokens:
            continue
        # Recall against requested title: all important target words matter.
        recall = len(job_tokens & target_tokens) / len(target_tokens)
        # Precision prevents a very broad title from matching a narrow target by one word.
        precision = len(job_tokens & target_tokens) / len(job_tokens)
        overlap = 2 * recall * precision / (recall + precision) if recall + precision else 0.0
        best = max(best, 0.7 * recall + 0.3 * overlap)
    return min(1.0, best)

def _skill_matches(profile: dict, job_words: set[str]) -> tuple[list[str], list[str], float]:
    skills = _clean_list(profile.get("skills"))
    matched, missing = [], []
    for skill in skills:
        skill_tokens = tokens(skill)
        if skill_tokens and skill_tokens.issubset(job_words):
            matched.append(skill)
        else:
            missing.append(skill)
    fit = len(matched) / len(skills) if skills else 0.0
    return matched, missing, fit

def _profile_qualification_text(profile: dict) -> str:
    parts = []
    for item in profile.get("qualifications") or []:
        if isinstance(item, dict):
            parts.extend(str(v) for v in item.values() if v)
        else:
            parts.append(str(item))
    parts.extend(_clean_list(profile.get("certifications")))
    return " ".join(parts)

def _experience_fit(job_text: str, profile: dict) -> float | None:
    """Only score experience when the vacancy states a recognisable years requirement."""
    patterns = [
        r"(\d{1,2})\s*\+?\s*years?\s+(?:of\s+)?experience",
        r"minimum\s+of\s+(\d{1,2})\s+years?",
        r"at\s+least\s+(\d{1,2})\s+years?",
    ]
    required = []
    for pattern in patterns:
        required.extend(int(x) for x in re.findall(pattern, job_text, flags=re.I))
    if not required:
        return None
    try:
        candidate_years = float(profile.get("years_experience") or 0)
    except (TypeError, ValueError):
        candidate_years = 0.0
    needed = min(required)
    return min(1.0, candidate_years / needed) if needed > 0 else None

def assess_job(job: dict, profile: dict, prefs: dict) -> dict:
    """Return an explainable, profession-independent suitability assessment."""
    text = _job_text(job)
    job_words = tokens(text)
    target_titles = _clean_list(prefs.get("job_titles"))
    title_fit = _title_fit(job.get("title", ""), target_titles)

    matched, missing, skill_fit = _skill_matches(profile, job_words)
    qualification_text = _profile_qualification_text(profile)
    qualification_tokens = tokens(qualification_text) - STOPWORDS
    job_requirement_tokens = tokens(text) - STOPWORDS
    qualification_fit = (
        len(qualification_tokens & job_requirement_tokens) / len(qualification_tokens)
        if qualification_tokens else None
    )

    experience_fit = _experience_fit(text, profile)
    industry_terms = _clean_list(prefs.get("industries"))
    industry_fit = None
    if industry_terms:
        industry_fit = 1.0 if any(tokens(term) & job_words for term in industry_terms) else 0.0

    # Redistribute weights across dimensions with evidence. Missing job/profile data
    # is omitted, not treated as a perfect match.
    components = [(0.35, title_fit)]
    if _clean_list(profile.get("skills")):
        components.append((0.35, skill_fit))
    if qualification_fit is not None:
        components.append((0.10, qualification_fit))
    if experience_fit is not None:
        components.append((0.15, experience_fit))
    if industry_fit is not None:
        components.append((0.05, industry_fit))
    weight_total = sum(weight for weight, _ in components)
    score = round(100 * sum(weight * value for weight, value in components) / weight_total, 1) if weight_total else 0.0

    # A job with no meaningful title overlap must not score as a strong occupational match.
    if title_fit < 0.20:
        score = min(score, 29.0)
    elif title_fit < 0.35:
        score = min(score, 49.0)

    reasons = []
    if title_fit >= 0.6:
        reasons.append("Job title closely matches a preferred role.")
    elif title_fit >= 0.35:
        reasons.append("Job title partially matches a preferred role.")
    else:
        reasons.append("Job title has limited overlap with preferred roles.")
    if matched:
        reasons.append(f"Matched skills: {', '.join(matched[:6])}.")
    if missing:
        reasons.append(f"Profile skills not found in the listing: {', '.join(missing[:6])}.")
    if experience_fit is None:
        reasons.append("The listing does not state a clear years-of-experience requirement.")
    else:
        reasons.append("Experience fit is estimated from the stated years requirement.")

    return {
        "score": score,
        "matched_skills": matched[:20],
        "missing_skills": missing[:20],
        "title_fit": round(title_fit, 3),
        "reasons": reasons,
    }

def score_job(job: dict, profile: dict, prefs: dict):
    """Backward-compatible wrapper for existing callers."""
    result = assess_job(job, profile, prefs)
    return result["score"], result["matched_skills"], result["missing_skills"]

async def collect_jobs(prefs: dict) -> list[dict]:
    titles = _clean_list(prefs.get("job_titles"))
    locations = _clean_list(prefs.get("locations")) or ["South Africa"]
    if not titles:
        return []

    jobs: list[dict] = []
    source_counts = {"Adzuna": 0, "Remotive": 0, "Jobicy": 0}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        if ADZUNA_APP_ID and ADZUNA_APP_KEY:
            # Fetch up to three pages per title/location combination. This broadens
            # discovery while keeping each individual search bounded.
            for title in titles[:5]:
                for location in locations[:3]:
                    for page in range(1, 4):
                        try:
                            response = await client.get(
                                f"https://api.adzuna.com/v1/api/jobs/za/search/{page}",
                                params={
                                    "app_id": ADZUNA_APP_ID,
                                    "app_key": ADZUNA_APP_KEY,
                                    "results_per_page": 50,
                                    "what": title,
                                    "where": location,
                                },
                            )
                            response.raise_for_status()
                            page_results = response.json().get("results", [])
                            for item in page_results:
                                jobs.append({
                                    "source": "Adzuna",
                                    "external_id": str(item.get("id", "")),
                                    "title": item.get("title", ""),
                                    "company": (item.get("company") or {}).get("display_name", ""),
                                    "location": (item.get("location") or {}).get("display_name", ""),
                                    "description": item.get("description", ""),
                                    "url": item.get("redirect_url", ""),
                                    "work_arrangement": "",
                                    "employment_type": item.get("contract_type") or item.get("contract_time") or "",
                                    "salary_min": item.get("salary_min"),
                                    "salary_max": item.get("salary_max"),
                                    "salary_currency": "ZAR",
                                    "industry": (item.get("category") or {}).get("label", ""),
                                })
                            if len(page_results) < 50:
                                break
                        except httpx.HTTPError as error:
                            logger.warning(
                                "Adzuna search failed for title %r/location %r/page %s: %s",
                                title, location, page, error,
                            )
                            break
        else:
            logger.info("Adzuna skipped: ADZUNA_APP_ID or ADZUNA_APP_KEY is not configured")

        # Remotive exposes a search endpoint without the same page parameter used by Adzuna.
        for title in titles[:5]:
            try:
                response = await client.get(
                    "https://remotive.com/api/remote-jobs",
                    params={"search": title},
                )
                response.raise_for_status()
                for item in response.json().get("jobs", [])[:60]:
                    jobs.append({
                        "source": "Remotive",
                        "external_id": str(item.get("id", "")),
                        "title": item.get("title", ""),
                        "company": item.get("company_name", ""),
                        "location": item.get("candidate_required_location", "Remote"),
                        "description": item.get("description", ""),
                        "url": item.get("url", ""),
                        "work_arrangement": "Remote",
                        "employment_type": item.get("job_type", ""),
                        "salary_min": None,
                        "salary_max": None,
                        "salary_currency": "",
                        "industry": item.get("category", ""),
                    })
            except httpx.HTTPError as error:
                logger.warning("Remotive search failed for title %r: %s", title, error)

            try:
                response = await client.get(
                    "https://jobicy.com/api/v2/remote-jobs",
                    params={"count": 50, "tag": title},
                )
                response.raise_for_status()
                for item in response.json().get("jobs", []):
                    jobs.append({
                        "source": "Jobicy",
                        "external_id": str(item.get("id", "")),
                        "title": item.get("jobTitle", ""),
                        "company": item.get("companyName", ""),
                        "location": item.get("jobGeo", "Remote"),
                        "description": item.get("jobDescription", ""),
                        "url": item.get("url", ""),
                        "work_arrangement": "Remote",
                        "employment_type": item.get("jobType", ""),
                        "salary_min": None,
                        "salary_max": None,
                        "salary_currency": "",
                        "industry": item.get("jobIndustry", ""),
                    })
            except httpx.HTTPError as error:
                logger.warning("Jobicy search failed for title %r: %s", title, error)

    # Deduplicate within this search by provider ID, falling back to URL.
    unique = []
    seen = set()
    for job in jobs:
        external_key = job.get("external_id") or job.get("url")
        key = (job.get("source"), str(external_key or ""))
        if job.get("url") and external_key and key not in seen:
            seen.add(key)
            unique.append(job)
            source_counts[job["source"]] = source_counts.get(job["source"], 0) + 1

    filtered = filter_jobs(unique, prefs)
    filtered_counts = {source: 0 for source in source_counts}
    for job in filtered:
        filtered_counts[job.get("source", "Unknown")] = filtered_counts.get(job.get("source", "Unknown"), 0) + 1

    logger.info("Job collection before filters: %s", source_counts)
    logger.info("Job collection after filters: %s (total=%s)", filtered_counts, len(filtered))
    return filtered
