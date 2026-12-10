from fastapi import FastAPI,Depends,HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel,EmailStr
from typing import Optional
from io import BytesIO
from docx import Document
from docx.shared import Pt
from supabase import create_client
from app.config import SUPABASE_URL,SUPABASE_SERVICE_ROLE_KEY,FRONTEND_ORIGIN
from app.auth import current_user,admin_client,require_admin
from app.services.job_engine import collect_jobs,score_job
app=FastAPI(title="CV Job Finder API")
app.add_middleware(CORSMiddleware,allow_origins=[x.strip() for x in FRONTEND_ORIGIN.split(",") if x.strip()] if FRONTEND_ORIGIN!="*" else ["*"],allow_credentials=True,allow_methods=["*"],allow_headers=["*"])
def db(): return create_client(SUPABASE_URL,SUPABASE_SERVICE_ROLE_KEY)
class Profile(BaseModel):
    full_name:str=""; phone:str=""; location:str=""; headline:str=""; professional_summary:str=""
    years_experience:float=0; skills:list[str]=[]; qualifications:list[dict]=[]; employment_history:list[dict]=[]
    certifications:list[str]=[]; cv_storage_path:Optional[str]=None
class Preferences(BaseModel):
    job_titles:list[str]=[]; locations:list[str]=[]; work_arrangements:list[str]=["Remote","Hybrid","On-site"]
    employment_types:list[str]=["Permanent","Contract"]; industries:list[str]=[]; min_salary:Optional[float]=None; currency:str="ZAR"
class Invite(BaseModel):
    email:EmailStr; full_name:str=""
class Access(BaseModel):
    banned:bool
@app.get("/")
def root(): return {"service":"CV Job Finder API","status":"running"}
@app.get("/health")
def health(): return {"ok":True}
@app.get("/me")
def me(user=Depends(current_user)): return {"id":user.id,"email":user.email,"role":(user.app_metadata or {}).get("role","user")}
@app.get("/profile")
def get_profile(user=Depends(current_user)):
    return db().table("profiles").select("*").eq("id",user.id).maybe_single().execute().data or {}
@app.put("/profile")
def put_profile(payload:Profile,user=Depends(current_user)):
    row=payload.model_dump(); row["id"]=user.id
    result=db().table("profiles").upsert(row).execute()
    return result.data[0] if result.data else {"saved":True}
@app.get("/preferences")
def get_prefs(user=Depends(current_user)):
    return db().table("job_preferences").select("*").eq("user_id",user.id).maybe_single().execute().data or {}
@app.put("/preferences")
def put_prefs(payload:Preferences,user=Depends(current_user)):
    row=payload.model_dump(); row["user_id"]=user.id
    result=db().table("job_preferences").upsert(row).execute()
    return result.data[0] if result.data else {"saved":True}
@app.get("/jobs")
def get_jobs(user=Depends(current_user),limit:int=100):
    return db().table("saved_jobs").select("*").eq("user_id",user.id).order("match_score",desc=True).limit(min(limit,200)).execute().data or []
@app.post("/search")
async def search(user=Depends(current_user)):
    client=db()
    profile=client.table("profiles").select("*").eq("id",user.id).maybe_single().execute().data or {}
    prefs=client.table("job_preferences").select("*").eq("user_id",user.id).maybe_single().execute().data or {}
    if not prefs.get("job_titles"): raise HTTPException(400,"Add target job titles before searching.")
    jobs=await collect_jobs(prefs); saved=0
    # Replace the previous search-result set for this user so obsolete global results do not remain.
    client.table("saved_jobs").delete().eq("user_id",user.id).execute()
    for job in jobs:
        score,matched,missing=score_job(job,profile,prefs)
        row={**job,"user_id":user.id,"match_score":score,"matched_skills":matched,"missing_skills":missing}
        try:
            res=client.table("saved_jobs").upsert(row,on_conflict="user_id,source,external_id").execute()
            saved+=len(res.data or [])
        except Exception: pass
    client.table("search_runs").insert({"user_id":user.id,"search_terms":prefs["job_titles"],"results_count":saved}).execute()
    return {"collected":len(jobs),"saved":saved}
@app.get("/admin/users")
def users(user=Depends(current_user)):
    require_admin(user); result=admin_client().auth.admin.list_users()
    items=result if isinstance(result,list) else getattr(result,"users",[])
    return [{"id":u.id,"email":u.email,"created_at":str(u.created_at),"banned_until":str(u.banned_until) if getattr(u,"banned_until",None) else None,"role":(u.app_metadata or {}).get("role","user")} for u in items]
@app.post("/admin/invite")
def invite(payload:Invite,user=Depends(current_user)):
    require_admin(user)
    try:
        result=admin_client().auth.admin.invite_user_by_email(payload.email,options={"data":{"full_name":payload.full_name}})
        return {"id":result.user.id,"email":result.user.email,"invited":True}
    except Exception as e: raise HTTPException(400,f"Invitation failed: {e}")
@app.patch("/admin/users/{uid}/access")
def access(uid:str,payload:Access,user=Depends(current_user)):
    require_admin(user)
    if uid==user.id: raise HTTPException(400,"You cannot suspend your own admin account.")
    try:
        admin_client().auth.admin.update_user_by_id(uid,{"ban_duration":"876000h" if payload.banned else "none"})
        return {"id":uid,"banned":payload.banned}
    except Exception as e: raise HTTPException(400,f"Access update failed: {e}")
@app.get("/jobs/{job_id}/tailored-cv")
def tailored_cv(job_id:str,user=Depends(current_user)):
    client=db()
    job=client.table("saved_jobs").select("*").eq("id",job_id).eq("user_id",user.id).maybe_single().execute().data
    if not job: raise HTTPException(404,"Job not found.")
    p=client.table("profiles").select("*").eq("id",user.id).maybe_single().execute().data or {}
    doc=Document(); doc.styles["Normal"].font.name="Aptos"; doc.styles["Normal"].font.size=Pt(10)
    doc.add_heading(p.get("full_name") or "Candidate",0)
    doc.add_paragraph(" | ".join(x for x in [user.email,p.get("phone"),p.get("location")] if x))
    doc.add_heading(p.get("headline") or "Professional Profile",1)
    if p.get("professional_summary"): doc.add_paragraph(p["professional_summary"])
    doc.add_heading("Target role",1); doc.add_paragraph(f'{job["title"]} | {job["company"]}')
    if p.get("skills"): doc.add_heading("Skills",1); doc.add_paragraph(", ".join(p["skills"]))
    for title,key in [("Employment history","employment_history"),("Education","qualifications")]:
        entries=p.get(key) or []
        if entries:
            doc.add_heading(title,1)
            for item in entries:
                doc.add_heading(f'{item.get("job_title",item.get("qualification",""))} | {item.get("company",item.get("institution",""))}',2)
                for bullet in item.get("responsibilities",[])+item.get("achievements",[]): doc.add_paragraph(bullet,style="List Bullet")
    if p.get("certifications"): doc.add_heading("Certifications",1); doc.add_paragraph(", ".join(p["certifications"]))
    stream=BytesIO(); doc.save(stream); stream.seek(0)
    return StreamingResponse(stream,media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",headers={"Content-Disposition":'attachment; filename="tailored_cv.docx"'})
