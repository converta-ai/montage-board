// Общие компоненты Vue: модальное окно, зона перетаскивания, выбор файла из _inputs.
(function () {
  const MB = window.MB;

  // Файл, брошенный мимо зоны, не должен открываться в браузере вместо страницы.
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  const hasFiles = (e) => Array.from((e.dataTransfer && e.dataTransfer.types) || []).includes("Files");
  MB.hasFiles = hasFiles;

  // v-drop="(files) => …" — принять файлы, перетащенные из проводника.
  const drop = {
    mounted(el, binding) {
      let depth = 0;
      const state = {
        handler: binding.value,
        enter(e) {
          if (!hasFiles(e)) return;
          e.preventDefault();
          depth++;
          el.classList.add("is-over");
        },
        over(e) {
          if (hasFiles(e)) e.preventDefault();
        },
        leave() {
          depth = Math.max(0, depth - 1);
          if (!depth) el.classList.remove("is-over");
        },
        drop(e) {
          if (!hasFiles(e)) return;
          e.preventDefault();
          e.stopPropagation();
          depth = 0;
          el.classList.remove("is-over");
          state.handler(Array.from(e.dataTransfer.files));
        },
      };
      el._mbDrop = state;
      el.classList.add("dropzone");
      el.addEventListener("dragenter", state.enter);
      el.addEventListener("dragover", state.over);
      el.addEventListener("dragleave", state.leave);
      el.addEventListener("drop", state.drop);
    },
    updated(el, binding) {
      el._mbDrop.handler = binding.value;
    },
    unmounted(el) {
      const s = el._mbDrop;
      el.removeEventListener("dragenter", s.enter);
      el.removeEventListener("dragover", s.over);
      el.removeEventListener("dragleave", s.leave);
      el.removeEventListener("drop", s.drop);
    },
  };

  // Загрузить файл в _inputs проекта. Одинаковый файл второй раз не копируется.
  MB.uploadInput = async function (projectId, file) {
    const form = new FormData();
    form.append("file", file);
    const r = await MB.api("POST", `/api/projects/${projectId}/inputs`, form);
    MB.toast(r.reused ? `«${r.name}» уже есть в _inputs — беру его` : `«${r.name}» скопирован в _inputs`, {
      kind: "ok",
      timeout: 2500,
    });
    return r;
  };

  // Текстовое поле растёт по содержимому.
  const autosize = {
    mounted(el) {
      const fit = () => {
        el.style.height = "auto";
        el.style.height = `${el.scrollHeight + 2}px`;
      };
      el._fit = fit;
      el.addEventListener("input", fit);
      requestAnimationFrame(fit);
    },
    updated(el) {
      el._fit();
    },
  };

  // Ссылки «Скачать»: оригинал файла с исходным именем, без пережатия.
  // Имя, под которым доска отдаёт файл при скачивании: F6_first_v1.jpg.
  MB.downloadName = (code, f) =>
    `${code}_${{ first_frame: "first", last_frame: "last", clip: "video" }[f.kind]}_v${f.version}.${(f.path.split(".").pop() || "").toLowerCase()}`;
  MB.fileDownload = (id) => `/api/files/${id}/download`;
  MB.rawDownload = (projectId, path) => `${MB.rawUrl(projectId, path)}?download=1`;

  let metaPromise = null;
  MB.meta = () => (metaPromise = metaPromise || MB.get("/api/meta"));

  const MbModal = {
    props: { title: String, wide: Boolean, xl: Boolean },
    emits: ["close"],
    mounted() {
      this._esc = (e) => e.key === "Escape" && this.$emit("close");
      document.addEventListener("keydown", this._esc);
      this.$nextTick(() => {
        const first = this.$el.querySelector(".modal__body input, .modal__body textarea");
        if (first) first.focus();
      });
    },
    unmounted() {
      document.removeEventListener("keydown", this._esc);
    },
    template: `
      <div class="modal-backdrop" @mousedown.self="$emit('close')">
        <div class="modal" :class="{ 'modal--wide': wide, 'modal--xl': xl }" role="dialog" aria-modal="true" :aria-label="title">
          <div class="modal__head">
            <h2>{{ title }}</h2>
            <button class="icon-btn" type="button" @click="$emit('close')" aria-label="Закрыть">✕</button>
          </div>
          <div class="modal__body"><slot /></div>
          <div class="modal__foot" v-if="$slots.foot"><slot name="foot" /></div>
        </div>
      </div>`,
  };

  const TIMESTAMPS_EXTENSIONS = [".txt", ".md", ".csv", ".tsv", ".json", ".srt", ".vtt", ".lrc", ".cue"];
  const isTimestampsFile = (name) => TIMESTAMPS_EXTENSIONS.some((ext) => name.toLowerCase().endsWith(ext));
  MB.validateTimestampsFile = (file) => {
    if (!isTimestampsFile(file.name)) throw new Error("Для таймкодов нужен текстовый файл, например TXT, SRT или VTT.");
  };

  const KIND_FILTER = {
    audio: ["audio", "video"],
    image: ["image"],
    video: ["video"],
    document: ["document", "other"],
    any: null,
  };
  const KIND_ACCEPT = {
    audio: "audio/*,video/*",
    image: "image/*",
    video: "video/*",
    document: ".pdf,.doc,.docx,.txt,.md,.rtf,.odt",
    timestamps: TIMESTAMPS_EXTENSIONS.join(","),
    any: "",
  };
  const KIND_ICON = { audio: "♪", video: "▶", document: "DOC", other: "•••" };

  const MbInputPicker = {
    components: { MbModal },
    directives: { drop },
    props: {
      projectId: { type: Number, required: true },
      kind: { type: String, default: "any" },
      title: { type: String, default: "Выбрать файл" },
      multiple: Boolean,
      allowUpload: { type: Boolean, default: true }, // false — только выбор из уже лежащих файлов
    },
    emits: ["pick", "close"],
    data: () => ({ items: [], loading: true, uploading: false, showAll: false, query: "" }),
    computed: {
      accept() {
        return KIND_ACCEPT[this.kind] || "";
      },
      groups() {
        const q = this.query.trim().toLowerCase();
        const groups = new Map();
        for (const item of this.items) {
          if (!this.showAll && !this.matchesKind(item)) continue;
          if (q && !item.path.toLowerCase().includes(q)) continue;
          if (!groups.has(item.folder)) groups.set(item.folder, []);
          groups.get(item.folder).push(item);
        }
        return Array.from(groups, ([folder, items]) => ({ folder, items }));
      },
      hidden() {
        if (this.kind === "timestamps" || this.showAll) return 0;
        return this.items.filter((item) => !this.matchesKind(item)).length;
      },
    },
    async mounted() {
      try {
        this.items = (await MB.get(`/api/projects/${this.projectId}/inputs`)).items;
      } catch (e) {
        MB.showError(e);
      } finally {
        this.loading = false;
      }
    },
    methods: {
      matchesKind(item) {
        if (this.kind === "timestamps") return isTimestampsFile(item.name);
        const allowed = KIND_FILTER[this.kind];
        return !allowed || allowed.includes(item.kind);
      },
      thumb(item) {
        return item.kind === "image" ? MB.rawUrl(this.projectId, item.path) : null;
      },
      icon(kind) {
        return KIND_ICON[kind] || "•••";
      },
      size: (n) => MB.fmt.bytes(n),
      choose(item) {
        this.$emit("pick", item.path);
        this.$emit("close");
      },
      async upload(files) {
        if (!files.length) return;
        this.uploading = true;
        try {
          for (const f of this.multiple ? files : files.slice(0, 1)) {
            if (this.kind === "timestamps") MB.validateTimestampsFile(f);
            const r = await MB.uploadInput(this.projectId, f);
            this.$emit("pick", r.path);
          }
          this.$emit("close");
        } catch (e) {
          MB.showError(e);
        } finally {
          this.uploading = false;
        }
      },
      onFileInput(e) {
        this.upload(Array.from(e.target.files));
        e.target.value = "";
      },
    },
    template: `
      <mb-modal :title="title" wide @close="$emit('close')">
        <div v-drop="files => allowUpload && upload(files)">
          <div class="row">
            <input class="input grow" v-model="query" placeholder="Поиск по имени файла">
            <label v-if="allowUpload" class="btn" :class="{ 'btn--primary': !items.length }">
              {{ uploading ? 'Загружаю…' : 'Загрузить с компьютера' }}
              <input type="file" hidden :accept="accept" :multiple="multiple" @change="onFileInput">
            </label>
          </div>
          <p v-if="allowUpload" class="hint">Или перетащите файл сюда из проводника — он скопируется в папку _inputs проекта.</p>
          <p v-else class="hint">Файл скопируется к шоту с правильным именем, оригинал останется на месте.</p>

          <p v-if="loading" class="dim">Загружаю список…</p>
          <p v-else-if="!groups.length" class="dim">
            В _inputs нет подходящих файлов.
            <button v-if="hidden" class="btn btn--ghost btn--sm" @click="showAll = true">Показать все ({{ hidden }})</button>
          </p>
          <template v-for="g in groups" :key="g.folder">
            <div class="picker-group">{{ g.folder }}</div>
            <ul class="picker-list">
              <li v-for="item in g.items" :key="item.path">
                <button class="picker-item" type="button" @click="choose(item)">
                  <span class="picker-item__icon">
                    <img v-if="thumb(item)" :src="thumb(item)" alt="" loading="lazy">
                    <template v-else>{{ icon(item.kind) }}</template>
                  </span>
                  <span class="picker-item__name">{{ item.name }}</span>
                  <span class="faint nowrap">{{ size(item.size_bytes) }}</span>
                </button>
              </li>
            </ul>
          </template>
          <p v-if="hidden && groups.length" class="hint">
            Скрыто файлов другого типа: {{ hidden }}.
            <button class="btn btn--ghost btn--sm" @click="showAll = true">Показать все</button>
          </p>
        </div>
      </mb-modal>`,
  };

  MB.components = { MbModal, MbInputPicker };
  MB.directives = { drop, autosize };

  // Создать приложение Vue с общими компонентами.
  MB.createApp = function (options) {
    const app = Vue.createApp(options);
    for (const [name, c] of Object.entries(MB.components)) app.component(name, c);
    for (const [name, d] of Object.entries(MB.directives)) app.directive(name, d);
    app.config.errorHandler = (err) => {
      console.error(err);
      MB.toast("Ошибка интерфейса", { kind: "error", detail: String(err) });
    };
    return app;
  };
})();
