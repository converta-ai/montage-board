# Montage Board

**A shot table where a human and AI agents make a video together.**
Each project is one table: the brief on top, then the script shot by shot — first frame,
last frame, prompts, the generated clip, status and comments. You work in the browser;
agents work through a REST API with their own keys. Files stay on your disk.

[English](#why) · [Русский](#русский) · [Українська](#українська)

---

## Why

AI video is assembled from dozens of generated pieces. Without a single table, prompts,
frames and clips scatter across chats and folders, and nobody knows which shot is final,
which one is being regenerated, or which file is the latest. Montage Board makes the table
the source of truth — for you and for every agent.

## What it does

- **Projects and briefs** — voice-over, script, references, client notes, characters with
  reference images. Duplicate a project as a template.
- **Shot table** — timecodes, voice-over text, frame description, first/last frame, clip,
  status, assignee. Drag rows to reorder; drop a file from the file manager onto a row and it
  lands in the right folder with the next version number.
- **Statuses with rules** — an agent cannot move a shot to "needs video" before the human has
  approved the frames, so credits are not burnt animating rejected frames. Every transition is
  journaled with who did it.
- **Agent API** — per-agent keys (`X-API-Key`), `claim` locks a shot for N minutes, uploads by
  file or by URL, OpenAPI at `/docs`. The agent guide is [docs/API.md](docs/API.md), and a test
  keeps it in sync with the code.
- **Prompt builder** — assembles first-frame, last-frame and video prompts from the shot plan,
  character passports and project rules; optional generation through a LiteLLM gateway;
  version history with "who wrote this and how".
- **Media** — thumbnails and posters via ffmpeg (optional), an inline player, an `approved/`
  folder with numbered clips ready for the editor, CSV export.
- **Access** — on your own machine the browser gets a session automatically; behind a
  Cloudflare Tunnel the UI requires a verified Cloudflare Access JWT (signature, issuer,
  audience, e-mail), while the API works with agent keys.

Stack: Python 3.12, FastAPI, SQLite, Vue 3 without a build step (vendored, works offline).

## Quick start

### Windows installer

Download `MontageBoard-Setup-x64.exe` and `MontageBoard-Setup-x64.exe.sha256` from the same
[Releases](../../releases) page. The installer bundles Python; Docker is not needed. Check the
checksum in PowerShell from your downloads folder:

```powershell
$expected = ((Get-Content .\MontageBoard-Setup-x64.exe.sha256 -Raw).Trim() -split '\s+')[0]
$actual = (Get-FileHash .\MontageBoard-Setup-x64.exe -Algorithm SHA256).Hash
if ($actual -ne $expected) { throw 'SHA-256 mismatch' }
```

The installer is unsigned: if the checksum matches and SmartScreen says "Unknown publisher",
choose **More info → Run anyway**. The "Montage Board" shortcut opens the board in the browser;
on first run pick the projects folder and set up an AI provider (or later). Data, settings and keys
live in `%APPDATA%\Montage Board`; keys are protected with DPAPI for the current user and survive
upgrades (install the new version over the old one) and uninstalling. For thumbnails add FFmpeg and
FFprobe to `PATH` or point the local config at them. An automated install/upgrade/uninstall check
for Windows Sandbox is in [packaging/windows/SANDBOX.md](packaging/windows/SANDBOX.md).

### Linux / macOS

```bash
git clone https://github.com/<you>/montage-board.git _app && cd _app
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env              # set MONTAGE_ROOT to the folder above _app, e.g. $(dirname $PWD)
.venv/bin/python run.py --open    # http://localhost:8765
```

### Windows from source

```bat
git clone https://github.com/<you>/montage-board.git D:\Montage\_app
cd D:\Montage\_app
py -3.12 -m venv .venv && .venv\Scripts\pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python run.py --open
```

On machines with Smart App Control, venv launchers may be blocked: install a private Python
with [uv](https://docs.astral.sh/uv/) into `.python\` and run `python -m …` / `python run.py`
instead of `.exe` wrappers; `scripts\start.bat` does exactly that.

### Give an agent a key

```bash
python -m app.keys create my-agent      # prints the key once; stored in .env (AGENT_KEYS)
python -m app.keys list
python -m app.keys revoke my-agent
```

Then point the agent at [docs/API.md](docs/API.md). Keys can also be issued in **Settings**.

### Server install

[deploy/montage-board.service](deploy/montage-board.service) runs the board as a dedicated
system user. Set `LOCAL_HUMAN=off` there (other processes on a server can reach loopback),
`TUNNEL_PORT` for the tunnel, and `ACCESS_*` for Cloudflare Access.

## Folder layout

```
MONTAGE_ROOT/
  _app/       this repository
  _data/      SQLite database and thumbnails
  _backup/    for your copies of _data/montage.db (the board does not back itself up)
  <project>/  _inputs/ frames/ clips/ approved/ export/
```

## Optional features

| Feature | Turn on with |
|---|---|
| Thumbnails, posters, clip metadata | ffmpeg + ffprobe in `PATH` or `FFMPEG=` |
| Prompt generation and "Rewrite with AI" | an AI provider: the built-in LiteLLM gateway (`LITELLM_URL`, `LLM_MODEL`, key file via `LoadCredential=litellm_key:` or `LITELLM_API_KEY_FILE`) or any OpenAI-compatible endpoint in `AI_PROVIDER_CONFIG`; routes per process (`AI_DEFAULT_ROUTING`, `AI_PROMPT_MODEL`) are then edited in **Settings** |
| Agent access levels | `AGENT_ROLES` — read / comment / generate / admin per agent key; every agent request is audited |
| UI through Cloudflare Tunnel | `TUNNEL_PORT`, `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`, `ACCESS_ALLOWED_EMAILS` |

Features that are not configured are hidden, not shown as dead buttons.

## Tests

```bash
python -m pytest      # runs in a temp folder with its own .env; your data is untouched
```

## Contributing · License

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Licensed under [MIT](LICENSE);
bundled libraries — [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The UI is in Russian;
translations are welcome.

---

## Русский

**Montage Board** — монтажная таблица для ИИ-роликов. Один проект — одна таблица: сверху
вводные, ниже сценарий по шотам с первым и последним кадром, промтами, готовым фрагментом,
статусом и комментариями. Владелец работает в браузере, ИИ-агенты — через REST API по своим
ключам. Файлы остаются на вашем диске. Статусы с правилами (агент не отправит шот в анимацию
до одобрения кадров), журнал всех переходов, сборщик промтов, превью через ffmpeg, папка
`approved/` с пронумерованными фрагментами для монтажа.

Запуск — раздел [Quick start](#quick-start): `pip install -r requirements.txt`,
`.env.example` → `.env`, `python run.py --open`. Инструкция для агентов — `docs/API.md`.

## Українська

**Montage Board** — монтажна таблиця для ШІ-роликів. Один проєкт — одна таблиця: зверху
вступні дані, нижче сценарій по шотах із першим і останнім кадром, промтами, готовим
фрагментом, статусом і коментарями. Власник працює в браузері, ШІ-агенти — через REST API
за власними ключами. Файли залишаються на вашому диску. Статуси з правилами (агент не
відправить шот в анімацію до схвалення кадрів), журнал усіх переходів, збирач промтів,
прев'ю через ffmpeg, тека `approved/` з пронумерованими фрагментами для монтажу.

Запуск — розділ [Quick start](#quick-start): `pip install -r requirements.txt`,
`.env.example` → `.env`, `python run.py --open`. Інструкція для агентів — `docs/API.md`.
