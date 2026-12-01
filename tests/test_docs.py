"""Документация для агентов не расходится с кодом: методы, этапы, ошибки."""

import re
from pathlib import Path

from app.main import app
from app.prompt_builder import BUILD_STAGES

DOC = (Path(__file__).parent.parent / "docs" / "API.md").read_text(encoding="utf-8")


def _routes() -> set[tuple[str, str]]:
    return {(m.upper(), re.sub(r"\{[^}]+\}", "{}", path)) for path, item in app.openapi()["paths"].items()
            for m in item if m in ("get", "post", "put", "patch", "delete")} | {("GET", "/api/openapi.json")}


def _exists(method: str, path: str) -> bool:
    """Путь из документа — шаблон ({id}) или конкретный (/api/shots/12) — есть среди методов доски."""
    concrete = re.sub(r"\{[^}]+\}", "x", path)
    return any(m == method and re.fullmatch(p.replace("{}", "[^/]+"), concrete) for m, p in _routes())


def test_every_method_in_the_doc_exists():
    found = re.findall(r"`?(GET|POST|PUT|PATCH|DELETE) (/api/[^\s`?\"')|]+)", DOC)
    missing = [(m, p) for m, p in found if not _exists(m, p.rstrip(".,;…"))]
    assert len(found) > 30 and not missing


def test_curl_examples_use_existing_paths():
    for path in re.findall(r"\$MB(/api/[^\s\"'?]+)", DOC):
        assert any(_exists(m, path) for m in ("GET", "POST", "PUT", "PATCH", "DELETE")), path


def test_builder_section_covers_all_stages_and_codes():
    section = DOC[DOC.index("## Как собирать промты"):DOC.index("## Файлы")]
    for stage in (*BUILD_STAGES, "simplify"):
        assert f"`{stage}`" in section, stage
    for word in ("base_version", "input_hash", "package_outdated", "prompt-package", "plan/draft", "chain-frame", "stale", "role"):
        assert word in section, word


def test_error_codes_in_the_doc_are_raised_by_the_code():
    source = "".join(p.read_text(encoding="utf-8") for p in (Path(__file__).parent.parent / "app").glob("*.py"))
    table = DOC[DOC.index("| HTTP | `code`"):]
    codes = set(re.findall(r"`([a-z_]+)`", table)) - {"code", "details", "kind", "did_you_mean", "on_conflict", "update", "skip",
                                                       "available", "base_version", "input_hash"}
    unknown = [c for c in codes if f'"{c}"' not in source and not c.endswith("_") and "*" not in c]
    assert not unknown, unknown
