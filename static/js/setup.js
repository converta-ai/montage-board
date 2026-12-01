MB.createApp({
  data: () => ({
    state: null, folder: "", url: "", key: "", mode: "simple", common: "", targets: ["prompt"],
    routes: {}, models: [], connection: "", busy: false, error: "",
  }),
  async mounted() {
    try {
      this.state = await MB.get("/api/setup");
      this.folder = this.state.projects;
    } catch (e) {
      this.error = e.message;
    }
  },
  methods: {
    async check() {
      this.busy = true;
      this.error = "";
      try {
        const response = await MB.post("/api/setup/check", { url: this.url.trim(), key: this.key });
        this.models = response.models;
        this.connection = response.reachable ? "Подключение работает" : "Подключиться не удалось";
      } catch (e) {
        this.error = e.message;
      } finally {
        this.busy = false;
      }
    },
    async save(withAI) {
      this.busy = true;
      this.error = "";
      try {
        const models = this.mode === "simple"
          ? Object.fromEntries(this.targets.map((process) => [process, this.common.trim()]))
          : Object.fromEntries(Object.entries(this.routes).filter(([, model]) => model && model.trim()));
        await MB.post("/api/setup", {
          projects: this.folder, mode: this.mode,
          ...(withAI ? { provider: { url: this.url.trim(), key: this.key }, models } : {}),
        });
        this.key = "";
        window.location.replace("/");
      } catch (e) {
        this.error = e.message;
      } finally {
        this.busy = false;
      }
    },
  },
  template: `
    <div class="page-head"><h1>{{ state?.complete ? "Подключение ИИ" : "Первый запуск" }}</h1></div>
    <p v-if="error" class="banner banner--danger" role="alert">{{ error }}</p>
    <form v-if="state" class="panel setup-form" @submit.prevent="save(true)">
      <label>Папка проектов
        <input class="input" v-model="folder" :readonly="state.complete" required>
      </label>
      <label>Адрес API провайдера
        <input class="input" type="url" v-model="url" autocomplete="off" required>
      </label>
      <label>Ключ провайдера
        <input class="input" type="password" v-model="key" autocomplete="new-password" required>
      </label>
      <div class="row wrap">
        <button class="btn" type="button" @click="check" :disabled="busy || !url.trim() || !key">Проверить подключение</button>
        <span class="dim" role="status">{{ connection }}</span>
      </div>
      <datalist id="provider-models"><option v-for="model in models" :key="model" :value="model"></option></datalist>
      <label>Режим
        <select class="input" v-model="mode">
          <option value="simple">Одна модель</option>
          <option value="advanced">По процессам</option>
        </select>
      </label>
      <template v-if="mode === 'simple'">
        <label>Общая модель
          <input class="input" v-model="common" list="provider-models" required>
        </label>
        <fieldset>
          <legend>Процессы модели</legend>
          <div class="row wrap">
            <label class="row" v-for="(label, process) in state.processes" :key="process">
              <input type="checkbox" v-model="targets" :value="process"> {{ label }}
            </label>
          </div>
        </fieldset>
      </template>
      <div v-else class="setup-form">
        <label v-for="(label, process) in state.processes" :key="process">{{ label }}
          <input class="input" v-model="routes[process]" list="provider-models" placeholder="Не настроено">
        </label>
      </div>
      <div class="row wrap">
        <button class="btn btn--primary" :disabled="busy || (mode === 'simple' && !targets.length)" type="submit">Сохранить</button>
        <button v-if="!state.complete" class="btn btn--ghost" :disabled="busy || !folder.trim()" type="button" @click="save(false)">Настроить ИИ позже</button>
        <a v-else class="btn btn--ghost" href="/settings">Отмена</a>
      </div>
    </form>`,
}).mount("#app");
