// Таблица шотов (раздел 4): правка в ячейках, статусы, перетаскивание строк и файлов, фильтры, импорт.
(function () {
  const MB = window.MB;

  const IMAGE_RE = /\.(jpe?g|jpe|png|webp)$/i;
  const VIDEO_RE = /\.(mp4|mov|webm|m4v)$/i;
  const LAST_RE = /(^|[^a-zа-яё])(last|end|конец|последн)/i;
  const KIND_LABEL = { first_frame: "первый кадр", last_frame: "последний кадр", clip: "видео" };
  const nameOf = (f) => f.name || MB.baseName(f.path);
  // После этих событий меняется состав или порядок строк — таблицу проще перечитать целиком.
  const FULL_RELOAD = new Set(["create", "delete", "reorder", "import"]);
  const LIVE_TEXT = {
    online: "Изменения агентов появляются сразу",
    connecting: "Подключаюсь к живым изменениям…",
    reconnecting: "Нет связи с сервисом — переподключаюсь…",
    off: "Живые изменения недоступны — обновите страницу",
  };
  const CLEAR_ACTIONS = [
    { id: "frames", label: "Очистить кадры" },
    { id: "prompts", label: "Очистить промты" },
    { id: "all", label: "Очистить всё" },
  ];
  const shotCount = (n) => {
    const word = n % 10 === 1 && n % 100 !== 11 ? "шота" : "шотов";
    return `${n} ${word}`;
  };
  const statusLabel = (code) => (MB.STATUSES.find((s) => s.code === code) || { label: code }).label;
  const hhmm = (ts) => (ts ? new Date(ts).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : "");

  // Какой файл куда: брошен на ячейку — туда; на строку — видео в «Видео», картинки в кадры
  // (с «last»/«конец» в имени — в последний, иначе по порядку имён: первый, затем последний).
  function planUpload(files, target) {
    const plan = [];
    const skipped = [];
    const videos = files.filter((f) => VIDEO_RE.test(nameOf(f)));
    const images = files.filter((f) => IMAGE_RE.test(nameOf(f))).sort((a, b) => nameOf(a).localeCompare(nameOf(b)));
    const other = files.filter((f) => !videos.includes(f) && !images.includes(f));
    if (target === "clip" || target === "auto") {
      if (videos[0]) plan.push({ file: videos[0], kind: "clip" });
      skipped.push(...videos.slice(1));
    } else {
      skipped.push(...videos);
    }
    if (target === "first_frame" || target === "last_frame") {
      if (images[0]) plan.push({ file: images[0], kind: target });
      skipped.push(...images.slice(1));
    } else if (target === "auto") {
      const last = images.find((f) => LAST_RE.test(nameOf(f)));
      const rest = images.filter((f) => f !== last);
      if (rest[0]) plan.push({ file: rest[0], kind: "first_frame" });
      if (last || rest[1]) plan.push({ file: last || rest[1], kind: "last_frame" });
      skipped.push(...rest.slice(last ? 1 : 2));
    } else {
      skipped.push(...images);
    }
    return { plan, skipped, other };
  }

  const TYPES = [
    { code: "a_roll", label: "A-roll" },
    { code: "b_roll", label: "B-roll" },
    { code: "title", label: "Титр" },
    { code: "transition", label: "Переход" },
  ];
  const TOOLS = ["HeyGen", "Higgsfield seedance", "Higgsfield nano banana", "Krea", "другое"];
  const QA = [
    { code: "hands", label: "Руки", short: "Р" },
    { code: "fingers", label: "Пальцы", short: "П" },
    { code: "utensils", label: "Приборы", short: "Пр" },
    { code: "food", label: "Еда", short: "Е" },
    { code: "face", label: "Лицо", short: "Л" },
    { code: "text", label: "Текст в кадре", short: "Т" },
  ];
  // fixed — колонку нельзя скрыть; hidden — скрыта по умолчанию (широкие промты).
  const COLUMNS = [
    { key: "num", label: "№", width: 58, fixed: true },
    { key: "code", label: "Код", width: 84, fixed: true },
    { key: "time", label: "Время", width: 136, fixed: true },
    { key: "duration", label: "Длит.", width: 60 },
    { key: "shot_type", label: "Тип", width: 100 },
    { key: "voiceover_text", label: "Озвучка", width: 250 },
    { key: "scene", label: "Сцена", width: 150 },
    { key: "description", label: "Что в кадре", width: 280 },
    { key: "prompt_first", label: "Промт первого кадра", width: 260, hidden: true },
    { key: "prompt_last", label: "Промт последнего кадра", width: 260, hidden: true },
    { key: "prompt_video", label: "Промт видео", width: 260, hidden: true },
    { key: "tool", label: "Инструмент", width: 150 },
    { key: "first_frame", label: "Первый кадр", width: 98 },
    { key: "last_frame", label: "Последний", width: 98 },
    { key: "clip", label: "Видео", width: 98 },
    { key: "version", label: "Верс.", width: 54 },
    { key: "status", label: "Статус", width: 160, fixed: true },
    { key: "qa", label: "Проверка", width: 190 },
    { key: "rework_comment", label: "Комментарий к переделке", width: 220 },
    { key: "assignee", label: "Исполнитель", width: 130 },
    { key: "cost_credits", label: "Кредиты", width: 82 },
    { key: "actions", label: "", width: 40, fixed: true },
  ];
  const TEXT_COLS = new Set(["voiceover_text", "scene", "description", "prompt_first", "prompt_last", "prompt_video", "rework_comment"]);

  // Секунды → «0:21» или «0:27.5» — компактнее, чем мм:сс.дд из API.
  function tc(sec) {
    if (sec == null) return null;
    const cs = Math.round(sec * 100);
    const h = Math.floor(cs / 360000);
    const m = Math.floor((cs % 360000) / 6000);
    const s = Math.floor((cs % 6000) / 100);
    const rest = cs % 100;
    const base = (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(s).padStart(2, "0")}`;
    return rest ? `${base}.${String(rest).padStart(2, "0").replace(/0$/, "")}` : base;
  }
  const num1 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });

  function fit(el) {
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight + 2}px`;
  }

  // Ячейка: щелчок — правка, выход из поля — сохранить, Esc — отменить.
  const MbCell = {
    props: {
      value: [String, Number],
      multiline: Boolean,
      numeric: Boolean,
      mono: Boolean,
      list: String,
      clamp: { type: Boolean, default: true },
      placeholder: { type: String, default: "—" },
      label: String,
    },
    emits: ["save"],
    data: () => ({ editing: false, draft: "" }),
    computed: {
      empty() {
        return this.value == null || this.value === "";
      },
    },
    methods: {
      start() {
        this.draft = this.empty ? "" : String(this.value);
        this.editing = true;
        this.$nextTick(() => {
          const el = this.$refs.input;
          if (!el) return;
          el.focus();
          if (this.multiline) fit(el);
          else el.select();
        });
      },
      commit() {
        if (!this.editing) return;
        this.editing = false;
        const v = this.draft.trim();
        if (v === (this.empty ? "" : String(this.value))) return;
        if (v === "") return this.$emit("save", null);
        if (this.numeric) {
          const n = Number(v.replace(",", ".").replace(/\s/g, ""));
          return this.$emit("save", Number.isFinite(n) ? n : v);
        }
        this.$emit("save", v);
      },
      onKey(e) {
        if (e.key === "Escape") {
          e.preventDefault();
          this.editing = false;
        } else if (e.key === "Enter" && (!this.multiline || e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          this.commit();
        }
      },
      grow: (e) => fit(e.target),
    },
    template: `
      <textarea v-if="editing && multiline" ref="input" class="cell-input" v-model="draft" :aria-label="label"
                @blur="commit" @keydown="onKey" @input="grow"></textarea>
      <input v-else-if="editing" ref="input" class="cell-input" :class="{ mono }" v-model="draft" :list="list"
             :aria-label="label" @blur="commit" @keydown="onKey">
      <div v-else class="cell-view" :class="{ 'cell-view--clamp': clamp, mono, 'is-empty': empty }" tabindex="0"
           role="button" :aria-label="label" :title="empty ? '' : String(value)" @click="start" @keydown.enter.prevent="start"
           >{{ empty ? placeholder : value }}</div>`,
  };

  const ShotsTable = {
    components: { MbCell },
    props: { projectId: { type: Number, required: true } },
    emits: ["changed"],
    data() {
      return {
        shots: [],
        loading: true,
        panelId: null,
        dropHover: null, // { id, kind } — над какой строкой и ячейкой держат файл
        uploads: {}, // id шота → { kind, name, pct }
        exportMenu: false,
        kindLabel: KIND_LABEL,
        live: MB.live.state,
        recent: {}, // id шота → { who, kind, ts } — кто изменил его, пока страница открыта
        flash: {}, // id шота → true на пару секунд после чужого изменения
        staleByShot: {}, // id шота → что устарело (промты)
        panelPulse: 0, // чужое изменение открытого в панели шота — панель перечитает версии и журнал
        q: "",
        statusFilter: [],
        typeFilter: "",
        assigneeFilter: "",
        selectedIds: new Set(),
        selectionAnchor: null,
        actionMenu: false,
        clearActions: CLEAR_ACTIONS,
        clearRequest: null,
        actionBusy: false,
        hiddenCols: MB.store.get(`mb.cols.${this.projectId}`, COLUMNS.filter((c) => c.hidden).map((c) => c.key)),
        colsMenu: false,
        importState: null,
        importables: [],
        rework: null,
        agents: [],
        statuses: MB.STATUSES,
        types: TYPES,
        tools: TOOLS,
        qaItems: QA,
      };
    },
    computed: {
      columns() {
        return COLUMNS.filter((c) => c.fixed || !this.hiddenCols.includes(c.key));
      },
      optionalColumns() {
        return COLUMNS.filter((c) => !c.fixed);
      },
      tableWidth() {
        return this.columns.reduce((sum, c) => sum + c.width, 0);
      },
      filtersActive() {
        return Boolean(this.q.trim() || this.statusFilter.length || this.typeFilter || this.assigneeFilter);
      },
      filtered() {
        const q = this.q.trim().toLowerCase();
        return this.shots.filter((s) => {
          if (this.statusFilter.length && !this.statusFilter.includes(s.status)) return false;
          if (this.typeFilter && s.shot_type !== this.typeFilter) return false;
          if (this.assigneeFilter && (s.assignee || "") !== this.assigneeFilter) return false;
          if (q) {
            const hay = [s.code, s.voiceover_text, s.scene, s.description, s.prompt_first, s.prompt_last,
              s.prompt_video, s.tool, s.assignee, s.rework_comment].join("\n").toLowerCase();
            if (!hay.includes(q)) return false;
          }
          return true;
        });
      },
      selectedShots() {
        return this.filtered.filter((s) => this.selectedIds.has(s.id));
      },
      allSelected() {
        return this.filtered.length > 0 && this.selectedShots.length === this.filtered.length;
      },
      clearTitle() {
        const request = this.clearRequest;
        return request ? `${request.action.label} у ${shotCount(request.shots.length)}?` : "";
      },
      counts() {
        const out = {};
        for (const s of this.shots) out[s.status] = (out[s.status] || 0) + 1;
        return out;
      },
      assigneeOptions() {
        const names = new Set(["Владелец", ...this.agents]);
        for (const s of this.shots) if (s.assignee) names.add(s.assignee);
        return [...names];
      },
      summaryText() {
        const list = this.filtered;
        const sec = list.reduce((sum, s) => sum + (s.duration_sec || 0), 0);
        const cost = list.reduce((sum, s) => sum + (s.cost_credits || 0), 0);
        const parts = [this.filtersActive ? `${list.length} из ${this.shots.length} шотов` : `${list.length} шотов`];
        if (sec) parts.push(tc(Math.round(sec)));
        if (cost) parts.push(`${num1.format(cost)} кредитов`);
        return parts.join(" · ");
      },
      csvUrl() {
        return `/api/projects/${this.projectId}/export/table.csv`;
      },
      panelShot() {
        return this.shots.find((s) => s.id === this.panelId) || null;
      },
      panelPos() {
        return this.filtered.findIndex((s) => s.id === this.panelId);
      },
      liveTitle() {
        return LIVE_TEXT[this.live] || "";
      },
      importLabel() {
        const s = this.importState;
        if (!s) return "";
        const p = s.preview;
        if (s.on_conflict === "update" && p.conflicts.length) return `Добавить ${p.new}, обновить ${p.conflicts.length}`;
        return `Добавить ${p.new} ${p.new === 1 ? "шот" : "шотов"}`;
      },
    },
    watch: {
      filtered(shots) {
        const visible = new Set(shots.map((s) => s.id));
        for (const id of this.selectedIds) {
          if (!visible.has(id)) this.selectedIds.delete(id);
        }
        if (!visible.has(this.selectionAnchor)) this.selectionAnchor = null;
        if (!this.selectedIds.size) this.actionMenu = false;
        if (this.clearRequest && !this.actionBusy && !this.sameClearSelection()) this.closeClear();
      },
      projectId() {
        this.resetSelection();
        this.closeClear();
      },
      filtersActive(active) {
        if (this.sortable) this.sortable.option("disabled", active);
      },
    },
    async mounted() {
      // Подписка до первой загрузки: событие, пришедшее во время неё, не потеряется.
      this._liveIds = new Set();
      this._liveFull = false;
      this._unlive = MB.live.on((msg) => this.onLive(msg));
      this.live = MB.live.state;
      document.addEventListener("keydown", this.onSelectionEscape);
      document.addEventListener("click", this.onActionOutside);
      await this.load();
      this.sortable = Sortable.create(this.$refs.tbody, {
        handle: ".drag-handle",
        animation: 120,
        disabled: this.filtersActive,
        onEnd: (e) => this.onDrop(e),
      });
      this.loadImportables();
      // Файл утащили за окно или бросили мимо — снять подсветку строки.
      this._dropReset = (e) => {
        if (e.type === "drop" || !e.relatedTarget) this.dropHover = null;
      };
      window.addEventListener("dragleave", this._dropReset);
      window.addEventListener("drop", this._dropReset);
      try {
        this.agents = (await MB.get("/api/settings/agents")).items.map((a) => a.name);
      } catch {
        /* список агентов — только подсказка */
      }
    },
    beforeUnmount() {
      if (this.sortable) this.sortable.destroy();
      document.removeEventListener("keydown", this.onSelectionEscape);
      document.removeEventListener("click", this.onActionOutside);
      window.removeEventListener("dragleave", this._dropReset);
      window.removeEventListener("drop", this._dropReset);
      if (this._unlive) this._unlive();
      clearTimeout(this._liveTimer);
      clearTimeout(this._staleTimer);
    },
    methods: {
      tc,
      dur(s) {
        return s.duration_sec == null ? "" : `${num1.format(s.duration_sec)} с`;
      },
      isText: (key) => TEXT_COLS.has(key),
      typeLabel: (code) => (TYPES.find((t) => t.code === code) || {}).label,
      qaClass(v) {
        return v === true ? "is-ok" : v === false ? "is-bad" : "";
      },
      qaTitle(item, v) {
        return `${item.label}: ${v === true ? "ок" : v === false ? "брак" : "не проверено"} — щёлкните, чтобы сменить`;
      },

      async load() {
        try {
          this.shots = (await MB.get(`/api/projects/${this.projectId}/shots`)).items;
        } catch (e) {
          MB.showError(e);
        } finally {
          this.loading = false;
        }
        this.loadStale();
      },
      // Устаревшие промты — отдельной сводкой: её считает сервер, таблице хватает раз в секунду.
      loadStale() {
        clearTimeout(this._staleTimer);
        this._staleTimer = setTimeout(async () => {
          try {
            const r = await MB.get(`/api/projects/${this.projectId}/stale`);
            this.staleByShot = Object.fromEntries(r.items.map((x) => [x.shot_id, x]));
          } catch {
            /* бейдж — подсказка: без него таблица работает */
          }
        }, 800);
      },
      staleTitle(id) {
        return this.staleByShot[id].prompts.map((p) => `${p.stage_label}: ${p.changed.join(", ")}`).join("; ");
      },
      async loadImportables() {
        try {
          const items = (await MB.get(`/api/projects/${this.projectId}/inputs`)).items;
          this.importables = items.filter((i) => /\.(json|csv)$/i.test(i.name));
        } catch {
          this.importables = [];
        }
      },
      replace(shot) {
        const i = this.shots.findIndex((s) => s.id === shot.id);
        if (i >= 0) this.shots.splice(i, 1, shot);
        this.$emit("changed");
      },

      // ── Правка ──
      async patch(shot, field, value) {
        try {
          this.replace(await MB.patch(`/api/shots/${shot.id}`, { [field]: value }));
        } catch (e) {
          MB.showError(e);
        }
      },
      cycleQa(shot, code) {
        const cur = shot.qa[code];
        const next = cur == null ? true : cur === true ? false : null;
        this.patch(shot, "qa", { [code]: next });
      },
      onStatus(shot, e) {
        const target = e.target.value;
        e.target.value = shot.status; // до ответа сервера показываем прежний статус
        this.changeStatus(shot, target);
      },
      changeStatus(shot, target) {
        if (target === shot.status) return;
        if (target === "rework") {
          const what = ["need_video", "video_ready", "accepted"].includes(shot.status) ? "video" : "frames";
          this.rework = { shot, comment: "", target: what };
          return;
        }
        this.postStatus(shot, { status: target });
      },
      async postStatus(shot, body) {
        try {
          const r = await MB.post(`/api/shots/${shot.id}/status`, body);
          this.replace(r);
          (r.warnings || []).forEach((w) => MB.toast(w, { kind: "error", timeout: 7000 }));
          return true;
        } catch (e) {
          MB.showError(e);
          return false;
        }
      },
      async submitRework() {
        const r = this.rework;
        if (!r.comment.trim()) return;
        const ok = await this.postStatus(r.shot, { status: "rework", comment: r.comment.trim(), rework_target: r.target });
        if (ok) this.rework = null;
      },
      async addShot() {
        try {
          const r = await MB.post(`/api/projects/${this.projectId}/shots`, {});
          this.shots.push(...r.created);
          MB.toast(`Добавлен шот ${r.created[0].code} — код можно поменять щелчком`, { kind: "ok" });
          this.$emit("changed");
          this.$nextTick(() => {
            const wrap = this.$refs.wrap;
            if (wrap) wrap.scrollTop = wrap.scrollHeight;
          });
        } catch (e) {
          MB.showError(e);
        }
      },
      async removeShot(shot) {
        if (!confirm(`Удалить шот ${shot.code}?\n\nЕго файлы останутся в папке проекта.`)) return;
        try {
          await MB.del(`/api/shots/${shot.id}`);
          if (this.panelId === shot.id) this.panelId = null;
          await this.load();
          this.$emit("changed");
        } catch (e) {
          MB.showError(e);
        }
      },
      async refreshShot(id, quiet = false) {
        try {
          this.replace(await MB.get(`/api/shots/${id}`));
          this.loadStale();
        } catch (e) {
          if (e.status === 404) this.shots = this.shots.filter((s) => s.id !== id); // шот удалили
          else if (!quiet) MB.showError(e);
        }
      },

      // ── Живые изменения: чужие правки (агенты, другие вкладки) ──
      onLive(msg) {
        if (msg.type === "state") {
          this.live = msg.state;
          return;
        }
        if (msg.type === "resync") {
          this.load();
          this.panelPulse++;
          return;
        }
        const statusEvents = [];
        if (msg.events.some((e) => e.action === "project_update")) this.loadStale(); // сменились паспорта, правила или стиль
        for (const e of msg.events) {
          if (FULL_RELOAD.has(e.action)) this._liveFull = true;
          if (!e.shot_id) continue;
          this._liveIds.add(e.shot_id);
          this.recent[e.shot_id] = { who: e.actor, kind: e.actor_kind, ts: e.ts };
          if (e.action === "status" && e.actor_kind === "agent") statusEvents.push(e);
        }
        this.toastStatuses(statusEvents);
        // Пачку событий (импорт, правка многих шотов) применяем разом.
        clearTimeout(this._liveTimer);
        this._liveTimer = setTimeout(() => this.applyLive(), 150);
      },
      async applyLive() {
        const ids = [...this._liveIds];
        const full = this._liveFull || ids.length > 15;
        this._liveIds.clear();
        this._liveFull = false;
        if (full) await this.load();
        else await Promise.all(ids.map((id) => this.refreshShot(id, true)));
        for (const id of ids) {
          this.flash[id] = true;
          setTimeout(() => delete this.flash[id], 2000);
        }
        if (this.panelId && ids.includes(this.panelId)) this.panelPulse++;
        this.$emit("changed");
      },
      // Агент сдал работу — это то, чего владелец ждёт: сообщить сразу.
      toastStatuses(list) {
        if (!list.length) return;
        if (list.length > 3) {
          const who = [...new Set(list.map((e) => e.actor))].join(", ");
          MB.toast(`${who}: сменил статус у ${list.length} шотов`, { timeout: 6000 });
          return;
        }
        for (const e of list) {
          const shot = this.shots.find((s) => s.id === e.shot_id);
          MB.toast(`${e.actor}: ${shot ? shot.code : "шот"} → ${statusLabel(e.new)}`, { timeout: 6000 });
        }
      },
      hhmm,

      // ── Панель шота ──
      openPanel(shot) {
        this.panelId = shot.id;
      },
      navPanel(step) {
        const next = this.filtered[this.panelPos + step];
        if (!next) return;
        this.panelId = next.id;
        this.$nextTick(() => {
          const row = this.$refs.tbody && this.$refs.tbody.querySelector(`tr[data-id="${next.id}"]`);
          if (row) row.scrollIntoView({ block: "nearest" });
        });
      },

      // ── Файлы: перетаскивание из проводника в строку ──
      dropKind(e) {
        const cell = e.target.closest && e.target.closest("[data-drop]");
        return cell ? cell.dataset.drop : "auto";
      },
      rowDragEnter(e) {
        if (!MB.hasFiles(e)) return;
        e.preventDefault();
        e.stopPropagation(); // не подсвечивать всю таблицу как зону импорта
      },
      rowDragOver(shot, e) {
        if (!MB.hasFiles(e)) return;
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = "copy";
        const kind = this.dropKind(e);
        if (!this.dropHover || this.dropHover.id !== shot.id || this.dropHover.kind !== kind) this.dropHover = { id: shot.id, kind };
      },
      rowDragLeave(shot, e) {
        if (!MB.hasFiles(e)) return;
        e.stopPropagation();
        if (!e.currentTarget.contains(e.relatedTarget) && this.dropHover && this.dropHover.id === shot.id) this.dropHover = null;
      },
      rowDrop(shot, e) {
        if (!MB.hasFiles(e)) return;
        e.preventDefault();
        e.stopPropagation();
        const kind = this.dropKind(e);
        this.dropHover = null;
        this.uploadFiles(shot, Array.from(e.dataTransfer.files), kind);
      },
      isDropCell(shot, key) {
        const h = this.dropHover;
        return Boolean(h && h.id === shot.id && h.kind === key);
      },
      // Загрузить файлы в шот: File с компьютера или { path } из папки проекта.
      async uploadFiles(shot, files, target = "auto") {
        const { plan, skipped, other } = planUpload(files, target);
        const imports = other.filter((f) => f instanceof File && /\.(json|csv)$/i.test(f.name));
        if (imports.length) this.onDropFiles(imports);
        const unknown = other.filter((f) => !imports.includes(f));
        if (unknown.length) {
          MB.toast(`Не кадр и не видео: ${unknown.map(nameOf).join(", ")}`, {
            kind: "error", detail: "Кадры — JPG, PNG, WebP; видео — MP4, MOV, WebM, M4V.", timeout: 7000,
          });
        }
        if (skipped.length) {
          const where = target === "auto" ? "в строку" : `в «${KIND_LABEL[target]}»`;
          MB.toast(`Лишнее пропущено: ${skipped.map(nameOf).join(", ")}`, {
            kind: "error", detail: `${where} кладётся по одному файлу каждого вида.`, timeout: 7000,
          });
        }
        if (!plan.length) return;
        if (shot.status === "accepted" && plan.some((p) => p.kind === "clip") &&
            !confirm(`Шот ${shot.code} уже принят. Новое видео станет текущим и заменит файл в approved\\. Продолжить?`)) return;

        let done = 0;
        for (const { file, kind } of plan) {
          this.uploads[shot.id] = { kind, name: nameOf(file), pct: 0 };
          try {
            const r = await MB.uploadShotFile(shot.id, kind, file, (pct) => {
              if (this.uploads[shot.id]) this.uploads[shot.id].pct = pct;
            });
            done++;
            MB.toast(`${shot.code}: ${KIND_LABEL[kind]} v${r.version} — ${MB.baseName(r.path)}`, { kind: "ok", timeout: 3000 });
            (r.warnings || []).forEach((w) => MB.toast(`${shot.code}: ${w}`, { kind: "error", timeout: 9000 }));
          } catch (e) {
            MB.showError(e);
          }
        }
        delete this.uploads[shot.id];
        if (done) await this.refreshShot(shot.id);
      },
      async saveExport() {
        this.exportMenu = false;
        try {
          const r = await MB.post(`/api/projects/${this.projectId}/export/save`);
          MB.toast(`Сохранено в ${r.dir}`, { kind: "ok", detail: r.files.map((p) => p.split(/[\\/]/).pop()).join(", "), timeout: 7000 });
        } catch (e) {
          MB.showError(e);
        }
      },

      // ── Порядок ──
      onDrop({ oldIndex, newIndex, item, from }) {
        if (oldIndex === newIndex) return;
        // Вернуть строку на место: DOM двигает только Vue, по новому порядку в данных.
        from.removeChild(item);
        from.insertBefore(item, from.children[oldIndex] || null);
        const list = this.shots.slice();
        const [moved] = list.splice(oldIndex, 1);
        list.splice(newIndex, 0, moved);
        this.shots = list;
        this.saveOrder();
      },
      async saveOrder() {
        try {
          const r = await MB.put(`/api/projects/${this.projectId}/order`, { shot_ids: this.shots.map((s) => s.id) });
          this.shots = r.items;
          this.$emit("changed");
        } catch (e) {
          MB.showError(e);
          await this.load();
        }
      },

      // ── Колонки и фильтры ──
      toggleCol(key) {
        const i = this.hiddenCols.indexOf(key);
        if (i >= 0) this.hiddenCols.splice(i, 1);
        else this.hiddenCols.push(key);
        MB.store.set(`mb.cols.${this.projectId}`, this.hiddenCols);
      },
      toggleStatus(code) {
        const i = this.statusFilter.indexOf(code);
        if (i >= 0) this.statusFilter.splice(i, 1);
        else this.statusFilter.push(code);
      },
      resetFilters() {
        this.q = "";
        this.statusFilter = [];
        this.typeFilter = "";
        this.assigneeFilter = "";
      },

      // ── Выбор шотов и массовые действия ──
      toggleShot(id, event) {
        const visible = this.filtered;
        const anchor = visible.findIndex((s) => s.id === this.selectionAnchor);
        if (event.shiftKey && anchor >= 0) {
          const target = visible.findIndex((s) => s.id === id);
          for (const shot of visible.slice(Math.min(anchor, target), Math.max(anchor, target) + 1)) {
            this.selectedIds.add(shot.id);
          }
          this.selectionAnchor = id;
        } else if (this.selectedIds.has(id)) {
          this.selectedIds.delete(id);
          if (this.selectionAnchor === id) this.selectionAnchor = [...this.selectedIds].at(-1) ?? null;
        } else {
          this.selectedIds.add(id);
          this.selectionAnchor = id;
        }
        event.target.checked = this.selectedIds.has(id);
        if (!this.selectedIds.size) this.actionMenu = false;
      },
      toggleAllShots() {
        if (this.allSelected) this.resetSelection();
        else {
          this.selectedIds = new Set(this.filtered.map((s) => s.id));
          this.selectionAnchor = null;
        }
      },
      resetSelection() {
        this.selectedIds.clear();
        this.selectionAnchor = null;
        this.actionMenu = false;
      },
      onSelectionEscape(event) {
        if (event.key === "Escape") this.resetSelection();
      },
      onActionOutside(event) {
        if (this.actionMenu && !this.$refs.actionMenu.contains(event.target)) this.actionMenu = false;
      },
      async setBulkStatus(status) {
        if (this.actionBusy || !this.selectedShots.length) return;
        const shotIds = this.selectedShots.map((s) => s.id);
        this.actionMenu = false;
        this.actionBusy = true;
        try {
          const result = await MB.post(`/p/${this.projectId}/shot-status`, { status: status.code, shot_ids: shotIds });
          const updated = new Map(result.items.map((shot) => [shot.id, shot]));
          this.shots = this.shots.map((shot) => updated.has(shot.id) ? { ...shot, ...updated.get(shot.id) } : shot);
          this.resetSelection();
          if (updated.has(this.panelId)) this.panelPulse++;
          this.$emit("changed");
          MB.toast(`Статус ${shotCount(shotIds.length)} → ${status.label}`, { kind: "ok" });
        } catch (e) {
          MB.showError(e);
          this.$nextTick(() => this.$refs.actionButton?.focus());
        } finally {
          this.actionBusy = false;
        }
      },
      openClear(action) {
        this.actionMenu = false;
        if (!this.selectedShots.length) return;
        this.clearRequest = {
          action, projectId: this.projectId,
          shots: this.selectedShots.map(({ id, code }) => ({ id, code })),
        };
        this.$nextTick(() => {
          if (this.clearRequest) this.$refs.clearDialog.showModal();
        });
      },
      closeClear() {
        if (this.actionBusy) return;
        this.$refs.clearDialog.close();
        this.clearRequest = null;
        this.$nextTick(() => this.$refs.actionButton?.focus());
      },
      sameClearSelection() {
        const request = this.clearRequest;
        const selected = new Map(this.selectedShots.map(({ id, code }) => [id, code]));
        return request.projectId === this.projectId && request.shots.length === selected.size &&
          request.shots.every(({ id, code }) => selected.get(id) === code);
      },
      async confirmClear() {
        if (this.actionBusy) return;
        if (!this.sameClearSelection()) {
          this.closeClear();
          return;
        }
        const request = this.clearRequest;
        this.actionBusy = true;
        try {
          const result = await MB.post(`/p/${request.projectId}/clear-shots`, {
            action: request.action.id, shot_ids: request.shots.map((s) => s.id),
          });
          this.resetSelection();
          MB.toast("Действие выполнено", { kind: "ok" });
          if (result.missing_files.length) MB.toast("Некоторых файлов уже не было на диске", {
            kind: "error", detail: result.missing_files.join(", "), timeout: 7000,
          });
          await this.load();
          this.panelPulse++;
          this.$emit("changed");
          this.actionBusy = false;
          this.closeClear();
        } catch (e) {
          this.actionBusy = false;
          MB.showError(e);
        }
      },

      // ── Импорт ──
      importForm(source, extra) {
        const fd = new FormData();
        if (source.file) fd.append("file", source.file);
        else fd.append("path", source.path);
        for (const [k, v] of Object.entries(extra)) fd.append(k, v);
        return fd;
      },
      onImportFile(e) {
        const f = e.target.files[0];
        e.target.value = "";
        if (f) this.previewImport({ file: f, name: f.name });
      },
      onDropFiles(files) {
        const f = files.find((x) => /\.(json|csv)$/i.test(x.name));
        if (f) this.previewImport({ file: f, name: f.name });
        else if (files.some((x) => IMAGE_RE.test(x.name) || VIDEO_RE.test(x.name)))
          MB.toast("Кадр или видео перетащите на строку нужного шота", { kind: "error" });
        else MB.toast("Для импорта перетащите файл .json или .csv", { kind: "error" });
      },
      async previewImport(source) {
        try {
          const p = await MB.api("POST", `/api/projects/${this.projectId}/import`, this.importForm(source, { dry_run: "true" }));
          this.importState = { source, name: source.name, preview: p, on_conflict: p.conflicts.length ? "skip" : "error", busy: false };
        } catch (e) {
          MB.showError(e);
        }
      },
      async runImport() {
        const s = this.importState;
        s.busy = true;
        try {
          const r = await MB.api("POST", `/api/projects/${this.projectId}/import`, this.importForm(s.source, { on_conflict: s.on_conflict }));
          const parts = [`добавлено ${r.count}`];
          if (r.updated_count) parts.push(`обновлено ${r.updated_count}`);
          if (r.skipped.length) parts.push(`пропущено ${r.skipped.length}`);
          MB.toast(`Импорт «${r.file}»: ${parts.join(", ")}`, { kind: "ok", timeout: 6000 });
          this.importState = null;
          await this.load();
          this.$emit("changed");
        } catch (e) {
          MB.showError(e);
          s.busy = false;
        }
      },
    },
    template: `
      <section class="shots" aria-label="Таблица шотов" v-drop="onDropFiles">
        <div class="shots__toolbar">
          <div class="row wrap grow">
            <h2 class="shots__title">Шоты</h2>
            <span class="live" :class="'live--' + live" :title="liveTitle" role="status" :aria-label="liveTitle">
              <i></i>{{ live === 'online' ? 'в реальном времени' : live === 'off' ? 'без обновлений' : 'нет связи…' }}
            </span>
            <input class="input search" type="search" v-model="q" placeholder="Поиск: код, озвучка, описание, промты" aria-label="Поиск по шотам">
            <select class="select select--auto" v-model="typeFilter" aria-label="Фильтр по типу">
              <option value="">Все типы</option>
              <option v-for="t in types" :key="t.code" :value="t.code">{{ t.label }}</option>
            </select>
            <select class="select select--auto" v-model="assigneeFilter" aria-label="Фильтр по исполнителю">
              <option value="">Все исполнители</option>
              <option v-for="a in assigneeOptions" :key="a" :value="a">{{ a }}</option>
            </select>
            <div class="menu-wrap" ref="actionMenu">
              <button class="btn btn--sm" type="button" ref="actionButton"
                      :aria-expanded="actionMenu" :disabled="!selectedShots.length || actionBusy"
                      @click="actionMenu = !actionMenu">Действие{{ selectedShots.length ? ' (' + selectedShots.length + ')' : '' }}</button>
              <div v-if="actionMenu" class="menu action-menu">
                <details class="action-status">
                  <summary class="menu__item">Сменить статус</summary>
                  <div class="action-status__items" role="group" aria-label="Статусы шотов">
                    <button v-for="status in statuses" :key="status.code" class="menu__item" type="button"
                            @click="setBulkStatus(status)">
                      <span class="chip__dot" :class="'seg--' + status.code"></span>{{ status.label }}
                    </button>
                  </div>
                </details>
                <button v-for="action in clearActions" :key="action.id" class="menu__item" type="button" @click="openClear(action)">{{ action.label }}</button>
              </div>
            </div>
            <button v-if="filtersActive" class="btn btn--ghost btn--sm" @click="resetFilters">Сбросить фильтры</button>
          </div>
          <div class="row wrap">
            <div class="menu-wrap">
              <button class="btn btn--sm" @click="colsMenu = !colsMenu" :aria-expanded="colsMenu">Колонки ▾</button>
              <div v-if="colsMenu" class="menu" @mouseleave="colsMenu = false">
                <label v-for="c in optionalColumns" :key="c.key" class="menu__item">
                  <input type="checkbox" :checked="!hiddenCols.includes(c.key)" @change="toggleCol(c.key)"> {{ c.label }}
                </label>
              </div>
            </div>
            <label class="btn btn--sm">Импорт…<input type="file" hidden accept=".json,.csv" @change="onImportFile"></label>
            <div class="menu-wrap">
              <button class="btn btn--sm" @click="exportMenu = !exportMenu" :aria-expanded="exportMenu">Экспорт ▾</button>
              <div v-if="exportMenu" class="menu menu--right" @mouseleave="exportMenu = false">
                <a class="menu__item" :href="csvUrl" @click="exportMenu = false">Скачать таблицу (CSV для Excel)</a>
                <button class="menu__item" @click="saveExport">Сохранить в папку export\\ — таблица и список для монтажа</button>
              </div>
            </div>
            <button class="btn btn--sm btn--primary" @click="addShot">+ Шот</button>
          </div>
        </div>

        <div class="status-filter">
          <button v-for="s in statuses" :key="s.code" class="chip chip--btn" :class="{ 'is-on': statusFilter.includes(s.code) }"
                  :aria-pressed="statusFilter.includes(s.code)" @click="toggleStatus(s.code)">
            <span class="chip__dot" :class="'seg--' + s.code"></span>{{ s.label }} <b>{{ counts[s.code] || 0 }}</b>
          </button>
          <span class="faint status-filter__sum">{{ summaryText }}</span>
        </div>

        <div class="table-wrap" ref="wrap">
          <table class="shots-table" :style="{ width: tableWidth + 'px' }">
            <colgroup><col v-for="c in columns" :key="c.key" :style="{ width: c.width + 'px' }"></colgroup>
            <thead>
              <tr>
                <th v-for="c in columns" :key="c.key" :class="'col-' + c.key" :title="c.label">
                  {{ c.label }}
                  <input v-if="c.key === 'num'" class="shot-checkbox" type="checkbox" aria-label="Выбрать все видимые шоты"
                         :checked="allSelected" :indeterminate.prop="selectedShots.length > 0 && !allSelected"
                         :disabled="!filtered.length || actionBusy" @change="toggleAllShots">
                </th>
              </tr>
            </thead>
            <tbody ref="tbody">
              <tr v-for="s in filtered" :key="s.id" :data-id="s.id"
                  :class="['st-' + s.status, { 'is-selected': panelId === s.id || selectedIds.has(s.id), 'is-file-over': dropHover && dropHover.id === s.id, 'is-flash': flash[s.id] }]"
                  @dragenter="rowDragEnter" @dragover="rowDragOver(s, $event)" @dragleave="rowDragLeave(s, $event)" @drop="rowDrop(s, $event)">
                <template v-for="c in columns" :key="c.key">
                  <td v-if="c.key === 'num'" class="col-num">
                    <span class="drag-handle" :class="{ 'is-disabled': filtersActive }"
                          :title="filtersActive ? 'Перетаскивание — без фильтров' : 'Перетащите, чтобы поменять порядок'">⋮⋮</span><button
                          class="num-btn" @click="openPanel(s)" :title="'Открыть шот ' + s.code" :aria-label="'Открыть шот ' + s.code">{{ s.position }}</button>
                    <input class="shot-checkbox" type="checkbox" :aria-label="'Выбрать шот ' + s.code"
                           :checked="selectedIds.has(s.id)" :disabled="actionBusy" @click="toggleShot(s.id, $event)">
                  </td>
                  <td v-else-if="c.key === 'code'" class="col-code">
                    <mb-cell :value="s.code" mono :clamp="false" label="Код шота" @save="v => patch(s, 'code', v)"></mb-cell>
                    <div v-if="s.claimed_by" class="cell-note" :title="'Взят в работу до ' + s.claimed_until">🔒 {{ s.claimed_by }}</div>
                    <div v-if="staleByShot[s.id] && staleByShot[s.id].prompts.length" class="cell-note cell-note--warn" :title="'Промт устарел — ' + staleTitle(s.id)">промт ⚠</div>
                    <div v-if="recent[s.id]" class="cell-note cell-note--live" :class="{ 'is-agent': recent[s.id].kind === 'agent' }"
                         :title="'Изменил ' + recent[s.id].who + ' в ' + hhmm(recent[s.id].ts) + ' — подробности в журнале шота'">✎ {{ recent[s.id].who }} · {{ hhmm(recent[s.id].ts) }}</div>
                  </td>
                  <td v-else-if="c.key === 'time'" class="col-time">
                    <div class="tc">
                      <mb-cell :value="tc(s.tc_start_sec)" mono :clamp="false" placeholder="0:00" label="Начало" @save="v => patch(s, 'tc_start', v)"></mb-cell>
                      <span class="faint">–</span>
                      <mb-cell :value="tc(s.tc_end_sec)" mono :clamp="false" placeholder="0:00" label="Конец" @save="v => patch(s, 'tc_end', v)"></mb-cell>
                    </div>
                  </td>
                  <td v-else-if="c.key === 'duration'" class="dim nowrap">{{ dur(s) }}</td>
                  <td v-else-if="c.key === 'shot_type'">
                    <select class="cell-select" :value="s.shot_type || ''" aria-label="Тип шота"
                            @change="patch(s, 'shot_type', $event.target.value || null)">
                      <option value="">—</option>
                      <option v-for="t in types" :key="t.code" :value="t.code">{{ t.label }}</option>
                    </select>
                  </td>
                  <td v-else-if="isText(c.key)">
                    <mb-cell :value="s[c.key]" multiline :label="c.label" @save="v => patch(s, c.key, v)"></mb-cell>
                  </td>
                  <td v-else-if="c.key === 'tool'">
                    <mb-cell :value="s.tool" list="mb-tools" label="Инструмент" @save="v => patch(s, 'tool', v)"></mb-cell>
                  </td>
                  <td v-else-if="c.key === 'first_frame' || c.key === 'last_frame' || c.key === 'clip'" class="drop-cell"
                      :class="{ 'is-drop-target': isDropCell(s, c.key) }" :data-drop="c.key" :data-label="'↓ ' + kindLabel[c.key]">
                    <button v-if="s[c.key]" class="thumb-cell" :class="{ 'thumb-cell--clip': c.key === 'clip' }" @click="openPanel(s)"
                            :title="s[c.key].path + ' (v' + s[c.key].version + ') — открыть шот'">
                      <img :src="s[c.key].thumb_url" alt="" loading="lazy" @error="$event.target.style.visibility = 'hidden'">
                      <span v-if="c.key === 'clip'" class="thumb-cell__play">▶</span>
                      <span v-if="s[c.key].stale" class="thumb-cell__stale" :title="'Устарело: ' + s[c.key].stale_reason">устарело</span>
                    </button>
                    <span v-else class="drop-hint" :title="'Перетащите ' + kindLabel[c.key] + ' из проводника'">—</span>
                    <div v-if="uploads[s.id] && uploads[s.id].kind === c.key" class="upload-bar" :title="uploads[s.id].name">
                      <i :style="{ width: Math.round(uploads[s.id].pct * 100) + '%' }"></i>
                    </div>
                  </td>
                  <td v-else-if="c.key === 'version'" class="dim">{{ s.version || '' }}</td>
                  <td v-else-if="c.key === 'status'">
                    <select class="cell-select status-select" :value="s.status" aria-label="Статус" @change="onStatus(s, $event)">
                      <option v-for="st in statuses" :key="st.code" :value="st.code">{{ st.label }}</option>
                    </select>
                    <div v-if="s.status === 'rework' && s.rework_target" class="cell-note">
                      переделать {{ s.rework_target === 'video' ? 'видео' : 'кадры' }}
                    </div>
                  </td>
                  <td v-else-if="c.key === 'qa'">
                    <div class="qa">
                      <button v-for="item in qaItems" :key="item.code" class="qa__item" :class="qaClass(s.qa[item.code])"
                              :title="qaTitle(item, s.qa[item.code])" :aria-label="qaTitle(item, s.qa[item.code])"
                              @click="cycleQa(s, item.code)">{{ item.short }}</button>
                    </div>
                  </td>
                  <td v-else-if="c.key === 'assignee'">
                    <mb-cell :value="s.assignee" list="mb-assignees" label="Исполнитель" @save="v => patch(s, 'assignee', v)"></mb-cell>
                  </td>
                  <td v-else-if="c.key === 'cost_credits'">
                    <mb-cell :value="s.cost_credits" numeric :clamp="false" label="Кредиты" @save="v => patch(s, 'cost_credits', v)"></mb-cell>
                  </td>
                  <td v-else-if="c.key === 'actions'" class="col-actions">
                    <button class="icon-btn" title="Удалить шот" :aria-label="'Удалить шот ' + s.code" @click="removeShot(s)">✕</button>
                  </td>
                </template>
              </tr>
            </tbody>
          </table>

          <p v-if="loading" class="dim table-msg">Загружаю шоты…</p>
          <div v-else-if="!shots.length" class="empty table-empty">
            <h2>Шотов пока нет</h2>
            <p>Импортируйте раскадровку — JSON или CSV: кнопкой «Импорт…» или перетащите файл сюда.</p>
            <div v-if="importables.length" class="row wrap" style="justify-content: center; margin-top: 12px">
              <button v-for="f in importables" :key="f.path" class="btn btn--primary"
                      @click="previewImport({ path: f.path, name: f.name })">Импортировать {{ f.path }}</button>
            </div>
          </div>
          <p v-else-if="!filtered.length" class="dim table-msg">Под фильтры ничего не подходит.</p>
        </div>

        <datalist id="mb-tools"><option v-for="t in tools" :key="t" :value="t"></option></datalist>
        <datalist id="mb-assignees"><option v-for="a in assigneeOptions" :key="a" :value="a"></option></datalist>

        <teleport to="body">
          <shot-panel v-if="panelShot" :shot="panelShot" :shots="shots" :project-id="projectId" :pos="panelPos" :total="filtered.length" :pulse="panelPulse"
                      :upload="uploads[panelShot.id]" :statuses="statuses" :types="types" :qa-items="qaItems"
                      @close="panelId = null" @nav="navPanel" @patch="(f, v) => patch(panelShot, f, v)"
                      @status="t => changeStatus(panelShot, t)" @qa="code => cycleQa(panelShot, code)"
                      @upload="(files, kind) => uploadFiles(panelShot, files, kind)" @refresh="refreshShot(panelShot.id)"></shot-panel>
        </teleport>

        <dialog class="modal clear-dialog" ref="clearDialog" aria-labelledby="clear-shots-title"
                @cancel.prevent="resetSelection(); closeClear()">
          <div class="modal__head"><h2 id="clear-shots-title">{{ clearTitle }}</h2></div>
          <div class="modal__body" v-if="clearRequest">
            <ul class="clear-codes" aria-label="Коды шотов">
              <li v-for="shot in clearRequest.shots" :key="shot.id">{{ shot.code }}</li>
            </ul>
          </div>
          <div class="modal__foot">
            <button class="btn" type="button" autofocus :disabled="actionBusy" @click="closeClear">Отмена</button>
            <button class="btn clear-confirm" type="button" :disabled="actionBusy" @click="confirmClear">
              {{ actionBusy ? 'Очищаю…' : (clearRequest && clearRequest.action.label) }}
            </button>
          </div>
        </dialog>

        <mb-modal v-if="importState" :title="'Импорт: ' + importState.name" wide @close="importState = null">
          <p style="margin: 0">
            Шотов в файле: <b>{{ importState.preview.total }}</b> · новых: <b>{{ importState.preview.new }}</b>
            <template v-if="importState.preview.conflicts.length"> · уже есть в таблице: <b>{{ importState.preview.conflicts.length }}</b></template>
          </p>
          <div v-if="importState.preview.conflicts.length" class="stack" style="gap: 6px">
            <p class="dim" style="margin: 0">Эти коды уже есть: {{ importState.preview.conflicts.slice(0, 24).join(', ') }}{{ importState.preview.conflicts.length > 24 ? '…' : '' }}</p>
            <label class="radio"><input type="radio" value="skip" v-model="importState.on_conflict"> Пропустить их, добавить только новые</label>
            <label class="radio"><input type="radio" value="update" v-model="importState.on_conflict"> Обновить их поля из файла</label>
          </div>
          <p v-if="importState.preview.ignored_columns.length" class="hint">
            Колонки, которые не переносятся: {{ importState.preview.ignored_columns.join(', ') }}
          </p>
          <table class="table table--compact">
            <thead><tr><th>Код</th><th>Время</th><th>Тип</th><th>Озвучка</th><th>Что в кадре</th></tr></thead>
            <tbody>
              <tr v-for="(r, i) in importState.preview.preview" :key="i">
                <td class="mono">{{ r.code }}</td>
                <td class="mono nowrap">{{ r.tc_start || '' }}–{{ r.tc_end || '' }}</td>
                <td class="nowrap">{{ r.shot_type || '—' }}</td>
                <td>{{ r.voiceover_text }}</td>
                <td>{{ r.description }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="importState.preview.total > importState.preview.preview.length" class="hint">
            …и ещё {{ importState.preview.total - importState.preview.preview.length }}. Все шоты встанут в конец таблицы в порядке файла.
          </p>
          <template #foot>
            <button class="btn" @click="importState = null">Отмена</button>
            <button class="btn btn--primary" @click="runImport"
                    :disabled="importState.busy || (!importState.preview.new && importState.on_conflict !== 'update')">
              {{ importState.busy ? 'Импортирую…' : importLabel }}
            </button>
          </template>
        </mb-modal>

        <mb-modal v-if="rework" :title="'На переделку: ' + rework.shot.code" @close="rework = null">
          <form id="rework-form" class="stack" @submit.prevent="submitRework">
            <div>
              <label class="label" for="rw-comment">Что исправить</label>
              <textarea id="rw-comment" class="textarea" v-model="rework.comment" required
                        placeholder="Например: пальцы на левой руке слиплись, 0:03"></textarea>
            </div>
            <div class="row wrap">
              <label class="radio"><input type="radio" value="frames" v-model="rework.target"> Переделать кадры</label>
              <label class="radio"><input type="radio" value="video" v-model="rework.target"> Переделать видео</label>
            </div>
            <p class="hint" style="margin: 0">Агент увидит комментарий, исправит и вернёт шот в «Кадры готовы» или «Видео готово».</p>
          </form>
          <template #foot>
            <button class="btn" type="button" @click="rework = null">Отмена</button>
            <button class="btn btn--primary" type="submit" form="rework-form" :disabled="!rework.comment.trim()">Отправить на переделку</button>
          </template>
        </mb-modal>
      </section>`,
  };

  MB.components.ShotsTable = ShotsTable;
  MB.components.MbCell = MbCell;
  MB.tc = tc;
})();
