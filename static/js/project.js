// Страница проекта: шапка с вводными (раздел 3), таблица шотов, живые изменения.
const PROJECT_ID = Number(location.pathname.split("/")[2]);

const NUMBER_FIELDS = new Set(["budget_amount", "format_fps"]);

MB.createApp({
  data: () => ({
    pid: PROJECT_ID,
    project: null,
    form: {},
    notFound: false,
    collapsed: MB.store.get(`mb.headerCollapsed.${PROJECT_ID}`, false),
    saving: 0,
    savedAt: 0,
    now: Date.now(),
    picker: null,
    briefEditing: false,
    scriptTextOpen: false,
    newRule: { text: "", date: MB.today() },
    newCharName: "",
    meta: {},
    toolsOpen: false,
    templatesOpen: false,
  }),
  computed: {
    briefHtml() {
      const text = this.form.brief || "";
      return text ? DOMPurify.sanitize(marked.parse(text, { breaks: true, gfm: true })) : "";
    },
    saveState() {
      if (this.saving) return { text: "Сохраняю…", cls: "is-saving" };
      if (this.now - this.savedAt < 2500) return { text: "Сохранено", cls: "is-saved" };
      return { text: "Изменения сохраняются сразу", cls: "save-state--idle" };
    },
    summary() {
      const p = this.project;
      const out = [];
      if (p.client) out.push(p.client);
      if (p.deadline_preview) out.push(`Превью ${MB.fmt.date(p.deadline_preview)} · ${MB.fmt.daysLeft(p.deadline_preview).text}`);
      if (p.deadline_final) out.push(`Финал ${MB.fmt.date(p.deadline_final)} · ${MB.fmt.daysLeft(p.deadline_final).text}`);
      const fmt = [p.format_resolution, p.format_fps && `${p.format_fps} fps`, p.format_aspect].filter(Boolean).join(", ");
      if (fmt) out.push(fmt);
      if (p.duration) out.push(`Длительность ${p.duration}`);
      if (p.rules.length) out.push(`Правил клиента: ${p.rules.length}`);
      if (p.characters.length) out.push(`Персонажей: ${p.characters.length}`);
      return out;
    },
  },
  async mounted() {
    setInterval(() => (this.now = Date.now()), 1000);
    MB.meta().then((m) => (this.meta = m)).catch(MB.showError);
    try {
      this.setProject(await MB.get(`/api/projects/${this.pid}`));
    } catch (e) {
      if (e.status === 404 || e.status === 422) this.notFound = true;
      else MB.showError(e);
      return;
    }
    // Живые изменения: таблица слушает их сама, здесь — только шапка (её могли поменять в другой вкладке).
    MB.live.on((msg) => {
      if (msg.type === "resync" || (msg.type === "changes" && msg.events.some((e) => e.action === "project_update"))) {
        this.reloadProject();
      }
    });
    MB.live.connect(this.pid);
  },
  methods: {
    setProject(p) {
      this.project = p;
      this.form = MB.clone(p);
      document.title = `${p.name} — Montage Board`;
    },
    // Свежая шапка с сервера. Поле, которое сейчас правится здесь и ещё не сохранено, не трогаем.
    async reloadProject() {
      try {
        const p = await MB.get(`/api/projects/${this.pid}`);
        const before = this.project;
        this.project = p;
        for (const key of Object.keys(p)) {
          if (MB.same(this.form[key], before[key])) this.form[key] = MB.clone(p[key]);
        }
        document.title = `${p.name} — Montage Board`;
      } catch {
        /* не страшно: шапка обновится при следующем изменении */
      }
    },
    raw(path) {
      return MB.rawUrl(this.pid, path);
    },
    base: (path) => MB.baseName(path),
    fmtDays(d) {
      const x = MB.fmt.daysLeft(d);
      return x || { text: "", cls: "" };
    },

    // ── Сохранение ──
    async save(changes) {
      this.saving++;
      try {
        const p = await MB.patch(`/api/projects/${this.pid}`, changes);
        this.project = p;
        for (const key of Object.keys(changes)) this.form[key] = MB.clone(p[key]);
        document.title = `${p.name} — Montage Board`;
        this.savedAt = Date.now();
        return true;
      } catch (e) {
        MB.showError(e);
        for (const key of Object.keys(changes)) this.form[key] = MB.clone(this.project[key]);
        return false;
      } finally {
        this.saving--;
      }
    },
    saveField(key) {
      let value = this.form[key];
      if (typeof value === "string") value = value.trim();
      if (value === "" || value === undefined) value = null;
      if (NUMBER_FIELDS.has(key) && value !== null) value = Number(value);
      if (MB.same(value, this.project[key])) return;
      this.save({ [key]: value });
    },
    toggleCollapsed() {
      this.collapsed = !this.collapsed;
      MB.store.set(`mb.headerCollapsed.${this.pid}`, this.collapsed);
    },

    // ── Файлы шапки ──
    openPicker(target) {
      const titles = {
        voiceover: ["audio", "Озвучка", false],
        script: ["document", "Сценарий целиком", false],
        timestamps: ["timestamps", "Таймкоды аудио", false],
        style: ["image", "Картинки стиля и локации", true],
      };
      const [kind, title, multiple] = Array.isArray(target)
        ? ["image", `Референсы: ${this.form.characters[target[1]].name}`, true]
        : titles[target];
      this.picker = { target, kind, title, multiple };
    },
    attach(target, path) {
      if (target === "voiceover") return this.save({ voiceover_file: path });
      if (target === "script") return this.save({ script_file: path });
      if (target === "timestamps") return this.save({ timestamps_file: path });
      if (target === "style") {
        if (!this.form.style_images.includes(path)) this.form.style_images.push(path);
        return this.save({ style_images: this.form.style_images });
      }
      const ch = this.form.characters[target[1]];
      if (!ch.refs.includes(path)) ch.refs.push(path);
      return this.save({ characters: this.form.characters });
    },
    async dropOn(target, files) {
      const list = ["voiceover", "script", "timestamps"].includes(target) ? files.slice(0, 1) : files;
      for (const f of list) {
        try {
          if (target === "timestamps") MB.validateTimestampsFile(f);
          const r = await MB.uploadInput(this.pid, f);
          await this.attach(target, r.path);
        } catch (e) {
          MB.showError(e);
        }
      }
    },
    detach(field) {
      this.save({ [field]: null });
    },
    removeStyle(i) {
      this.form.style_images.splice(i, 1);
      this.save({ style_images: this.form.style_images });
    },

    // ── Персонажи ──
    addCharacter() {
      const name = this.newCharName.trim();
      if (!name) return;
      this.form.characters.push({ name, description: null, refs: [], features: [], looks: [], props: [], ref_roles: {}, draft: false });
      this.newCharName = "";
      this.saveCharacters();
    },
    removeCharacter(i) {
      if (!confirm(`Убрать персонажа «${this.form.characters[i].name}» из шапки? Картинки останутся в _inputs.`)) return;
      this.form.characters.splice(i, 1);
      this.saveCharacters();
    },
    removeRef(ci, ri) {
      this.form.characters[ci].refs.splice(ri, 1);
      this.saveCharacters();
    },
    saveCharacters() {
      if (!MB.same(this.form.characters, this.project.characters)) this.save({ characters: this.form.characters });
    },

    // ── Правила и правки клиента ──
    addRule() {
      const text = this.newRule.text.trim();
      if (!text) return;
      this.form.rules.unshift({ text, date: this.newRule.date || MB.today() });
      this.newRule = { text: "", date: MB.today() };
      this.saveRules();
    },
    removeRule(i) {
      this.form.rules.splice(i, 1);
      this.saveRules();
    },
    saveRules() {
      this.form.rules = this.form.rules.filter((r) => (r.text || "").trim());
      if (!MB.same(this.form.rules, this.project.rules)) this.save({ rules: this.form.rules });
    },

    finishBrief() {
      this.briefEditing = false;
      this.saveField("brief");
    },
    editBrief() {
      this.briefEditing = true;
      this.$nextTick(() => this.$refs.brief && this.$refs.brief.focus());
    },
    copyPath() {
      MB.copy(this.project.folder_path, "Путь к папке скопирован — вставьте его в адресную строку проводника");
    },
    async removeProject() {
      const ok = confirm(
        `Удалить проект «${this.project.name}» из таблицы?\n\n` +
          `Папка ${this.project.folder_path} и все файлы в ней останутся на диске.`
      );
      if (!ok) return;
      try {
        await MB.del(`/api/projects/${this.pid}`);
        location.href = "/";
      } catch (e) {
        MB.showError(e);
      }
    },
  },
  template: `
    <div class="page page--wide">
      <div v-if="notFound" class="empty">
        <h2>Проект не найден</h2>
        <p>Возможно, его удалили. <a href="/">К списку проектов</a></p>
      </div>

      <template v-else-if="project">
        <div class="crumbs"><a href="/">Проекты</a> / {{ project.folder }}</div>

        <section class="hcard" aria-label="Шапка проекта">
          <div class="hcard__top">
            <div class="grow">
              <input class="input input--title" v-model="form.name" @change="saveField('name')"
                     @keydown.enter="$event.target.blur()" aria-label="Название проекта">
            </div>
            <span class="save-state" :class="saveState.cls">{{ saveState.text }}</span>
            <button class="btn btn--sm" @click="toggleCollapsed" :aria-expanded="!collapsed">
              {{ collapsed ? 'Развернуть шапку ▾' : 'Свернуть шапку ▴' }}
            </button>
          </div>

          <div v-if="collapsed" class="hcard__summary">
            <span v-for="s in summary" :key="s">{{ s }}</span>
            <span v-if="!summary.length" class="faint">Шапка не заполнена</span>
          </div>

          <div class="hcard__voice" v-drop="files => dropOn('voiceover', files)">
            <strong class="nowrap">Озвучка</strong>
            <template v-if="project.voiceover_file">
              <audio controls preload="metadata" :src="raw(project.voiceover_file)"></audio>
              <span class="dim nowrap" :title="project.voiceover_file">{{ base(project.voiceover_file) }}</span>
              <button class="btn btn--ghost btn--sm" @click="openPicker('voiceover')">Заменить</button>
              <button class="icon-btn" @click="detach('voiceover_file')" title="Убрать из шапки" aria-label="Убрать озвучку">✕</button>
            </template>
            <template v-else>
              <span class="dim grow">Не выбрана — перетащите mp3/wav сюда или</span>
              <button class="btn btn--sm" @click="openPicker('voiceover')">Выбрать из _inputs</button>
            </template>
          </div>

          <div v-show="!collapsed" class="hcard__body">
            <div class="hcard__col">
              <div class="section">
                <div class="section__head"><h2>Основное</h2></div>
                <dl class="kv">
                  <dt>Клиент</dt>
                  <dd><input class="input" v-model="form.client" @change="saveField('client')" placeholder="Paul F"></dd>

                  <dt>Канал связи</dt>
                  <dd class="row">
                    <input class="input grow" v-model="form.client_link" @change="saveField('client_link')"
                           placeholder="https://www.upwork.com/…" type="url">
                    <a v-if="project.client_link" class="btn btn--sm" :href="project.client_link" target="_blank" rel="noopener">Открыть</a>
                  </dd>

                  <dt>Дедлайн превью</dt>
                  <dd class="row">
                    <input class="input" type="date" v-model="form.deadline_preview" @change="saveField('deadline_preview')" style="max-width: 170px">
                    <span :class="fmtDays(project.deadline_preview).cls" class="nowrap">{{ fmtDays(project.deadline_preview).text }}</span>
                  </dd>

                  <dt>Дедлайн финал</dt>
                  <dd class="row">
                    <input class="input" type="date" v-model="form.deadline_final" @change="saveField('deadline_final')" style="max-width: 170px">
                    <span :class="fmtDays(project.deadline_final).cls" class="nowrap">{{ fmtDays(project.deadline_final).text }}</span>
                  </dd>

                  <dt>Бюджет</dt>
                  <dd class="row">
                    <input class="input" type="number" min="0" step="any" v-model="form.budget_amount"
                           @change="saveField('budget_amount')" placeholder="120" style="max-width: 110px">
                    <input class="input" v-model="form.budget_currency" @change="saveField('budget_currency')"
                           list="currencies" placeholder="USD" style="max-width: 90px">
                    <input class="input grow" v-model="form.budget_note" @change="saveField('budget_note')"
                           list="budget-notes" placeholder="fixed">
                  </dd>

                  <dt>Формат</dt>
                  <dd class="row">
                    <input class="input grow" v-model="form.format_resolution" @change="saveField('format_resolution')"
                           list="resolutions" placeholder="1920×1080">
                    <input class="input" type="number" min="0" step="any" v-model="form.format_fps"
                           @change="saveField('format_fps')" list="fps" placeholder="25 fps" style="max-width: 90px" aria-label="Кадров в секунду">
                    <input class="input" v-model="form.format_aspect" @change="saveField('format_aspect')"
                           list="aspects" placeholder="16:9" style="max-width: 80px" aria-label="Соотношение сторон">
                  </dd>

                  <dt>Длительность</dt>
                  <dd><input class="input" v-model="form.duration" @change="saveField('duration')" placeholder="мм:сс, например 12:16" style="max-width: 200px"></dd>

                  <dt>Папка проекта</dt>
                  <dd>
                    <div class="folder-path">
                      <span :title="project.folder_path">{{ project.folder_path }}</span>
                      <button class="btn btn--ghost btn--sm" @click="copyPath">Копировать путь</button>
                    </div>
                  </dd>
                </dl>
              </div>

              <div class="section">
                <div class="section__head">
                  <h2>Бриф</h2>
                  <button v-if="!briefEditing" class="btn btn--ghost btn--sm" @click="editBrief">Редактировать</button>
                  <button v-else class="btn btn--sm" @click="finishBrief">Готово</button>
                </div>
                <textarea v-if="briefEditing" ref="brief" class="textarea mono" v-autosize v-model="form.brief"
                          @blur="finishBrief" placeholder="Что и зачем снимаем. Поддерживается Markdown: ## заголовки, - списки, **жирный**."></textarea>
                <div v-else class="md-view" @click="editBrief" title="Нажмите, чтобы редактировать">
                  <div v-if="briefHtml" class="md" v-html="briefHtml"></div>
                  <span v-else class="placeholder">Бриф пока пуст — нажмите, чтобы написать. Поддерживается Markdown.</span>
                </div>
              </div>
            </div>

            <div class="hcard__col">
              <section class="section" aria-labelledby="timestamps-title">
                <div class="section__head"><h2 id="timestamps-title">Таймкоды аудио</h2></div>
                <div class="file-slot" v-drop="files => dropOn('timestamps', files)">
                  <template v-if="project.timestamps_file">
                    <a class="file-slot__name" :href="raw(project.timestamps_file)" target="_blank" rel="noopener"
                       :title="project.timestamps_file">{{ base(project.timestamps_file) }}</a>
                    <button class="btn btn--ghost btn--sm" @click="openPicker('timestamps')">Заменить</button>
                    <button class="icon-btn" @click="detach('timestamps_file')" aria-label="Убрать файл таймкодов">✕</button>
                  </template>
                  <template v-else>
                    <span class="file-slot__name dim">Перетащите текстовый файл</span>
                    <button class="btn btn--sm" @click="openPicker('timestamps')">Прикрепить файл</button>
                  </template>
                </div>
              </section>

              <div class="section">
                <div class="section__head"><h2>Правила и правки клиента</h2><span class="faint">{{ form.rules.length }}</span></div>
                <form class="rule-add" @submit.prevent="addRule">
                  <input class="input" v-model="newRule.text" placeholder="Новая правка, например «пар тонкими струйками, ~25%»">
                  <button class="btn" type="submit" :disabled="!newRule.text.trim()">Добавить</button>
                </form>
                <p class="hint">Агенты читают эти правила перед каждой генерацией. Дата ставится сегодняшняя — её можно поменять.</p>
                <ul class="rules" style="margin-top: 10px">
                  <li v-for="(r, i) in form.rules" :key="i" class="rule">
                    <input class="input" type="date" v-model="r.date" @change="saveRules" aria-label="Дата правки">
                    <textarea class="textarea" v-autosize v-model="r.text" @change="saveRules" rows="1"
                              style="min-height: 32px" aria-label="Текст правки"></textarea>
                    <button class="icon-btn" @click="removeRule(i)" title="Удалить правку" aria-label="Удалить правку">✕</button>
                  </li>
                </ul>
                <p v-if="!form.rules.length" class="faint">Правок пока нет.</p>
              </div>

              <div class="section">
                <div class="section__head"><h2>Сценарий целиком</h2></div>
                <div class="file-slot" v-drop="files => dropOn('script', files)">
                  <template v-if="project.script_file">
                    <a class="file-slot__name" :href="raw(project.script_file)" target="_blank" rel="noopener"
                       :title="project.script_file">{{ base(project.script_file) }}</a>
                    <button class="btn btn--ghost btn--sm" @click="openPicker('script')">Заменить</button>
                    <button class="icon-btn" @click="detach('script_file')" aria-label="Убрать файл сценария">✕</button>
                  </template>
                  <template v-else>
                    <span class="file-slot__name dim">Файл не выбран — перетащите docx/pdf или</span>
                    <button class="btn btn--sm" @click="openPicker('script')">Выбрать из _inputs</button>
                  </template>
                </div>
                <div style="margin-top: 8px">
                  <button v-if="!scriptTextOpen && !form.script_text" class="btn btn--ghost btn--sm" @click="scriptTextOpen = true">+ Вставить текст сценария</button>
                  <textarea v-else class="textarea" v-autosize v-model="form.script_text" @change="saveField('script_text')"
                            placeholder="Текст сценария целиком"></textarea>
                </div>
              </div>

              <div class="section">
                <div class="section__head"><h2>Заметки</h2></div>
                <textarea class="textarea" v-autosize v-model="form.notes" @change="saveField('notes')" placeholder="Свободно"></textarea>
              </div>
            </div>

            <div class="hcard__wide">
              <div class="section">
                <div class="section__head"><h2>Персонажи</h2><span class="faint">{{ form.characters.length }}</span></div>
                <div class="chars">
                  <div v-for="(c, ci) in form.characters" :key="c.id || ci" class="chars__drop" v-drop="files => dropOn(['char', ci], files)">
                    <mb-passport :c="c" :project-id="pid" :role-options="meta.character_ref_roles || []"
                                 @save="saveCharacters" @remove="removeCharacter(ci)" @pick="openPicker(['char', ci])"
                                 @remove-ref="ri => removeRef(ci, ri)"></mb-passport>
                  </div>
                  <form class="char" @submit.prevent="addCharacter" style="border-style: dashed; background: transparent">
                    <input class="input" v-model="newCharName" placeholder="Имя нового персонажа" aria-label="Имя нового персонажа">
                    <button class="btn" type="submit" :disabled="!newCharName.trim()">Добавить персонажа</button>
                    <p class="hint" style="margin: 0">Картинки перетаскиваются на карточку; роль каждой указывается в паспорте.</p>
                  </form>
                </div>
              </div>

              <div class="section" v-drop="files => dropOn('style', files)">
                <div class="section__head">
                  <h2>Паспорт видео: стиль и локация</h2>
                  <div class="row wrap">
                    <button class="btn btn--sm" type="button" @click="toolsOpen = true">Реестр инструментов</button>
                    <button class="btn btn--sm" type="button" @click="templatesOpen = true">Каркасы и инструкции</button>
                  </div>
                </div>
                <mb-video-passport :form="form" :project="project" :role-options="meta.style_ref_roles || []"
                                   @field="saveField" @save="save" @pick="openPicker('style')" @remove-image="removeStyle"></mb-video-passport>
              </div>
            </div>
          </div>
        </section>

        <shots-table :key="pid" :project-id="pid"></shots-table>

        <div class="row" style="justify-content: flex-end; margin-top: 24px">
          <span class="faint" style="font-size: 12px">Папка и файлы останутся на диске</span>
          <button class="btn btn--sm btn--danger" @click="removeProject">Удалить проект</button>
        </div>
      </template>

      <p v-else class="dim">Загружаю…</p>

      <datalist id="currencies"><option value="USD"></option><option value="EUR"></option><option value="UAH"></option><option value="RUB"></option></datalist>
      <datalist id="budget-notes"><option value="fixed"></option><option value="почасово"></option></datalist>
      <datalist id="resolutions"><option value="1920×1080"></option><option value="1080×1920"></option><option value="3840×2160"></option><option value="1080×1080"></option></datalist>
      <datalist id="fps"><option value="24"></option><option value="25"></option><option value="30"></option><option value="50"></option><option value="60"></option></datalist>
      <datalist id="aspects"><option value="16:9"></option><option value="9:16"></option><option value="1:1"></option><option value="4:5"></option></datalist>
    </div>

    <mb-input-picker v-if="picker" :project-id="pid" :kind="picker.kind" :title="picker.title" :multiple="picker.multiple"
                     @pick="path => attach(picker.target, path)" @close="picker = null"></mb-input-picker>
    <mb-tools-modal v-if="toolsOpen" @close="toolsOpen = false"></mb-tools-modal>
    <mb-templates-modal v-if="templatesOpen" @close="templatesOpen = false"></mb-templates-modal>`,
}).mount("#app");
