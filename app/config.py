"""Настройки сервиса. Читаются из .env рядом с кодом (MONTAGE_ROOT/_app/.env)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
# MB_ENV_FILE нужен только тестам: они работают со своим .env и своей папкой.
DESKTOP_HOME = Path(os.environ["APPDATA"]) / "Montage Board" if os.getenv("MB_DESKTOP") == "1" else None
ENV_FILE = DESKTOP_HOME / ".env" if DESKTOP_HOME else Path(os.getenv("MB_ENV_FILE") or APP_DIR / ".env")
load_dotenv(ENV_FILE, encoding="utf-8")

# Сервис слушает только этот компьютер. Из локальной сети его не видно,
# снаружи он доступен только через Cloudflare Tunnel. Намеренно не в .env.
BIND_HOST = "127.0.0.1"


def _optional_int(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


def _flag(value: str | None, default: bool) -> bool:
    value = (value or "").strip().lower()
    if not value:
        return default
    return value in ("1", "on", "yes", "true", "да")


def _list(value: str | None) -> tuple[str, ...]:
    """Список через «,» или «;» — в нижнем регистре, без пустых."""
    parts = (value or "").replace(";", ",").split(",")
    return tuple(p.strip().lower() for p in parts if p.strip())


def _find_tool(env_value: str | None, name: str, sibling_of: str | None = None) -> str | None:
    """ffmpeg / ffprobe: путь из .env, рядом с ffmpeg или из PATH. None — не найден."""
    value = (env_value or "").strip().strip('"')
    if value:
        return value if Path(value).is_file() else None
    if sibling_of:
        candidate = Path(sibling_of).with_name(name + Path(sibling_of).suffix)
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def _key_file() -> Path | None:
    """Файл ключа LiteLLM: LITELLM_API_KEY_FILE или credential systemd (LoadCredential=litellm_key:…)."""
    if value := (os.getenv("LITELLM_API_KEY_FILE") or "").strip():
        return Path(value)
    if folder := os.getenv("CREDENTIALS_DIRECTORY"):
        return Path(folder) / "litellm_key"
    return None


@dataclass(frozen=True)
class Settings:
    montage_root: Path
    env_file: Path
    local_port: int
    tunnel_port: int | None
    disk_warn_gb: float
    human_name: str
    claim_minutes: int
    max_upload_mb: int
    approved_mode: str  # "hardlink" или "copy"
    ffmpeg: str | None  # миниатюры и постеры; без него интерфейс показывает оригиналы
    ffprobe: str | None  # длительность, размер кадра, fps
    # Человек на LOCAL_PORT: on — сессия выдаётся при открытии страницы (ПК владельца);
    # off — порт только для API по ключу (сервер, где до loopback достают другие процессы).
    local_human: bool = True
    # Cloudflare Access для интерфейса через туннель. Пока не заданы все три — интерфейс
    # через туннель закрыт («Вход закрыт»), API по ключу работает.
    access_team_domain: str = ""  # <команда>.cloudflareaccess.com
    access_aud: str = ""  # Application Audience (AUD) Tag приложения интерфейса
    access_allowed_emails: tuple[str, ...] = ()
    # Сборщик промтов: модель через LiteLLM. Ключ — только файлом (systemd LoadCredential), не в .env.
    llm_url: str = "http://127.0.0.1:4000"
    llm_model: str = "brain-deepseek"
    llm_key_file: Path | None = None
    llm_vision: bool = False  # on — модель видит картинки: этапам last и video передаётся первый кадр
    llm_thinking: bool = True  # off — модель отвечает без скрытых рассуждений (дешевле и быстрее)
    llm_timeout: int = 180
    desktop_home: Path | None = None

    @property
    def projects_root(self) -> Path:
        if self.desktop_home:
            from .desktop_profile import load

            profile = load(self.desktop_home)
            return Path(profile["projects"]) if profile else self.desktop_home / "Projects"
        return self.montage_root

    @property
    def data_dir(self) -> Path:
        return self.desktop_home / "data" if self.desktop_home else self.montage_root / "_data"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def backup_dir(self) -> Path:
        return self.desktop_home / "backups" if self.desktop_home else self.montage_root / "_backup"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "montage.db"

    @classmethod
    def from_env(cls) -> "Settings":
        mode = (os.getenv("APPROVED_MODE") or "hardlink").strip().lower()
        ffmpeg = _find_tool(os.getenv("FFMPEG"), "ffmpeg")
        return cls(
            montage_root=Path(os.getenv("MONTAGE_ROOT") or APP_DIR.parent).resolve(),
            env_file=ENV_FILE,
            local_port=int(os.getenv("LOCAL_PORT", "8765")),
            tunnel_port=None if DESKTOP_HOME else _optional_int(os.getenv("TUNNEL_PORT")),
            disk_warn_gb=float(os.getenv("DISK_WARN_GB", "2")),
            human_name=(os.getenv("HUMAN_NAME") or "Владелец").strip(),
            claim_minutes=int(os.getenv("CLAIM_MINUTES", "30")),
            max_upload_mb=int(os.getenv("MAX_UPLOAD_MB", "1024")),
            approved_mode=mode if mode in ("hardlink", "copy") else "hardlink",
            ffmpeg=ffmpeg,
            ffprobe=_find_tool(os.getenv("FFPROBE"), "ffprobe", sibling_of=ffmpeg),
            local_human=True if DESKTOP_HOME else _flag(os.getenv("LOCAL_HUMAN"), default=True),
            access_team_domain=(os.getenv("ACCESS_TEAM_DOMAIN") or "").strip().lower()
                .removeprefix("https://").rstrip("/"),
            access_aud=(os.getenv("ACCESS_AUD") or "").strip(),
            access_allowed_emails=_list(os.getenv("ACCESS_ALLOWED_EMAILS")),
            llm_url=(os.getenv("LITELLM_URL") or "http://127.0.0.1:4000").strip().rstrip("/"),
            llm_model=(os.getenv("LLM_MODEL") or "brain-deepseek").strip(),
            llm_key_file=_key_file(),
            llm_vision=_flag(os.getenv("LLM_VISION"), default=False),
            llm_thinking=_flag(os.getenv("LLM_THINKING"), default=True),
            llm_timeout=int(os.getenv("LLM_TIMEOUT", "180")),
            desktop_home=DESKTOP_HOME,
        )


settings = Settings.from_env()
