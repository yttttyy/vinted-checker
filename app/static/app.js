const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v, d = 2) => (v == null ? "—" : Number(v).toFixed(d));
const pct = (v) => (v == null ? "—" : Math.round(v * 100) + "%");
const sign = (v) => (v == null ? "" : v >= 0 ? "good" : "bad");
const ago = (ts) => {
  if (!ts) return "—";
  const s = Date.now() / 1000 - ts;
  if (s < 60) return Math.round(s) + " с назад";
  if (s < 3600) return Math.round(s / 60) + " мин назад";
  if (s < 86400) return Math.round(s / 3600) + " ч назад";
  return Math.round(s / 86400) + " дн назад";
};
const LEVEL = { "brand+status": "бренд+состояние", brand: "бренд", filter: "весь фильтр", none: "мало данных" };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

let META = { domains: [], statuses: {} };
let FILTERS = [];

/* ---------------- simple / advanced mode ---------------- */
const simple = () => document.body.classList.contains("simple");
const ADV_SORTS = [["score", "score"], ["profit", "профит"], ["discount", "скидка"]];
function applyMode(advanced) {
  document.body.classList.toggle("simple", !advanced);
  $("#mode").checked = advanced;
  const sort = $("#feed-sort");
  ADV_SORTS.forEach(([v, t]) => {
    const o = [...sort.options].find((x) => x.value === v);
    if (advanced && !o) sort.add(new Option(t, v));
    if (!advanced && o) o.remove();
  });
}
applyMode(localStorage.getItem("mode") === "advanced");
$("#mode").addEventListener("change", (e) => {
  localStorage.setItem("mode", e.target.checked ? "advanced" : "simple");
  applyMode(e.target.checked);
  if (simple() && $("nav button.active").classList.contains("adv")) $('nav button[data-tab="feed"]').click();
  loadStatus();
  loadFeed();
});

/* ---------------- tabs ---------------- */
$$("nav button").forEach((b) =>
  b.addEventListener("click", () => {
    $$("nav button").forEach((x) => x.classList.toggle("active", x === b));
    $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
    location.hash = b.dataset.tab;
    if (b.dataset.tab === "filters") loadFilters();
    if (b.dataset.tab === "analytics") loadAnalytics();
    if (b.dataset.tab === "settings") loadSettings();
  })
);

/* ---------------- status ---------------- */
async function loadStatus() {
  try {
    const s = await api("/api/status");
    $("#status").innerHTML = `<span class="dot"></span>${s.demo ? "ДЕМО · " : ""}${Object.keys(s.transport || {}).length ? "доступ: " + Object.values(s.transport).map((m) => (m === "api" ? "API" : "страница каталога")).join("/") + " · " : ""}${s.items} объявл.${simple() ? "" : ` · сделок за 24ч: ${s.deals_24h}`}${s.waiting ? ` · жду Vinted: ${esc(s.waiting)}` : s.running.length ? " · сканирую…" : ""}${s.ai.today ? ` · ИИ за сутки: ${s.ai.today}/${s.ai.limit}` : ""}`;
    $("#ai-note").textContent = !FILTERS.some((f) => f.ai_prompt) ? "" : s.ai.error ? `ИИ остановился, повтор через 10 минут. ${s.ai.error}` : s.ai.today >= s.ai.limit ? "Суточный лимит ИИ исчерпан. Его можно поднять в настройках." : "";
  } catch {
    $("#status").innerHTML = `<span class="dot" style="background:var(--bad)"></span>нет связи с сервером`;
  }
}

/* ---------------- feed ---------------- */
let feedOffset = 0;
function card(it) {
  const img = it.photo ? `style="background-image:url('${esc(it.photo)}')"` : "";
  return `<div class="item ${it.is_deal ? "deal" : ""}" data-id="${it.id}" data-url="${esc(it.url)}">
    <div class="thumb" ${img}>${it.photo ? "" : "◇"}
      ${it.discount != null ? `<span class="adv badge ${it.discount > 0 ? "good" : "bad"}">${it.discount > 0 ? "−" : "+"}${Math.abs(Math.round(it.discount * 100))}%</span>` : ""}
      <span class="adv badge score">${Math.round(it.score || 0)}</span>
      <button class="star" data-star="${it.id}" title="В избранное">${it.starred ? "★" : "☆"}</button>
    </div>
    <div class="body">
      <div class="title" title="${esc(it.title)}">${esc(it.title)}</div>
      <div class="meta">${esc(it.brand || "без бренда")} · ${esc(it.size)} · ${esc(it.status)}</div>
      ${["yes", "maybe"].includes(it.ai_match) ? `<div class="ai ${it.ai_match}">${it.ai_match === "yes" ? "✓" : "?"} ${esc(it.ai_reason)}</div>` : ""}
      <div class="prices"><span class="p">${money(it.price)} ${esc(it.currency === "EUR" ? "€" : it.currency)}</span><span class="muted adv">рынок ${money(it.ref_price, 0)}</span></div>
      <div class="kpis adv"><span class="${sign(it.profit)}">профит ${it.profit != null ? (it.profit >= 0 ? "+" : "") + money(it.profit) : "—"}</span><span>ROI ${pct(it.roi)}</span></div>
      <div class="meta">${esc(it.filter_name)} · ${ago(it.first_seen)}${it.state && it.state !== "active" ? ` · <b class="warn">${{ sold: "продано", reserved: "резерв", gone: "снято" }[it.state] || it.state}</b>` : ""}</div>
    </div></div>`;
}
async function loadFeed(append = false) {
  if (!append) feedOffset = 0;
  const p = new URLSearchParams({
    deals_only: !simple() && $("#feed-deals").checked,
    starred: $("#feed-starred").checked,
    ai_only: $("#feed-ai").checked,
    min_score: simple() ? 0 : $("#feed-score").value || 0,
    sort: $("#feed-sort").value,
    q: $("#feed-q").value,
    limit: 60,
    offset: feedOffset,
  });
  if ($("#feed-filter").value) p.set("filter_id", $("#feed-filter").value);
  const r = await api("/api/items?" + p);
  const html = r.items.map(card).join("");
  if (append) $("#feed").insertAdjacentHTML("beforeend", html);
  else $("#feed").innerHTML = html || `<div class="empty">Пока пусто. ${FILTERS.length ? "Дождитесь следующей проверки или расширьте лимит цены." : "Вставьте ссылку на категорию Vinted в поле выше."}</div>`;
  feedOffset += r.items.length;
  $("#feed-count").textContent = `${r.total} шт.`;
  $("#feed-more").style.display = feedOffset < r.total ? "" : "none";
}
["#feed-filter", "#feed-deals", "#feed-starred", "#feed-ai", "#feed-score", "#feed-sort"].forEach((s) => $(s).addEventListener("change", () => loadFeed()));
let qTimer;
$("#feed-q").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => loadFeed(), 300); });
$("#feed-more").addEventListener("click", () => loadFeed(true));
$("#feed").addEventListener("click", async (e) => {
  const star = e.target.closest("[data-star]");
  if (star) {
    e.stopPropagation();
    const on = star.textContent.trim() !== "★";
    await api(`/api/items/${star.dataset.star}`, { method: "POST", body: { starred: on } });
    star.textContent = on ? "★" : "☆";
    return;
  }
  const c = e.target.closest(".item");
  if (!c) return;
  if (simple()) window.open(c.dataset.url, "_blank", "noopener");
  else openItem(c.dataset.id);
});

/* ---------------- item detail ---------------- */
async function openItem(id) {
  const d = await api("/api/items/" + id);
  const it = d.item;
  const cs = d.comparables_stats;
  const hist = d.price_history.length > 1 ? d.price_history.map((h) => `${money(h.price)} (${new Date(h.ts * 1000).toLocaleString()})`).join(" → ") : "не менялась";
  $("#item-body").innerHTML = `
    <div class="detail">
      <div>${it.photo ? `<img src="${esc(it.photo)}" alt="">` : `<div class="noimg"></div>`}
        <p><a href="${esc(it.url)}" target="_blank" rel="noopener">Открыть на Vinted ↗</a></p>
        <p class="muted">Продавец: ${esc(it.seller)}<br>❤ ${it.favourites} · 👁 ${it.views}<br>Найдено ${ago(it.first_seen)}<br>Фильтр: ${esc(it.filter_name)}</p>
        <div class="row"><button id="d-star">${it.starred ? "★ В избранном" : "☆ В избранное"}</button><button id="d-hide" class="ghost">Скрыть</button></div>
      </div>
      <div>
        <h3 style="margin-top:0">${esc(it.title)}</h3>
        <p class="muted">${esc(it.brand || "без бренда")} · ${esc(it.size)} · ${esc(it.status)}</p>
        <table class="calc">
          <tr><td>Цена</td><td>${money(it.price)}</td></tr>
          <tr><td>+ защита покупателя и доставка</td><td>${money(it.cost != null ? it.cost - it.price : null)}</td></tr>
          <tr class="sum"><td>Себестоимость</td><td>${money(it.cost)}</td></tr>
          <tr><td>Рыночная цена (медиана, ${it.ref_n} шт., ${LEVEL[it.ref_level] || "—"})</td><td>${money(it.ref_price)}</td></tr>
          <tr><td>Ожидаемая цена продажи</td><td>${money(it.expected_sale)}</td></tr>
          <tr class="sum"><td>Профит / ROI</td><td class="${sign(it.profit)}">${it.profit >= 0 ? "+" : ""}${money(it.profit)} / ${pct(it.roi)}</td></tr>
          <tr><td>Скидка к рынку</td><td>${pct(it.discount)}</td></tr>
          <tr><td>Score</td><td>${Math.round(it.score || 0)} / 100 ${it.is_deal ? '<b class="good">· СДЕЛКА</b>' : ""}</td></tr>
          <tr><td>История цены</td><td style="font-size:12px">${esc(hist)}</td></tr>
        </table>
        <h4>Сравнимые объявления того же бренда (${cs.n || 0})</h4>
        ${cs.n ? `<p class="muted mono">медиана ${money(cs.median)} · Q1 ${money(cs.q1)} · Q3 ${money(cs.q3)} · мин ${money(cs.min)} · макс ${money(cs.max)}</p>
          ${strip(d.comparables.map((c) => c.price), it.price, it.ref_price)}` : '<p class="muted">нет данных</p>'}
        <div class="mini">${d.comparables.slice(0, 15).map((c) => `<a href="${esc(c.url)}" target="_blank" rel="noopener"><div class="t" style="background-image:url('${esc(c.photo)}')"></div><b>${money(c.price)}</b> ${esc(c.status)}<br><span class="muted">${esc(c.size)}</span></a>`).join("")}</div>
        ${d.seller_items.length ? `<h4>Другие вещи продавца, попавшие в фильтры (${d.seller_items.length})</h4><p class="muted">${d.seller_items.map((s) => `${esc(s.title)} — ${money(s.price)}`).join("<br>")}</p>` : ""}
      </div>
    </div>`;
  $("#d-star").onclick = async () => { await api(`/api/items/${id}`, { method: "POST", body: { starred: !it.starred } }); openItem(id); loadFeed(); };
  $("#d-hide").onclick = async () => { await api(`/api/items/${id}`, { method: "POST", body: { hidden: true } }); $("#item-dlg").close(); loadFeed(); };
  if (!$("#item-dlg").open) $("#item-dlg").showModal();
}

/* price strip: dots of comparable prices, marker for the item and the reference */
function strip(prices, mark, ref) {
  if (!prices.length) return "";
  const all = [...prices, mark, ref].filter((x) => x != null);
  const lo = Math.min(...all), hi = Math.max(...all), W = 560, H = 46;
  const x = (v) => 10 + ((v - lo) / (hi - lo || 1)) * (W - 20);
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
    <line x1="10" x2="${W - 10}" y1="22" y2="22" stroke="#2a2f3a"/>
    ${prices.map((p) => `<circle cx="${x(p)}" cy="22" r="4" fill="#8b93a3" opacity=".55"><title>${money(p)}</title></circle>`).join("")}
    ${ref != null ? `<line x1="${x(ref)}" x2="${x(ref)}" y1="8" y2="36" stroke="#f2b84b" stroke-width="2"/><text x="${x(ref)}" y="46" text-anchor="middle">рынок ${money(ref, 0)}</text>` : ""}
    <circle cx="${x(mark)}" cy="22" r="7" fill="#19b4a5"/><text x="${x(mark)}" y="8" text-anchor="middle">эта ${money(mark, 0)}</text>
  </svg>`;
}

/* ---------------- monitors ---------------- */
function renderMonitors() {
  const box = $("#monitors");
  if (box.contains(document.activeElement) && document.activeElement.matches("input:not([type=checkbox]), select")) return; // do not disturb typing
  box.innerHTML = FILTERS.map((f) => `<div class="mon ${f.enabled ? "" : "off"}" data-id="${f.id}">
    <input type="checkbox" data-k="enabled" ${f.enabled ? "checked" : ""} title="Включить или поставить на паузу" aria-label="Мониторинг включён">
    <input class="name" data-k="name" value="${esc(f.name)}" title="Нажмите, чтобы переименовать" aria-label="Название">
    <select data-k="sort_mode" aria-label="Что брать с Vinted" title="По релевантности — как на сайте по умолчанию, меньше мусора. Новые — всё подряд по времени.">${[["relevance", "по релевантности"], ["new", "новые"], ["both", "и то и другое"]].map(([v, t]) => `<option value="${v}" ${f.sort_mode === v ? "selected" : ""}>${t}</option>`).join("")}</select>
    <span class="limits">от <input type="number" min="0" step="any" data-k="show_from" value="${f.show_from ?? ""}" aria-label="Цена от"> до <input type="number" min="0" step="any" data-k="show_to" value="${f.show_to ?? ""}" aria-label="Цена до"> €</span>
    <span class="info">${!f.enabled ? "на паузе" : f.last_run ? `проверено ${ago(f.last_run)}` : "первая проверка…"} · собрано ${f.total_items}${f.ai_prompt ? `<br>ИИ: проверено ${f.ai_checked}, подошло ${f.ai_yes}, возможно ${f.ai_maybe}${f.ai_queue ? `, в очереди ${f.ai_queue}` : ""}` : ""}</span>
    <button class="small ${f.ai_prompt ? "on" : "ghost"}" data-ai title="Отбор с помощью ИИ">ИИ</button>
    <button class="small ghost" data-del title="Удалить" aria-label="Удалить">✕</button>
    ${f.last_error ? `<div class="err">${esc(f.last_error)}</div>` : ""}
  </div>`).join("");
}
async function patchMonitor(input) {
  const id = input.closest(".mon").dataset.id, k = input.dataset.k;
  if (!input.validity.valid) return;
  const v = input.type === "checkbox" ? input.checked : input.type === "number" ? (input.value === "" ? null : Number(input.value)) : input.value.trim();
  if (input.tagName === "SELECT") input.blur(); // let the row refresh
  try {
    await api("/api/monitors/" + id, { method: "PATCH", body: { [k]: v } });
    $("#mon-note").textContent = "";
    await loadFilters();
    await loadFeed();
  } catch (e) { $("#mon-note").textContent = "Не удалось сохранить: " + e.message; }
}
const monTimers = new Map();
$("#monitors").addEventListener("input", (e) => {
  const i = e.target;
  clearTimeout(monTimers.get(i));
  monTimers.set(i, setTimeout(() => { monTimers.delete(i); patchMonitor(i); }, i.type === "checkbox" || i.tagName === "SELECT" ? 0 : 500));
});
$("#monitors").addEventListener("click", async (e) => {
  if (e.target.closest("[data-ai]")) return openAI(FILTERS.find((x) => x.id == e.target.closest(".mon").dataset.id));
  if (!e.target.closest("[data-del]")) return;
  const f = FILTERS.find((x) => x.id == e.target.closest(".mon").dataset.id);
  if (!confirm(`Удалить «${f.name}» вместе с собранными объявлениями?`)) return;
  await api("/api/filters/" + f.id, { method: "DELETE" });
  await loadFilters();
  loadFeed();
});
let aiFor = null;
function openAI(f) {
  aiFor = f.id;
  $("#ai-name").textContent = f.name;
  $("#ai-text").value = f.ai_prompt || FILTERS.findLast((x) => x.ai_prompt)?.ai_prompt || ""; // offer the last request
  $("#ai-dlg").returnValue = "";
  $("#ai-dlg").showModal();
  $("#ai-text").focus();
}
$("#ai-dlg").addEventListener("close", async () => {
  if ($("#ai-dlg").returnValue !== "ok") return;
  try {
    await api("/api/monitors/" + aiFor, { method: "PATCH", body: { ai_prompt: $("#ai-text").value } });
    await loadFilters();
    loadStatus();
  } catch (e) { $("#mon-note").textContent = "Не удалось сохранить: " + e.message; }
});
$("#mon-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#mon-add"), note = $("#mon-note");
  btn.disabled = true;
  note.textContent = "Добавляю…";
  try {
    let m;
    for (const url of $("#mon-url").value.split(/\s+(?=https?:\/\/)/)) m = await api("/api/monitors", { method: "POST", body: { url } }); // several links at once
    $("#mon-url").value = "";
    note.textContent = m.note || "";
    await loadFilters();
    // show the first batch as soon as it is there
    for (let i = 0; i < 120; i++) {
      if (i && i % 4 === 0) loadFeed();
      await new Promise((r) => setTimeout(r, 1500));
      await loadFilters();
      loadStatus();
      const f = FILTERS.find((x) => x.id === m.id);
      if (!f || f.last_run) break;
      btn.disabled = false;
    }
    loadFeed();
    loadStatus();
  } catch (err) { note.textContent = err.message; }
  finally { btn.disabled = false; }
});

/* ---------------- filters ---------------- */
async function loadFilters() {
  FILTERS = await api("/api/filters");
  const sel = (id, all) => {
    const el = $(id), cur = el.value;
    el.innerHTML = (all ? `<option value="">Все мониторинги</option>` : "") + FILTERS.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("");
    if ([...el.options].some((o) => o.value === cur)) el.value = cur;
  };
  sel("#feed-filter", true);
  sel("#an-filter", false);
  renderMonitors();
  $("#filters-table tbody").innerHTML = FILTERS.length ? FILTERS.map((f) => {
    const params = [
      f.search_text && `«${esc(f.search_text)}»`,
      f.catalog_ids && `кат: ${esc(f.catalog_ids)}`,
      f.brand_ids && `бренды: ${esc(f.brand_ids)}`,
      (f.price_from || f.price_to) && `${f.price_from ?? 0}–${f.price_to ?? "∞"} €`,
      (f.show_from != null || f.show_to != null) && `в ленте ${f.show_from ?? 0}–${f.show_to ?? "∞"} €`,
      f.status_ids && f.status_ids.split(",").map((s) => META.statuses[s] || s).join("/"),
      f.exclude_words && `−${esc(f.exclude_words)}`,
      f.extra_params && `+ ${esc(f.extra_params)}`,
    ].filter(Boolean).join(" · ");
    return `<tr>
      <td><b>${esc(f.name)}</b><br><span class="muted">vinted.${esc(f.domain)} ${f.enabled ? "" : "· <span class='warn'>выключен</span>"}</span></td>
      <td>${params || '<span class="muted">без ограничений</span>'}<br><span class="muted">профит ≥ ${f.min_profit} € · скидка ≥ ${Math.round(f.min_discount * 100)}%</span></td>
      <td class="num">${f.interval_sec} с</td>
      <td class="num">${f.items_24h}</td>
      <td class="num good">${f.deals_24h}</td>
      <td>${ago(f.last_run)} <span class="muted">(${f.last_count})</span>${f.last_error ? `<div class="err">${esc(f.last_error)}</div>` : ""}</td>
      <td class="actions"><button class="small" data-act="scan" data-id="${f.id}">Скан</button><button class="small" data-act="edit" data-id="${f.id}">Изм.</button><button class="small ghost" data-act="del" data-id="${f.id}">✕</button></td>
    </tr>`;
  }).join("") : `<tr><td colspan="7" class="empty">Фильтров пока нет</td></tr>`;
}
$("#filters-table").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const f = FILTERS.find((x) => x.id == b.dataset.id);
  if (b.dataset.act === "edit") openFilter(f);
  if (b.dataset.act === "del" && confirm(`Удалить «${f.name}» вместе с собранными объявлениями?`)) { await api("/api/filters/" + f.id, { method: "DELETE" }); loadFilters(); }
  if (b.dataset.act === "scan") { b.disabled = true; b.textContent = "…"; try { await api(`/api/filters/${f.id}/scan`, { method: "POST" }); } finally { loadFilters(); loadFeed(); } }
});

const DEFAULTS = { domain: "lt", interval_sec: 120, min_profit: 5, min_discount: 0.25, shipping_cost: 3.5, resale_discount: 0.05, min_samples: 10, window_days: 14, enabled: true, notify: true };
let editingId = null;
function fillForm(f) {
  const form = $("#filter-form");
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.name === "min_discount_pct") el.value = f.min_discount != null ? Math.round(f.min_discount * 100) : "";
    else if (el.name === "resale_discount_pct") el.value = f.resale_discount != null ? Math.round(f.resale_discount * 100) : "";
    else if (el.type === "checkbox") el.checked = !!f[el.name];
    else if (el.name in f) el.value = f[el.name] ?? "";
  }
  const on = new Set(String(f.status_ids || "").split(",").filter(Boolean));
  $$("#f-statuses .chip").forEach((c) => c.classList.toggle("on", on.has(c.dataset.v)));
}
function openFilter(f) {
  editingId = f?.id || null;
  $("#filter-dlg-title").textContent = f?.id ? "Редактировать фильтр" : "Новый фильтр";
  $("#filter-form").reset();
  $("#f-url").value = "";
  $("#f-note").textContent = "";
  fillForm({ ...DEFAULTS, name: "", search_text: "", catalog_ids: "", brand_ids: "", size_ids: "", status_ids: "", price_from: "", price_to: "", include_words: "", exclude_words: "", extra_params: "", ...(f || {}) });
  $("#filter-dlg").showModal();
}
$("#new-filter").onclick = () => openFilter(null);
$("#f-statuses").addEventListener("click", (e) => { const c = e.target.closest(".chip"); if (c) c.classList.toggle("on"); });
$("#f-parse").onclick = async () => {
  try {
    $("#f-note").textContent = "Загружаю…";
    const p = await api("/api/parse-url", { method: "POST", body: { url: $("#f-url").value } });
    $("#f-note").textContent = p.note || "";
    const form = $("#filter-form");
    if (!form.elements.name.value) p.name = p.name_hint || p.search_text || "Фильтр " + (FILTERS.length + 1);
    delete p.note; delete p.name_hint;
    fillForm({ ...Object.fromEntries([...form.elements].filter((e) => e.name).map((e) => [e.name, e.type === "checkbox" ? e.checked : e.value])),
      min_discount: form.elements.min_discount_pct.value / 100, resale_discount: form.elements.resale_discount_pct.value / 100, ...p });
  } catch (e) { $("#f-note").textContent = "Не удалось разобрать ссылку: " + e.message; }
};
$("#filter-form").addEventListener("submit", async (e) => {
  if (e.submitter?.value !== "ok") return;
  e.preventDefault();
  const form = e.target;
  const num = (v) => (v === "" ? null : Number(v));
  const g = (n) => form.elements[n].value;
  const body = {
    name: g("name"), domain: g("domain"), search_text: g("search_text"), catalog_ids: g("catalog_ids"),
    brand_ids: g("brand_ids"), size_ids: g("size_ids"),
    status_ids: $$("#f-statuses .chip.on").map((c) => c.dataset.v).join(","),
    price_from: num(g("price_from")), price_to: num(g("price_to")),
    include_words: g("include_words"), exclude_words: g("exclude_words"), extra_params: g("extra_params").trim(),
    interval_sec: Math.max(30, Number(g("interval_sec")) || 120),
    min_profit: Number(g("min_profit")) || 0, min_discount: (Number(g("min_discount_pct")) || 0) / 100,
    shipping_cost: Number(g("shipping_cost")) || 0, resale_discount: (Number(g("resale_discount_pct")) || 0) / 100,
    min_samples: Number(g("min_samples")) || 10, window_days: Number(g("window_days")) || 14,
    enabled: form.elements.enabled.checked, notify: form.elements.notify.checked,
  };
  try {
    await api(editingId ? "/api/filters/" + editingId : "/api/filters", { method: editingId ? "PUT" : "POST", body });
    $("#filter-dlg").close();
    loadFilters();
    setTimeout(() => { loadFilters(); loadFeed(); }, 2500);
  } catch (err) { alert(err.message); }
});

/* ---------------- analytics ---------------- */
function bars(data, { label, value, height = 160, fmtLabel = (x) => x, every = 4, title }) {
  if (!data.length) return '<p class="muted">нет данных</p>';
  const W = 640, H = height, pad = 22, max = Math.max(...data.map(value), 1), bw = (W - 10) / data.length;
  return `<svg viewBox="0 0 ${W} ${H + pad}" width="100%">
    ${data.map((d, i) => {
      const h = (value(d) / max) * (H - 10);
      return `<rect class="bar" x="${5 + i * bw + 1}" y="${H - h}" width="${Math.max(1, bw - 2)}" height="${h}" rx="2"><title>${esc(title ? title(d) : value(d))}</title></rect>
        ${i % every === 0 ? `<text x="${5 + i * bw}" y="${H + 15}">${esc(fmtLabel(label(d)))}</text>` : ""}`;
    }).join("")}
  </svg>`;
}
async function loadAnalytics() {
  if (!FILTERS.length) await loadFilters();
  const fid = $("#an-filter").value;
  if (!fid) { $("#an-body").innerHTML = '<div class="empty">Создайте фильтр, чтобы собрать данные</div>'; return; }
  const a = await api(`/api/analytics/${fid}?days=${$("#an-days").value}`);
  const s = a.stats;
  const table = (rows, name) => `<table class="tbl"><thead><tr><th>${name}</th><th class="num">шт.</th><th class="num">Q1</th><th class="num">медиана</th><th class="num">Q3</th><th class="num">сделок</th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td>${esc(r.key)}</td><td class="num">${r.n}</td><td class="num">${money(r.q1)}</td><td class="num">${money(r.median)}</td><td class="num">${money(r.q3)}</td><td class="num good">${r.deals || ""}</td></tr>`).join("")}</tbody></table>`;
  $("#an-body").innerHTML = s.n ? `
    <div class="stats">
      <div class="stat"><div class="v">${s.n}</div><div class="l">объявлений</div></div>
      <div class="stat"><div class="v">${money(s.median)}</div><div class="l">медиана (без выбросов)</div></div>
      <div class="stat"><div class="v">${money(s.q1)}–${money(s.q3, 0)}</div><div class="l">межквартильный диапазон</div></div>
      <div class="stat"><div class="v">${money(s.mean)}</div><div class="l">среднее</div></div>
      <div class="stat"><div class="v">${money(s.min, 0)} / ${money(s.max, 0)}</div><div class="l">мин / макс</div></div>
      <div class="stat"><div class="v good">${a.deals}</div><div class="l">сделок найдено</div></div>
    </div>
    <div class="two">
      <div class="card"><h3>Распределение цен</h3>${bars(a.histogram, { label: (d) => d.from, value: (d) => d.count, fmtLabel: (v) => money(v, 0), title: (d) => `${money(d.from)}–${money(d.to)}: ${d.count} шт.` })}</div>
      <div class="card"><h3>Новые объявления по часам (48 ч) — скорость предложения</h3>${bars(a.flow, { label: (d) => d.hours_ago, value: (d) => d.count, every: 6, fmtLabel: (v) => (v ? "−" + v + "ч" : "сейчас"), title: (d) => `${d.hours_ago} ч назад: ${d.count}` })}</div>
    </div>
    <div class="two">
      <div class="card"><h3>Бренды</h3>${table(a.brands, "Бренд")}</div>
      <div class="card"><h3>Состояние</h3>${table(a.statuses, "Состояние")}
        <h3 style="margin-top:18px">Последние сканы</h3>
        <table class="tbl"><thead><tr><th>Когда</th><th class="num">получено</th><th class="num">новых</th><th class="num">сделок (48ч)</th><th class="num">сек</th></tr></thead><tbody>
        ${a.scans.map((r) => `<tr><td>${ago(r.ts)}${r.error ? `<div class="err">${esc(r.error)}</div>` : ""}</td><td class="num">${r.fetched}</td><td class="num">${r.new}</td><td class="num">${r.deals}</td><td class="num">${r.duration}</td></tr>`).join("")}</tbody></table>
      </div>
    </div>` : '<div class="empty">Данных пока нет — дождитесь первого скана</div>';
}
$("#an-filter").onchange = loadAnalytics;
$("#an-days").onchange = loadAnalytics;

/* ---------------- probe ---------------- */
let lastProbe = null;
$("#probe-go").onclick = async () => {
  const btn = $("#probe-go");
  btn.disabled = true; btn.textContent = "Загружаю…";
  try {
    const r = await api("/api/probe", { method: "POST", body: { url: $("#probe-url").value, pages: Number($("#probe-pages").value) } });
    lastProbe = r;
    const s = r.stats;
    $("#probe-body").innerHTML = (r.note ? `<div class="card note-card">${esc(r.note)}</div>` : "") + (s.n ? `
      <div class="stats">
        <div class="stat"><div class="v">${s.n}</div><div class="l">объявлений</div></div>
        <div class="stat"><div class="v">${money(s.median)}</div><div class="l">медиана</div></div>
        <div class="stat"><div class="v">${money(s.q1)}–${money(s.q3, 0)}</div><div class="l">Q1–Q3</div></div>
        <div class="stat"><div class="v">${money(s.min, 0)} / ${money(s.max, 0)}</div><div class="l">мин / макс</div></div>
      </div>
      <div class="two">
        <div class="card"><h3>Медианы по брендам</h3><table class="tbl"><thead><tr><th>Бренд</th><th class="num">шт.</th><th class="num">Q1</th><th class="num">медиана</th><th class="num">Q3</th></tr></thead><tbody>
          ${r.brands.map((b) => `<tr><td>${esc(b.key)}</td><td class="num">${b.n}</td><td class="num">${money(b.q1)}</td><td class="num">${money(b.median)}</td><td class="num">${money(b.q3)}</td></tr>`).join("")}</tbody></table></div>
        <div class="card"><h3>Дешевле всего относительно рынка</h3><table class="tbl"><thead><tr><th>Объявление</th><th class="num">цена</th><th class="num">рынок</th><th class="num">скидка</th></tr></thead><tbody>
          ${r.items.slice(0, 25).map((i) => `<tr><td><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a><br><span class="muted">${esc(i.status)} · ${esc(i.size)}</span></td><td class="num">${money(i.price)}</td><td class="num">${money(i.ref_price)}</td><td class="num ${sign(i.discount)}">${pct(i.discount)}</td></tr>`).join("")}</tbody></table></div>
      </div>` : '<div class="empty">Ничего не найдено</div>');
  } catch (e) {
    $("#probe-body").innerHTML = `<div class="card err">Ошибка: ${esc(e.message)}</div>`;
  } finally { btn.disabled = false; btn.textContent = "Анализ"; }
};
$("#probe-save").onclick = async () => {
  if (!$("#probe-url").value) return alert("Вставьте ссылку");
  let p;
  try { p = await api("/api/parse-url", { method: "POST", body: { url: $("#probe-url").value } }); }
  catch (e) { return alert(e.message); }
  const note = p.note; const name = p.name_hint || p.search_text || "Новый фильтр";
  delete p.note; delete p.name_hint;
  openFilter({ ...DEFAULTS, ...p, name });
  $("#f-note").textContent = note || "";
};

/* ---------------- settings ---------------- */
async function loadSettings() {
  const s = await api("/api/settings");
  $("#s-token").value = s.tg_token; $("#s-chat").value = s.tg_chat_id; $("#s-minscore").value = s.tg_min_score || 0;
  $("#s-aimodel").value = s.ai_model; $("#s-aidaily").value = s.ai_daily || 1000;
}
$("#s-save").onclick = async () => {
  await api("/api/settings", { method: "POST", body: { tg_token: $("#s-token").value, tg_chat_id: $("#s-chat").value, tg_min_score: $("#s-minscore").value } });
  $("#s-msg").textContent = "Сохранено";
};
$("#s-test").onclick = async () => {
  $("#s-msg").textContent = "Отправляю…";
  const r = await api("/api/settings/test-telegram", { method: "POST" });
  $("#s-msg").textContent = r.ok ? "Отправлено ✔" : "Не удалось — проверьте токен и chat id";
};

$("#s-find").onclick = async () => {
  $("#s-msg").textContent = "Ищу…";
  try {
    await api("/api/settings", { method: "POST", body: { tg_token: $("#s-token").value.trim() } });
    const r = await api("/api/settings/find-chat", { method: "POST" });
    $("#s-chat").value = r.chat_id;
    $("#s-msg").textContent = `Нашёл чат: ${r.name}`;
  } catch (e) { $("#s-msg").textContent = e.message; }
};
const saveAI = () => api("/api/settings", { method: "POST", body: { ai_model: $("#s-aimodel").value.trim(), ai_daily: $("#s-aidaily").value } });
$("#s-aisave").onclick = async () => { await saveAI(); $("#s-aimsg").textContent = "Сохранено"; };
$("#s-aitest").onclick = async () => {
  const b = $("#s-aitest");
  b.disabled = true; $("#s-aimsg").textContent = "Спрашиваю, до минуты…";
  try { await saveAI(); await api("/api/settings/test-ai", { method: "POST" }); $("#s-aimsg").textContent = "Работает ✔"; loadStatus(); }
  catch (e) { $("#s-aimsg").textContent = e.message; }
  finally { b.disabled = false; }
};

/* ---------------- init ---------------- */
(async function init() {
  META = await api("/api/meta");
  DEFAULTS.domain = META.default_domain || "lt";
  $("select[name=domain]").innerHTML = META.domains.map((d) => `<option>${d}</option>`).join("");
  $("#f-statuses").innerHTML = Object.entries(META.statuses).map(([k, v]) => `<span class="chip" data-v="${k}">${v}</span>`).join("");
  await loadFilters();
  await loadFeed();
  loadStatus();
  const tab = location.hash.slice(1);
  if (tab) $(simple() ? `nav button:not(.adv)[data-tab="${tab}"]` : `nav button[data-tab="${tab}"]`)?.click();
  setInterval(() => {
    loadStatus();
    loadFilters();
    if ($("#tab-feed").classList.contains("active") && !$("#item-dlg").open && feedOffset <= 60) loadFeed();
  }, 15000);
})();
