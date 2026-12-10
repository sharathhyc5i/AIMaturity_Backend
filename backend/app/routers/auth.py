from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from ..auth import CurrentUser, current_user, easy_auth_enabled
from ..config import settings

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/config")
def auth_config():
    """Public: how the web app should sign people in."""
    return dict(
        mode=settings.auth_mode,
        # App Service Authentication endpoints (same site as the app)
        me_url="/.auth/me",
        login_url="/.auth/login/aad",
        logout_url="/.auth/logout",
        ready=settings.auth_mode != "microsoft" or easy_auth_enabled(),
        allowed_domains=sorted(settings.domain_set),
    )


@router.get("/me")
def me(user: CurrentUser = Depends(current_user)):
    return dict(email=user.email, name=user.name, role=user.role)


def _origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme in ("http", "https") and p.netloc else ""


@router.get("/return", include_in_schema=False)
def back_to_app(to: str = "/"):
    """Where Microsoft sign-in comes back to when the web app is on another site.

    App Service only returns people to paths on its own site unless the other site is on its
    allowed-redirect list, so sign-in comes back here and this forwards to the web app. It only
    forwards to the sites in CORS_ORIGINS, so it cannot be used to send people anywhere else."""
    allowed = [o.strip().rstrip("/") for o in settings.cors_origins.split(",") if o.strip()]
    if _origin(to) in {o.lower() for o in allowed}:
        return RedirectResponse(to, status_code=302)
    # Unknown or relative target: the web app's start page (the first https site listed)
    home = next((o for o in allowed if o.startswith("https://")), allowed[0] if allowed else "")
    return RedirectResponse(f"{home}/" if home else "/", status_code=302)
