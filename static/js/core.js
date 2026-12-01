// Общее для всех страниц: запросы к API, уведомления, форматирование.
(function () {
  const MB = (window.MB = window.MB || {});

  class ApiError extends Error {
    constructor(status, error) {
      super((error && error.message) || `Ошибка ${status}`);
      this.status = status;
      this.error = error || {};
    }
  }
  MB.ApiError = ApiError;

  // Id вкладки: сервер помечает им события, и вкладка не перечитывает своё же изменение.
  MB.clientId = (window.crypto && crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`)
    .replace(/[^A-Za-z0-9_-]/g, "")
    .slice(0, 64);

  // Все запросы интерфейса идут с этим заголовком — без него сервер не примет запись по сессии браузера.
  MB.api = async function (method, url, body, signal) {
    const opts = { method, signal, headers: { "X-Requested-With": "montage-board", "X-Client-Id": MB.clientId } };
    if (body instanceof FormData) {
      opts.body = body;
    } else if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let r;
    try {
      r = await fetch(url, opts);
    } catch (e) {
      if (signal && signal.aborted) throw e;
      throw new ApiError(0, {
        message: "Нет связи с сервисом.",
        how_to_fix: "Проверьте, что Montage Board запущен (scripts\\start.bat).",
      });
    }
    const isJson = (r.headers.get("content-type") || "").includes("application/json");
    const data = isJson ? await r.json() : null;
    if (!r.ok) throw new ApiError(r.status, data && data.error);
    return data;
  };
  // Файл шота: File — загрузка с прогрессом (fetch его не показывает), { path } — копия из папки проекта.
  MB.uploadShotFile = function (shotId, kind, source, onProgress) {
    const url = `/api/shots/${shotId}/files`;
    if (!(source instanceof File)) return MB.post(url, { kind, path: source.path });
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader("X-Requested-With", "montage-board");
      xhr.setRequestHeader("X-Client-Id", MB.clientId);
      xhr.responseType = "json";
      if (onProgress) xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
        else reject(new ApiError(xhr.status, xhr.response && xhr.response.error));
      };
      xhr.onerror = () =>
        reject(new ApiError(0, { message: "Нет связи с сервисом.", how_to_fix: "Проверьте, что Montage Board запущен." }));
      const form = new FormData();
      form.append("kind", kind);
      form.append("file", source);
      xhr.send(form);
    });
  };
  // Живые изменения проекта (Server-Sent Events). Подписчики получают:
  // { type: "changes", events } — чужие изменения одной транзакции (записи журнала);
  // { type: "resync" } — связь прерывалась, данные надо перечитать; { type: "state", state }.
  MB.live = {
    listeners: new Set(),
    state: "off", // off | connecting | online | reconnecting
    source: null,
    on(fn) {
      this.listeners.add(fn);
      return () => this.listeners.delete(fn);
    },
    emit(msg) {
      for (const fn of this.listeners) {
        try {
          fn(msg);
        } catch (e) {
          console.error(e);
        }
      }
    },
    setState(state) {
      if (state === this.state) return;
      this.state = state;
      this.emit({ type: "state", state });
    },
    connect(projectId, wasOpen = false) {
      if (this.source || typeof EventSource === "undefined") return;
      let opened = wasOpen;
      const src = (this.source = new EventSource(`/api/projects/${projectId}/events`));
      this.setState("connecting");
      src.addEventListener("hello", () => {
        this.setState("online");
        if (opened) this.emit({ type: "resync" }); // пока связи не было, могли что-то пропустить
        opened = true;
      });
      src.addEventListener("changes", (e) => {
        let events;
        try {
          events = JSON.parse(e.data);
        } catch {
          return;
        }
        const others = events.filter((x) => x.client !== MB.clientId);
        if (others.length) this.emit({ type: "changes", events: others });
      });
      src.addEventListener("resync", () => this.emit({ type: "resync" }));
      src.onerror = () => {
        if (src.readyState !== EventSource.CLOSED) return this.setState("reconnecting"); // браузер переподключится сам
        // Сервер отказал (например, сессия устарела) — пробуем заново реже.
        this.setState("off");
        src.close();
        this.source = null;
        setTimeout(() => this.connect(projectId, opened), 10000);
      };
    },
  };

  MB.get = (url) => MB.api("GET", url);
  MB.post = (url, body) => MB.api("POST", url, body === undefined ? {} : body);
  MB.patch = (url, body) => MB.api("PATCH", url, body);
  MB.put = (url, body) => MB.api("PUT", url, body);
  MB.del = (url) => MB.api("DELETE", url);

  // ── Уведомления ──
  MB.toast = function (message, { kind = "info", detail = "", timeout = 4000 } = {}) {
    const box = document.getElementById("toasts");
    if (!box) return;
    const el = document.createElement("div");
    el.className = `toast toast--${kind}`;
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    el.innerHTML = `<div class="toast__msg"></div>${detail ? '<div class="toast__detail"></div>' : ""}`;
    el.querySelector(".toast__msg").textContent = message;
    if (detail) el.querySelector(".toast__detail").textContent = detail;
    el.addEventListener("click", () => el.remove());
    box.appendChild(el);
    setTimeout(() => el.remove(), timeout);
  };
  MB.showError = (e) =>
    MB.toast(e.message || String(e), { kind: "error", detail: (e.error && e.error.how_to_fix) || "", timeout: 9000 });

  // ── Форматирование ──
  const GB = 1024 ** 3;
  const num1 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
  const dateFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", year: "numeric" });
  const dateTimeFmt = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

  MB.fmt = {
    bytes(n) {
      if (n == null) return "";
      if (n >= GB) return `${num1.format(n / GB)} ГБ`;
      if (n >= 1024 ** 2) return `${num1.format(n / 1024 ** 2)} МБ`;
      if (n >= 1024) return `${Math.round(n / 1024)} КБ`;
      return `${n} Б`;
    },
    date(iso) {
      if (!iso) return "";
      const [y, m, d] = iso.split("-").map(Number);
      return dateFmt.format(new Date(y, m - 1, d));
    },
    dateTime(ts) {
      return ts ? dateTimeFmt.format(new Date(ts)) : "";
    },
    // Сколько дней до даты: {text, cls}
    daysLeft(iso) {
      if (!iso) return null;
      const [y, m, d] = iso.split("-").map(Number);
      const today = new Date();
      today.setHours(0, 0, 0, 0);
      const days = Math.round((new Date(y, m - 1, d) - today) / 86400000);
      if (days < 0) return { text: `просрочен на ${-days} дн.`, cls: "is-overdue" };
      if (days === 0) return { text: "сегодня", cls: "is-soon" };
      if (days === 1) return { text: "завтра", cls: "is-soon" };
      return { text: `через ${days} дн.`, cls: days <= 3 ? "is-soon" : "" };
    },
  };

  MB.today = function () {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };

  // Путь внутри папки проекта → адрес файла.
  MB.rawUrl = (projectId, path) =>
    `/api/projects/${projectId}/raw/` + path.split("/").map(encodeURIComponent).join("/");

  MB.baseName = (path) => (path || "").split("/").pop();

  // Как сервер: имя проекта → имя папки.
  MB.folderFromName = function (name) {
    return (name || "")
      .trim()
      .replace(/[<>:"/\\|?*\u0000-\u001f]+/g, "-")
      .replace(/[\s\-—–]+/g, "-")
      .replace(/^[-_. ]+|[-_. ]+$/g, "")
      .slice(0, 80);
  };

  MB.clone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
  MB.same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  // Удобства одного зрителя (свёрнута ли шапка) — в localStorage, если он доступен.
  MB.store = {
    get(key, fallback) {
      try {
        const v = localStorage.getItem(key);
        return v === null ? fallback : JSON.parse(v);
      } catch {
        return fallback;
      }
    },
    set(key, value) {
      try {
        localStorage.setItem(key, JSON.stringify(value));
      } catch {
        /* приватный режим и т.п. — не страшно */
      }
    },
  };

  MB.STATUSES = [
    { code: "draft", label: "Черновик" },
    { code: "need_frames", label: "Нужны кадры" },
    { code: "frames_ready", label: "Кадры готовы" },
    { code: "need_video", label: "Нужно видео" },
    { code: "video_ready", label: "Видео готово" },
    { code: "rework", label: "На переделку" },
    { code: "accepted", label: "Принято" },
  ];

  MB.copy = async function (text, what = "Скопировано") {
    try {
      await navigator.clipboard.writeText(text);
      MB.toast(what, { kind: "ok", timeout: 2000 });
    } catch {
      MB.toast("Не удалось скопировать", { kind: "error", detail: text });
    }
  };

  // Подсветка текущего пункта меню.
  document.addEventListener("DOMContentLoaded", () => {
    const here = location.pathname.startsWith("/settings") ? "settings" : "home";
    document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("is-active", a.dataset.nav === here));
  });
})();
