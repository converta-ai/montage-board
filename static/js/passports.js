// Паспорта персонажей, паспорт видео, реестр инструментов, каркасы промтов.
(function () {
  const MB = window.MB;

  const lines = (text) => text.split("\n").map((x) => x.trim()).filter(Boolean);
  const nextName = (list, base) => {
    let n = list.length + 1;
    while (list.some((x) => x.name === `${base} ${n}`)) n++;
    return `${base} ${n}`;
  };

  // ── Картинки с ролью и «Скачать» ──
  const MbRefs = {
    props: {
      projectId: { type: Number, required: true },
      paths: Array,
      roles: Object, // путь → код роли
      options: Array, // [{ code, label }]
      add: { type: String, default: "+ референс" },
    },
    emits: ["role", "remove", "pick"],
    methods: {
      raw(p) {
        return MB.rawUrl(this.projectId, p);
      },
      dl(p) {
        return MB.rawDownload(this.projectId, p);
      },
      base: (p) => MB.baseName(p),
    },
    template: `
      <div class="refs">
        <figure v-for="(p, i) in paths" :key="p" class="ref">
          <a class="ref__img" :href="raw(p)" target="_blank" rel="noopener" :title="p"><img :src="raw(p)" :alt="base(p)" loading="lazy"></a>
          <select class="select ref__role" :value="(roles || {})[p] || ''" :aria-label="'Роль картинки ' + base(p)"
                  @change="$emit('role', p, $event.target.value || null)">
            <option value="">роль не указана</option>
            <option v-for="o in options" :key="o.code" :value="o.code">{{ o.label }}</option>
          </select>
          <div class="ref__actions">
            <a class="btn btn--ghost btn--sm" :href="dl(p)" download :title="'Скачать оригинал: ' + base(p)">Скачать</a>
            <button class="icon-btn" type="button" @click="$emit('remove', i)" :aria-label="'Убрать картинку ' + base(p)" title="Убрать из паспорта (файл останется)">✕</button>
          </div>
        </figure>
        <button class="thumb thumb--add" type="button" @click="$emit('pick')">{{ add }}</button>
      </div>`,
  };

  // ── Список строк: образы, реквизит, пресеты ──
  const MbRows = {
    props: { items: Array, fields: Array, addLabel: String, newName: String, rowLabel: String },
    emits: ["change"],
    methods: {
      add() {
        this.items.push(Object.fromEntries(this.fields.map((f) => [f.key, f.key === "name" ? nextName(this.items, this.newName) : null])));
        this.$emit("change");
      },
      remove(i) {
        if (!confirm(`Убрать «${this.items[i].name}»?`)) return;
        this.items.splice(i, 1);
        this.$emit("change");
      },
      changed(row) {
        if (!(row.name || "").trim()) row.name = nextName(this.items, this.newName);
        this.$emit("change");
      },
    },
    template: `
      <div class="rows">
        <div v-for="(row, i) in items" :key="row.id || i" class="rows__item">
          <div class="rows__head">
            <input class="input" v-model="row.name" @change="changed(row)" :aria-label="rowLabel + ': название'">
            <span v-if="row.id" class="faint mono rows__id" title="Стабильный id: на него ссылается план">{{ row.id }}</span>
            <button class="icon-btn" type="button" @click="remove(i)" :aria-label="'Убрать ' + row.name">✕</button>
          </div>
          <div class="rows__fields">
            <label v-for="f in fields.filter(x => x.key !== 'name')" :key="f.key">
              <span class="label">{{ f.label }}</span>
              <textarea class="textarea textarea--row" rows="1" v-autosize v-model="row[f.key]" @change="changed(row)" :placeholder="f.placeholder"></textarea>
            </label>
          </div>
        </div>
        <button class="btn btn--ghost btn--sm" type="button" @click="add">+ {{ addLabel }}</button>
      </div>`,
  };

  // ── Паспорт персонажа ──
  const MbPassport = {
    components: { MbRefs, MbRows },
    props: { c: { type: Object, required: true }, projectId: { type: Number, required: true }, roleOptions: Array },
    emits: ["save", "remove", "pick", "remove-ref"],
    data: () => ({ open: false, featuresText: "", roleText: "" }),
    computed: {
      summary() {
        const c = this.c;
        const parts = [];
        if ((c.looks || []).length) parts.push(`образов: ${c.looks.length}`);
        if ((c.props || []).length) parts.push(`реквизит: ${c.props.length}`);
        const noRole = (c.refs || []).filter((p) => !(c.ref_roles || {})[p]).length;
        if ((c.refs || []).length) parts.push(`картинок: ${c.refs.length}${noRole ? `, без роли ${noRole}` : ""}`);
        return parts.join(" · ");
      },
      lookFields: () => [
        { key: "name" },
        { key: "clothes", label: "Одежда", placeholder: "Шорты, боксёрки" },
        { key: "colors", label: "Цвета", placeholder: "Серо-чёрный камуфляж" },
        { key: "accessories", label: "Аксессуары", placeholder: "Красные перчатки" },
      ],
      propFields: () => [{ key: "name" }, { key: "look", label: "Вид", placeholder: "Красные, потёртые, с золотыми манжетами" }],
    },
    watch: {
      c: {
        immediate: true,
        handler() {
          this.featuresText = (this.c.features || []).join("\n");
          this.roleText = this.c.role || "";
        },
      },
    },
    methods: {
      saveFeatures() {
        this.c.features = lines(this.featuresText);
        this.$emit("save");
      },
      saveRole() {
        this.c.role = this.roleText.trim() || null;
        this.$emit("save");
      },
      setRefRole(path, role) {
        this.c.ref_roles = { ...(this.c.ref_roles || {}), [path]: role };
        this.$emit("save");
      },
      confirmPassport() {
        this.c.draft = false;
        this.$emit("save");
      },
      ensure(key) {
        if (!this.c[key]) this.c[key] = [];
        return this.c[key];
      },
      rawUrl(p) {
        return MB.rawUrl(this.projectId, p);
      },
    },
    template: `
      <div class="char passport" :class="{ 'is-open': open }">
        <div class="char__head">
          <input class="input" v-model="c.name" @change="$emit('save')" aria-label="Имя персонажа" style="font-weight: 600">
          <button class="icon-btn" type="button" @click="$emit('remove')" title="Убрать персонажа" aria-label="Убрать персонажа">✕</button>
        </div>
        <div class="passport__line">
          <span v-if="c.id" class="faint mono" title="Стабильный id: на него ссылаются план и промты">{{ c.id }}</span>
          <span v-if="c.draft" class="badge badge--warn" title="Перенесён из прежней шапки — проверьте и отметьте проверенным">черновик</span>
          <span v-if="!c.role" class="badge badge--warn" title="Без роли в видеопромт попадёт имя">нет роли</span>
        </div>
        <div v-if="!open" class="passport__short">
          <p v-if="c.description" class="dim passport__clamp">{{ c.description }}</p>
          <p v-if="summary" class="faint" style="margin: 0; font-size: 12px">{{ summary }}</p>
          <div v-if="(c.refs || []).length" class="thumbs">
            <span v-for="p in c.refs.slice(0, 5)" :key="p" class="thumb"><img :src="rawUrl(p)" :alt="p" loading="lazy"></span>
          </div>
        </div>
        <template v-else>
          <label>
            <span class="label">Роль по-английски <span class="faint">— в видео и лупе идёт вместо имени</span></span>
            <input class="input" v-model="roleText" @change="saveRole" placeholder="the old man">
          </label>
          <label>
            <span class="label">Внешность: силуэт, лицо, волосы</span>
            <textarea class="textarea" v-autosize v-model="c.description" @change="$emit('save')"></textarea>
          </label>
          <label>
            <span class="label">Неизменные признаки: 2–4, по одному в строке</span>
            <textarea class="textarea" v-autosize v-model="featuresText" @change="saveFeatures" placeholder="красный платок&#10;шрам над бровью" style="min-height: 52px"></textarea>
          </label>
          <label>
            <span class="label">Стилизация, если отличается от общего стиля</span>
            <textarea class="textarea" v-autosize v-model="c.styling" @change="$emit('save')" style="min-height: 40px"></textarea>
          </label>
          <div>
            <span class="label">Образы</span>
            <mb-rows :items="ensure('looks')" :fields="lookFields" add-label="образ" new-name="Образ" row-label="Образ" @change="$emit('save')"></mb-rows>
          </div>
          <div>
            <span class="label">Реквизит</span>
            <mb-rows :items="ensure('props')" :fields="propFields" add-label="предмет" new-name="Предмет" row-label="Реквизит" @change="$emit('save')"></mb-rows>
          </div>
          <div>
            <span class="label">Референсы и их роли</span>
            <mb-refs :project-id="projectId" :paths="c.refs || []" :roles="c.ref_roles" :options="roleOptions"
                     @role="setRefRole" @remove="i => $emit('remove-ref', i)" @pick="$emit('pick')"></mb-refs>
          </div>
        </template>
        <div class="row wrap">
          <button class="btn btn--sm" type="button" @click="open = !open" :aria-expanded="open">{{ open ? 'Свернуть ▴' : 'Паспорт ▾' }}</button>
          <button v-if="open && c.draft" class="btn btn--sm" type="button" @click="confirmPassport" title="Убирает пометку «черновик»">Отметить проверенным</button>
        </div>
      </div>`,
  };

  // ── Паспорт видео ──
  const MbVideoPassport = {
    components: { MbRefs, MbRows },
    props: { form: { type: Object, required: true }, project: { type: Object, required: true }, roleOptions: Array },
    emits: ["field", "save", "pick", "remove-image"],
    computed: {
      presetFields: () => [
        { key: "name" },
        { key: "environment", label: "Окружение", placeholder: "Боксёрский ринг на арене" },
        { key: "light", label: "Источник света", placeholder: "Неон, прожекторы сверху" },
        { key: "atmosphere", label: "Атмосфера", placeholder: "Ночь, лёгкая дымка" },
      ],
    },
    methods: {
      ensurePresets() {
        if (!this.form.style_presets) this.form.style_presets = [];
        return this.form.style_presets;
      },
      setRole(path, role) {
        this.form.style_ref_roles = { ...(this.form.style_ref_roles || {}), [path]: role };
        this.$emit("save", { style_ref_roles: this.form.style_ref_roles });
      },
      savePresets() {
        if (!MB.same(this.form.style_presets, this.project.style_presets)) this.$emit("save", { style_presets: this.form.style_presets });
      },
    },
    template: `
      <div class="stack">
        <label>
          <span class="label">Визуальный стиль</span>
          <textarea class="textarea" v-autosize v-model="form.style_text" @change="$emit('field', 'style_text')"
                    placeholder="Например: жирные рисованные контуры, плоские тени"></textarea>
        </label>
        <div class="grid-2">
          <label>
            <span class="label">Палитра и фактура</span>
            <textarea class="textarea" v-autosize v-model="form.style_palette" @change="$emit('field', 'style_palette')" style="min-height: 56px"></textarea>
          </label>
          <label>
            <span class="label">Кадрирование <span class="faint">— пропорции из «Формата»: {{ project.format_aspect || 'не указаны' }}</span></span>
            <textarea class="textarea" v-autosize v-model="form.style_framing" @change="$emit('field', 'style_framing')" style="min-height: 56px" placeholder="Герой по центру, сверху место под титр"></textarea>
          </label>
          <label class="grid-2__wide">
            <span class="label">Типичные движения камеры и темп</span>
            <textarea class="textarea" v-autosize v-model="form.style_camera" @change="$emit('field', 'style_camera')" style="min-height: 40px"></textarea>
          </label>
        </div>
        <div>
          <span class="label">Пресеты «локация и свет»</span>
          <mb-rows :items="ensurePresets()" :fields="presetFields" add-label="пресет" new-name="Пресет" row-label="Пресет" @change="savePresets"></mb-rows>
        </div>
        <div>
          <span class="label">Референсы и их роли <span class="faint">— в промт идут только с указанной ролью</span></span>
          <mb-refs :project-id="project.id" :paths="form.style_images" :roles="form.style_ref_roles" :options="roleOptions" add="+ картинка"
                   @role="setRole" @remove="i => $emit('remove-image', i)" @pick="$emit('pick')"></mb-refs>
        </div>
      </div>`,
  };

  // ── Реестр инструментов ──
  const TRI = [
    { v: "", label: "не проверено" },
    { v: "true", label: "да" },
    { v: "false", label: "нет" },
  ];
  const MbToolsModal = {
    emits: ["close"],
    data: () => ({ items: [], kinds: [], loading: true, adding: { name: "", code: "", kind: "video", touched: false }, TRI }),
    async mounted() {
      try {
        const [tools, meta] = await Promise.all([MB.get("/api/tools"), MB.meta()]);
        this.items = tools.items;
        this.kinds = meta.tool_kinds;
      } catch (e) {
        MB.showError(e);
      } finally {
        this.loading = false;
      }
    },
    methods: {
      tri: (v) => (v === null || v === undefined ? "" : String(v)),
      parseTri: (s) => (s === "" ? null : s === "true"),
      async patch(t, body) {
        try {
          const r = await MB.patch(`/api/tools/${t.id}`, body);
          this.items.splice(this.items.indexOf(t), 1, r);
        } catch (e) {
          MB.showError(e);
          this.items = (await MB.get("/api/tools")).items;
        }
      },
      setRefs(t, raw) {
        const n = raw.trim() === "" ? null : Number(raw);
        this.patch(t, { max_refs: Number.isInteger(n) || n === null ? n : t.max_refs });
      },
      setDuration(t, mode) {
        if (mode === "fixed") this.patch(t, { duration_mode: "fixed", duration_fixed: t.duration_fixed || 8 });
        else this.patch(t, { duration_mode: mode || null, duration_fixed: null });
      },
      nameTyped() {
        if (!this.adding.touched) this.adding.code = this.adding.name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40);
      },
      async add() {
        const a = this.adding;
        try {
          const t = await MB.post("/api/tools", { name: a.name.trim(), code: a.code.trim(), kind: a.kind });
          this.items.push(t);
          this.adding = { name: "", code: "", kind: a.kind, touched: false };
        } catch (e) {
          MB.showError(e);
        }
      },
      async remove(t) {
        if (!confirm(`Убрать «${t.name}» из реестра? В старых планах он останется.`)) return;
        try {
          await MB.del(`/api/tools/${t.id}`);
          this.items.splice(this.items.indexOf(t), 1);
        } catch (e) {
          MB.showError(e);
        }
      },
      rename(t, e) {
        const v = e.target.value.trim();
        if (v && v !== t.name) this.patch(t, { name: v });
        else e.target.value = t.name;
      },
      note(t, e) {
        const v = e.target.value.trim() || null;
        if (v !== t.notes) this.patch(t, { notes: v });
      },
    },
    template: `
      <mb-modal title="Реестр инструментов — общий для всех проектов" xl @close="$emit('close')">
        <p class="hint" style="margin-top: 0">Флаги «не проверено» подтверждаешь здесь: пока они пусты, в карточке шота будет предупреждение.</p>
        <p v-if="loading" class="dim">Загружаю…</p>
        <div v-else class="tools-scroll">
          <table class="table table--compact tools">
            <thead><tr><th>Инструмент</th><th>Тип</th><th>Первый кадр</th><th>Последний кадр</th><th>Референсов</th><th>Пропорции параметром</th><th>Длительность</th><th>Звук</th><th>Заметка</th><th></th></tr></thead>
            <tbody>
              <tr v-for="t in items" :key="t.id" :class="{ 'is-unverified': t.unverified.length }">
                <td><input class="input input--cell" :value="t.name" @change="rename(t, $event)" :aria-label="'Название ' + t.code"><div class="faint mono tools__code">{{ t.code }}</div></td>
                <td class="nowrap">{{ t.kind_label }}</td>
                <td v-for="f in ['first_frame', 'last_frame']" :key="f">
                  <select class="select input--cell" :class="{ 'is-warn': t[f] === null }" :value="tri(t[f])" :aria-label="t.name + ': ' + f" @change="patch(t, { [f]: parseTri($event.target.value) })">
                    <option v-for="o in TRI" :key="o.v" :value="o.v">{{ o.label }}</option>
                  </select>
                </td>
                <td><input class="input input--cell" :class="{ 'is-warn': t.max_refs === null }" inputmode="numeric" :value="t.max_refs === null ? '' : t.max_refs" placeholder="не проверено" :aria-label="t.name + ': сколько референсов'" @change="setRefs(t, $event.target.value)"></td>
                <td>
                  <select class="select input--cell" :class="{ 'is-warn': t.aspect_param === null }" :value="tri(t.aspect_param)" :aria-label="t.name + ': пропорции параметром'" @change="patch(t, { aspect_param: parseTri($event.target.value) })">
                    <option v-for="o in TRI" :key="o.v" :value="o.v">{{ o.label }}</option>
                  </select>
                </td>
                <td>
                  <select class="select input--cell" :class="{ 'is-warn': !t.duration_mode }" :value="t.duration_mode || ''" :aria-label="t.name + ': длительность'" @change="setDuration(t, $event.target.value)">
                    <option value="">не проверено</option><option value="param">параметром</option><option value="fixed">фиксированная</option>
                  </select>
                  <input v-if="t.duration_mode === 'fixed'" class="input input--cell" inputmode="decimal" :value="t.duration_fixed" :aria-label="t.name + ': секунд'" @change="patch(t, { duration_fixed: Number($event.target.value.replace(',', '.')) || t.duration_fixed })">
                </td>
                <td>
                  <select class="select input--cell" :class="{ 'is-warn': t.audio === null }" :value="tri(t.audio)" :aria-label="t.name + ': генерирует звук'" @change="patch(t, { audio: parseTri($event.target.value) })">
                    <option v-for="o in TRI" :key="o.v" :value="o.v">{{ o.label }}</option>
                  </select>
                </td>
                <td><textarea class="textarea input--cell" rows="2" :value="t.notes" :aria-label="t.name + ': заметка'" @change="note(t, $event)"></textarea></td>
                <td><button class="icon-btn" type="button" @click="remove(t)" :aria-label="'Убрать ' + t.name">✕</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <form class="row wrap" @submit.prevent="add">
          <input class="input" v-model="adding.name" @input="nameTyped" placeholder="Новый инструмент" aria-label="Название нового инструмента" style="max-width: 220px">
          <input class="input mono" v-model="adding.code" @input="adding.touched = true" placeholder="код латиницей" aria-label="Код нового инструмента" style="max-width: 180px">
          <select class="select select--auto" v-model="adding.kind" aria-label="Тип"><option v-for="k in kinds" :key="k.code" :value="k.code">{{ k.label }}</option></select>
          <button class="btn" type="submit" :disabled="!adding.name.trim() || !adding.code.trim()">Добавить</button>
        </form>
      </mb-modal>`,
  };

  // ── Каркасы и инструкции ──
  const MbTemplatesModal = {
    emits: ["close"],
    data: () => ({ items: [], key: null, detail: null, text: "", note: "", saving: false }),
    computed: {
      dirty() {
        return this.detail && this.text.trim() !== this.detail.body.trim();
      },
    },
    async mounted() {
      try {
        this.items = (await MB.get("/api/templates")).items;
        await this.open(this.items[0].key);
      } catch (e) {
        MB.showError(e);
      }
    },
    methods: {
      when: (ts) => MB.fmt.dateTime(ts),
      async open(key) {
        if (this.dirty && !confirm("Правки этого каркаса не сохранены. Уйти без сохранения?")) return;
        this.key = key;
        this.detail = await MB.get(`/api/templates/${key}`);
        this.text = this.detail.body;
        this.note = "";
      },
      async save() {
        this.saving = true;
        try {
          const r = await MB.put(`/api/templates/${this.key}`, { body: this.text, note: this.note || null });
          MB.toast(`${r.label}: версия ${r.version}`, { kind: "ok" });
          this.items = (await MB.get("/api/templates")).items;
          this.detail = await MB.get(`/api/templates/${this.key}`);
          this.text = this.detail.body;
          this.note = "";
        } catch (e) {
          MB.showError(e);
        } finally {
          this.saving = false;
        }
      },
      restore(h) {
        this.text = h.body;
        this.note = `возврат к версии ${h.version}`;
      },
    },
    template: `
      <mb-modal title="Каркасы и инструкции" xl @close="$emit('close')">
        <p class="hint" style="margin-top: 0">Правка — новая версия. Действует последняя; на старых промтах отмечено, какой версией они собраны.</p>
        <div class="templates">
          <nav class="templates__list" aria-label="Каркасы">
            <button v-for="t in items" :key="t.key" type="button" class="templates__item" :class="{ 'is-on': t.key === key }" @click="open(t.key)">
              {{ t.label }} <span class="faint">v{{ t.version }}</span>
            </button>
          </nav>
          <div v-if="detail" class="stack">
            <textarea class="textarea mono templates__body" v-model="text" :aria-label="detail.label"></textarea>
            <div class="row wrap">
              <input class="input grow" v-model="note" placeholder="Что изменил (необязательно)" aria-label="Что изменил">
              <button class="btn btn--primary" type="button" :disabled="!dirty || saving" @click="save">{{ saving ? 'Сохраняю…' : 'Сохранить новую версию' }}</button>
            </div>
            <details v-if="detail.history.length > 1">
              <summary class="dim">История: {{ detail.history.length }} версий</summary>
              <ul class="templates__history">
                <li v-for="h in detail.history" :key="h.version">
                  <span class="nowrap"><b>v{{ h.version }}</b> <span class="faint">{{ h.author }}, {{ when(h.created_at) }}</span></span>
                  <span class="dim grow">{{ h.note }}</span>
                  <button v-if="h.version !== detail.version" class="btn btn--ghost btn--sm" type="button" @click="restore(h)">Взять в поле</button>
                  <span v-else class="badge">действует</span>
                </li>
              </ul>
            </details>
          </div>
        </div>
      </mb-modal>`,
  };

  Object.assign(MB.components, { MbPassport, MbVideoPassport, MbToolsModal, MbTemplatesModal, MbRefs, MbRows });
})();
