from fastapi import Header, HTTPException
from supabase import create_client
from app.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
def admin_client():
    return create_client(SUPABASE_URL,SUPABASE_SERVICE_ROLE_KEY)
def current_user(authorization: str|None=Header(default=None)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401,"Please sign in.")
    try:
        user=admin_client().auth.get_user(authorization.split(" ",1)[1]).user
        if not user: raise ValueError()
        return user
    except Exception:
        raise HTTPException(401,"Session invalid or expired.")
def require_admin(user):
    if (getattr(user,"app_metadata",{}) or {}).get("role")!="admin":
        raise HTTPException(403,"Administrator access required.")
