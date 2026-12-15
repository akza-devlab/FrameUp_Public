"""Two small layers in front of every request: a size limit that turns big bodies away
before anything reads them, and the security headers every page and answer carries, so an
install behind any proxy (or none) gets them."""

MAX_BODY = 256 * 1024   # the largest real request, the settings, is a few kilobytes

CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self'; "
       "connect-src 'self' https://geocoding-api.open-meteo.com; manifest-src 'self'; "
       "frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")

HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), interest-cohort=()"),
]


# The control app and dashboard files: a proxy or browser may keep them, but must ask whether
# they changed before using them (a cheap 304 when not), so a deploy shows at once.
APP_FILES = ("/control/", "/dashboard/")

UPLOAD_PATH = "/v1/art"
MAX_UPLOAD_BODY = 12 * 1024 * 1024 + 1024   # art images only; see art.MAX_UPLOAD


class _TooLarge(Exception):
    pass


async def _refuse(send) -> None:
    body = b'{"detail":"request too large"}'
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())] + HEADERS})
    await send({"type": "http.response.body", "body": body})


class Guard:
    def __init__(self, app, max_body: int = MAX_BODY):
        self.app, self.max_body = app, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.max_body
        if scope["method"] == "POST" and scope["path"] == UPLOAD_PATH:
            limit = max(limit, MAX_UPLOAD_BODY)
        for name, value in scope["headers"]:
            if name == b"content-length" and (not value.isdigit() or int(value) > limit):
                return await _refuse(send)

        seen, started = 0, False

        async def limited_receive():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:    # a chunked body with no length given
                    raise _TooLarge
            return message

        async def secured_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [h for h in HEADERS if h[0] not in present]
                if scope["path"].startswith(APP_FILES) and b"cache-control" not in present:
                    extra.append((b"cache-control", b"no-cache"))
                if scope.get("scheme") == "https" and b"strict-transport-security" not in present:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                message = {**message, "headers": list(message.get("headers", [])) + extra}
            await send(message)

        try:
            await self.app(scope, limited_receive, secured_send)
        except _TooLarge:
            if not started:
                await _refuse(send)
