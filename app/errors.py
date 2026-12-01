"""Понятные ошибки API: что не так и как исправить.

Формат любой ошибки:
    {"error": {"code": "...", "message": "...", "how_to_fix": "...", "details": {...}}}
code — для программ (не меняется), message и how_to_fix — по-русски, для людей и агентов.
"""

from __future__ import annotations

import difflib

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# Все имена полей, которые принимает API, — чтобы подсказать при опечатке.
KNOWN_FIELDS: set[str] = set()


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, how_to_fix: str | None = None, **details):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.how_to_fix = how_to_fix
        self.details = details

    def body(self) -> dict:
        error = {"code": self.code, "message": self.message}
        if self.how_to_fix:
            error["how_to_fix"] = self.how_to_fix
        if self.details:
            error["details"] = self.details
        return {"error": error}

    def response(self) -> JSONResponse:
        return JSONResponse(self.body(), status_code=self.status)


def not_found(what: str, ident: object, how_to_fix: str | None = None) -> ApiError:
    return ApiError(404, "not_found", f"{what} {ident} не найден.", how_to_fix or "Проверьте id.")


_PROBLEMS = {
    "missing": "обязательное поле не заполнено",
    "extra_forbidden": "неизвестное поле",
    "string_type": "нужна строка",
    "int_parsing": "нужно целое число",
    "int_type": "нужно целое число",
    "int_from_float": "нужно целое число",
    "float_parsing": "нужно число",
    "float_type": "нужно число",
    "bool_parsing": "нужно true или false",
    "bool_type": "нужно true или false",
    "list_type": "нужен список [...]",
    "dict_type": "нужен объект {...}",
    "model_type": "нужен объект {...}",
    "model_attributes_type": "нужен объект {...}",
    "json_invalid": "тело запроса — некорректный JSON",
    "literal_error": "недопустимое значение",
    "string_too_long": "слишком длинная строка",
    "too_short": "список пуст или слишком короткий",
    "too_long": "слишком длинный список",
    "greater_than_equal": "значение меньше допустимого",
    "union_tag_invalid": "недопустимое значение",
}


def describe_validation_errors(errors: list[dict], prefix: str = "") -> list[dict]:
    """Ошибки pydantic → список {field, problem, did_you_mean?, allowed?} по-русски."""
    problems = []
    for e in errors:
        loc = [str(x) for x in e.get("loc", ()) if x not in ("body",)]
        field = prefix + ".".join(loc) if loc else (prefix.rstrip(".") or "(тело запроса)")
        item = {"field": field, "problem": _PROBLEMS.get(e.get("type"), e.get("msg", "ошибка"))}
        if e.get("type") == "extra_forbidden" and loc:
            match = difflib.get_close_matches(loc[-1], KNOWN_FIELDS, n=1, cutoff=0.6)
            if match:
                item["did_you_mean"] = match[0]
        if e.get("type") == "literal_error":
            item["allowed"] = (e.get("ctx") or {}).get("expected")
        problems.append(item)
    return problems


def invalid_request(problems: list[dict]) -> ApiError:
    shown = "; ".join(
        f"{p['field']} — {p['problem']}" + (f" (может, {p['did_you_mean']}?)" if p.get("did_you_mean") else "")
        for p in problems[:5]
    )
    more = f" и ещё {len(problems) - 5}" if len(problems) > 5 else ""
    return ApiError(
        422,
        "invalid_request",
        f"Неверные данные запроса: {shown}{more}.",
        "Исправьте перечисленные поля и повторите запрос. Описание всех полей: /api/openapi.json",
        problems=problems,
    )


async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return exc.response()


async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return invalid_request(describe_validation_errors(exc.errors())).response()


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 404:
        err = ApiError(404, "no_such_endpoint", f"Нет такого адреса: {request.method} {request.url.path}.",
                       "Список методов API: /docs (или /api/openapi.json).")
    elif exc.status_code == 405:
        err = ApiError(405, "method_not_allowed",
                       f"Метод {request.method} не поддерживается для {request.url.path}.",
                       "Проверьте метод (GET/POST/PATCH/PUT/DELETE) в /docs.")
    else:
        err = ApiError(exc.status_code, "http_error", str(exc.detail))
    return err.response()
