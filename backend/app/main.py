from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, Field
from datetime import datetime, timezone
import re
from typing import Optional
from io import BytesIO
import logging

from docx import Document
from docx.shared import Pt
from supabase import create_client

from app.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, FRONTEND_ORIGIN
from app.auth import current_user, admin_client, require_admin
from app.services.job_engine import collect_jobs, assess_job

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
    return (
        db().table("saved_jobs").select("*").eq("user_id", user.id)
        .order("match_score", desc=True).limit(min(limit, 200)).execute().data or []
    )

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
    doc = Document()
    doc.styles["Normal"].font.name = "Aptos"
    doc.styles["Normal"].font.size = Pt(10)
    doc.add_heading(profile.get("full_name") or "Candidate", 0)
    doc.add_paragraph(" | ".join(
        value for value in [user.email, profile.get("phone"), profile.get("location")] if value
    ))
    doc.add_heading(profile.get("headline") or "Professional Profile", 1)
    if profile.get("professional_summary"):
        doc.add_paragraph(profile["professional_summary"])
    doc.add_heading("Target role", 1)
    doc.add_paragraph(f'{job["title"]} | {job["company"]}')
    if profile.get("skills"):
        doc.add_heading("Skills", 1)
        doc.add_paragraph(", ".join(profile["skills"]))
    for title, key in [("Employment history", "employment_history"), ("Education", "qualifications")]:
        entries = profile.get(key) or []
        if entries:
            doc.add_heading(title, 1)
            for item in entries:
                doc.add_heading(
                    f'{item.get("job_title", item.get("qualification", ""))} | '
                    f'{item.get("company", item.get("institution", ""))}', 2
                )
                for bullet in (item.get("responsibilities") or []) + (item.get("achievements") or []):
                    doc.add_paragraph(bullet, style="List Bullet")
    if profile.get("certifications"):
        doc.add_heading("Certifications", 1)
        doc.add_paragraph(", ".join(profile["certifications"]))
    stream = BytesIO()
    doc.save(stream)
    content = stream.getvalue()
    safe_company = re.sub(r"[^A-Za-z0-9_-]+", "_", job.get("company") or "Company").strip("_")
    filename = f"CV_{safe_company}_{job_id[:8]}.docx"
    storage_path = f"{user.id}/{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}_{filename}"
    try:
        client.storage.from_("generated-cvs").upload(
            storage_path, content,
            {"content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
        )
        client.table("generated_cvs").insert({
            "user_id": user.id,
            "job_id": job_id,
            "job_title": job.get("title") or "",
            "company": job.get("company") or "",
            "filename": filename,
            "storage_path": storage_path,
        }).execute()
    except Exception:
        logger.exception("Could not save generated CV for user %s", user.id)
        raise HTTPException(500, "The CV could not be saved to My Documents. Please try again.")
    stream.seek(0)
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
