"use strict";
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];

/* Hinweis nach einer Aktion */
const flash = document.cookie.match(/(?:^|; )sk_flash="?([^;"]*)/);
if (flash) {
  document.cookie = "sk_flash=; max-age=0; path=/";
  const t = document.createElement("div");
  t.id = "toast"; t.setAttribute("role", "status"); t.textContent = decodeURIComponent(flash[1]);
  document.body.append(t); setTimeout(() => t.remove(), 5000);
}

/* Formulare per fetch senden: Bei einem Fehler bleiben alle Eingaben stehen */
let changed = false;
document.addEventListener("submit", async e => {
  const f = e.target;
  if (f.method !== "post") return;
  e.preventDefault();
  const btn = e.submitter;
  if (btn?.dataset.confirm && !confirm(btn.dataset.confirm.replace("{n}", $$("[name=id]:checked", f).length))) return;
  const data = new FormData(f);
  if (btn?.name) data.set(btn.name, btn.value);
  const all = $$("button", f); all.forEach(b => b.disabled = true);
  let msg = "Keine Verbindung zum Server. Bitte noch einmal versuchen.";
  try {
    const url = btn?.getAttribute("formaction") || f.getAttribute("action");
    const r = await fetch(url, {method: "POST", body: data, headers: {Accept: "application/json"}});
    if (r.ok) { changed = false; r.url === location.href.split("#")[0] ? location.reload() : location.assign(r.url); return; }
    msg = (await r.json().catch(() => ({}))).error || "Auf dem Server ist ein Fehler aufgetreten. Einzelheiten stehen im Protokoll des Dienstes.";
  } catch {}
  all.forEach(b => b.disabled = false);
  let box = $(".error", f);
  if (!box) { box = document.createElement("p"); box.className = "error"; box.setAttribute("role", "alert"); f.prepend(box); }
  box.textContent = msg; box.scrollIntoView({block: "center"});
});

/* Warnung bei ungespeicherten Änderungen */
$$("form[data-guard]").forEach(f => f.addEventListener("input", () => changed = true));
addEventListener("beforeunload", e => { if (changed) e.preventDefault(); });

$("#more")?.addEventListener("click", e => {
  const open = $(".box").classList.toggle("open"); e.currentTarget.setAttribute("aria-expanded", open);
});

/* Positionen im Dokument */
const num = t => { t = t.replace(/[\s€]/g, ""); if (t.includes(",")) t = t.replace(/\./g, "").replace(",", "."); else if (/^-?[1-9]\d{0,2}(\.\d{3})+$/.test(t)) t = t.replace(/\./g, ""); return Number(t) || 0; };
const eur = c => (c / 100).toLocaleString("de-DE", {style: "currency", currency: "EUR"});
const lines = $(".lines");
if (lines) {
  const round = x => Math.sign(x) * Math.round(Math.abs(x) + 1e-7);
  const sum = () => {
    let total = 0;
    $$(".line", lines).forEach(l => {
      const v = round(num($("[name=l_qty]", l).value) * Math.round(num($("[name=l_price]", l).value) * 100));
      $("output", l).textContent = eur(v); total += v;
    });
    $("#total").textContent = eur(total);
  };
  const add = () => { lines.append($("#line").content.cloneNode(true)); sum(); return lines.lastElementChild; };
  $("#add").addEventListener("click", () => $("input", add()).focus());
  lines.addEventListener("input", sum);
  lines.addEventListener("click", e => { if (e.target.closest(".x")) { e.target.closest(".line").remove(); changed = true; sum(); } });
  $("#article")?.addEventListener("change", e => {
    const o = e.target.selectedOptions[0]; if (!o.value) return;
    const l = $$(".line", lines).find(x => !$("[name=l_name]", x).value && !$("[name=l_price]", x).value) || add();
    $("[name=l_name]", l).value = o.dataset.name; $("[name=l_desc]", l).value = o.dataset.desc;
    $("[name=l_price]", l).value = o.dataset.price; $("[name=l_unit]", l).value = o.dataset.unit;
    e.target.value = ""; changed = true; sum();
  });
  const contact = $("[name=contact_id]"), project = $("[name=project_id]");
  const filter = () => $$("option[data-c]", project).forEach(o => { o.hidden = o.dataset.c !== contact.value; if (o.hidden && o.selected) project.value = ""; });
  contact.addEventListener("change", filter); filter();
  if (!lines.children.length) add(); sum();
}

/* Belege: Ablegen, Kategorie-Vorschlag, passende Felder */
$$(".drop").forEach(d => {
  const input = $("input", d);
  input.addEventListener("change", () => input.files.length && d.closest("form").requestSubmit());
  ["dragover", "dragleave", "drop"].forEach(n => d.addEventListener(n, e => { e.preventDefault(); d.classList.toggle("over", n === "dragover"); }));
  d.addEventListener("drop", e => { input.files = e.dataTransfer.files; input.dispatchEvent(new Event("change")); });
});
const cat = $("#category");
if (cat) {
  const kind = $("[name=kind]"), last = JSON.parse(cat.dataset.last);
  const show = () => {
    $("#hint").textContent = cat.selectedOptions[0]?.dataset.hint || "";
    $("#useful").hidden = cat.value !== "anlage" || kind.value === "einnahme";
    $("#catbox").hidden = kind.value === "einnahme";
  };
  cat.addEventListener("change", show); kind.addEventListener("change", show);
  $("[name=supplier]").addEventListener("change", e => { if (!cat.value && last[e.target.value]) { cat.value = last[e.target.value]; show(); } });
  show();
}
$$("[data-today]").forEach(b => b.addEventListener("click", () => { $(b.dataset.today).value = b.value; changed = true; }));

/* Kontakte markieren */
const bulk = $("#bulk");
if (bulk && $("#all")) {
  const boxes = $$("[name=id]", bulk), all = $("#all");
  const count = () => {
    const n = boxes.filter(b => b.checked).length;
    $("#picked").textContent = n; $(".bulkbar").hidden = !n;
    all.checked = n === boxes.length; all.indeterminate = n > 0 && n < boxes.length;
  };
  all.addEventListener("change", () => { boxes.forEach(b => b.checked = all.checked); count(); });
  bulk.addEventListener("change", e => { if (e.target.name === "id") count(); });
  count();
}

/* Laufende Stoppuhr */
$$("[data-since]").forEach(el => {
  const t0 = Date.now() - Number(el.dataset.since) * 1000;
  const tick = () => { const s = Math.max(0, Math.floor((Date.now() - t0) / 1000)); el.textContent = `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
  tick(); setInterval(tick, 1000);
});
