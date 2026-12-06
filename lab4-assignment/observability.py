"""أدوات مشتركة للمراقبة: معرّف الطلب، السجل JSON، وتنسيق الأخطاء."""
import json
import logging
import os
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_request_id: ContextVar[str] = ContextVar("request_id", default="-")


def request_id() -> str:
    return _request_id.get()


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "request_id": request_id(),
            "message": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            kind, error = record.exc_info[0], record.exc_info[1]
            entry["error"] = f"{kind.__name__}: {(str(error).splitlines() or [''])[0]}"
        return json.dumps(entry, ensure_ascii=False)


def get_logger(service: str) -> logging.Logger:
    logger = logging.getLogger(service)
    logger.handlers.clear()
    handlers = [logging.StreamHandler(sys.stdout)]
    if os.getenv("LOG_FILE"):
        handlers.append(logging.FileHandler(os.environ["LOG_FILE"], encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(JsonFormatter(service))
        logger.addHandler(handler)
    logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    logger.propagate = False
    return logger


def error_body(status: int, message: str, details: list | None = None) -> dict:
    body = {"status": status, "message": message, "request_id": request_id()}
    if details:
        body["details"] = details
    return {"error": body}


def setup(app: FastAPI, service: str) -> logging.Logger:
    log = get_logger(service)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        token = _request_id.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error")
            response = JSONResponse(error_body(500, "Internal server error"), status_code=500)
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        response.headers["X-Request-ID"] = rid
        log.info("request", extra={"fields": {
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "duration_ms": duration_ms,
        }})
        _request_id.reset(token)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return JSONResponse(error_body(exc.status_code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = []
        for error in exc.errors():
            location = error.get("loc", ())
            field = ".".join(str(part) for part in location[1:]) or str(location[0])
            details.append({"field": field, "problem": error.get("msg", "Invalid value")})
        log.warning("invalid request", extra={"fields": {"problems": len(details)}})
        return JSONResponse(error_body(422, "The request is not valid", details), status_code=422)

    return log
