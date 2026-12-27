"""API data and authorization decisions must not be replayed from HTTP caches."""


class ApiNoStoreMiddleware:
    """Plain ASGI send wrapper: keep authenticated review context in its task."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/"):
            return await self.app(scope, receive, send)

        async def no_store(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                vary = []
                for name, value in headers:
                    if name.lower() == b"vary":
                        vary.extend(part.strip() for part in value.split(b",") if part.strip())
                for name in (b"Cookie", b"Authorization"):
                    if name.lower() not in {part.lower() for part in vary}:
                        vary.append(name)
                headers = [(name, value) for name, value in headers
                           if name.lower() not in {b"cache-control", b"pragma", b"expires", b"vary"}]
                headers.extend([(b"cache-control", b"private, no-store"), (b"pragma", b"no-cache"),
                                (b"expires", b"0"), (b"vary", b", ".join(vary))])
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, no_store)
