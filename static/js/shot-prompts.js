// План шота и промты в карточке: сборка, правка, версии, вложения, «Сделать текущей».
(function () {
  const MB = window.MB;

  const MODES = [
    { code: "first", label: "только первый" },
    { code: "first_last", label: "первый + последний" },
    { code: "loop", label: "луп" },
    { code: "chain", label: "цепочка" },
  ];
  const EMPTY = {
    characters: [], preset: null, framing: null, start: null, action: null, final: null, camera: null, frame_mode: "first",
    chain_from: null, chain_with_last: false, image_tool: null, video_tool: null, on_screen_text: null, speech: null,
    avatar: null, voice_span: null, assumptions: [],
  };
  const lines = (text) => text.split("\n").map((x) => x.trim()).filter(Boolean);
  const usd = (v) => (v == null ? "" : `$${v.toFixed(4).replace(/0+$/, "").replace(/\.$/, "")}`);

  // ── План ──
  const MbShotPlan = {
    props: { shot: { type: Object, required: true }, projectId: { type: Number, required: true }, shots: Array, pulse: Number },
    emits: ["saved", "refresh", "plan"],
    data: () => ({ server: null, form: null, assumptionsText: "", project: null, tools: [], busy: "", draftNote: null, remote: null, loading: true }),
    computed: {
      imageTools() {
        return this.tools.filter((t) => t.kind === "image");
      },
      videoTools() {
        return this.tools.filter((t) => t.kind !== "image");
      },
      videoTool() {
        return this.tools.find((t) => t.code === this.form.video_tool) || null;
      },
      modes() {
        return MODES;
      },
      dirty() {
        if (!this.form || !this.server) return false;
        return !MB.same(this.payload(), this.norm(this.server.plan || EMPTY));
      },
      chainShots() {
        return (this.shots || []).filter((s) => s.id !== this.shot.id);
      },
      who() {
        const s = this.server;
        return s && s.version ? `v${s.version} · ${s.author}, ${MB.fmt.dateTime(s.created_at)}` : "плана ещё нет";
      },
    },
    watch: {
      "shot.id": { immediate: true, handler: "reset" },
      pulse() {
        this.load();
      },
      "shot.updated_at"() {
        this.load();
      },
    },
    methods: {
      norm(p) {
        // Порядок ключей и пустые значения — одинаковые, чтобы сравнивать правки.
        const out = {};
        for (const k of Object.keys(EMPTY)) {
          let v = p[k];
          if (typeof v === "string" && !v.trim()) v = null;
          if (k === "characters") v = (v || []).map((c) => ({ id: c.id, look: c.look || null }));
          if (k === "assumptions") v = v || [];
          out[k] = v === undefined ? EMPTY[k] : v;
        }
        return out;
      },
      payload() {
        return this.norm({ ...this.form, assumptions: lines(this.assumptionsText) });
      },
      setForm(plan) {
        this.form = MB.clone(this.norm(plan || EMPTY));
        this.assumptionsText = this.form.assumptions.join("\n");
      },
      async reset() {
        this.form = null;
        this.draftNote = null;
        this.remote = null;
        this.loading = true;
        await this.load(true);
      },
      async load(force = false) {
        const id = this.shot.id;
        try {
          const [plan, project, tools] = await Promise.all([
            MB.get(`/api/shots/${id}/plan`), MB.get(`/api/projects/${this.projectId}`), MB.get("/api/tools"),
          ]);
          if (id !== this.shot.id) return;
          this.project = project;
          this.tools = tools.items;
          if (force || !this.form || !this.dirty) {
            this.server = plan;
            this.setForm(plan.plan);
            this.remote = null;
          } else if (plan.version !== this.server.version) {
            this.remote = plan; // план сменили, а здесь несохранённые правки — не затираем их
          } else {
            this.server = plan;
          }
          this.$emit("plan", this.server.plan);
        } catch (e) {
          if (e.status !== 404) MB.showError(e);
        } finally {
          this.loading = false;
        }
      },
      takeRemote() {
        this.server = this.remote;
        this.setForm(this.remote.plan);
        this.remote = null;
        this.draftNote = null;
      },
      async draft() {
        if (this.dirty && !confirm("Черновик заменит несохранённые правки плана. Продолжить?")) return;
        this.busy = "draft";
        try {
          const d = await MB.post(`/api/shots/${this.shot.id}/plan/draft`);
          this.setForm(d.draft);
          this.draftNote = { warnings: d.warnings, cost: d.cost_usd, model: d.model };
          MB.toast("Черновик собран — проверьте и сохраните", { kind: "ok" });
        } catch (e) {
          MB.showError(e);
        } finally {
          this.busy = "";
        }
      },
      async save() {
        this.busy = "save";
        try {
          this.server = await MB.put(`/api/shots/${this.shot.id}/plan`, { ...this.payload(), base_version: this.server.version });
          this.setForm(this.server.plan);
          this.draftNote = null;
          this.remote = null;
          this.$emit("plan", this.server.plan);
          MB.toast(`План сохранён: v${this.server.version}`, { kind: "ok" });
          this.$emit("saved");
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
          if (e.error && e.error.code === "plan_changed") this.load();
        } finally {
          this.busy = "";
        }
      },
      cancel() {
        this.setForm(this.server.plan);
        this.draftNote = null;
      },
      // ── Персонажи ──
      chosen(id) {
        return this.form.characters.find((c) => c.id === id);
      },
      toggleChar(id, on) {
        if (on) this.form.characters.push({ id, look: null });
        else this.form.characters = this.form.characters.filter((c) => c.id !== id);
      },
      usd,
      tool(kind, code) {
        const t = this.tools.find((x) => x.code === code);
        return t ? t.name : code;
      },
    },
    template: `
      <section class="spanel__sec plan" aria-label="План шота">
        <div class="spanel__media-head">
          <h3>План шота <span class="faint" style="text-transform: none; letter-spacing: 0">{{ who }}</span></h3>
          <button class="btn btn--sm" type="button" :disabled="!!busy || !form" @click="draft"
                  title="Модель соберёт черновик из сценария. В план он попадёт после «Сохранить»">{{ busy === 'draft' ? 'Собираю…' : 'Собрать план' }}</button>
        </div>
        <p v-if="loading" class="dim">Загружаю план…</p>
        <template v-else-if="form">
          <p v-if="remote" class="spanel__note spanel__note--warn">
            План обновил {{ remote.author }} (v{{ remote.version }}), а здесь несохранённые правки.
            <button class="btn btn--sm" type="button" @click="takeRemote">Показать новый план</button>
          </p>
          <p v-if="draftNote" class="spanel__note">Черновик модели, не сохранён. {{ draftNote.cost != null ? usd(draftNote.cost) : '' }}</p>
          <ul v-if="server.warnings.length" class="plan__warn">
            <li v-for="w in server.warnings" :key="w">{{ w }}</li>
          </ul>
          <ul v-if="draftNote && draftNote.warnings.length" class="plan__warn">
            <li v-for="w in draftNote.warnings" :key="w">{{ w }}</li>
          </ul>

          <div class="plan__field">
            <span class="label">Персонажи и образы</span>
            <div v-if="project && project.characters.length" class="plan__chars">
              <div v-for="c in project.characters" :key="c.id" class="plan__char">
                <label class="radio"><input type="checkbox" :checked="!!chosen(c.id)" @change="toggleChar(c.id, $event.target.checked)"> {{ c.name }}</label>
                <select v-if="chosen(c.id)" class="select select--auto" v-model="chosen(c.id).look" :aria-label="'Образ: ' + c.name">
                  <option :value="null">образ не выбран</option>
                  <option v-for="l in c.looks || []" :key="l.id" :value="l.id">{{ l.name }}</option>
                </select>
              </div>
            </div>
            <p v-else class="hint" style="margin: 0">В шапке проекта нет персонажей.</p>
          </div>
          <label class="plan__field"><span class="label">Пресет «локация и свет»</span>
            <select class="select" v-model="form.preset">
              <option :value="null">не выбран</option>
              <option v-for="p in (project && project.style_presets) || []" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
          </label>
          <label class="plan__field"><span class="label">Крупность и ракурс</span><input class="input" v-model="form.framing"></label>
          <label class="plan__field"><span class="label">Старт: кто где, позы, реквизит до события</span><textarea class="textarea" v-autosize v-model="form.start" rows="2"></textarea></label>
          <label class="plan__field"><span class="label">Действие: одно главное событие и реакция</span><textarea class="textarea" v-autosize v-model="form.action" rows="2"></textarea></label>
          <label class="plan__field"><span class="label">Финал: видимый результат</span><textarea class="textarea" v-autosize v-model="form.final" rows="2"></textarea></label>
          <div class="plan__grid">
            <label class="plan__field"><span class="label">Камера</span><input class="input" v-model="form.camera" placeholder="фиксированная"></label>
            <label class="plan__field"><span class="label">Режим кадров</span>
              <select class="select" v-model="form.frame_mode">
                <option v-for="m in modes" :key="m.code" :value="m.code">{{ m.label }}</option>
              </select>
            </label>
            <template v-if="form.frame_mode === 'chain'">
              <label class="plan__field"><span class="label">Первый кадр из видео шота</span>
                <select class="select" v-model="form.chain_from"><option :value="null">не выбран</option>
                  <option v-for="s in chainShots" :key="s.id" :value="s.id">{{ s.code }}{{ s.clip ? '' : ' (видео ещё нет)' }}</option></select></label>
              <label class="radio"><input type="checkbox" v-model="form.chain_with_last"> с последним кадром</label>
            </template>
            <label class="plan__field"><span class="label">Инструмент картинки</span>
              <select class="select" v-model="form.image_tool"><option :value="null">не выбран</option>
                <option v-for="t in imageTools" :key="t.code" :value="t.code">{{ t.name }}</option></select></label>
            <label class="plan__field"><span class="label">Инструмент видео</span>
              <select class="select" v-model="form.video_tool"><option :value="null">не выбран</option>
                <option v-for="t in videoTools" :key="t.code" :value="t.code">{{ t.name }}{{ t.kind === 'avatar' ? ' (аватар)' : '' }}</option></select></label>
            <template v-if="videoTool && videoTool.kind === 'avatar'">
              <label class="plan__field"><span class="label">Аватар</span><input class="input" v-model="form.avatar"></label>
              <label class="plan__field"><span class="label">Отрезок озвучки</span><input class="input" v-model="form.voice_span" placeholder="0:32–0:38"></label>
            </template>
            <label class="plan__field"><span class="label">Текст в кадре — дословно</span><input class="input" v-model="form.on_screen_text" placeholder="нет"></label>
            <label class="plan__field"><span class="label">Реплика / липсинк</span><input class="input" v-model="form.speech" placeholder="нет"></label>
          </div>
          <label class="plan__field"><span class="label">Допущения: как понято спорное, по одному в строке</span>
            <textarea class="textarea" v-autosize v-model="assumptionsText" rows="2"></textarea></label>
          <div class="row wrap">
            <button class="btn btn--primary btn--sm" type="button" :disabled="!!busy || !dirty" @click="save">{{ busy === 'save' ? 'Сохраняю…' : 'Сохранить план' }}</button>
            <button v-if="dirty" class="btn btn--ghost btn--sm" type="button" :disabled="!!busy" @click="cancel">Отменить правки</button>
            <span v-if="dirty" class="faint" style="font-size: 12px">есть несохранённые правки</span>
          </div>
        </template>
      </section>`,
  };

  // ── Промты ──
  const FIELD_OF = { first: "prompt_first", last: "prompt_last" };

  const MbShotPrompts = {
    props: { shot: { type: Object, required: true }, projectId: { type: Number, required: true }, pulse: Number, planPulse: Number },
    emits: ["refresh"],
    data: () => ({
      toolList: [], data: null, plan: null, att: {}, attError: {}, busy: {}, editing: {}, drafts: {}, history: {}, target: "first", llm: null, loading: true,
      editBases: {}, rewriteRequests: {}, rewriting: {}, rewriteErrors: {},
      bypassTitle: "Записан прямо в поле (PATCH, пачка или импорт), а не через сборщик",
    }),
    computed: {
      byStage() {
        const out = {};
        for (const v of (this.data && this.data.items) || []) (out[v.stage] = out[v.stage] || []).push(v);
        return out;
      },
      activeVideo() {
        return this.data ? this.data.video_stage : null;
      },
      avatar() {
        const t = this.plan && this.plan.plan && this.toolByCode[this.plan.plan.video_tool];
        return t && t.kind === "avatar" ? this.plan.plan : null;
      },
      toolByCode() {
        return Object.fromEntries((this.toolList || []).map((t) => [t.code, t]));
      },
      stages() {
        const p = this.plan && this.plan.plan;
        const has = (s) => Boolean(this.byStage[s]);
        const out = ["first"];
        if ((p && (p.frame_mode === "first_last" || p.chain_with_last)) || has("last")) out.push("last");
        if (p && !this.avatar) {
          if (p.frame_mode === "loop") out.push("loop");
          else out.push("video_fl", "video_f");
        }
        ["video", "video_fl", "video_f", "loop"].forEach((s) => has(s) && out.push(s));
        if ((this.shot.rework_comment || "").trim() || has("rework")) out.push("rework");
        return [...new Set(out)];
      },
    },
    watch: {
      "shot.id": { immediate: true, handler: "reset" },
      pulse() {
        this.load();
      },
      planPulse() {
        this.load();
      },
      "shot.updated_at"() {
        this.load();
      },
    },
    unmounted() { this._disposed = true; },
    methods: {
      async reset() {
        this.data = null;
        this.att = {};
        this.attError = {};
        this.editing = {};
        this.drafts = {};
        this.editBases = {};
        this.rewriteRequests = {};
        this.rewriting = {};
        this.rewriteErrors = {};
        this.history = {};
        this.loading = true;
        await this.load();
      },
      async load() {
        const id = this.shot.id;
        try {
          const [data, plan, tools, llm] = await Promise.all([
            MB.get(`/api/shots/${id}/prompts`), MB.get(`/api/shots/${id}/plan`), MB.get("/api/tools"), MB.get("/api/llm/status"),
          ]);
          if (id !== this.shot.id) return;
          this.data = data;
          this.plan = plan;
          this.toolList = tools.items;
          this.llm = llm;
          await this.loadAttachments();
        } catch (e) {
          if (e.status !== 404) MB.showError(e);
        } finally {
          this.loading = false;
        }
      },
      async loadAttachments() {
        const id = this.shot.id;
        if (!this.plan.plan) return;
        const result = await Promise.all(this.stages.filter((s) => s !== "video").map(async (s) => {
          try {
            const r = await MB.get(`/api/shots/${id}/attachments?stage=${s}${s === "rework" ? `&target=${this.target}` : ""}`);
            return [s, r.items, ""];
          } catch (e) {
            return [s, [], e.message];
          }
        }));
        if (id !== this.shot.id) return;
        for (const [s, items, err] of result) {
          this.att[s] = items;
          this.attError[s] = err;
        }
      },
      stageLabel: (s) => ({ first: "Первый кадр", last: "Последний кадр", video: "Видео (прежний промт)", video_fl: "Видео: первый + последний", video_f: "Видео: только первый", loop: "Луп", rework: "Правка по комментарию" }[s]),
      current(s) {
        return (this.byStage[s] || []).find((v) => v.current) || null;
      },
      proposed(s) {
        return (this.byStage[s] || []).filter((v) => v.proposed);
      },
      // Список вложений к промту: тот, к которому промт написан; нет — тот, что собирается сейчас.
      attachments(s) {
        const c = this.current(s);
        return c && c.attachments ? c.attachments : this.att[s] || [];
      },
      isMain(s) {
        return s === "first" || s === "last" || s === this.activeVideo;
      },
      buildable: (s) => s !== "video",
      canBuild(s) {
        return this.llm && this.llm.configured && this.plan && this.plan.plan && !this.busy[s] && !this.rewriting[s] && this.buildable(s);
      },
      why(s) {
        if (!this.llm || !this.llm.configured) return "Генерация на доске не настроена — агент может собрать промт сам по пакету";
        if (!this.plan || !this.plan.plan) return "Сначала соберите и сохраните план шота";
        return s === "rework" ? "Исправить кадр по «Комментарию к переделке»" : "Собрать промт моделью доски";
      },
      async generate(s, body = {}) {
        this.busy[s] = true;
        try {
          const r = await MB.post(`/api/shots/${this.shot.id}/prompts/generate`, { stage: s, ...(s === "rework" ? { target: this.target } : {}), ...body });
          const st = r.stage;
          this.say(r, st);
          await this.load();
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
        } finally {
          this.busy[s] = false;
        }
      },
      say(r, st) {
        const label = this.stageLabel(st);
        if (!r.current) MB.toast(`${label}: текущий промт поправили вы — новая версия сохранена рядом`, { timeout: 6000 });
        else MB.toast(`${label}: версия ${r.version} ${usd(r.cost_usd)}`, { kind: "ok", detail: (r.warnings || []).filter((w) => !/Текущий промт/.test(w)).slice(0, 3).join(" "), timeout: 6000 });
      },
      async simplify(s) {
        this.busy[s] = true;
        try {
          const r = await MB.post(`/api/shots/${this.shot.id}/prompts/generate`, { stage: "simplify", base: s });
          this.say(r, s);
          await this.load();
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
        } finally {
          this.busy[s] = false;
        }
      },
      edit(s) {
        const version = this.current(s);
        this.drafts[s] = version ? version.text : "";
        this.editBases[s] = version ? version.id : null;
        this.rewriteRequests[s] = "";
        this.rewriteErrors[s] = "";
        this.editing[s] = true;
      },
      async saveEdit(s) {
        if (this.rewriting[s]) return;
        const text = this.drafts[s].trim();
        try {
          if (this.isMain(s)) {
            const field = FIELD_OF[s] || "prompt_video";
            await MB.patch(`/api/shots/${this.shot.id}`, { [field]: text || null });
          } else {
            await MB.post(`/api/shots/${this.shot.id}/prompts`, { stage: s, text });
          }
          this.editing[s] = false;
          await this.load();
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
        }
      },
      canRewrite(s) {
        return this.llm?.configured && this.editBases[s] && this.current(s) && this.drafts[s].trim() && this.rewriteRequests[s].trim()
          && !this.rewriting[s] && !this.busy[s];
      },
      async rewrite(s) {
        if (!this.canRewrite(s)) return;
        const id = this.shot.id;
        this.rewriting[s] = true;
        this.rewriteErrors[s] = "";
        try {
          const api = `/api/shots/${id}/regenerations`;
          const { id: jobId } = await MB.post(api, {
            process: "prompt", target: s, version_id: this.editBases[s],
            text: this.drafts[s], edit_request: this.rewriteRequests[s],
            ...(s === "rework" ? { rework_target: this.target } : {}),
          });
          while (this.shot.id === id && !this._disposed) {
            const response = await MB.get(api);
            const job = response.items.find((item) => item.id === jobId);
            if (!job) throw Error("Задание ИИ-правки недоступно.");
            if (job.status === "failed") throw Error(job.error || "Не удалось выполнить ИИ-правку.");
            if (job.status === "succeeded") {
              if (!job.is_current) MB.toast("Результат сохранён в истории версий.");
              this.editing[s] = false;
              await this.load();
              this.$emit("refresh");
              break;
            }
            await new Promise((resolve) => setTimeout(resolve, 1200));
          }
        } catch (e) {
          if (this.shot.id === id && !this._disposed) this.rewriteErrors[s] = e.message || "Не удалось выполнить ИИ-правку.";
        } finally {
          if (this.shot.id === id && !this._disposed) this.rewriting[s] = false;
        }
      },
      async makeCurrent(v) {
        try {
          await MB.post(`/api/prompts/${v.id}/make-current`);
          MB.toast(`Текущей стала версия ${v.version}`, { kind: "ok" });
          await this.load();
          this.$emit("refresh");
        } catch (e) {
          MB.showError(e);
        }
      },
      copyPrompt(s, text) {
        MB.copy(text, `Промт «${this.stageLabel(s)}» скопирован`);
      },
      copyWithAttachments(s) {
        const v = this.current(s);
        const list = this.attachments(s).map((a) => `${a.number ? `image ${a.number}` : a.role} — ${a.label}: ${MB.baseName(a.path)}`);
        MB.copy(list.length ? `${v.text}\n\nВложения:\n${list.join("\n")}` : v.text, "Промт и список вложений скопированы");
      },
      attUrl(a) {
        return a.file_id ? `/api/files/${a.file_id}/thumb` : MB.rawUrl(this.projectId, a.path);
      },
      attDownload(a) {
        return a.file_id ? MB.fileDownload(a.file_id) : MB.rawDownload(this.projectId, a.path);
      },
      attNo(a) {
        return a.number ? `image ${a.number}` : { start: "start", end: "end" }[a.role] || a.role;
      },
      originClass: (v) => (v.author_kind === "human" ? "badge--ok" : v.author_kind === "llm" ? "badge--accent" : ""),
      when: (ts) => MB.fmt.dateTime(ts),
      usd,
    },
    template: `
      <section class="spanel__sec prompts" aria-label="Промты">
        <h3>Промты <span v-if="data && data.proposed" class="badge badge--warn" style="text-transform: none; letter-spacing: 0">ждут решения: {{ data.proposed }}</span></h3>
        <p v-if="loading" class="dim">Загружаю промты…</p>
        <template v-else-if="data">
          <p v-if="!plan.plan" class="spanel__note">Плана ещё нет: промт собирается из плана. Прежние промты — ниже.</p>
          <p v-if="avatar" class="spanel__note">
            Аватар {{ avatar.avatar || '— не указан' }}, отрезок озвучки {{ avatar.voice_span || 'не указан' }}. Для аватара видеопромт не собирается.
          </p>

          <div v-for="s in stages" :key="s" class="prompt" :class="{ 'is-main': isMain(s) }">
            <div class="prompt__head">
              <b>{{ stageLabel(s) }}</b>
              <span v-if="s === activeVideo && ['video_fl', 'video_f', 'loop'].includes(s)" class="badge badge--accent" title="Лежит в поле «Промт видео»">основной</span>
              <template v-if="current(s)">
                <span class="badge" :class="originClass(current(s))" :title="current(s).origin_label">{{ current(s).author }} · v{{ current(s).version }}</span>
                <span v-if="current(s).origin === 'ai_edit'" class="badge badge--accent">правка ИИ</span>
                <span v-if="current(s).bypass" class="badge badge--warn" :title="bypassTitle">мимо сборщика: {{ current(s).author }}</span>
                <span v-if="current(s).stale && current(s).stale.stale" class="badge badge--warn" :title="'Изменилось: ' + current(s).stale.changed.join(', ')">устарел</span>
              </template>
            </div>
            <p v-if="current(s) && current(s).stale && current(s).stale.stale" class="prompt__stale">Изменилось: {{ current(s).stale.changed.join(', ') }}</p>

            <template v-if="editing[s]">
              <textarea class="textarea" v-autosize v-model="drafts[s]" rows="5" :aria-label="'Промт: ' + stageLabel(s)" :readonly="!!rewriting[s]"></textarea>
              <div v-if="llm && llm.prompt_edit" class="row wrap prompt__rewrite">
                <label class="prompt__rewrite-input">
                  <span>Что поправить</span>
                  <input class="input" type="text" v-model="rewriteRequests[s]" maxlength="4000" :disabled="!editBases[s] || !current(s) || !!rewriting[s]">
                </label>
                <button class="btn btn--sm" type="button" :disabled="!canRewrite(s)" :aria-busy="!!rewriting[s]" @click="rewrite(s)">
                  <span v-if="rewriting[s]" class="prompt__spinner" aria-hidden="true"></span>{{ rewriting[s] ? 'Переписываю…' : 'Переписать ИИ' }}
                </button>
              </div>
              <p v-if="rewriteErrors[s]" class="prompt__rewrite-error" role="alert">{{ rewriteErrors[s] }}</p>
              <div class="row wrap">
                <button class="btn btn--primary btn--sm" type="button" :disabled="!!rewriting[s]" @click="saveEdit(s)">Сохранить свою версию</button>
                <button class="btn btn--ghost btn--sm" type="button" :disabled="!!rewriting[s]" @click="editing[s] = false">Отмена</button>
              </div>
            </template>
            <pre v-else-if="current(s) && current(s).text" class="prompt__text">{{ current(s).text }}</pre>
            <p v-else class="faint" style="margin: 0">Промта ещё нет.</p>
            <div v-if="current(s) && current(s).edit_request" class="prompt__edit-meta">
              <div><b>Что изменить</b> {{ current(s).edit_request }}</div>
              <div v-if="current(s).note"><b>Комментарий ИИ</b> {{ current(s).note }}</div>
            </div>

            <div v-if="s === 'rework'" class="row wrap">
              <span class="dim" style="font-size: 13px">Править:</span>
              <label class="radio"><input type="radio" value="first" v-model="target" @change="loadAttachments"> первый кадр</label>
              <label class="radio"><input type="radio" value="last" v-model="target" @change="loadAttachments"> последний кадр</label>
            </div>

            <div class="row wrap prompt__actions">
              <button v-if="buildable(s) && !avatar" class="btn btn--sm" type="button" :disabled="!canBuild(s)" :title="why(s)" @click="generate(s)">{{ busy[s] ? 'Собираю…' : (current(s) ? 'Собрать заново' : 'Собрать') }}</button>
              <button v-if="current(s) && !editing[s] && buildable(s)" class="btn btn--ghost btn--sm" type="button" :disabled="!canBuild(s) || busy[s]" @click="simplify(s)" title="Короткая нейтральная версия после ложной блокировки модерацией">Упростить</button>
              <button v-if="!editing[s]" class="btn btn--ghost btn--sm" type="button" @click="edit(s)">{{ current(s) ? 'Править' : 'Написать самому' }}</button>
              <button v-if="current(s)" class="btn btn--ghost btn--sm" type="button" @click="copyPrompt(s, current(s).text)">Копировать</button>
              <button v-if="current(s) && attachments(s).length" class="btn btn--ghost btn--sm" type="button" @click="copyWithAttachments(s)">Копировать промт + вложения</button>
              <button v-if="(byStage[s] || []).length > 1" class="btn btn--ghost btn--sm" type="button" @click="history[s] = !history[s]" :aria-expanded="!!history[s]">История {{ byStage[s].length }} {{ history[s] ? '▴' : '▾' }}</button>
            </div>

            <div v-for="v in proposed(s)" :key="v.id" class="prompt__offer">
              <div class="row wrap"><b>Предложено</b><span class="faint">{{ v.author }} · v{{ v.version }} · {{ when(v.created_at) }}</span>
                <span v-if="v.bypass" class="badge badge--warn" :title="bypassTitle">мимо сборщика: {{ v.author }}</span></div>
              <pre class="prompt__text">{{ v.text }}</pre>
              <div class="row wrap">
                <button class="btn btn--sm btn--primary" type="button" @click="makeCurrent(v)">Сделать текущей</button>
                <button class="btn btn--ghost btn--sm" type="button" @click="copyPrompt(s, v.text)">Копировать</button>
              </div>
            </div>

            <div v-if="attachments(s).length" class="prompt__att">
              <div v-for="a in attachments(s)" :key="a.role + a.path" class="att">
                <img :src="attUrl(a)" :alt="a.label" loading="lazy" @error="$event.target.style.visibility = 'hidden'">
                <span class="att__no mono">{{ attNo(a) }}</span>
                <span class="att__label" :title="a.path">{{ a.label }}</span>
                <a class="btn btn--ghost btn--sm" :href="attDownload(a)" download :title="'Скачать оригинал: ' + a.path">Скачать</a>
              </div>
            </div>
            <p v-if="attError[s] && !attachments(s).length" class="hint" style="margin: 4px 0 0">{{ attError[s] }}</p>

            <ul v-if="history[s]" class="prompt__history">
              <li v-for="v in byStage[s]" :key="v.id">
                <div class="row wrap">
                  <b>v{{ v.version }}</b>
                  <span class="badge" :class="originClass(v)">{{ v.author }}</span>
                  <span v-if="v.bypass" class="badge badge--warn" :title="bypassTitle">мимо сборщика: {{ v.author }}</span>
                  <span class="faint">{{ v.bypass ? '' : v.origin_label + ' · ' }}{{ when(v.created_at) }}{{ v.cost_usd != null ? ' · ' + usd(v.cost_usd) : '' }}</span>
                  <span v-if="v.current" class="badge badge--ok">текущая</span>
                  <button v-else class="btn btn--ghost btn--sm" type="button" @click="makeCurrent(v)">Сделать текущей</button>
                </div>
                <pre class="prompt__text prompt__text--small">{{ v.text }}</pre>
                <div v-if="v.edit_request" class="prompt__edit-meta">
                  <div><b>Что изменить</b> {{ v.edit_request }}</div>
                  <div v-if="v.note"><b>Комментарий ИИ</b> {{ v.note }}</div>
                </div>
              </li>
            </ul>
          </div>
        </template>
      </section>`,
  };

  Object.assign(MB.components, { MbShotPlan, MbShotPrompts });
})();
