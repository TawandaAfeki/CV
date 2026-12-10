import re, httpx
from app.config import ADZUNA_APP_ID, ADZUNA_APP_KEY
def tokens(text):
    return set(re.findall(r"[a-zA-Z][a-zA-Z0-9+#.]{1,}",(text or "").lower()))
def score_job(job,profile,prefs):
    profile_words=tokens(" ".join([profile.get("headline",""),profile.get("professional_summary","")," ".join(profile.get("skills") or [])]))
    job_words=tokens(job.get("title","")+" "+job.get("description",""))
    matched=sorted(profile_words & job_words)
    skills=profile.get("skills") or []
    missing=[s for s in skills if not (tokens(s)&job_words)]
    title_match=any(tokens(t)&tokens(job.get("title","")) for t in (prefs.get("job_titles") or []))
    score=min(100,round((len(matched)/max(1,min(18,len(profile_words))))*70+(30 if title_match else 0),1))
    return score,matched[:20],missing[:20]
async def collect_jobs(prefs):
    titles=prefs.get("job_titles") or ["Data Analyst"]
    locations=prefs.get("locations") or ["South Africa"]
    jobs=[]
    async with httpx.AsyncClient(timeout=25,follow_redirects=True) as client:
        if ADZUNA_APP_ID and ADZUNA_APP_KEY:
            for title in titles[:5]:
                try:
                    r=await client.get("https://api.adzuna.com/v1/api/jobs/za/search/1",params={"app_id":ADZUNA_APP_ID,"app_key":ADZUNA_APP_KEY,"results_per_page":50,"what":title,"where":locations[0]})
                    r.raise_for_status()
                    for x in r.json().get("results",[]):
                        jobs.append({"source":"Adzuna","external_id":str(x.get("id","")),"title":x.get("title",""),"company":(x.get("company") or {}).get("display_name",""),"location":(x.get("location") or {}).get("display_name",""),"description":x.get("description",""),"url":x.get("redirect_url",""),"work_arrangement":"","employment_type":""})
                except httpx.HTTPError: pass
        try:
            r=await client.get("https://remotive.com/api/remote-jobs",params={"search":titles[0]})
            r.raise_for_status()
            for x in r.json().get("jobs",[])[:60]:
                jobs.append({"source":"Remotive","external_id":str(x.get("id","")),"title":x.get("title",""),"company":x.get("company_name",""),"location":x.get("candidate_required_location","Remote"),"description":x.get("description",""),"url":x.get("url",""),"work_arrangement":"Remote","employment_type":x.get("job_type","")})
        except httpx.HTTPError: pass
        try:
            r=await client.get("https://jobicy.com/api/v2/remote-jobs",params={"count":50,"tag":titles[0]})
            r.raise_for_status()
            for x in r.json().get("jobs",[]):
                jobs.append({"source":"Jobicy","external_id":str(x.get("id","")),"title":x.get("jobTitle",""),"company":x.get("companyName",""),"location":x.get("jobGeo","Remote"),"description":x.get("jobDescription",""),"url":x.get("url",""),"work_arrangement":"Remote","employment_type":x.get("jobType","")})
        except httpx.HTTPError: pass
    unique=[]; seen=set()
    for j in jobs:
        key=(j["source"],j["external_id"] or j["url"])
        if j["url"] and key not in seen: seen.add(key); unique.append(j)
    return unique
