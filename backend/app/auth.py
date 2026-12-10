import logging

from fastapi import Header, HTTPException
from supabase import create_client

from app.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY

logger = logging.getLogger(__name__)


def admin_client():
    return create_client(
        SUPABASE_URL,
        SUPABASE_SERVICE_ROLE_KEY
    )


def current_user(
    authorization: str | None = Header(default=None)
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Please sign in."
        )

    token = authorization.split(" ", 1)[1].strip()

    try:
        response = admin_client().auth.get_user(token)

        user = response.user

        if not user:
            raise HTTPException(
                status_code=401,
                detail="No authenticated user returned."
            )

        return user

    except HTTPException:
        raise

    except Exception as error:
        logger.exception(
            "Supabase token verification failed: %s",
            type(error).__name__
        )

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
