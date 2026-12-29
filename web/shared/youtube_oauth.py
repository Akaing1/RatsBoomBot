import hmac
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from config.settings import settings

YOUTUBE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_URL = "https://www.googleapis.com/youtube/v3"
YOUTUBE_CHAT_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


@dataclass(frozen=True)
class YouTubeTokenResponse:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: str
    subject_key: str = field(default="", repr=False)
    client_id: str = ""


@dataclass(frozen=True)
class YouTubeChannel:
    channel_id: str
    title: str


def _binding(purpose: str, value: str) -> str:
    return hmac.digest(settings.SESSION_SECRET.encode(), (purpose + ":" + value).encode(), "sha256").hex()


async def _google_keys() -> dict:
    # Fixed Google JWKS endpoint. Never resolve a URL supplied in a token.
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get("https://www.googleapis.com/oauth2/v3/certs")
        response.raise_for_status()
        return response.json()


async def verify_google_identity(raw: str, nonce: str) -> str:
    """Google OIDC authorization-code flow. Neither raw token nor subject leaves this verifier."""
    if not settings.YOUTUBE_OPENID_ENABLED:
        raise ValueError("OpenID identity verification is disabled.")
    import jwt

    try:
        if not isinstance(raw, str) or len(raw) > 16384 or not nonce or not settings.YOUTUBE_CLIENT_ID:
            raise ValueError
        header = jwt.get_unverified_header(raw)
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid or header["alg"] != "RS256":
            raise ValueError
        key, = [k for k in (await _google_keys())["keys"] if k.get("kid") == kid
                and k.get("use", "sig") == "sig" and k.get("alg", "RS256") == "RS256" and k["kty"] == "RSA"]
        claims = jwt.decode(raw, jwt.PyJWK.from_dict(key, algorithm="RS256").key,
                            algorithms=["RS256"], audience=settings.YOUTUBE_CLIENT_ID,
                            issuer=["accounts.google.com", "https://accounts.google.com"],
                            options={"strict_aud": True, "require": ["iss", "aud", "iat", "exp", "nonce", "sub"]})
        subject = claims["sub"]
        if (claims.get("azp", settings.YOUTUBE_CLIENT_ID) != settings.YOUTUBE_CLIENT_ID
                or not isinstance(claims["nonce"], str) or not hmac.compare_digest(claims["nonce"], nonce)
                or not isinstance(subject, str) or not subject.isascii() or not subject.isprintable()
                or not subject.strip() or len(subject) > 255
                or type(claims["iat"]) is not int or type(claims["exp"]) is not int):
            raise ValueError
        return _binding("https://accounts.google.com", subject)
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError, OverflowError, httpx.HTTPError):
        raise ValueError("Google identity could not be verified. Restart YouTube authorization.") from None


def build_youtube_oauth_url(state: str) -> str:
    params = {
        "client_id": settings.YOUTUBE_CLIENT_ID,
        "redirect_uri": settings.YOUTUBE_REDIRECT_URI,
        "response_type": "code",
        "scope": YOUTUBE_CHAT_SCOPE,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state
    }
    if settings.YOUTUBE_OPENID_ENABLED:
        params.update(scope="openid " + YOUTUBE_CHAT_SCOPE, nonce=_binding("youtube-nonce", state),
                      include_granted_scopes="false")
    return f"{YOUTUBE_AUTHORIZE_URL}?{urlencode(params)}"


async def exchange_youtube_code(code: str, state: str | None = None) -> YouTubeTokenResponse:
    if settings.YOUTUBE_OPENID_ENABLED and not state:
        raise ValueError("Missing YouTube authorization state.")
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            YOUTUBE_TOKEN_URL,
            data={
                "client_id": settings.YOUTUBE_CLIENT_ID,
                "client_secret": settings.YOUTUBE_CLIENT_SECRET,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": settings.YOUTUBE_REDIRECT_URI
            }
        )
    response.raise_for_status()
    payload = response.json()
    refresh_token = payload.get("refresh_token")

    if not refresh_token:
        raise ValueError("Google did not provide a refresh token. Revoke the existing app connection and try again.")

    expires_at = datetime.now(UTC) + timedelta(seconds=int(payload.get("expires_in", 3600)))
    if not settings.YOUTUBE_OPENID_ENABLED:
        return YouTubeTokenResponse(payload["access_token"], refresh_token, expires_at.isoformat())
    identity = await verify_google_identity(payload.get("id_token"), _binding("youtube-nonce", state))
    return YouTubeTokenResponse(payload["access_token"], refresh_token, expires_at.isoformat(), identity, settings.YOUTUBE_CLIENT_ID)


async def fetch_youtube_channel(access_token: str) -> YouTubeChannel:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            f"{YOUTUBE_API_URL}/channels",
            params={"part": "id,snippet", "mine": "true", "maxResults": 1},
            headers={"Authorization": f"Bearer {access_token}"}
        )
    response.raise_for_status()
    items = response.json().get("items", [])

    if not items:
        raise ValueError("The selected Google account does not have a YouTube channel.")

    item = items[0]
    return YouTubeChannel(str(item["id"]), str(item.get("snippet", {}).get("title") or item["id"]))
