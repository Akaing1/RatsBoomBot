"""Unregistered POST adapter for isolated WebSub delivery tests."""

from starlette.requests import Request
from starlette.responses import Response

from bot.services.channels.youtube_uploads import InvalidHint, UploadTrigger
from bot.services.channels.youtube_websub import MAX_BYTES
from config.settings import settings


async def upload_callback(request: Request, owner: str, trigger: UploadTrigger) -> Response:
    if not settings.DISCORD_MEDIA_ENABLED:
        return Response(status_code=404)
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    signatures = request.headers.getlist("x-hub-signature")
    if len(signatures) != 1:
        return Response(status_code=400)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            return Response(status_code=413)
        body.extend(chunk)
    try:
        await trigger.notify(owner, bytes(body), signatures[0])
    except InvalidHint:
        return Response(status_code=400)
    except Exception:
        # Never expose transport exceptions, credentials or payloads to the hub.
        return Response(status_code=503)
    return Response(status_code=202)
