"""Request origin and sanitized validation errors shared by the working screen and coding API."""
from typing import Any
import uuid
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute


class PlatformError(Exception):
    def __init__(self, status: int, code: str, message: str, fields=None, details=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = list(fields or [])
        self.details = dict(details or {})
        self.retryable = bool(retryable)

    def envelope(self, request_id: str) -> dict[str, Any]:
        return {"error": {"status": self.status, "code": self.code, "message": self.message,
                          "request_id": request_id, "fields": self.fields, "details": self.details,
                          "retryable": self.retryable}}

def _same_origin(request):
    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer")
        if referer:
            parsed = urlsplit(referer)
            origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin == f"{request.url.scheme}://{request.url.netloc}"


class PlatformRoute(APIRoute):
    def get_route_handler(self):
        inner = super().get_route_handler()

        async def handle(request):
            request_id = uuid.uuid4().hex
            request.state.platform_request_id = request_id
            try:
                cookie_write = (request.method not in {"GET", "HEAD", "OPTIONS"}
                    and request.cookies.get("hive_session")
                    and not request.headers.get("authorization", "").startswith("Bearer "))
                if cookie_write and not _same_origin(request):
                    raise PlatformError(403, "ORIGIN_REJECTED", "Session writes must come from the same origin.")
                response = await inner(request)
            except PlatformError as error:
                response = JSONResponse(error.envelope(request_id), status_code=error.status)
            except HTTPException as error:
                message = "Sign in to the live workspace first." if error.status_code == 401 else "Cannot complete the request."
                response = JSONResponse(PlatformError(error.status_code, "UNAUTHENTICATED"
                    if error.status_code == 401 else "REQUEST_REJECTED", message).envelope(request_id),
                    status_code=error.status_code)
            except RequestValidationError as error:
                fields = [{"field": ".".join(str(x) for x in item["loc"]),
                           "code": item["type"], "message": "Invalid request field format."}
                          for item in error.errors()]
                response = JSONResponse(PlatformError(422, "VALIDATION_FAILED",
                    "Check the request fields.", fields=fields).envelope(request_id), status_code=422)
            response.headers["X-Request-Id"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle
