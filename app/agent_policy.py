"""Политика API для токенов агентов."""

from .keys import ROLES

HUMAN = "human"

WRITES = {
    ("POST", "/api/shots/{shot_id}/comments"): "comment",
    ("POST", "/api/projects/{project_id}/shots"): "generate",
    ("PATCH", "/api/shots/{shot_id}"): "generate",
    ("POST", "/api/shots/{shot_id}/claim"): "generate",
    ("POST", "/api/shots/{shot_id}/release"): "generate",
    ("POST", "/api/shots/{shot_id}/status"): "generate",
    ("POST", "/api/projects/{project_id}/import"): "generate",
    ("POST", "/api/shots/{shot_id}/files"): "generate",
    ("POST", "/api/shots/{shot_id}/chain-frame"): "generate",
    ("PUT", "/api/shots/{shot_id}/plan"): "generate",
    ("POST", "/api/shots/{shot_id}/plan/draft"): "generate",
    ("POST", "/api/shots/{shot_id}/prompts/generate"): "generate",
    ("POST", "/api/shots/{shot_id}/prompts"): "generate",
    ("PUT", "/api/shots/{shot_id}/attachments"): "generate",
    ("POST", "/api/shots/{shot_id}/regenerations"): "generate",
    ("POST", "/api/projects"): "admin",
    ("POST", "/api/projects/{project_id}/duplicate"): "admin",
    ("PATCH", "/api/projects/{project_id}"): "admin",
    ("POST", "/api/projects/{project_id}/inputs"): "admin",
    ("PUT", "/api/projects/{project_id}/order"): "admin",
    ("POST", "/api/files/{file_id}/make-current"): "admin",
    ("POST", "/api/prompts/{version_id}/make-current"): "admin",
    ("POST", "/api/transcripts/{version_id}/make-current"): "admin",
    ("PUT", "/api/templates/{key}"): "admin",
    ("POST", "/api/tools"): "admin",
    ("PATCH", "/api/tools/{tool_id}"): "admin",
    ("DELETE", "/api/tools/{tool_id}"): "admin",
    ("POST", "/api/projects/{project_id}/export/save"): "admin",
    ("DELETE", "/api/projects/{project_id}"): HUMAN,
    ("DELETE", "/api/shots/{shot_id}"): HUMAN,
    ("DELETE", "/api/files/{file_id}"): HUMAN,
    ("POST", "/p/{project_id}/shot-status"): HUMAN,
    ("POST", "/p/{project_id}/clear-shots"): HUMAN,
    ("POST", "/api/shots/{shot_id}/prompts/rewrite"): HUMAN,
    ("POST", "/api/setup"): HUMAN,
    ("POST", "/api/setup/check"): HUMAN,
    ("PATCH", "/api/settings/ai"): HUMAN,
    ("POST", "/api/settings/ai/providers/{provider_id}/check"): HUMAN,
    ("POST", "/api/settings/agents"): HUMAN,
    ("DELETE", "/api/settings/agents/{name}"): HUMAN,
    ("PATCH", "/api/settings/agents/{name}"): HUMAN,
}

# Уже выданные ключи сохраняют прежние права. Доступ к новым заданиям
# появляется после явного выбора уровня в управлении ключами.
SCOPED_ONLY = {("POST", "/api/shots/{shot_id}/regenerations")}


def required(method: str, path: str) -> str:
    if method in ("GET", "HEAD"):
        return HUMAN if path == "/api/setup" or path.startswith("/api/settings/") else "read"
    return WRITES.get((method, path), HUMAN)


def allowed(role: str, minimum: str) -> bool:
    return minimum != HUMAN and ROLES.index(role) >= ROLES.index(minimum)
