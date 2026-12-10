import logging
from fastapi import Header, HTTPException
from supabase import create_client
from app.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY

logger = logging.getLogger(__name__)

def admin_client():
    return create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)


def current_user(authorization: str | None = Header(default=None)):

    logger.warning(
        "AUTH CHECK: Authorization header received: %s",
        bool(authorization)
    )

    if not authorization or not authorization.lower().startswith("bearer "):
        logger.error("AUTH CHECK: Missing or invalid Authorization header")
        raise HTTPException(status_code=401, detail="Please sign in.")

    token = authorization.split(" ", 1)[1].strip()

    logger.warning("AUTH CHECK: Token received, length: %s", len(token))

    try:
        response = admin_client().auth.get_user(token)
        user = response.user

        if not user:
            logger.error("AUTH CHECK: Supabase returned no user")
            raise HTTPException(status_code=401, detail="No authenticated user returned.")

        logger.warning("AUTH CHECK: Supabase successfully verified user")
        return user

    except HTTPException:
        raise

    except Exception:
        logger.exception("AUTH CHECK: Supabase token verification failed")
        raise HTTPException(
            status_code=401,
            detail="Authentication verification failed."
        )


def require_admin(user):
    if (getattr(user, "app_metadata", {}) or {}).get("role") != "admin":
        raise HTTPException(
            status_code=403,
            detail="Administrator access required."
        )
