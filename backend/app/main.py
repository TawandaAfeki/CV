from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, Field
from datetime import datetime, timezone
import re
import time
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
    core_competencies: list[str] = Field(default_factory=list)
    technical_proficiency: list[str] = Field(default_factory=list)
    custom_sections: list[dict] = Field(default_factory=list)
    professional_memberships: list[str] = Field(default_factory=list)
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

class CVGenerationRequest(BaseModel):
    confirmed_skills: list[str] = Field(default_factory=list)

class ApplicationStatus(BaseModel):
    status: str

    @classmethod
    def validate_status(cls, value):
        if value not in {"not_applied", "applied", "response", "interview", "offer"}:
            raise ValueError("Invalid application status")
        return value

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
    client = db()
    rows = (
        client.table("saved_jobs").select("*").eq("user_id", user.id)
        .order("match_score", desc=True).limit(min(limit, 200)).execute().data or []
    )
    profile = client.table("profiles").select("*").eq("id", user.id).maybe_single().execute().data or {}
    prefs = client.table("job_preferences").select("*").eq("user_id", user.id).maybe_single().execute().data or {}
    # Recalculate for already-saved jobs as well as newly collected jobs. This fixes
    # old rows that stored the previous, backwards definition of missing_skills.
    for row in rows:
        assessment = assess_job(row, profile, prefs)
        row["matched_skills"] = assessment["matched_skills"]
        row["missing_skills"] = assessment["missing_skills"]
    return rows

@app.patch("/jobs/{job_id}/application-status")
def update_application_status(job_id: str, payload: ApplicationStatus, user=Depends(current_user)):
    allowed = {"not_applied", "applied", "response", "interview", "offer"}
    if payload.status not in allowed:
        raise HTTPException(400, "Invalid application status.")
    result = db().table("saved_jobs").update({"application_status": payload.status}).eq(
        "id", job_id
    ).eq("user_id", user.id).execute()
    if not result.data:
        raise HTTPException(404, "Job not found.")
    return result.data[0]

@app.get("/documents")
def get_documents(user=Depends(current_user)):
    return db().table("generated_cvs").select("id,job_id,job_title,company,filename,created_at").eq(
        "user_id", user.id
    ).order("created_at", desc=True).limit(200).execute().data or []

@app.get("/documents/{document_id}/download")
def download_document(document_id: str, user=Depends(current_user)):
    client = db()
    document = client.table("generated_cvs").select("*").eq("id", document_id).eq(
        "user_id", user.id
    ).maybe_single().execute().data
    if not document:
        raise HTTPException(404, "Document not found.")
    try:
        content = client.storage.from_("generated-cvs").download(document["storage_path"])
        return StreamingResponse(
            BytesIO(content),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{document["filename"]}"'},
        )
    except Exception:
        logger.exception("CV download failed")
        raise HTTPException(500, "Could not download this CV.")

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

    # Accumulate results. A job missing from a later provider response is not assumed closed.
    saved = 0
    for row in assessed:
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

@app.post("/jobs/{job_id}/tailored-cv")
def tailored_cv(job_id: str, payload: CVGenerationRequest, user=Depends(current_user)):
    """Generate and privately save a job-specific CV with candidate-confirmed skills."""
    client = db()
    job = (
        client.table("saved_jobs").select("*").eq("id", job_id)
        .eq("user_id", user.id).maybe_single().execute().data
    )
    if not job:
        raise HTTPException(404, "Job not found.")

    profile = (
        client.table("profiles").select("*").eq("id", user.id)
        .maybe_single().execute().data or {}
    )

    # Recalculate from the actual advert and current profile. Older saved rows may
    # contain missing_skills from the previous, backwards comparison.
    prefs = (
        client.table("job_preferences").select("*").eq("user_id", user.id)
        .maybe_single().execute().data or {}
    )
    assessment = assess_job(job, profile, prefs)
    missing = assessment.get("missing_skills") or []
    if not isinstance(missing, list):
        missing = []
    allowed = {str(skill).strip().casefold(): str(skill).strip() for skill in missing if str(skill).strip()}
    requested = payload.confirmed_skills or []
    if len(requested) > 50:
        raise HTTPException(400, "Please select no more than 50 skills.")
    confirmed = []
    seen = set()
    for skill in requested:
        key = str(skill).strip().casefold()
        if key not in allowed:
            raise HTTPException(400, "One or more selected skills are not in this job's missing-skills list.")
        if key not in seen:
            confirmed.append(allowed[key])
            seen.add(key)

    stream, qa = generate_tailored_cv(
        profile, job, candidate_email=user.email or "", confirmed_skills=confirmed
    )
    filename_parts = [profile.get("full_name") or "Candidate", job.get("title") or "CV"]
    safe_filename = "_".join(
        "".join(ch for ch in str(part) if ch.isalnum() or ch in " -_").strip().replace(" ", "_")
        for part in filename_parts
    ) or "Tailored_CV"
    filename = f"{safe_filename}.docx"
    storage_path = f"{user.id}/{job_id}/{int(time.time())}_{filename}"
    content = stream.getvalue()
    try:
        client.storage.from_("generated-cvs").upload(
            storage_path, content,
            {"content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "upsert": "false"},
        )
        inserted = client.table("generated_cvs").insert({
            "user_id": user.id,
            "job_id": job_id,
            "job_title": job.get("title") or "",
            "company": job.get("company") or "",
            "filename": filename,
            "storage_path": storage_path,
        }).execute()
        if not inserted.data:
            raise RuntimeError("Generated CV metadata could not be saved.")
    except Exception:
        logger.exception("Could not save generated CV for user %s and job %s", user.id, job_id)
        try:
            client.storage.from_("generated-cvs").remove([storage_path])
        except Exception:
            logger.warning("Could not clean up generated CV object after save failure.")
        raise HTTPException(500, "The CV was generated but could not be saved to My Documents. Please try again.")

    stream.seek(0)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-ATS-Compatibility-Score": str(qa["ats_compatibility_score"]),
        "X-Job-Alignment-Score": str(qa["job_alignment_score"]),
        "Access-Control-Expose-Headers": "X-ATS-Compatibility-Score, X-Job-Alignment-Score, Content-Disposition",
    }
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )
