// Настройки: ключи агентов и сведения о сервисе.
MB.createApp({
  data: () => ({
    agents: [],
    ai: null,
    aiBusy: false,
    aiChecks: {},
    info: null,
    meta: null,
    name: "",
    role: "read",
    roles: ["read", "comment", "generate", "admin"],
    roleDrafts: {},
    agentAudit: null,
    auditBusy: false,
    newKey: null,
    busy: false,
    loading: true,
    error: null,
  }),
  async mounted() {
    try {
      const [info, meta, ai] = await Promise.all([
        MB.get("/api/system/info"), MB.get("/api/meta"), MB.get("/api/settings/ai"),
      ]);
      this.ai = ai;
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
    models(process) {
      return (this.ai?.providers || []).flatMap((provider) => provider.models
        .filter((model) => !process || model.processes.includes(process))
        .map((model) => ({ provider: provider.id, model: model.id })));
    },
    async saveAI() {
      this.aiBusy = true;
      try {
        const { mode, routes } = this.ai;
        this.ai = await MB.patch("/api/settings/ai", {
          mode, default: this.ai.default, routes: Object.fromEntries(Object.entries(routes).filter(([, value]) => value)),
        });
        MB.toast("Настройки провайдеров сохранены", { kind: "ok" });
      } catch (e) {
        MB.showError(e);
      } finally {
        this.aiBusy = false;
      }
    },
    async checkAI(id) {
      this.aiChecks[id] = "Проверяю…";
      try {
        const result = await MB.post(`/api/settings/ai/providers/${encodeURIComponent(id)}/check`);
        const missing = [...new Set(Object.values(this.ai.active)
          .filter((choice) => choice?.provider === id && !result.models.includes(choice.model))
          .map((choice) => choice.model))];
        if (!result.reachable) this.aiChecks[id] = "Подключиться не удалось";
        else if (missing.length) this.aiChecks[id] = "Нет доступа к моделям " + missing.join(", ");
        else this.aiChecks[id] = "Подключение работает";
      } catch (e) {
        this.aiChecks[id] = e.message;
      }
    },
    async load() {
      this.agents = (await MB.get("/api/settings/agents")).items;
      this.roleDrafts = Object.fromEntries(this.agents.map((entry) => [entry.name, entry.role]));
    },
    async saveRole(entry) {
      this.busy = true;
      try {
        await MB.patch(`/api/settings/agents/${encodeURIComponent(entry.name)}`, { role: this.roleDrafts[entry.name] });
        MB.toast("Уровень агента сохранён", { kind: "ok" });
        await this.load();
      } catch (e) {
        MB.showError(e);
      } finally {
        this.busy = false;
      }
    },
    async loadAudit() {
      if (this.auditBusy) return;
      this.auditBusy = true;
      try {
        this.agentAudit = (await MB.get("/api/settings/agents/audit")).items;
      } catch (e) {
        MB.showError(e);
      } finally {
        this.auditBusy = false;
      }
    },
    seen: (ts) => (ts ? MB.fmt.dateTime(ts) : "ещё не заходил"),
    async create() {
      const name = this.name.trim().toLowerCase();
      if (!name) return;
      this.busy = true;
      try {
        this.newKey = await MB.post("/api/settings/agents", { name, role: this.role });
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

      <section v-if="ai" class="panel">
        <h2>Провайдеры ИИ</h2>
        <a v-if="info?.desktop_setup" class="btn btn--primary" href="/setup">Подключить провайдера</a>
        <form @submit.prevent="saveAI">
          <div class="row wrap" style="margin: 12px 0">
            <label for="ai-mode">Режим</label>
            <select id="ai-mode" class="input" v-model="ai.mode">
              <option value="simple">Простой</option>
              <option value="advanced">Продвинутый</option>
            </select>
          </div>
          <div v-if="ai.mode === 'simple'" class="row wrap" style="margin: 12px 0">
            <label for="ai-default">Общая модель</label>
            <select id="ai-default" class="input" v-model="ai.default">
              <option :value="null">Запасная модель</option>
              <option v-for="choice in models()" :key="choice.provider + '/' + choice.model" :value="choice">
                {{ choice.provider }} / {{ choice.model }}
              </option>
            </select>
          </div>
          <div v-else v-for="(label, process) in ai.processes" :key="process" class="row wrap" style="margin: 12px 0">
            <label :for="'ai-' + process">{{ label }}</label>
            <select :id="'ai-' + process" class="input" v-model="ai.routes[process]">
              <option :value="undefined">Не настроено</option>
              <option v-for="choice in models(process)" :key="choice.provider + '/' + choice.model" :value="choice">
                {{ choice.provider }} / {{ choice.model }}
              </option>
            </select>
          </div>
          <button class="btn btn--primary" :disabled="aiBusy" type="submit">Сохранить настройки</button>
        </form>
        <table class="table" style="margin-top: 16px">
          <thead><tr><th>Провайдер</th><th>Ключ</th><th>Подключение</th></tr></thead>
          <tbody>
            <tr v-for="p in ai.providers" :key="p.id">
              <td>{{ p.id }}</td>
              <td class="mono dim">{{ p.key_masked || '—' }}</td>
              <td>
                <button class="btn btn--sm" type="button" :disabled="aiChecks[p.id] === 'Проверяю…'" @click="checkAI(p.id)">Проверить подключение</button>
                <span class="dim" aria-live="polite">{{ aiChecks[p.id] }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h2>Ключи агентов</h2>
        <p class="dim" style="margin-top: 0">
          Каждому агенту — свой ключ: он передаёт его в заголовке <code>X-API-Key</code>, а имя агента
          попадает в журнал как автор изменений.
          <span v-if="info?.desktop_setup != null">Ключи защищены Windows DPAPI.</span>
          <span v-else>Ключи хранятся в файле <code>.env</code>.</span>
          Отозванный ключ перестаёт работать сразу.
        </p>

        <div v-if="newKey" class="keybox" style="margin: 14px 0">
          <strong>Ключ для «{{ newKey.name }}» · {{ newKey.role }}</strong> — скопируйте сейчас, он показывается один раз.
          <code>{{ newKey.key }}</code>
          <div class="row">
            <button class="btn btn--sm btn--primary" @click="copyKey">Скопировать ключ</button>
            <button class="btn btn--sm btn--ghost" @click="newKey = null">Скрыть</button>
          </div>
        </div>

        <p v-if="loading" class="dim">Загружаю…</p>
        <table v-else-if="agents.length" class="table" style="margin: 10px 0 16px">
          <thead><tr><th>Агент</th><th>Ключ</th><th>Уровень</th><th>Последний запрос</th><th></th></tr></thead>
          <tbody>
            <tr v-for="a in agents" :key="a.name">
              <td><strong>{{ a.name }}</strong></td>
              <td class="mono faint">{{ a.key_masked }}</td>
              <td>
                <select class="input" :aria-label="'Уровень ' + a.name" v-model="roleDrafts[a.name]">
                  <option v-for="level in roles" :key="level" :value="level">{{ level }}</option>
                </select>
                <span v-if="a.legacy" class="hint">Прежние права</span>
                <button v-if="a.legacy || roleDrafts[a.name] !== a.role" class="btn btn--sm" type="button" :disabled="busy"
                        @click="saveRole(a)">Применить уровень</button>
              </td>
              <td class="dim">{{ seen(a.last_seen_at) }}</td>
              <td style="text-align: right"><button class="btn btn--sm btn--danger" @click="revoke(a)">Отозвать</button></td>
            </tr>
          </tbody>
        </table>
        <p v-else-if="!error" class="faint" style="margin: 10px 0 16px">Ключей пока нет.</p>

        <form class="row wrap" @submit.prevent="create">
          <input class="input grow" v-model="name" placeholder="Имя агента, например claude-code или grokbot"
                 pattern="[a-zA-Z0-9][a-zA-Z0-9\\-]{1,31}" title="Латиница, цифры и «-», от 2 до 32 знаков">
          <label class="row">Уровень
            <select class="input" v-model="role">
              <option v-for="level in roles" :key="level" :value="level">{{ level }}</option>
            </select>
          </label>
          <button class="btn btn--primary" type="submit" :disabled="busy || !name.trim()">Выдать ключ</button>
        </form>
        <p class="hint">read — смотреть · comment — комментировать · generate — выполнять задачи · admin — управлять доской</p>
        <details @toggle="$event.target.open && !agentAudit && loadAudit()">
          <summary>Журнал действий агентов</summary>
          <button class="btn btn--sm" type="button" :disabled="auditBusy" @click="loadAudit()">Обновить</button>
          <p v-if="agentAudit && !agentAudit.length" class="dim">Записей пока нет.</p>
          <div v-if="agentAudit?.length" class="agent-audit-list">
            <table class="table">
              <thead><tr><th>Время</th><th>Агент</th><th>Действие</th><th>Результат</th></tr></thead>
              <tbody>
                <tr v-for="event in agentAudit" :key="event.id">
                  <td>{{ seen(event.ts) }}</td>
                  <td>{{ event.actor }} · {{ event.role }}</td>
                  <td><code>{{ event.action }} {{ event.target }}</code></td>
                  <td>{{ event.status }}{{ event.outcome === 'succeeded' ? ' · готово' : event.outcome === 'failed' ? ' · ошибка' : '' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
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
