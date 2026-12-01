# Montage Board — инструкция для ИИ-агентов

Montage Board — таблица монтажа ролика. Одна строка = один шот (непрерывный фрагмент видео).
Ты работаешь с ней через REST API (JSON). Владелец работает в браузере и принимает решения.

## Подключение

| | |
|---|---|
| Доска на этой машине | `http://localhost:8765` |
| Доска снаружи | `https://board.example.com` — ваш поддомен за Cloudflare Tunnel + Access |
| Ключ | заголовок `X-API-Key: <ключ>` или `Authorization: Bearer <ключ>` |
| Проверить ключ | `GET /api/whoami` → `{"name": "grokbot", "kind": "agent"}` |
| Сервис жив? | `GET /api/health` (без ключа) |
| Все методы и поля | `GET /api/openapi.json` |
| Справочники | `GET /api/meta` — статусы, переходы, типы шотов, пункты QA, форматы файлов |

Если ПК владельца выключен, сервис не отвечает — подожди и повтори позже.

## Правила

1. **Перед работой над шотом прочитай вводные проекта:** `GET /api/projects/{id}` — бриф, формат,
   персонажи, стиль и **правила и правки клиента** (`rules`). Правки клиента живут там, а не в чатах.
2. **«Нужно видео» и «Принято» ставит только владелец.** Так кредиты не тратятся на анимацию неодобренных кадров.
3. **Ты не удаляешь** шоты и файлы и не меняешь порядок строк.
4. **Принятый шот не меняется.** Нужна правка — оставь комментарий.
5. **Бери шот в работу** перед генерацией: `POST /api/shots/{id}/claim` — блокировка на 30 минут,
   повторный claim продлевает. Сдача работы (`frames_ready` / `video_ready`) снимает блокировку.
6. **Новая генерация не затирает старую:** каждая загрузка — следующая версия (`A2_v1.mp4`, `A2_v2.mp4`).
7. Все изменения пишутся в журнал под твоим именем.
8. **Промты собираются из плана шота, а не из памяти** — раздел «Как собирать промты».
9. **Правку владельца не заменяешь.** Если текущий промт поправил он, твой текст сохранится рядом как
   предложенная версия, и ты увидишь это в `warnings`. Это действует и для `PATCH`, и для пачки, и для импорта.
10. **Промты пишешь через сборщик.** Промт, записанный прямо в поле (`PATCH`, пачка, импорт), доска помечает
    в карточке бейджем «мимо сборщика» с именем агента; в `GET /api/shots/{id}/prompts` у такой версии `bypass: true`.

## Статусы шота

| Код | Название | Что значит |
|---|---|---|
| `draft` | Черновик | есть текст и описание |
| `need_frames` | Нужны кадры | промты готовы, агент может брать |
| `frames_ready` | Кадры готовы | ждут одобрения владельца |
| `need_video` | Нужно видео | кадры одобрены, агент может анимировать — **ставит владелец** |
| `video_ready` | Видео готово | ждёт проверки |
| `rework` | На переделку | с комментарием; `rework_target` = `frames` или `video` |
| `accepted` | Принято | можно ставить в монтаж — **ставит владелец** |

Переходы агента:

```
draft        → need_frames
need_frames  → frames_ready      (нужен первый кадр)
need_video   → video_ready       (нужно видео)
frames_ready → rework            (с comment — брак в кадрах)
video_ready  → rework            (с comment — брак в видео)
rework       → frames_ready      (если rework_target = frames)
rework       → video_ready       (если rework_target = video)
```

`GET /api/shots/{id}` в поле `allowed_statuses` показывает, куда этот шот можно перевести тебе сейчас.
Статус можно передать кодом или по-русски («Кадры готовы»).

## Сценарии

### Сценарист: загрузить раскадровку

```bash
curl -X POST "$MB/api/projects/1/shots" -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{
  "shots": [
    {"code": "A1", "tc_start": "0:00", "tc_end": "0:21", "shot_type": "a_roll",
     "voiceover_text": "Hello, my dears…", "description": "Бабушка у стола с индейкой"},
    {"code": "P2", "tc_start": "0:21", "tc_end": "0:27", "shot_type": "b_roll",
     "voiceover_text": "First, pat it dry…", "scene": "Шаг 1: обсушить",
     "description": "Руки промокают индейку", "prompt_first": "…", "status": "need_frames"}
  ],
  "on_conflict": "error"
}'
```

- Пачка создаётся целиком или не создаётся вовсе.
- Готовый файл раскадровки (JSON как выше или CSV с русскими заголовками) можно загрузить целиком:
  `POST /api/projects/1/import` — форма с полем `file` или `path` (файл в папке проекта, например
  `_inputs/storyboard.json`), `on_conflict` и `dry_run=true` (только проверить, ничего не записывая).
- `on_conflict`: `error` — ошибка, если код уже есть; `skip` — пропустить; `update` — обновить поля.
- Код шота — латиница, цифры, `-`, `_` (A2, P3, B-14, D3a). Регистр сохраняется, но `d3a` и `D3a` —
  один и тот же код. Не меняется при перестановке.
- Таймкоды: `0:21`, `00:21.50`, `1:02:03.5` или число секунд. В ответе — `мм:сс.дд`.
- `shot_type`: `a_roll`, `b_roll`, `title`, `transition`.
- Вставить шот на место: поле `position` (номер строки, с 1).

### Генератор кадров

```bash
# 1. Свободные шоты, которым нужны кадры
curl "$MB/api/projects/1/shots?status=need_frames&available=true" -H "X-API-Key: $KEY"
# 2. Взять в работу
curl -X POST "$MB/api/shots/12/claim" -H "X-API-Key: $KEY"
# 3. Загрузить кадр — файлом…
curl -X POST "$MB/api/shots/12/files" -H "X-API-Key: $KEY" -F kind=first_frame -F file=@frame.jpg
#    …или ссылкой на готовый рендер
curl -X POST "$MB/api/shots/12/files" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"kind": "first_frame", "url": "https://cdn.example.com/render.jpg"}'
# 4. Записать промт, модель и стоимость
curl -X PATCH "$MB/api/shots/12" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"prompt_first": "…", "tool": "Higgsfield nano banana", "cost_credits": 4}'
# 5. Сдать
curl -X POST "$MB/api/shots/12/status" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"status": "frames_ready"}'
```

### Аниматор

То же, но `status=need_video`, файл `kind=clip`, сдача — `video_ready`.
Видео можно загружать только в статусах `need_video`, `video_ready` и `rework` (видео).

### Проверяющий (QA)

```bash
# Отчёт по чек-листу: true — ок, false — проблема, null — не проверено
curl -X POST "$MB/api/shots/12/comments" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"text": "пальцы на левой руке слиплись", "qa": {"hands": true, "fingers": false, "face": true}}'
# Вернуть на переделку (комментарий обязателен)
curl -X POST "$MB/api/shots/12/status" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"status": "rework", "comment": "пальцы на левой руке слиплись, 0:03"}'
```

Пункты QA: `hands` (руки), `fingers` (пальцы), `utensils` (приборы), `food` (еда), `face` (лицо), `text` (текст в кадре).

## Как собирать промты

Доска собирает промты первого кадра, последнего кадра и видео из данных проекта, поэтому результат
одинаковый, кто бы их ни писал — модель доски или агент.

**Главный принцип:** один план шота → три промта. Первый кадр — состояние в начале. Последний —
видимый результат действия. Видео — движение между ними. Итог действия никогда не попадает в первый кадр:
сборщик его туда просто не передаёт.

Источники (всё в `GET /api/projects/{id}`):

| Что | Где |
|---|---|
| Паспорта персонажей | `characters`: `description` — внешность, `features`, `looks` (образы), `props`, `refs` + `ref_roles`, `role` — короткая роль по-английски |
| Паспорт видео | `style_text`, `style_palette`, `style_framing`, `style_camera`, `style_presets`, `style_images` + `style_ref_roles` |
| Правила клиента | `rules` — с датами, при противоречии действует более поздняя |
| Инструменты | `GET /api/tools` — что умеет модель; `null` у флага значит «не проверено» |
| Каркасы и инструкция | `GET /api/templates` — с номером версии; правит только владелец |

Паспорта, пресеты и правила меняет владелец. Агент меняет **план шота** и **пишет промты**.

### 1. План шота

```bash
curl "$MB/api/shots/12/plan" -H "X-API-Key: $KEY"                 # version 0 — плана нет; warnings — чего не хватает
curl -X POST "$MB/api/shots/12/plan/draft" -H "X-API-Key: $KEY"   # черновик моделью доски, ничего не записывает
curl -X PUT "$MB/api/shots/12/plan" -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{
  "base_version": 0,
  "characters": [{"id": "boxer", "look": "ring"}], "preset": "neon_ring",
  "framing": "средний план, боковой ракурс",
  "start": "Боксёр и аллигатор стоят в стойках", "action": "Боксёр бьёт правой вправо, аллигатор ныряет вниз",
  "final": "Аллигатор пригнулся, перчатка боксёра над его головой",
  "camera": "фиксированная", "frame_mode": "first_last",
  "image_tool": "nano_banana_pro", "video_tool": "veo_3", "assumptions": ["«ныряет» = уклон под удар"]}'
```

- `base_version` — версия плана, с которой ты работал (0, если плана не было). Не совпала — `409 plan_changed`:
  прочитай план заново, чужая правка не потеряется.
- `frame_mode`: `first` (только первый кадр), `first_last`, `loop`, `chain` (первый кадр — последний кадр
  видео шота `chain_from`; `chain_with_last` — видео и по последнему кадру).
- Старт — нейтральное состояние до события. Действие — одно главное событие и реакция, с рукой и направлением.
- Камера фиксированная, если в описании шота нет её движения.
- «Старт не сверен с кадром — проверь руками» — первый кадр уже есть, а модель картинок не видит: сверь сам.

### 2. Этапы

| `stage` | Что | Картинки |
|---|---|---|
| `first` | первый кадр | референсы персонажей и стиля: `image 1`, `image 2`… |
| `last` | последний кадр, правка первого | `image 1` — выбранный первый кадр, дальше референсы персонажей |
| `video_fl` | видео по первому и последнему кадру | роли `start` и `end`, без номеров |
| `video_f` | видео только по первому кадру | роль `start` |
| `loop` | луп | `start` и `end` — один и тот же кадр |
| `rework` | правка по «Комментарию к переделке» | `image 1` — текущий кадр (`target`: `first` или `last`), дальше референсы |
| `simplify` | короткая нейтральная версия текущего промта этапа `base` | как у исходного |

Вложения — в поле `attachments` пакета: `number`, `role`, `label`, `path`, `url`. Промт ссылается только на
эти номера. Список свой у каждого этапа: `GET /api/shots/{id}/attachments?stage=first`; задать вручную —
`PUT /api/shots/{id}/attachments` (`items: null` — снова автоматически).
Для инструмента-аватара (HeyGen) видеопромт не собирается.

### 3. Два пути

**Доска пишет сама** (модель через LiteLLM, бюджет ограничен):

```bash
curl -X POST "$MB/api/shots/12/prompts/generate" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"stage": "first"}'
# упростить после ложной блокировки модерацией
curl -X POST "$MB/api/shots/12/prompts/generate" -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"stage": "simplify", "base": "first"}'
```

**Пишешь сам.** Возьми пакет, напиши промт строго по `instruction` и `skeleton`, сохрани с `input_hash`:

```bash
curl "$MB/api/shots/12/prompt-package?stage=first" -H "X-API-Key: $KEY" > pkg.json
#  instruction — системная инструкция, message — готовый запрос к модели, attachments — вложения,
#  input_hash — отпечаток данных, по которым написан промт
curl -X POST "$MB/api/shots/12/prompts" -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{
  "stage": "first", "input_hash": "…", "text": "Medium shot, side angle. …\nNo on-screen text, no speech."}'
```

Автор — владелец ключа. Если данные изменились после того, как ты взял пакет, — `409 package_outdated`:
возьми пакет заново. Для `simplify` передай пакету `base`, а при записи — `"simplify": true` и `stage` исходного этапа.

### Правила промта

- По-английски, один абзац, затем отдельная строка «No …». Действует инструкция из пакета
  (`GET /api/templates/instruction`); в ней же правило: **не называть реальных людей**, персонажи — по паспорту.
- В видео и лупе персонаж называется по `role` («the boxer»), без внешности, света и стиля: их модель берёт из кадров.
- Картинки: только детали плана и паспортов, без слов о камере, кроме крупности и ракурса.
- Обязательные фразы каркаса («Use image 1 as the base», «End the shot in the composition of the last frame»,
  «Seamless loop, …») доска вернёт сама, если их не оказалось.
- Ответ `warnings` читай всегда: там «нет строки No», «слово о камере», «ссылка на лишнюю картинку» и то, что
  текущий промт — правка владельца.
- Статусы шота сборщик не меняет: «Нужно видео» и «Принято» ставит только владелец.

### Версии и устаревание

- `GET /api/shots/{id}/prompts` — все версии: автор, версии каркасов, `input_hash`, `stale`. Текущий текст — в
  `prompt_first`, `prompt_last`, `prompt_video` (у `prompt_video` — этап по режиму кадров).
- `stale` — что изменилось с момента сборки (`план`, `паспорт «Боксёр»`, `правила клиента`, `первый кадр`…).
  Прежние промты (не из сборщика) отметки не имеют.
- Файлы: у `last_frame` и `clip` поле `stale` — `true`, если первый кадр заменили после них; у видео режима
  «первый + последний» — и если заменили последний кадр. `null` — неизвестно. Файлы не удаляются.
- Сводка по проекту: `GET /api/projects/{id}/stale`.
- Цепочка: `POST /api/shots/{id}/chain-frame` — последний кадр видео другого шота становится первым кадром этого
  (PNG, видео источника не меняется). Видео источника заменили — первый кадр помечается `stale`.

## Файлы

| `kind` | Что | Форматы | Имя на диске |
|---|---|---|---|
| `first_frame` | первый кадр | JPG, PNG, WebP | `frames\A2_first_v1.jpg` |
| `last_frame` | последний кадр | JPG, PNG, WebP | `frames\A2_last_v1.jpg` |
| `clip` | готовый фрагмент | MP4, MOV, WebM, M4V | `clips\A2_v1.mp4` |

- Загрузка: `multipart/form-data` (поля `kind`, `file`) или JSON `{"kind", "url"}` — сервис скачает сам.
  Ссылки на локальную сеть не принимаются.
- Файл, который уже лежит в папке проекта, — JSON `{"kind", "path"}`, например
  `{"kind": "clip", "path": "clips/W4_v1.mp4"}` (повтор готового фрагмента) или `"_inputs/Refs/P2_pat_dry.jpg"`.
  Сервис сделает копию с правильным именем, исходник не трогает.
- В ответе на загрузку `media` — что сервис узнал о файле (`width`, `height`, у видео `duration`, `fps`),
  и `warnings` — расхождения с форматом проекта из шапки и с длиной шота:
  `"Видео 5,8 с — короче шота (6 с)."` Загрузка при этом проходит; исправь и загрузи новую версию, если нужно.
- Показать файл: `GET /api/files/{id}` (адрес — в поле `url` у файла). Скачать оригинал без пережатия:
  `GET /api/files/{id}/download` — имя `F6_first_v1.jpg`, `F6_video_v2.mp4`; исходное имя загрузки — в `original_name`.
  Файл из папки проекта: `GET /api/projects/{id}/raw/{path}?download=1`.
- Миниатюра кадра или постер видео: `GET /api/files/{id}/thumb` (`thumb_url`), `?size=m` — крупнее.
- Все версии: `GET /api/shots/{id}/files`.

## Живые изменения

Вместо опроса раз в минуту можно подписаться на изменения проекта (Server-Sent Events):

```bash
curl -N "$MB/api/projects/1/events" -H "X-API-Key: $KEY"
```

```
event: hello
data: {"project_id": 1}

id: 812
event: changes
data: [{"id": 812, "ts": "2026-11-18T14:25:34Z", "actor": "Владелец", "actor_kind": "human",
        "shot_id": 18, "action": "status", "field": "status", "old": "frames_ready", "new": "need_video"}]
```

- Одно сообщение `changes` — все изменения одной операции (импорт 110 шотов — одно сообщение).
- `action` — как в журнале: `status`, `update`, `file`, `comment`, `claim`, `create`, `reorder`…
- Пример: ждёшь `status` с `"new": "need_video"` — владелец одобрил кадры, можно анимировать.
- `resync` — часть событий пропущена: перечитай шоты. Раз в 15 с приходит `: ping`.

## Остальные методы

| Метод | Что делает |
|---|---|
| `GET /api/projects` | список проектов с прогрессом |
| `GET /api/projects/{id}` | вводные проекта целиком |
| `GET /api/projects/{id}/shots?status=&type=&assignee=&q=&available=` | шоты с фильтрами |
| `GET /api/shots/{id}` | шот целиком: поля, версии файлов, комментарии, `allowed_statuses` |
| `PATCH /api/shots/{id}` | изменить поля (не статус и не порядок) |
| `POST /api/shots/{id}/release` | освободить шот досрочно |
| `GET /api/shots/{id}/plan`, `PUT /api/shots/{id}/plan` | план шота: прочитать, сохранить версию |
| `GET /api/shots/{id}/plan/history`, `POST /api/shots/{id}/plan/draft` | версии плана; черновик моделью доски |
| `GET /api/shots/{id}/prompt-package?stage=` | пакет промта |
| `GET /api/shots/{id}/prompts`, `POST /api/shots/{id}/prompts` | все версии промтов; записать свой |
| `POST /api/shots/{id}/prompts/generate` | собрать моделью доски |
| `GET /api/shots/{id}/attachments?stage=`, `PUT /api/shots/{id}/attachments` | вложения этапа |
| `POST /api/shots/{id}/chain-frame` | первый кадр из видео другого шота |
| `GET /api/projects/{id}/stale` | что устарело в проекте |
| `GET /api/tools`, `GET /api/templates`, `GET /api/templates/{key}` | реестр инструментов, каркасы |
| `GET /api/llm/status` | настроена ли генерация на доске, расход |
| `GET /api/shots/{id}/journal` | журнал шота |
| `GET /api/projects/{id}/journal` | журнал проекта |
| `GET /api/projects/{id}/events` | живые изменения (см. выше) |
| `GET /api/projects/{id}/export` | принятые фрагменты по порядку для монтажа (с длиной видео) |
| `GET /api/projects/{id}/export/table.csv` | вся таблица в CSV |

## Ошибки

Любая ошибка — в одном формате:

```json
{"error": {
  "code": "forbidden_transition",
  "message": "Агент не может ставить «Нужно видео»: этот статус ставит только владелец, когда одобрит кадры…",
  "how_to_fix": "Загрузите кадры и поставьте «Кадры готовы» (frames_ready) — владелец посмотрит…",
  "details": {"current": "frames_ready", "requested": "need_video", "allowed": ["rework"]}
}}
```

Ветвись по `code`, читай `how_to_fix` — там сказано, что сделать.

| HTTP | `code` | Что делать |
|---|---|---|
| 401 | `auth_required`, `invalid_key` | нет ключа или он отозван — попроси владельца |
| 403 | `forbidden_transition` | переход не твой — смотри `details.allowed` |
| 403 | `upload_not_allowed` | файл этого типа сейчас загружать нельзя (кадры не одобрены / уже одобрены) |
| 403 | `shot_accepted` | шот принят — оставь комментарий |
| 403 | `human_only` | действие только для владельца |
| 409 | `shot_claimed` | шот держит другой агент — возьми другой (`available=true`) |
| 409 | `missing_file` | сначала загрузи файл |
| 409 | `duplicate_code` | код уже есть — `on_conflict: update` или `skip` |
| 400 / 422 | `invalid_*`, `invalid_request` | исправь поля из `details.problems`; при опечатке есть `did_you_mean` |
| 409 | `plan_required` | у шота нет плана — собери и сохрани |
| 409 | `plan_changed` | план обновили — прочитай заново и передай свежий `base_version` |
| 409 | `input_hash_required`, `package_outdated` | возьми пакет заново и передай его `input_hash` |
| 409 | `missing_first_frame`, `missing_frame`, `comment_required`, `no_prompt` | сначала загрузи кадр / напиши комментарий / собери промт |
| 409 | `avatar_no_video_prompt`, `chain_source_required`, `missing_clip` | для аватара промта нет; укажи шот-источник; у него ещё нет видео |
| 409 | `llm_not_configured` | доска не генерирует сама — пиши по пакету |
| 424 | `llm_failed`, `llm_bad_answer`, `frame_extract_failed` | модель или ffmpeg не ответили — повтори или сделай сам |
| 429 | `llm_rate_limited`, `llm_budget_exceeded` | слишком часто / бюджет исчерпан — пиши по пакету |
| 413 / 415 / 507 | `file_too_large`, `unsupported_file_type`, `disk_full` | файл слишком большой / не тот формат / нет места |
