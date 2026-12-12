from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, Field
from typing import Optional
from io import BytesIO
import logging

from docx import Document
from docx.shared import Pt
from supabase import create_client

from app.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, FRONTEND_ORIGIN
from app.auth import current_user, admin_client, require_admin
from app.services.job_engine import collect_jobs, assess_job
from app.services.cv_generator import generate_tailored_cv

logger = logging.getLogger(__name__)

app = FastAPI(title="CV Job Finder API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[x.strip() for x in FRONTEND_ORIGIN.split(",") if x.strip()]
    if FRONTEND_ORIGIN != "*" else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def db():
    return create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)

class Profile(BaseModel):
    full_name: str = ""
    phone: str = ""
    location: str = ""
    headline: str = ""
    professional_summary: str = ""
    years_experience: float = 0
    skills: list[str] = Field(default_factory=list)
    qualifications: list[dict] = Field(default_factory=list)
    employment_history: list[dict] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    cv_storage_path: Optional[str] = None

class Preferences(BaseModel):
    job_titles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_arrangements: list[str] = Field(default_factory=lambda: ["Remote", "Hybrid", "On-site"])
    employment_types: list[str] = Field(default_factory=lambda: ["Permanent", "Contract"])
    industries: list[str] = Field(default_factory=list)
    min_salary: Optional[float] = None
    currency: str = "ZAR"

class Invite(BaseModel):
    email: EmailStr
    full_name: str = ""

class Access(BaseModel):
    banned: bool

@app.get("/")
def root():
    return {"service": "CV Job Finder API", "status": "running"}

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/me")
def me(user=Depends(current_user)):
    return {"id": user.id, "email": user.email, "role": (user.app_metadata or {}).get("role", "user")}

@app.get("/profile")
def get_profile(user=Depends(current_user)):
    return db().table("profiles").select("*").eq("id", user.id).maybe_single().execute().data or {}

@app.put("/profile")
def put_profile(payload: Profile, user=Depends(current_user)):
    row = payload.model_dump()
    row["id"] = user.id
    result = db().table("profiles").upsert(row).execute()
    return result.data[0] if result.data else {"saved": True}

@app.get("/preferences")
def get_prefs(user=Depends(current_user)):
    return db().table("job_preferences").select("*").eq("user_id", user.id).maybe_single().execute().data or {}

@app.put("/preferences")
def put_prefs(payload: Preferences, user=Depends(current_user)):
    row = payload.model_dump()
    row["user_id"] = user.id
    result = db().table("job_preferences").upsert(row).execute()
    return result.data[0] if result.data else {"saved": True}

@app.get("/jobs")
def get_jobs(user=Depends(current_user), limit: int = 100):
    return (
        db().table("saved_jobs").select("*").eq("user_id", user.id)
        .order("match_score", desc=True).limit(min(limit, 200)).execute().data or []
    )

@app.post("/search")
async def search(user=Depends(current_user)):
    client = db()
    profile = (
        client.table("profiles").select("*").eq("id", user.id).maybe_single().execute().data or {}
    )
    prefs = (
        client.table("job_preferences").select("*").eq("user_id", user.id).maybe_single().execute().data or {}
    )
    if not prefs.get("job_titles"):
        raise HTTPException(400, "Add target job titles before searching.")

    print("SEARCH DEBUG: Starting job collection", flush=True)

    jobs = await collect_jobs(prefs)

    print(f"SEARCH DEBUG: Collected {len(jobs)} jobs", flush=True)

    assessed = []

    for job in jobs:
        assessment = assess_job(job, profile, prefs)

        # Dynamic relevance gate: no profession-specific title is hardcoded.
        # Require some title overlap, or stronger skill evidence when title wording differs.
        title_fit = assessment["title_fit"]
        matched_skills = assessment["matched_skills"]
        score = assessment["score"]
        if title_fit < 0.20 and len(matched_skills) < 2:
            continue
        if score < 30:
            continue

        row = {
            **job,
            "user_id": user.id,
            "match_score": score,
            "matched_skills": matched_skills,
            "missing_skills": assessment["missing_skills"],
        }
        assessed.append(row)

    # Do not erase a user's previous results when providers return no usable matches.
    if not assessed:
        return {
            "collected": len(jobs),
            "saved": 0,
            "message": "No sufficiently relevant jobs were found. Your previous results have been kept.",
        }

    # Accumulate opportunities: update duplicates, retain previously discovered jobs.
    saved = 0
    new_keys = set()
    for row in assessed:
        key = (row.get("source"), str(row.get("external_id") or row.get("url") or ""))
        new_keys.add(key)
        try:
            result = client.table("saved_jobs").upsert(
                row, on_conflict="user_id,source,external_id"
            ).execute()
            saved += len(result.data or [])
        except Exception:
            logger.exception(
                "Could not save job for user %s (source=%s, external_id=%s)",
                user.id, row.get("source"), row.get("external_id")
            )
            raise HTTPException(500, "A job result could not be saved. Previous results were retained.")

    client.table("search_runs").insert({
        "user_id": user.id,
        "search_terms": prefs["job_titles"],
        "results_count": saved,
    }).execute()
    return {"collected": len(jobs), "saved": saved}

@app.get("/admin/users")
def users(user=Depends(current_user)):
    require_admin(user)
    result = admin_client().auth.admin.list_users()
    items = result if isinstance(result, list) else getattr(result, "users", [])
    return [
        {
            "id": item.id,
            "email": item.email,
            "created_at": str(item.created_at),
            "banned_until": str(item.banned_until) if getattr(item, "banned_until", None) else None,
            "role": (item.app_metadata or {}).get("role", "user"),
        }
        for item in items
    ]

@app.post("/admin/invite")
def invite(payload: Invite, user=Depends(current_user)):
    require_admin(user)
    try:
        result = admin_client().auth.admin.invite_user_by_email(
            payload.email, options={"data": {"full_name": payload.full_name}}
        )
        return {"id": result.user.id, "email": result.user.email, "invited": True}
    except Exception as error:
        logger.exception("Invitation failed")
        raise HTTPException(400, "Invitation failed. Check the server logs.")

@app.patch("/admin/users/{uid}/access")
def access(uid: str, payload: Access, user=Depends(current_user)):
    require_admin(user)
    if uid == user.id:
        raise HTTPException(400, "You cannot suspend your own admin account.")
    try:
        admin_client().auth.admin.update_user_by_id(
            uid, {"ban_duration": "876000h" if payload.banned else "none"}
        )
        return {"id": uid, "banned": payload.banned}
    except Exception:
        logger.exception("User access update failed for %s", uid)
        raise HTTPException(400, "Access update failed. Check the server logs.")

@app.get("/jobs/{job_id}/tailored-cv")
def tailored_cv(job_id: str, user=Depends(current_user)):
    client = db()
    job = (
        client.table("saved_jobs").select("*").eq("id", job_id)
        .eq("user_id", user.id).maybe_single().execute().data
    )
    if not job:
        raise HTTPException(404, "Job not found.")
    profile = (
        client.table("profiles").select("*").eq("id", user.id).maybe_single().execute().data or {}
    )
    # Generate a fresh document for this exact job and this authenticated user's profile.
    stream, qa = generate_tailored_cv(profile, job, candidate_email=user.email or "")
    filename_parts = [profile.get("full_name") or "Candidate", job.get("title") or "CV"]
    safe_filename = "_".join(
        "".join(ch for ch in str(part) if ch.isalnum() or ch in " -_").strip().replace(" ", "_")
        for part in filename_parts
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{safe_filename}.docx"',
        "X-ATS-Compatibility-Score": str(qa["ats_compatibility_score"]),
        "X-Job-Alignment-Score": str(qa["job_alignment_score"]),
        "X-CV-QA-Warnings": " | ".join(qa["warnings"]),
        "Access-Control-Expose-Headers": "X-ATS-Compatibility-Score, X-Job-Alignment-Score, X-CV-QA-Warnings, Content-Disposition",
    }
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )
