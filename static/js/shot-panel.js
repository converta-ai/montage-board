// Панель шота справа (раздел 5, п. 4): все поля, кадры крупно, плеер, версии, комментарии, решения владельца.
(function () {
  const MB = window.MB;

  const KINDS = [
    { code: "clip", label: "Видео", accept: "video/*", picker: "video" },
    { code: "first_frame", label: "Первый кадр", accept: "image/*", picker: "image" },
    { code: "last_frame", label: "Последний кадр", accept: "image/*", picker: "image" },
  ];
  const GENERATION_TARGETS = [
    { process: "image", target: "first_frame", label: "Первый кадр" },
    { process: "image", target: "last_frame", label: "Последний кадр" },
    { process: "video", target: "clip", label: "Видео" },
    { process: "transcribe", target: "audio", label: "Расшифровка" },
  ];
  const JOB_STATUS = { queued: "В очереди", running: "Выполняется", succeeded: "Готово", failed: "Ошибка" };
  const TEXT_FIELDS = [
    { key: "scene", label: "Сцена" },
    { key: "voiceover_text", label: "Озвучка", multiline: true },
    { key: "description", label: "Что в кадре", multiline: true },
  ]; // промты — в блоке «Промты»: там их версии, вложения и кнопка «Сделать текущей»
  const num = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
  const FIELD_LABELS = {
    code: "код", tc_start: "начало", tc_end: "конец", shot_type: "тип", voiceover_text: "озвучка", scene: "сцена",
    description: "что в кадре", prompt_first: "промт первого кадра", prompt_last: "промт последнего кадра",
    prompt_video: "промт видео", tool: "инструмент", assignee: "исполнитель", cost_credits: "кредиты", qa: "проверка",
    first_frame: "первый кадр", last_frame: "последний кадр", clip: "видео", rework: "на переделку", comment: "",
    first: "первый кадр", last: "последний кадр", video: "видео", video_fl: "видео: первый + последний",
    video_f: "видео: только первый", loop: "луп",
  };
  const statusLabel = (code) => (MB.STATUSES.find((s) => s.code === code) || { label: code || "—" }).label;
  const short = (v, n = 70) => {
    if (v == null || v === "") return "—";
    const s = typeof v === "object" ? JSON.stringify(v) : String(v);
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  };

  const ShotPanel = {
    props: {
      shot: { type: Object, required: true },
      projectId: { type: Number, required: true },
      pos: Number,
      total: Number,
      upload: Object, // { kind, name, pct } — идёт загрузка в этот шот
      pulse: Number, // растёт при чужом изменении шота — перечитать версии, комментарии, журнал
      statuses: Array,
      types: Array,
      qaItems: Array,
      shots: Array,
    },
    emits: ["close", "nav", "patch", "status", "qa", "upload", "refresh"],
    data: () => ({
      planPulse: 0, plan: null, chaining: false,
      detail: null, journal: [], preview: {}, comment: "", posting: false, picker: null,
      kinds: KINDS, textFields: TEXT_FIELDS,
      jobs: [], transcripts: [], availableAI: {}, audioAvailable: false,
      generationTarget: "", generationEdit: "", generationSending: false,
      jobStatus: JOB_STATUS,
    }),
    computed: {
      // Меняется при любой правке шота — панель перечитывает версии, комментарии и журнал.
      revision() {
        const s = this.shot;
        return [s.id, s.updated_at, s.status, s.version, s.first_frame && s.first_frame.id,
          s.last_frame && s.last_frame.id, s.clip && s.clip.id, s.qa && JSON.stringify(s.qa), this.pulse].join("|");
      },
      generationTargets() {
        return GENERATION_TARGETS.filter((item) => this.availableAI[item.process]
          && (item.process !== "transcribe" || this.audioAvailable));
      },
      generationChoice() {
        return this.generationTargets.find((item) => item.target === this.generationTarget);
      },
      generationActive() {
        return this.jobs.some((item) => item.target === this.generationTarget && ["queued", "running"].includes(item.status));
      },
      changedText() {
        const s = this.shot;
        return s.updated_by ? `изменил ${s.updated_by}, ${MB.fmt.dateTime(s.updated_at)}` : "";
      },
      filesByKind() {
        const out = { clip: [], first_frame: [], last_frame: [] };
        for (const f of (this.detail && this.detail.files) || []) out[f.kind].push(f);
        return out;
      },
      comments() {
        return ((this.detail && this.detail.comments) || []).slice().reverse();
      },
      timeText() {
        const s = this.shot;
        const parts = [`№${s.position}`];
        if (s.tc_start_sec != null) parts.push(`${MB.tc(s.tc_start_sec)}–${MB.tc(s.tc_end_sec)}`);
        if (s.duration_sec != null) parts.push(`${num.format(s.duration_sec)} с`);
        if (s.shot_type_label) parts.push(s.shot_type_label);
        return parts.join(" · ");
      },
      canApprove() {
        const s = this.shot;
        return ["draft", "need_frames", "frames_ready"].includes(s.status) || (s.status === "rework" && s.rework_target === "frames");
      },
      canRework() {
        return ["frames_ready", "need_video", "video_ready", "accepted"].includes(this.shot.status);
      },
      chain() {
        const p = this.plan;
        if (!p || p.frame_mode !== "chain" || !p.chain_from) return null;
        return (this.shots || []).find((s) => s.id === p.chain_from) || null;
      },
      isLoop() {
        return Boolean(this.plan && this.plan.frame_mode === "loop");
      },
      approvedName() {
        return MB.baseName((this.shot.approved_path || "").replace(/\\/g, "/"));
      },
      claimUntil() {
        return this.shot.claimed_until ? MB.fmt.dateTime(this.shot.claimed_until) : "";
      },
    },
    watch: {
      revision: "load",
      "shot.id"() {
        this.plan = null;
        this.preview = {};
        this.comment = "";
        this.jobs = [];
        this.transcripts = [];
        this.generationTarget = "";
        this.generationEdit = "";
        this.loadGeneration();
      },
    },
    mounted() {
      this.load();
      this.loadGeneration();
      this._keys = (e) => {
        if (e.key !== "Escape" || e.defaultPrevented || document.querySelector(".modal-backdrop")) return;
        if (e.target.closest && e.target.closest("input, textarea, select")) return;
        this.$emit("close");
      };
      document.addEventListener("keydown", this._keys);
    },
    unmounted() {
      this._generationClosed = true;
      clearTimeout(this._generationTimer);
      document.removeEventListener("keydown", this._keys);
    },
    methods: {
      async loadGeneration() {
        clearTimeout(this._generationTimer);
        const id = this.shot.id;
        const request = this._generationRequest = {};
        const api = `/api/shots/${id}`;
        try {
          const [jobs, versions] = await Promise.all([MB.get(api + "/regenerations"), MB.get(api + "/transcripts")]);
          if (this._generationClosed || this.shot.id !== id || this._generationRequest !== request) return;
          const previous = this.jobs;
          this.jobs = jobs.items;
          this.availableAI = jobs.available;
          this.audioAvailable = jobs.has_audio;
          this.transcripts = versions.items;
          if (!this.generationChoice) this.generationTarget = this.generationTargets[0]?.target || "";
          if (jobs.items.some((job) => ["queued", "running"].includes(job.status))) {
            this._generationTimer = setTimeout(() => this.loadGeneration(), 1200);
          }
          if (previous.some((job) => ["queued", "running"].includes(job.status)
              && jobs.items.find((item) => item.id === job.id)?.status === "succeeded")) {
            this.$emit("refresh");
            this.load();
          }
        } catch (e) {
          if (!this._generationClosed && this.shot.id === id && this._generationRequest === request) MB.showError(e);
        }
      },
      async regenerate() {
        const choice = this.generationChoice;
        const id = this.shot.id;
        if (!choice || !this.generationEdit.trim() || this.generationActive || this.generationSending) return;
        this.generationSending = true;
        try {
          await MB.post(`/api/shots/${id}/regenerations`, {
            process: choice.process, target: choice.target, edit_request: this.generationEdit.trim(),
          });
          if (this.shot.id === id) {
            this.generationEdit = "";
            await this.loadGeneration();
            this.$emit("refresh");
            this.load();
          }
        } catch (e) {
          if (this.shot.id === id) MB.showError(e);
        } finally {
          this.generationSending = false;
        }
      },
      async restoreTranscript(version) {
        try {
          await MB.post(`/api/transcripts/${version.id}/make-current`);
          await this.loadGeneration();
        } catch (e) {
          MB.showError(e);
        }
      },
      generationLabel(job) {
        return GENERATION_TARGETS.find((item) => item.target === job.target)?.label || "Промт";
      },
      async load() {
        const id = this.shot.id;
        try {
          const [d, j] = await Promise.all([MB.get(`/api/shots/${id}`), MB.get(`/api/shots/${id}/journal?limit=60`)]);
          if (id !== this.shot.id) return; // пока грузили, перешли к другому шоту
          this.detail = d;
          this.journal = j.items;
        } catch (e) {
          if (e.status !== 404) MB.showError(e);
        }
      },
      // Запись журнала по-человечески: «Черновик → Нужны кадры», «промт видео: … → …».
      journalText(e) {
        const kind = FIELD_LABELS[e.field] || e.field || "";
        switch (e.action) {
          case "status":
            return `${statusLabel(e.old)} → ${statusLabel(e.new)}`;
          case "update":
            if (e.field === "qa") {
              const changed = Object.keys(e.new || {}).filter((k) => (e.old || {})[k] !== e.new[k]);
              return `проверка: ${changed.map((k) => `${this.qaLabel(k)} — ${this.qaText(e.new[k])}`).join(", ")}`;
            }
            return `${kind}: ${short(e.old, 40)} → ${short(e.new)}`;
          case "file":
            return `${kind} v${(e.new || {}).version} — ${MB.baseName((e.new || {}).path)}`;
          case "file_current":
            return `${kind}: текущая v${(e.new || {}).version}`;
          case "file_delete":
            return `${kind} v${(e.old || {}).version}`;
          case "claim":
            return `до ${MB.fmt.dateTime((e.new || {}).until)}`;
          case "plan":
            return `план v${(e.new || {}).version}`;
          case "prompt":
          case "prompt_proposed":
          case "prompt_current":
            return `${kind}${(e.new || {}).author ? `, ${e.new.author}` : ""}`;
          case "attachments":
            return `${kind}: ${(e.new || {}).auto ? "собирать автоматически" : `картинок ${(e.new || {}).count}`}`;
          case "comment":
            return short((e.new || {}).text, 90);
          case "create":
            return (e.new || {}).code || "";
          default:
            return "";
        }
      },
      // Что показать в плеере / на месте кадра: выбранную версию или текущую.
      shown(kind) {
        const p = this.preview[kind];
        return (p && this.filesByKind[kind].find((f) => f.id === p)) || this.shot[kind];
      },
      isPreview(kind) {
        const f = this.shown(kind);
        return Boolean(f && this.shot[kind] && f.id !== this.shot[kind].id);
      },
      showVersion(kind, f) {
        this.preview = { ...this.preview, [kind]: f.current ? null : f.id };
      },
      mediaText(f) {
        const m = f.media || {};
        const parts = [`v${f.version}`];
        if (m.width) parts.push(`${m.width}×${m.height}`);
        if (m.duration) parts.push(`${num.format(m.duration)} с`);
        if (m.fps) parts.push(`${num.format(m.fps)} fps`);
        parts.push(MB.fmt.bytes(f.size_bytes));
        return parts.join(" · ");
      },
      whoText(f) {
        return `${f.created_by}, ${MB.fmt.dateTime(f.created_at)}`;
      },
      clipShort(f) {
        const d = f && f.media && f.media.duration;
        const need = this.shot.duration_sec;
        return d && need && d + 0.1 < need ? `Видео короче шота: ${num.format(d)} с из ${num.format(need)} с` : "";
      },
      onStatus(e) {
        const target = e.target.value;
        e.target.value = this.shot.status;
        this.$emit("status", target);
      },
      onFile(kind, e) {
        const files = Array.from(e.target.files);
        e.target.value = "";
        if (files.length) this.$emit("upload", files, kind);
      },
      openPicker(kind) {
        const k = KINDS.find((x) => x.code === kind);
        this.picker = { kind, filter: k.picker, title: `${k.label} для ${this.shot.code}: файл из _inputs` };
      },
      async makeCurrent(f) {
        try {
          await MB.post(`/api/files/${f.id}/make-current`);
          this.preview = { ...this.preview, [f.kind]: null };
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
        }
      },
      async removeVersion(f) {
        const what = KINDS.find((k) => k.code === f.kind).label.toLowerCase();
        if (!confirm(`Убрать ${what} v${f.version} из шота ${this.shot.code}?\n\nФайл ${f.path} останется в папке проекта.`)) return;
        try {
          await MB.del(`/api/files/${f.id}`);
          this.preview = { ...this.preview, [f.kind]: null };
          this.$emit("refresh");
          this.load();
        } catch (e) {
          MB.showError(e);
        }
      },
      async addComment() {
        const text = this.comment.trim();
        if (!text) return;
        this.posting = true;
        try {
          await MB.post(`/api/shots/${this.shot.id}/comments`, { text });
          this.comment = "";
          await this.load();
        } catch (e) {
          MB.showError(e);
        } finally {
          this.posting = false;
        }
      },
      qaLabel(code) {
        return (this.qaItems.find((q) => q.code === code) || { label: code }).label;
      },
      qaClass(v) {
        return v === true ? "is-ok" : v === false ? "is-bad" : "";
      },
      qaText(v) {
        return v === true ? "ок" : v === false ? "брак" : "не проверено";
      },
      commentKind(c) {
        return { rework: "на переделку", qa: "отчёт QA" }[c.kind] || "";
      },
      when: (ts) => MB.fmt.dateTime(ts),
      copy(text, what) {
        MB.copy(text, what);
      },
      dl(f) {
        return MB.fileDownload(f.id);
      },
      dlName(f) {
        return MB.downloadName(this.shot.code, f);
      },
      // Первый кадр этого шота = последний кадр видео шота из плана.
      async takeChain() {
        this.chaining = true;
        try {
          const r = await MB.post(`/api/shots/${this.shot.id}/chain-frame`);
          MB.toast(r.reused ? `Первый кадр уже из этого видео ${r.source_code}` : `Последний кадр видео ${r.source_code} стал первым кадром: v${r.version}`, { kind: "ok" });
          this.preview = { ...this.preview, first_frame: null };
          this.$emit("refresh");
          this.load();
        } catch (e) {
          MB.showError(e);
        } finally {
          this.chaining = false;
        }
      },
      pct(u) {
        return u.pct >= 1 ? "обработка…" : `${Math.round(u.pct * 100)}%`;
      },
    },
    template: `
      <aside class="spanel" :class="'st-' + shot.status" role="dialog" :aria-label="'Шот ' + shot.code">
        <header class="spanel__head">
          <div class="spanel__title">
            <span class="spanel__code">{{ shot.code }}</span>
            <span class="dim">{{ timeText }}</span>
            <span v-if="changedText" class="faint spanel__changed">{{ changedText }}</span>
          </div>
          <div class="row" style="gap: 2px">
            <button class="icon-btn" :disabled="pos <= 0" @click="$emit('nav', -1)" title="Предыдущий шот" aria-label="Предыдущий шот">‹</button>
            <span class="faint nowrap spanel__count">{{ pos + 1 }} / {{ total }}</span>
            <button class="icon-btn" :disabled="pos >= total - 1" @click="$emit('nav', 1)" title="Следующий шот" aria-label="Следующий шот">›</button>
            <button class="icon-btn" @click="$emit('close')" title="Закрыть (Esc)" aria-label="Закрыть панель">✕</button>
          </div>
        </header>

        <div class="spanel__body">
          <section class="spanel__decide">
            <select class="select status-select" :value="shot.status" aria-label="Статус" @change="onStatus">
              <option v-for="st in statuses" :key="st.code" :value="st.code">{{ st.label }}</option>
            </select>
            <div class="row wrap">
              <button v-if="canApprove" class="btn" :class="{ 'btn--primary': shot.status === 'frames_ready' }"
                      :disabled="!shot.first_frame" @click="$emit('status', 'need_video')"
                      :title="shot.first_frame ? 'Кадры одобрены — агент может анимировать' : 'Сначала нужен первый кадр'">Одобрить кадры</button>
              <button v-if="shot.status !== 'accepted'" class="btn" :class="{ 'btn--primary': shot.status === 'video_ready' }"
                      :disabled="!shot.clip" @click="$emit('status', 'accepted')"
                      :title="shot.clip ? 'Видео пойдёт в approved\\\\ под номером порядка' : 'Сначала нужно видео'">Принять</button>
              <button v-if="canRework" class="btn btn--danger" @click="$emit('status', 'rework')">На переделку</button>
            </div>
          </section>
          <p v-if="shot.status === 'rework'" class="spanel__note spanel__note--bad">
            <b>Переделать {{ shot.rework_target === 'video' ? 'видео' : 'кадры' }}:</b> {{ shot.rework_comment }}
          </p>
          <p v-if="shot.approved_path" class="spanel__note spanel__note--ok">
            В approved\\: <span class="mono">{{ approvedName }}</span>
            <button class="btn btn--ghost btn--sm" @click="copy(shot.approved_path, 'Путь к файлу скопирован')">Копировать путь</button>
          </p>
          <p v-if="shot.claimed_by" class="spanel__note">🔒 В работе у {{ shot.claimed_by }} до {{ claimUntil }}</p>

          <section v-if="generationTargets.length || jobs.length || transcripts.length" class="spanel__media">
            <h3>Перегенерация с правками</h3>
            <form v-if="generationTargets.length" class="stack" @submit.prevent="regenerate">
              <label class="row wrap">Результат
                <select class="input" v-model="generationTarget">
                  <option v-for="item in generationTargets" :key="item.target" :value="item.target">{{ item.label }}</option>
                </select>
              </label>
              <label>Что поправить
                <textarea class="textarea" v-model="generationEdit" maxlength="4000" rows="2"></textarea>
              </label>
              <div><button class="btn btn--primary btn--sm" type="submit"
                   :disabled="generationSending || generationActive || !generationEdit.trim()">Перегенерировать</button></div>
            </form>
            <ul v-if="jobs.length" class="generation-jobs" aria-live="polite">
              <li v-for="job in jobs.slice(0, 6)" :key="job.id">
                <strong>{{ generationLabel(job) }} · {{ jobStatus[job.status] }}</strong>
                <span v-if="job.status === 'succeeded' && !job.is_current" class="dim"> · результат в истории</span>
                <span v-if="job.error" class="dim"> · {{ job.error }}</span>
              </li>
            </ul>
            <details v-if="transcripts.length">
              <summary>Расшифровка · версий {{ transcripts.length }}</summary>
              <article v-for="version in transcripts" :key="version.id" class="generation-transcript">
                <strong>v{{ version.version }}{{ version.is_current ? ' · текущая' : '' }}</strong>
                <p>{{ version.text }}</p>
                <button v-if="!version.is_current" class="btn btn--sm" @click="restoreTranscript(version)">Сделать текущей</button>
              </article>
            </details>
          </section>

          <section v-for="k in kinds" :key="k.code" class="spanel__media" :class="'spanel__media--' + k.code"
                   v-drop="files => $emit('upload', files, k.code)">
            <div class="spanel__media-head">
              <h3>{{ k.label }}</h3>
              <div class="row" style="gap: 4px">
                <a v-if="shown(k.code)" class="btn btn--ghost btn--sm" :href="dl(shown(k.code))" download
                   :title="'Скачать оригинал как ' + dlName(shown(k.code))">Скачать</a>
                <label class="btn btn--ghost btn--sm">Файл…<input type="file" hidden :accept="k.accept" @change="onFile(k.code, $event)"></label>
                <button class="btn btn--ghost btn--sm" @click="openPicker(k.code)">Из _inputs…</button>
              </div>
            </div>
            <template v-if="shown(k.code)">
              <video v-if="k.code === 'clip'" :key="shown('clip').id" class="spanel__video" controls preload="metadata"
                     :poster="shown('clip').thumb_url + '?size=m'" :src="shown('clip').url"></video>
              <a v-else class="spanel__img" :href="shown(k.code).url" target="_blank" rel="noopener" title="Открыть оригинал">
                <img :src="shown(k.code).thumb_url + '?size=m'" :alt="k.label + ' ' + shot.code">
              </a>
              <div class="spanel__meta">
                <span>{{ mediaText(shown(k.code)) }}</span>
                <span class="faint">{{ whoText(shown(k.code)) }}</span>
              </div>
              <p v-if="isPreview(k.code)" class="spanel__note">
                Это не текущая версия.
                <button class="btn btn--sm" @click="makeCurrent(shown(k.code))">Сделать текущей</button>
                <button class="btn btn--ghost btn--sm" @click="showVersion(k.code, shot[k.code])">Показать текущую</button>
              </p>
              <p v-if="shown(k.code).stale" class="spanel__note spanel__note--warn">Устарело: {{ shown(k.code).stale_reason }}. Файл не удалён.</p>
              <p v-if="k.code === 'clip' && clipShort(shown('clip'))" class="spanel__note spanel__note--warn">{{ clipShort(shown('clip')) }}</p>
            </template>
            <p v-if="k.code === 'last_frame' && isLoop" class="spanel__note">Луп: роль последнего кадра играет первый — отдельный файл не нужен.</p>
            <div v-if="k.code === 'first_frame' && chain" class="spanel__note">
              Цепочка: первый кадр — последний кадр видео {{ chain.code }}.
              <button class="btn btn--sm" type="button" :disabled="!chain.clip || chaining" @click="takeChain"
                      :title="chain.clip ? 'Доска извлечёт последний кадр и сделает его первым кадром этого шота' : 'У шота ' + chain.code + ' ещё нет видео'">
                {{ chaining ? 'Извлекаю…' : shown('first_frame') && shown('first_frame').stale ? 'Извлечь заново' : 'Взять последний кадр' }}</button>
            </div>
            <div v-if="!shown(k.code)" class="spanel__drop">Перетащите {{ k.code === 'clip' ? 'видео' : 'кадр' }} сюда из проводника</div>
            <div v-if="upload && upload.kind === k.code" class="upload-bar upload-bar--wide" :title="upload.name">
              <i :style="{ width: Math.round(upload.pct * 100) + '%' }"></i><span>{{ upload.name }} · {{ pct(upload) }}</span>
            </div>

            <ul v-if="filesByKind[k.code].length > 1" class="versions">
              <li v-for="f in filesByKind[k.code]" :key="f.id" :class="{ 'is-shown': shown(k.code) && shown(k.code).id === f.id }">
                <button class="versions__pick" @click="showVersion(k.code, f)" :title="'Показать v' + f.version">
                  <img v-if="k.code !== 'clip'" :src="f.thumb_url" alt="" loading="lazy">
                  <span v-else class="versions__play">▶</span>
                  <b>v{{ f.version }}</b>
                </button>
                <a class="icon-btn" :href="dl(f)" download :aria-label="'Скачать версию ' + f.version" :title="'Скачать оригинал как ' + dlName(f)">⭳</a>
                <span v-if="f.stale" class="badge badge--warn" :title="f.stale_reason">устарело</span>
                <span class="versions__info" :title="f.original_name || f.path">{{ f.original_name || f.path }} · {{ whoText(f) }}</span>
                <span v-if="f.current" class="badge">текущая</span>
                <button v-else class="btn btn--ghost btn--sm" @click="makeCurrent(f)">Сделать текущей</button>
                <button class="icon-btn" @click="removeVersion(f)" :aria-label="'Убрать версию ' + f.version" title="Убрать версию (файл останется на диске)">✕</button>
              </li>
            </ul>
            <p v-else-if="shot[k.code]" class="versions__one">
              <span class="faint">{{ shot[k.code].original_name || shot[k.code].path }}</span>
              <button class="btn btn--ghost btn--sm" @click="removeVersion(shot[k.code])">Убрать</button>
            </p>
          </section>

          <mb-shot-plan :shot="shot" :project-id="projectId" :shots="shots" :pulse="pulse" @saved="planPulse++" @plan="p => plan = p" @refresh="$emit('refresh')"></mb-shot-plan>
          <mb-shot-prompts :shot="shot" :project-id="projectId" :pulse="pulse" :plan-pulse="planPulse" @refresh="$emit('refresh')"></mb-shot-prompts>

          <section class="spanel__sec">
            <h3>Проверка</h3>
            <div class="qa qa--wide">
              <button v-for="item in qaItems" :key="item.code" class="qa__item" :class="qaClass(shot.qa[item.code])"
                      :title="item.label + ': ' + qaText(shot.qa[item.code]) + ' — щёлкните, чтобы сменить'"
                      @click="$emit('qa', item.code)">{{ item.label }}</button>
            </div>
          </section>

          <section class="spanel__sec">
            <h3>Поля</h3>
            <dl class="spanel__kv">
              <dt>Код</dt>
              <dd><mb-cell :value="shot.code" mono :clamp="false" label="Код шота" @save="v => $emit('patch', 'code', v)"></mb-cell></dd>
              <dt>Время</dt>
              <dd class="tc">
                <mb-cell :value="shot.tc_start_sec == null ? null : tc(shot.tc_start_sec)" mono :clamp="false" placeholder="0:00" label="Начало" @save="v => $emit('patch', 'tc_start', v)"></mb-cell>
                <span class="faint">–</span>
                <mb-cell :value="shot.tc_end_sec == null ? null : tc(shot.tc_end_sec)" mono :clamp="false" placeholder="0:00" label="Конец" @save="v => $emit('patch', 'tc_end', v)"></mb-cell>
              </dd>
              <dt>Тип</dt>
              <dd>
                <select class="cell-select" :value="shot.shot_type || ''" aria-label="Тип шота" @change="$emit('patch', 'shot_type', $event.target.value || null)">
                  <option value="">—</option>
                  <option v-for="t in types" :key="t.code" :value="t.code">{{ t.label }}</option>
                </select>
              </dd>
              <template v-for="f in textFields" :key="f.key">
                <dt>{{ f.label }}
                  <button v-if="f.copy && shot[f.key]" class="link-btn" @click="copy(shot[f.key], 'Промт скопирован')">копировать</button>
                </dt>
                <dd><mb-cell :value="shot[f.key]" :multiline="f.multiline" :clamp="false" :label="f.label" @save="v => $emit('patch', f.key, v)"></mb-cell></dd>
              </template>
              <dt>Инструмент</dt>
              <dd><mb-cell :value="shot.tool" list="mb-tools" label="Инструмент" @save="v => $emit('patch', 'tool', v)"></mb-cell></dd>
              <dt>Исполнитель</dt>
              <dd><mb-cell :value="shot.assignee" list="mb-assignees" label="Исполнитель" @save="v => $emit('patch', 'assignee', v)"></mb-cell></dd>
              <dt>Кредиты</dt>
              <dd><mb-cell :value="shot.cost_credits" numeric :clamp="false" label="Кредиты" @save="v => $emit('patch', 'cost_credits', v)"></mb-cell></dd>
            </dl>
          </section>

          <section class="spanel__sec">
            <h3>Комментарии и отчёты QA <span class="faint">{{ comments.length || '' }}</span></h3>
            <form class="spanel__comment" @submit.prevent="addComment">
              <textarea class="textarea" v-model="comment" rows="2" placeholder="Комментарий для агентов и для себя"
                        @keydown.ctrl.enter.prevent="addComment"></textarea>
              <button class="btn" type="submit" :disabled="posting || !comment.trim()">Добавить</button>
            </form>
            <ul class="comments">
              <li v-for="c in comments" :key="c.id" class="comment" :class="'comment--' + c.kind">
                <div class="comment__head">
                  <b>{{ c.author }}</b>
                  <span v-if="commentKind(c)" class="badge">{{ commentKind(c) }}</span>
                  <span class="faint">{{ when(c.created_at) }}</span>
                </div>
                <div v-if="c.text" class="comment__text">{{ c.text }}</div>
                <div v-if="c.qa" class="comment__qa">
                  <span v-for="(v, code) in c.qa" :key="code" class="qa__item" :class="qaClass(v)">{{ qaLabel(code) }}: {{ qaText(v) }}</span>
                </div>
              </li>
            </ul>
            <p v-if="detail && !comments.length" class="faint">Комментариев пока нет.</p>
          </section>

          <section class="spanel__sec">
            <h3>Журнал <span class="faint">{{ journal.length >= 60 ? 'последние 60' : journal.length || '' }}</span></h3>
            <ul class="journal">
              <li v-for="e in journal" :key="e.id">
                <span class="journal__when">{{ when(e.ts) }}</span>
                <span class="journal__who" :class="{ 'is-agent': e.actor_kind === 'agent' }">{{ e.actor }}</span>
                <span class="journal__what"><span class="dim">{{ e.action_label }}</span> {{ journalText(e) }}</span>
              </li>
            </ul>
          </section>
        </div>

        <mb-input-picker v-if="picker" :project-id="projectId" :kind="picker.filter" :title="picker.title" :allow-upload="false"
                         @pick="path => $emit('upload', [{ path }], picker.kind)" @close="picker = null"></mb-input-picker>
      </aside>`,
  };
  ShotPanel.methods.tc = (sec) => MB.tc(sec);

  MB.components.ShotPanel = ShotPanel;
})();
