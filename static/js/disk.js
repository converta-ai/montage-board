// Индикатор свободного места на диске и баннер «мало места».
// Подключается на всех страницах: нужны элементы #disk-meter и #disk-alert.
(function () {
  const POLL_MS = 60_000;
  const GB = 1024 ** 3;
  const fmt = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
  const gb = (bytes) => `${fmt.format(bytes / GB)} ГБ`;

  function render(d) {
    const meter = document.getElementById("disk-meter");
    const alert = document.getElementById("disk-alert");
    if (!meter) return;

    const usedPct = Math.round((d.used_bytes / d.total_bytes) * 100);
    meter.classList.toggle("is-low", d.low);
    meter.title = `Диск ${d.drive}: занято ${usedPct}%, всего ${gb(d.total_bytes)}`;
    meter.innerHTML = `
      <span>Диск ${d.drive} · свободно ${gb(d.free_bytes)}</span>
      <span class="disk-meter__bar"><span class="disk-meter__fill" style="width:${usedPct}%"></span></span>`;

    if (alert) {
      alert.hidden = !d.low;
      if (d.low) {
        alert.innerHTML = `<strong>Мало места на диске ${d.drive}</strong> — осталось ${gb(d.free_bytes)}
          (порог ${gb(d.warn_threshold_bytes)}). Освободите место, иначе новые кадры и фрагменты могут не сохраниться.`;
      }
    }
  }

  async function refresh() {
    try {
      const r = await fetch("/api/system/disk", { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      render(await r.json());
    } catch {
      const meter = document.getElementById("disk-meter");
      if (meter) meter.textContent = "Диск: нет данных";
    }
  }

  refresh();
  setInterval(refresh, POLL_MS);
})();
