// Настройки: ключи агентов и сведения о сервисе.
MB.createApp({
  data: () => ({
    agents: [],
    info: null,
    meta: null,
    name: "",
    newKey: null,
    busy: false,
    loading: true,
    error: null,
  }),
  async mounted() {
    try {
      const [info, meta] = await Promise.all([MB.get("/api/system/info"), MB.get("/api/meta")]);
      this.info = info;
      this.meta = meta;
      await this.load();
    } catch (e) {
      this.error = e;
      MB.showError(e);
    } finally {
      this.loading = false;
    }
  },
  methods: {
    async load() {
      this.agents = (await MB.get("/api/settings/agents")).items;
    },
    seen: (ts) => (ts ? MB.fmt.dateTime(ts) : "ещё не заходил"),
    async create() {
      const name = this.name.trim().toLowerCase();
      if (!name) return;
      this.busy = true;
      try {
        this.newKey = await MB.post("/api/settings/agents", { name });
        this.name = "";
        await this.load();
      } catch (e) {
        MB.showError(e);
      } finally {
        this.busy = false;
      }
    },
    async revoke(agent) {
      if (!confirm(`Отозвать ключ агента «${agent.name}»? Агент сразу потеряет доступ.`)) return;
      try {
        await MB.del(`/api/settings/agents/${encodeURIComponent(agent.name)}`);
        if (this.newKey && this.newKey.name === agent.name) this.newKey = null;
        MB.toast(`Ключ «${agent.name}» отозван`, { kind: "ok" });
        await this.load();
      } catch (e) {
        MB.showError(e);
      }
    },
    copyKey() {
      MB.copy(this.newKey.key, "Ключ скопирован");
    },
    copyRoot() {
      MB.copy(this.info.montage_root, "Путь скопирован");
    },
  },
  template: `
    <div class="page page--narrow">
      <div class="page-head"><h1>Настройки</h1></div>

      <section class="panel">
        <h2>Ключи агентов</h2>
        <p class="dim" style="margin-top: 0">
          Каждому агенту — свой ключ: он передаёт его в заголовке <code>X-API-Key</code>, а имя агента
          попадает в журнал как автор изменений. Ключи хранятся в файле <code>.env</code>;
          отозванный ключ перестаёт работать сразу.
        </p>

        <div v-if="newKey" class="keybox" style="margin: 14px 0">
          <strong>Ключ для «{{ newKey.name }}»</strong> — скопируйте сейчас, он показывается один раз.
          <code>{{ newKey.key }}</code>
          <div class="row">
            <button class="btn btn--sm btn--primary" @click="copyKey">Скопировать ключ</button>
            <button class="btn btn--sm btn--ghost" @click="newKey = null">Скрыть</button>
          </div>
        </div>

        <p v-if="loading" class="dim">Загружаю…</p>
        <table v-else-if="agents.length" class="table" style="margin: 10px 0 16px">
          <thead><tr><th>Агент</th><th>Ключ</th><th>Последний запрос</th><th></th></tr></thead>
          <tbody>
            <tr v-for="a in agents" :key="a.name">
              <td><strong>{{ a.name }}</strong></td>
              <td class="mono faint">{{ a.key_masked }}</td>
              <td class="dim">{{ seen(a.last_seen_at) }}</td>
              <td style="text-align: right"><button class="btn btn--sm btn--danger" @click="revoke(a)">Отозвать</button></td>
            </tr>
          </tbody>
        </table>
        <p v-else-if="!error" class="faint" style="margin: 10px 0 16px">Ключей пока нет.</p>

        <form class="row" @submit.prevent="create">
          <input class="input grow" v-model="name" placeholder="Имя агента, например claude-code или grokbot"
                 pattern="[a-zA-Z0-9][a-zA-Z0-9\\-]{1,31}" title="Латиница, цифры и «-», от 2 до 32 знаков">
          <button class="btn btn--primary" type="submit" :disabled="busy || !name.trim()">Выдать ключ</button>
        </form>
        <p class="hint">Латиница в нижнем регистре, цифры и «-». Инструкция для агентов — <code>_app/docs/API.md</code>.</p>
      </section>

      <section class="panel" v-if="info">
        <h2>Сервис</h2>
        <dl class="kv" style="margin-top: 12px">
          <dt>Версия</dt><dd>{{ info.version }}</dd>
          <dt>Корневая папка</dt>
          <dd><div class="folder-path"><span>{{ info.montage_root }}</span><button class="btn btn--ghost btn--sm" @click="copyRoot">Копировать путь</button></div></dd>
          <dt>Папки проектов</dt><dd>{{ info.project_folders.join(', ') || '—' }}</dd>
          <dt>Блокировка шота</dt><dd v-if="meta">{{ meta.claim_minutes }} мин</dd>
          <dt>Макс. размер файла</dt><dd v-if="meta">{{ meta.max_upload_mb }} МБ</dd>
          <dt>Описание API</dt><dd><a href="/docs" target="_blank" rel="noopener">/docs</a> · <a href="/api/openapi.json" target="_blank" rel="noopener">openapi.json</a></dd>
        </dl>
      </section>
    </div>`,
}).mount("#app");
