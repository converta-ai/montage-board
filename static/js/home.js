// Главная: карточки проектов, «Новый проект», «Дублировать как шаблон».
MB.createApp({
  data: () => ({
    loading: true,
    projects: [],
    folders: [],
    root: "",
    dialog: null,
    busy: false,
  }),
  computed: {
    // Папки в MONTAGE_ROOT, для которых ещё нет проекта (например, Space-Pancakes).
    orphanFolders() {
      const used = new Set(this.projects.map((p) => p.folder.toLowerCase()));
      return this.folders.filter((f) => !used.has(f.toLowerCase()));
    },
    folderState() {
      const f = (this.dialog && this.dialog.folder.trim().toLowerCase()) || "";
      if (!f) return "";
      if (this.projects.some((p) => p.folder.toLowerCase() === f)) return "taken";
      if (this.folders.some((x) => x.toLowerCase() === f)) return "exists";
      return "new";
    },
  },
  async mounted() {
    try {
      const [list, info] = await Promise.all([MB.get("/api/projects"), MB.get("/api/system/info")]);
      this.projects = list.items;
      this.folders = info.project_folders;
      this.root = info.montage_root;
    } catch (e) {
      MB.showError(e);
    } finally {
      this.loading = false;
    }
  },
  methods: {
    fmtDate: (d) => MB.fmt.date(d),
    days: (d) => MB.fmt.daysLeft(d) || { text: "", cls: "" },
    pct(p) {
      return p.stats.total ? Math.round((p.stats.accepted / p.stats.total) * 100) : 0;
    },
    segments(p) {
      const total = p.stats.total;
      if (!total) return [];
      return MB.STATUSES.map((s) => ({ code: s.code, pct: (p.stats.by_status[s.code] / total) * 100 })).filter(
        (s) => s.pct > 0
      );
    },
    progressTitle(p) {
      if (!p.stats.total) return "Шотов пока нет";
      return MB.STATUSES.filter((s) => p.stats.by_status[s.code])
        .map((s) => `${s.label}: ${p.stats.by_status[s.code]}`)
        .join(" · ");
    },
    open(p, e) {
      if (e && (e.target.closest("button") || e.target.closest("a"))) return;
      location.href = `/p/${p.id}`;
    },
    openCreate(folder) {
      this.dialog = {
        mode: "create",
        title: "Новый проект",
        name: folder || "",
        folder: folder || "",
        folderTouched: Boolean(folder),
        client: "",
      };
    },
    openDuplicate(p) {
      this.dialog = {
        mode: "duplicate",
        title: `Дублировать «${p.name}» как шаблон`,
        source: p,
        name: `${p.name} — следующий эпизод`,
        folder: `${p.folder}-2`,
        folderTouched: true,
      };
    },
    syncFolder() {
      if (!this.dialog.folderTouched) this.dialog.folder = MB.folderFromName(this.dialog.name);
    },
    async submit() {
      const d = this.dialog;
      this.busy = true;
      try {
        const body = { name: d.name.trim(), folder: d.folder.trim() || undefined };
        let p;
        if (d.mode === "create") {
          if (d.client.trim()) body.client = d.client.trim();
          p = await MB.post("/api/projects", body);
        } else {
          p = await MB.post(`/api/projects/${d.source.id}/duplicate`, body);
          (p.warnings || []).forEach((w) => MB.toast(w, { kind: "error", timeout: 8000 }));
        }
        location.href = `/p/${p.id}`;
      } catch (e) {
        MB.showError(e);
      } finally {
        this.busy = false;
      }
    },
  },
  template: `
    <div class="page">
      <div class="page-head">
        <h1>Проекты</h1>
        <button class="btn btn--primary" @click="openCreate()">+ Новый проект</button>
      </div>

      <div v-if="!loading && orphanFolders.length" class="notice">
        <span>В {{ root }} есть папки без проекта:</span>
        <button v-for="f in orphanFolders" :key="f" class="btn btn--sm" @click="openCreate(f)">
          {{ f }} → создать проект
        </button>
      </div>

      <p v-if="loading" class="dim">Загружаю…</p>

      <div v-else-if="!projects.length" class="empty">
        <h2>Проектов пока нет</h2>
        <p>Создайте проект и заполните шапку: бриф, озвучку, персонажей, правила клиента.</p>
        <button class="btn btn--primary" @click="openCreate(orphanFolders[0])">Новый проект</button>
      </div>

      <div v-else class="card-grid">
        <div v-for="p in projects" :key="p.id" class="pcard" @click="open(p, $event)">
          <div>
            <h3><a :href="'/p/' + p.id" style="color: inherit">{{ p.name }}</a></h3>
            <div class="pcard__meta" style="margin-top: 4px">
              <span v-if="p.client">{{ p.client }}</span>
              <span v-if="p.format_resolution">{{ p.format_resolution }}<template v-if="p.format_fps">, {{ p.format_fps }} fps</template></span>
              <span v-if="p.duration">{{ p.duration }}</span>
            </div>
          </div>

          <div class="pcard__meta">
            <span v-if="p.deadline_preview">Превью {{ fmtDate(p.deadline_preview) }}
              <span :class="days(p.deadline_preview).cls">· {{ days(p.deadline_preview).text }}</span></span>
            <span v-if="p.deadline_final">Финал {{ fmtDate(p.deadline_final) }}
              <span :class="days(p.deadline_final).cls">· {{ days(p.deadline_final).text }}</span></span>
            <span v-if="!p.deadline_preview && !p.deadline_final" class="faint">Дедлайны не заданы</span>
          </div>

          <div>
            <div class="progress" :title="progressTitle(p)">
              <span v-for="s in segments(p)" :key="s.code" class="progress__seg" :class="'seg--' + s.code"
                    :style="{ width: s.pct + '%' }"></span>
            </div>
            <div class="progress-label">
              <span>Принято {{ p.stats.accepted }} из {{ p.stats.total }}</span>
              <span>{{ pct(p) }}%</span>
            </div>
          </div>

          <div class="pcard__foot">
            <span class="mono faint pcard__folder" :title="p.folder_path">{{ p.folder }}</span>
            <button class="btn btn--ghost btn--sm" @click="openDuplicate(p)">Дублировать как шаблон</button>
          </div>
        </div>
      </div>
    </div>

    <mb-modal v-if="dialog" :title="dialog.title" @close="dialog = null">
      <form id="project-form" class="stack" @submit.prevent="submit">
        <div>
          <label class="label" for="pf-name">Название</label>
          <input id="pf-name" class="input" v-model="dialog.name" required maxlength="200"
                 placeholder="Space Pancakes — тест" @input="syncFolder">
        </div>
        <div>
          <label class="label" for="pf-folder">Папка в {{ root }}</label>
          <input id="pf-folder" class="input mono" v-model="dialog.folder" list="orphan-folders"
                 @input="dialog.folderTouched = true" placeholder="Space-Pancakes">
          <datalist id="orphan-folders"><option v-for="f in orphanFolders" :key="f" :value="f"></option></datalist>
          <p v-if="folderState === 'exists'" class="hint">Папка уже есть — её файлы останутся на месте, сервис добавит недостающие подпапки.</p>
          <p v-else-if="folderState === 'taken'" class="hint is-overdue">Эта папка уже занята другим проектом.</p>
          <p v-else class="hint">Сервис создаст папку с подпапками _inputs, frames, clips, approved, export.</p>
        </div>
        <div v-if="dialog.mode === 'create'">
          <label class="label" for="pf-client">Клиент</label>
          <input id="pf-client" class="input" v-model="dialog.client" placeholder="Paul F">
        </div>
        <p v-else class="hint">
          Скопируются клиент, формат, персонажи с картинками, стиль и правила клиента.
          Бриф, озвучка, сценарий, дедлайны и шоты — нет.
        </p>
      </form>
      <template #foot>
        <button class="btn" type="button" @click="dialog = null">Отмена</button>
        <button class="btn btn--primary" type="submit" form="project-form" :disabled="busy || folderState === 'taken'">
          {{ dialog.mode === 'create' ? 'Создать' : 'Дублировать' }}
        </button>
      </template>
    </mb-modal>`,
}).mount("#app");
