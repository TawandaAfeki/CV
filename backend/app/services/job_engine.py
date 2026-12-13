import html
import asyncio
import hashlib
import json
import logging
import os
import re
import time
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
    """Require an explicit location match or an explicit worldwide/eligible-region scope."""
    if not preferred_locations:
        return True
    location = _normalise(job.get("location") or "")
    wanted = [_normalise(x) for x in preferred_locations]
    if any(x and (x in location or location in x) for x in wanted):
        return True
    if not _is_remote(job):
        return False
    # Do not treat a generic 'Remote' label as proof that a South African user
    # can apply. The provider must state an eligible country or broader region.
    if any(term in location for term in GLOBAL_TERMS):
        return True
    if any(term in location for term in ("south africa", "johannesburg", "gauteng", "cape town", "durban", "pretoria")):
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

def _normalise_skill_phrase(value: str) -> str:
    """Normalise a whole skill phrase while preserving its word sequence."""
    value = html.unescape(str(value or "")).casefold()
    value = value.replace("&", " and ")
    value = re.sub(r"[^a-z0-9+#.]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


# Broad, profession-agnostic skill vocabulary used only to identify phrases
# explicitly present in vacancy text. Additions should be whole skill phrases.
JOB_SKILL_PHRASES = [
    "data analysis", "data analytics", "business analysis", "business intelligence",
    "data visualisation", "data visualization", "data modelling", "data modeling",
    "data engineering", "data science", "machine learning", "deep learning",
    "artificial intelligence", "statistical analysis", "quantitative analysis",
    "predictive modelling", "predictive modeling", "financial modelling",
    "financial modeling", "risk analysis", "risk management", "project management",
    "programme management", "program management", "product management",
    "stakeholder management", "relationship management", "client relationship management",
    "change management", "people management", "team management", "strategic planning",
    "business strategy", "problem solving", "critical thinking", "analytical thinking",
    "communication", "written communication", "verbal communication",
    "presentation skills", "report writing", "technical writing", "research",
    "requirements gathering", "systems analysis", "systems integration",
    "process improvement", "process mapping", "continuous improvement",
    "quality assurance", "quality control", "data validation", "data cleaning",
    "data governance", "data warehousing", "database management",
    "database administration", "database design", "software development",
    "web development", "mobile development", "application development",
    "software testing", "test automation", "automation", "cybersecurity",
    "information security", "network administration", "cloud computing",
    "cloud architecture", "systems administration", "technical support",
    "customer service", "customer support", "sales", "business development",
    "account management", "marketing", "digital marketing", "content creation",
    "content writing", "social media management", "search engine optimisation",
    "search engine optimization", "human resources", "talent acquisition",
    "recruitment", "training and development", "coaching", "mentoring",
    "budgeting", "forecasting", "financial analysis", "accounting",
    "financial reporting", "auditing", "compliance", "regulatory compliance",
    "operations management", "supply chain management", "logistics",
    "inventory management", "procurement", "administration", "event management",
    "teaching", "curriculum development", "classroom management",
    "health and safety", "occupational health and safety", "conflict resolution",
    "negotiation", "time management", "organisation", "organization",
    "attention to detail", "adaptability", "leadership", "teamwork",
    "collaboration", "decision making", "decision-making", "planning",
    "microsoft excel", "microsoft word", "microsoft powerpoint",
    "microsoft outlook", "microsoft office", "power bi", "tableau",
    "looker", "qlik", "sql", "sql server", "mysql", "postgresql",
    "python", "r", "r studio", "rstudio", "java", "javascript",
    "typescript", "c sharp", "c++", "html", "css", "react",
    "node.js", "php", "ruby", "matlab", "sas", "spss",
    "aws", "amazon web services", "microsoft azure", "google cloud",
    "google analytics", "google sheets", "salesforce", "hubspot",
    "sharepoint", "jira", "confluence", "git", "docker", "kubernetes",
    "pandas", "numpy", "scikit learn", "tensorflow", "pytorch",
    "excel", "powerpoint", "word", "outlook", "quickbooks",
    "sap", "oracle", "erp", "crm", "etl", "api development",
    "rest api", "agile", "scrum", "kanban", "lean", "six sigma",
]


def _phrase_present(phrase: str, normalised_text: str) -> bool:
    """Match the complete phrase in order, with word boundaries."""
    candidate = _normalise_skill_phrase(phrase)
    if not candidate:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(candidate) + r"(?![a-z0-9])",
                     normalised_text) is not None



def _profile_skill_items(profile: dict) -> list[str]:
    """Collect whole skill phrases from Skills, Core Competencies and Technical Proficiency."""
    fields = ("skills", "core_competencies", "technical_proficiency")
    collected = []
    seen = set()

    for field in fields:
        raw = profile.get(field) or []
        values = raw if isinstance(raw, (list, tuple, set)) else [raw]

        for value in values:
            if value is None:
                continue
            for line in str(value).splitlines():
                item = line.strip(" •\t-")
                key = _normalise_skill_phrase(item)
                if item and key and key not in seen:
                    collected.append(item)
                    seen.add(key)

    return collected


_SKILL_DISPLAY_OVERRIDES = {
    "sql": "SQL", "sql server": "SQL Server", "mysql": "MySQL",
    "postgresql": "PostgreSQL", "power bi": "Power BI", "aws": "AWS",
    "amazon web services": "Amazon Web Services", "api": "API",
    "rest api": "REST API", "erp": "ERP", "crm": "CRM",
    "html": "HTML", "css": "CSS", "javascript": "JavaScript",
    "typescript": "TypeScript", "matlab": "MATLAB", "rstudio": "RStudio",
    "r studio": "R Studio", "spss": "SPSS", "sas": "SAS",
    "qlik": "Qlik", "sap": "SAP", "jira": "Jira", "node.js": "Node.js",
    "c++": "C++", "c#": "C#",
}


def _display_skill(value: str) -> str:
    """Capitalise each word while retaining standard product and acronym casing."""
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
    key = _normalise_skill_phrase(cleaned)
    if key in _SKILL_DISPLAY_OVERRIDES:
        return _SKILL_DISPLAY_OVERRIDES[key]

    display = cleaned.lower().title()
    replacements = {
        " Sql ": " SQL ", " Aws ": " AWS ", " Api ": " API ",
        " Erp ": " ERP ", " Crm ": " CRM ", " Html ": " HTML ",
        " Css ": " CSS ", " Matlab ": " MATLAB ", " Spss ": " SPSS ",
        " Sas ": " SAS ", " Mysql ": " MySQL ", " Postgresql ": " PostgreSQL ",
        " Power Bi ": " Power BI ", " Rstudio ": " RStudio ",
        " Javascript ": " JavaScript ", " Typescript ": " TypeScript ",
    }
    padded = f" {display} "
    for old, new in replacements.items():
        padded = padded.replace(old, new)
    return padded.strip()


def _skill_matches(profile: dict, job_text: str) -> tuple[list[str], list[str], float]:
    """Compare advertised skills against all candidate profile skill sections."""
    profile_skills = _profile_skill_items(profile)
    normalised_job = _normalise_skill_phrase(job_text)

    advertised = []
    for phrase in JOB_SKILL_PHRASES:
        if _phrase_present(phrase, normalised_job):
            advertised.append(phrase)

    # Also recognise exact candidate phrases in the job ad even if they are not
    # part of the general phrase vocabulary.
    for skill in profile_skills:
        if _phrase_present(skill, normalised_job):
            advertised.append(skill)

    advertised_by_key = {}
    for phrase in advertised:
        key = _normalise_skill_phrase(phrase)
        if key:
            advertised_by_key.setdefault(key, phrase)

    # Do not count a short alias twice when it is part of a longer detected phrase.
    detected_keys = list(advertised_by_key)
    for short_key in detected_keys:
        for long_key in detected_keys:
            if short_key == long_key or len(long_key) <= len(short_key):
                continue
            if re.search(
                r"(?<![a-z0-9])" + re.escape(short_key) + r"(?![a-z0-9])",
                long_key,
            ):
                advertised_by_key.pop(short_key, None)
                break

    profile_by_key = {
        _normalise_skill_phrase(skill): skill
        for skill in profile_skills
        if _normalise_skill_phrase(skill)
    }

    matched = []
    missing = []
    for key, advert_phrase in advertised_by_key.items():
        if key in profile_by_key:
            matched.append(_display_skill(profile_by_key[key]))
        else:
            missing.append(_display_skill(advert_phrase))

    fit = len(matched) / len(advertised_by_key) if advertised_by_key else 0.0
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

    matched, missing, skill_fit = _skill_matches(profile, text)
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
    if matched or missing:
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
        reasons.append(f"Advertised skills not found in the profile: {', '.join(missing[:6])}.")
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

# Public ATS board results are cached per board to avoid fetching the same
# employer feed for every user search. Cache is process-local and expires after 30m.
_ATS_CACHE: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_ATS_CACHE_TTL_SECONDS = 1800
_QUERY_CACHE: dict[tuple[str, str, str], tuple[float, list[dict]]] = {}
_QUERY_CACHE_TTL_SECONDS = 900
_ATS_SEMAPHORE = asyncio.Semaphore(8)


def _json_env(name: str) -> list[dict]:
    """Read a JSON list of employer board definitions from an environment variable."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return []
    try:
        value = json.loads(raw)
        if not isinstance(value, list):
            raise ValueError("expected a JSON array")
        return [item for item in value if isinstance(item, dict)]
    except (json.JSONDecodeError, ValueError) as exc:
        logger.error("%s must be a valid JSON array of objects: %s", name, exc)
        return []


def _stable_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _cache_get(source: str, board: str) -> list[dict] | None:
    cached = _ATS_CACHE.get((source, board))
    if not cached:
        return None
    created, jobs = cached
    if time.monotonic() - created > _ATS_CACHE_TTL_SECONDS:
        _ATS_CACHE.pop((source, board), None)
        return None
    return jobs


def _cache_set(source: str, board: str, jobs: list[dict]) -> None:
    _ATS_CACHE[(source, board)] = (time.monotonic(), jobs)


async def _fetch_greenhouse_board(client: httpx.AsyncClient, employer: dict) -> list[dict]:
    board = str(employer.get("board") or employer.get("token") or "").strip()
    company = str(employer.get("name") or board).strip()
    if not board:
        return []
    cached = _cache_get("Greenhouse", board)
    if cached is not None:
        return cached
    url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
    try:
        async with _ATS_SEMAPHORE:
            response = await client.get(url, params={"content": "true"})
        response.raise_for_status()
        items = response.json().get("jobs", [])
        jobs = []
        for item in items:
            location = (item.get("location") or {}).get("name", "")
            departments = ", ".join(x.get("name", "") for x in item.get("departments", []) if isinstance(x, dict))
            jobs.append({
                "source": "Greenhouse",
                "external_id": f"{board}:{item.get('id') or _stable_id(item.get('absolute_url', ''))}",
                "title": item.get("title", ""),
                "company": company,
                "location": location,
                "description": item.get("content", "") or "",
                "url": item.get("absolute_url", ""),
                "work_arrangement": "",
                "employment_type": "",
                "salary_min": None,
                "salary_max": None,
                "salary_currency": "",
                "industry": departments,
            })
        _cache_set("Greenhouse", board, jobs)
        logger.info("Greenhouse board %s returned %s postings", board, len(jobs))
        return jobs
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("Greenhouse board %s could not be fetched: %s", board, exc)
        return []


async def _fetch_lever_site(client: httpx.AsyncClient, employer: dict) -> list[dict]:
    site = str(employer.get("site") or employer.get("name_key") or "").strip()
    company = str(employer.get("name") or site).strip()
    if not site:
        return []
    cached = _cache_get("Lever", site)
    if cached is not None:
        return cached
    url = f"https://api.lever.co/v0/postings/{site}"
    try:
        async with _ATS_SEMAPHORE:
            response = await client.get(url, params={"mode": "json"})
        response.raise_for_status()
        items = response.json()
        jobs = []
        for item in items if isinstance(items, list) else []:
            categories = item.get("categories") or {}
            location = categories.get("location") or item.get("workplaceType") or ""
            commitment = categories.get("commitment") or ""
            description = item.get("descriptionPlain") or item.get("description") or ""
            jobs.append({
                "source": "Lever",
                "external_id": f"{site}:{item.get('id') or _stable_id(item.get('hostedUrl', ''))}",
                "title": item.get("text", ""),
                "company": company,
                "location": location,
                "description": description,
                "url": item.get("hostedUrl") or item.get("applyUrl") or "",
                "work_arrangement": item.get("workplaceType", ""),
                "employment_type": commitment,
                "salary_min": None,
                "salary_max": None,
                "salary_currency": "",
                "industry": categories.get("team", ""),
            })
        _cache_set("Lever", site, jobs)
        logger.info("Lever site %s returned %s postings", site, len(jobs))
        return jobs
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("Lever site %s could not be fetched: %s", site, exc)
        return []


async def _fetch_jooble(client: httpx.AsyncClient, title: str, location: str) -> list[dict]:
    api_key = os.getenv("JOOBLE_API_KEY", "").strip()
    if not api_key:
        return []
    # Jooble API keys are issued for a specific country. Configure a South African
    # key for ZA searches; do not silently send a ZA location to another country's key.
    country = os.getenv("JOOBLE_COUNTRY", "za").strip().lower()
    cache_key = ("Jooble", title.casefold(), location.casefold())
    cached = _QUERY_CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] <= _QUERY_CACHE_TTL_SECONDS:
        return cached[1]
    url = f"https://jooble.org/api/{api_key}"
    try:
        response = await client.post(url, json={
            "keywords": title,
            "location": location or "South Africa",
            "page": 1,
            "ResultOnPage": 50,
        })
        response.raise_for_status()
        payload = response.json()
        jobs = []
        for item in payload.get("jobs", []) if isinstance(payload, dict) else []:
            link = item.get("link", "")
            jobs.append({
                "source": "Jooble",
                "external_id": str(item.get("id") or _stable_id(link or f"{title}|{item.get('title')}|{item.get('company')}")),
                "title": item.get("title", ""),
                "company": item.get("company", ""),
                "location": item.get("location", ""),
                "description": item.get("snippet", "") or item.get("description", ""),
                "url": link,
                "work_arrangement": "",
                "employment_type": item.get("type", ""),
                "salary_min": None,
                "salary_max": None,
                "salary_currency": "",
                "industry": "",
            })
        logger.info("Jooble returned %s results for a configured query (%s)", len(jobs), country.upper())
        _QUERY_CACHE[cache_key] = (time.monotonic(), jobs)
        return jobs
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        # Do not log request URLs because the API key is embedded in the URL.
        logger.warning("Jooble search failed for title %r: %s", title, exc.__class__.__name__)
        return []


async def _fetch_himalayas(client: httpx.AsyncClient, title: str) -> list[dict]:
    headers = {}
    api_key = os.getenv("HIMALAYAS_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    cache_key = ("Himalayas", title.casefold(), "ZA")
    cached = _QUERY_CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] <= _QUERY_CACHE_TTL_SECONDS:
        return cached[1]
    params = {"q": title, "country": "ZA", "page": 1}
    try:
        response = await client.get(
            "https://himalayas.app/jobs/api/search", params=params, headers=headers
        )
        response.raise_for_status()
        payload = response.json()
        items = payload if isinstance(payload, list) else payload.get("jobs", payload.get("results", []))
        jobs = []
        for item in items if isinstance(items, list) else []:
            link = item.get("applicationLink") or item.get("url") or item.get("applicationUrl") or ""
            guid = item.get("guid") or item.get("id") or _stable_id(link or f"{title}|{item.get('title')}|{item.get('companyName')}")
            restrictions = item.get("locationRestrictions") or []
            if isinstance(restrictions, str):
                restrictions = [restrictions]
            location_value = item.get("location") or restrictions
            if not location_value and (item.get("remote") or item.get("isRemote")):
                location_value = "Worldwide"  # API's empty restriction list means no country restriction.
            jobs.append({
                "source": "Himalayas",
                "external_id": str(guid),
                "title": item.get("title", ""),
                "company": item.get("companyName") or item.get("company") or "",
                "location": location_value or "Unknown",
                "description": item.get("description") or item.get("excerpt") or "",
                "url": link,
                "work_arrangement": "Remote" if item.get("remote") or item.get("isRemote") else "",
                "employment_type": item.get("employmentType") or item.get("employment_type") or "",
                "salary_min": item.get("salaryMin"),
                "salary_max": item.get("salaryMax"),
                "salary_currency": item.get("salaryCurrency") or "",
                "industry": item.get("category") or item.get("industry") or "",
            })
        logger.info("Himalayas returned %s results for a configured query", len(jobs))
        _QUERY_CACHE[cache_key] = (time.monotonic(), jobs)
        return jobs
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("Himalayas search failed for title %r: %s", title, exc.__class__.__name__)
        return []


async def collect_jobs(prefs: dict) -> list[dict]:
    """Collect vacancies from configured providers; matching remains user-profile-specific."""
    titles = _clean_list(prefs.get("job_titles"))
    locations = _clean_list(prefs.get("locations")) or ["South Africa"]
    if not titles:
        return []

    jobs: list[dict] = []
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        # Adzuna is limited to a small number of query combinations to reduce 429s.
        if ADZUNA_APP_ID and ADZUNA_APP_KEY:
            for title in titles[:3]:
                for location in locations[:2]:
                    try:
                        response = await client.get(
                            "https://api.adzuna.com/v1/api/jobs/za/search/1",
                            params={
                                "app_id": ADZUNA_APP_ID, "app_key": ADZUNA_APP_KEY,
                                "results_per_page": 30, "what": title, "where": location,
                            },
                        )
                        response.raise_for_status()
                        for item in response.json().get("results", []):
                            jobs.append({
                                "source": "Adzuna", "external_id": str(item.get("id", "")),
                                "title": item.get("title", ""),
                                "company": (item.get("company") or {}).get("display_name", ""),
                                "location": (item.get("location") or {}).get("display_name", ""),
                                "description": item.get("description", ""),
                                "url": item.get("redirect_url", ""),
                                "work_arrangement": "",
                                "employment_type": item.get("contract_type") or item.get("contract_time") or "",
                                "salary_min": item.get("salary_min"), "salary_max": item.get("salary_max"),
                                "salary_currency": "ZAR",
                                "industry": (item.get("category") or {}).get("label", ""),
                            })
                    except httpx.HTTPError as error:
                        logger.warning("Adzuna search failed for title %r/location %r: %s", title, location, error.__class__.__name__)

        # Search-based sources use each user's own job titles and preferred location.
        for title_index, title in enumerate(titles[:5]):
            try:
                response = await client.get("https://remotive.com/api/remote-jobs", params={"search": title})
                response.raise_for_status()
                for item in response.json().get("jobs", [])[:60]:
                    jobs.append({
                        "source": "Remotive", "external_id": str(item.get("id", "")),
                        "title": item.get("title", ""), "company": item.get("company_name", ""),
                        "location": item.get("candidate_required_location", "Remote"),
                        "description": item.get("description", ""), "url": item.get("url", ""),
                        "work_arrangement": "Remote", "employment_type": item.get("job_type", ""),
                        "salary_min": None, "salary_max": None, "salary_currency": "",
                        "industry": item.get("category", ""),
                    })
            except httpx.HTTPError as error:
                logger.warning("Remotive search failed for title %r: %s", title, error.__class__.__name__)

            try:
                response = await client.get("https://jobicy.com/api/v2/remote-jobs", params={"count": 50, "tag": title})
                response.raise_for_status()
                for item in response.json().get("jobs", []):
                    jobs.append({
                        "source": "Jobicy", "external_id": str(item.get("id", "")),
                        "title": item.get("jobTitle", ""), "company": item.get("companyName", ""),
                        "location": item.get("jobGeo", "Remote"),
                        "description": item.get("jobDescription", ""), "url": item.get("url", ""),
                        "work_arrangement": "Remote", "employment_type": item.get("jobType", ""),
                        "salary_min": None, "salary_max": None, "salary_currency": "",
                        "industry": item.get("jobIndustry", ""),
                    })
            except httpx.HTTPError as error:
                logger.warning("Jobicy search failed for title %r: %s", title, error.__class__.__name__)

            # Jooble has a comparatively small daily quota, so cap it at three
            # user-selected title queries per search. Query cache reduces repeat calls.
            if title_index < 3:
                jobs.extend(await _fetch_jooble(client, title, locations[0] if locations else "South Africa"))
            jobs.extend(await _fetch_himalayas(client, title))

        # Employer board identifiers are curated/configured by the application owner.
        # Format: GREENHOUSE_BOARDS='[{"name":"Company","board":"board_token"}]'
        #         LEVER_SITES='[{"name":"Company","site":"site_name"}]'
        greenhouse_boards = _json_env("GREENHOUSE_BOARDS")
        lever_sites = _json_env("LEVER_SITES")
        if greenhouse_boards:
            results = await asyncio.gather(*[_fetch_greenhouse_board(client, x) for x in greenhouse_boards])
            for batch in results:
                jobs.extend(batch)
        if lever_sites:
            results = await asyncio.gather(*[_fetch_lever_site(client, x) for x in lever_sites])
            for batch in results:
                jobs.extend(batch)

    unique = []
    seen = set()
    for job in jobs:
        key = (job.get("source"), job.get("external_id") or job.get("url"))
        if job.get("url") and key not in seen:
            seen.add(key)
            unique.append(job)
    logger.info("Job collection complete: %s raw, %s unique before preference filters", len(jobs), len(unique))
    return filter_jobs(unique, prefs)
