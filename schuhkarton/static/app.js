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

/* Auf schmalen Bildschirmen den aktiven Punkt ins Bild holen */
const sub = $(".subnav [aria-current]");
if (sub && innerWidth < 768) $(".subnav").scrollLeft = sub.offsetLeft - 60;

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

/* Farbschema: sofort zeigen, gespeichert wird erst mit dem Knopf */
$("#look")?.addEventListener("input", e => {
  const f = e.currentTarget, root = document.documentElement, t = f.theme.value;
  root.dataset.theme = t; root.dataset.mode = f.mode.value; $("#own").hidden = t !== "eigen";
  const own = {"--lbox": f.box.value, "--dbox": f.box.value, "--laccent": f.accent.value, "--daccent": f.accent.value};
  for (const [k, v] of Object.entries(own)) t === "eigen" ? root.style.setProperty(k, v) : root.style.removeProperty(k);
  if (t === "eigen") {
    const [r, g, b] = [1, 3, 5].map(i => parseInt(f.box.value.slice(i, i + 2), 16));
    const on = r * .3 + g * .59 + b * .11 > 140 ? "#101619" : "#ffffff";
    root.style.setProperty("--lonbox", on); root.style.setProperty("--donbox", on);
  } else ["--lonbox", "--donbox"].forEach(k => root.style.removeProperty(k));
});

/* Formular-Editor */
const des = $("#designer");
if (des) {
  const m = JSON.parse(des.dataset.model), lay = m.layout, list = $("#blocks"), pick = $("#addblock");
  let timer, run = 0, drag = null;
  const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  const refresh = () => {
    des.elements.layout.value = JSON.stringify(lay); clearTimeout(timer);
    timer = setTimeout(async () => {
      const id = ++run, box = $("#preview"), err = $("#perr"), data = new FormData(des);
      if ($("#level")) data.set("level", $("#level").value);
      box.classList.add("busy");
      try {
        const r = await fetch("/formulare/vorschau/" + des.dataset.key, {method: "POST", body: data, headers: {Accept: "application/json"}});
        const j = await r.json();
        if (id !== run) return;
        err.hidden = r.ok; err.textContent = j.error || "";
        if (r.ok) box.replaceChildren(...j.pages.map((src, i) => el("img", {src, alt: `Seite ${i + 1}`})));
      } catch { if (id === run) { err.hidden = false; err.textContent = "Die Vorschau konnte nicht geladen werden."; } }
      if (id === run) box.classList.remove("busy");
    }, 450);
  };
  const touch = () => { changed = true; refresh(); };
  const input = (label, get, set, area) => {
    const i = el(area ? "textarea" : "input", {value: get || ""}); i.addEventListener("input", () => { set(i.value); touch(); });
    return el("label", {}, label, i);
  };
  const check = (label, on, set) => {
    const i = el("input", {type: "checkbox", checked: on}); i.addEventListener("change", () => { set(i.checked); touch(); });
    return el("label", {}, i, label);
  };
  const body = b => {
    const o = [];
    if (b.type === "titel" && des.dataset.key !== "storno") o.push(input("Überschrift, leer für den Namen des Formulars", b.text, v => b.text = v));
    if (b.type === "text") o.push(input("Text", b.text, v => b.text = v, true), el("div", {className: "checks"}, check("Fett", b.bold, v => b.bold = v), check("Klein", b.small, v => b.small = v)));
    if (b.type === "positionen") o.push(el("div", {className: "checks"}, ...Object.entries(m.columns).filter(([k]) => !m.fixedCols || k === "pos").map(([k, t]) =>
      check(t, b.cols.includes(k), on => b.cols = on ? [...b.cols, k] : b.cols.filter(c => c !== k)))));
    if (b.type === "feld") {
      const s = el("select", {}, ...Object.entries(m.kinds).map(([k, t]) => el("option", {value: k, textContent: t, selected: k === b.kind})));
      s.addEventListener("change", () => { b.kind = s.value; touch(); });
      o.push(input("Bezeichnung", b.label, v => b.label = v), el("label", {}, "Art", s));
    }
    if (b.type === "unterschrift") o.push(input("Links", b.left, v => b.left = v), input("Rechts", b.right, v => b.right = v));
    if (b.type === "abstand") o.push(input("Höhe in mm", String(b.mm), v => b.mm = Number(v) || 10));
    if (b.type === "mahntext") ["Zahlungserinnerung", "1. Mahnung", "2. Mahnung"].forEach((t, i) => o.push(input(t, b.texts[i], v => b.texts[i] = v, true)));
    return o;
  };
  const move = (from, to) => { if (to < 0 || to >= lay.blocks.length) return; lay.blocks.splice(to, 0, lay.blocks.splice(from, 1)[0]); draw(); touch(); };
  const draw = () => {
    list.replaceChildren(...lay.blocks.map((b, i) => {
      const def = m.blocks[b.type], btn = (t, label, fn, off) => { const x = el("button", {type: "button", textContent: t, disabled: !!off, title: label}); x.setAttribute("aria-label", `${def.title}: ${label}`); x.addEventListener("click", fn); return x; };
      const name = el("b", {textContent: b.type === "feld" && b.label ? `Feld: ${b.label}` : def.title});
      const li = el("li", {className: "blk"}, el("div", {className: "bar"}, name, btn("↑", "nach oben", () => move(i, i - 1), !i), btn("↓", "nach unten", () => move(i, i + 1), i === lay.blocks.length - 1),
        ...(def.required ? [] : [btn("✕", "entfernen", () => { lay.blocks.splice(i, 1); draw(); touch(); })])));
      const parts = body(b); if (parts.length) li.append(el("div", {className: "body"}, ...parts));
      name.draggable = true;
      name.addEventListener("dragstart", e => { drag = i; li.classList.add("drag"); e.dataTransfer.setData("text/plain", ""); e.dataTransfer.setDragImage(li, 10, 10); });
      name.addEventListener("dragend", () => { drag = null; draw(); });
      li.addEventListener("dragover", e => { if (drag !== null) { e.preventDefault(); li.classList.add("target"); } });
      li.addEventListener("dragleave", () => li.classList.remove("target"));
      li.addEventListener("drop", e => { if (drag === null) return; e.preventDefault(); const from = drag; move(from, from < i ? i - 1 : i); });
      return li;
    }));
    const have = new Set(lay.blocks.map(b => b.type)), free = Object.entries(m.blocks).filter(([t, d]) => d.many || !have.has(t));
    pick.replaceChildren(...free.map(([t, d]) => el("option", {value: t, textContent: d.title})));
  };
  $("#addbtn").addEventListener("click", () => {
    const t = pick.value; if (!t) return;
    const id = () => Math.random().toString(36).slice(2, 10);
    lay.blocks.push({type: t, ...({positionen: {cols: Object.keys(m.columns)}, feld: {id: id(), label: "Neues Feld", kind: "text"}, text: {text: ""}, unterschrift: {left: "Ort, Datum", right: "Unterschrift"}, abstand: {mm: 10}, mahntext: {texts: [...m.mahntext]}}[t] || {})});
    draw(); touch(); list.lastElementChild.querySelector("input,textarea")?.focus();
  });
  const color = $("[data-s=accent]"), own = $("#ownaccent");
  own.checked = !!lay.style.accent; color.value = lay.style.accent || "#0f5c63"; color.hidden = !own.checked;
  own.addEventListener("change", () => { color.hidden = !own.checked; lay.style.accent = own.checked ? color.value : ""; touch(); });
  $$("[data-s]").forEach(i => {
    const k = i.dataset.s, box = i.type === "checkbox";
    if (k !== "accent") box ? i.checked = !!lay.style[k] : i.value = lay.style[k];
    i.addEventListener("input", () => { lay.style[k] = box ? i.checked : i.value; touch(); });
  });
  $("#level")?.addEventListener("change", refresh);
  draw(); refresh();
}

/* Laufende Stoppuhr */
$$("[data-since]").forEach(el => {
  const t0 = Date.now() - Number(el.dataset.since) * 1000;
  const tick = () => { const s = Math.max(0, Math.floor((Date.now() - t0) / 1000)); el.textContent = `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
  tick(); setInterval(tick, 1000);
});

/* Live-Suche: drei passende Treffer schon beim Tippen */
$$("input[data-live]").forEach(inp => {
  const wrap = document.createElement("span"), list = document.createElement("ul");
  wrap.className = "live"; inp.replaceWith(wrap); wrap.append(inp, list);
  list.className = "live-list"; list.id = "live-" + inp.dataset.live; list.setAttribute("role", "listbox"); list.setAttribute("aria-label", "Treffer"); list.hidden = true;
  Object.entries({role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": list.id, autocomplete: "off"}).forEach(([k, v]) => inp.setAttribute(k, v));
  let timer, seq = 0, active = -1;
  const options = () => $$("li[role=option]:not([aria-disabled])", list);
  const close = () => { list.hidden = true; inp.setAttribute("aria-expanded", "false"); inp.removeAttribute("aria-activedescendant"); active = -1; };
  const mark = i => { options().forEach((li, n) => li.setAttribute("aria-selected", n === i)); active = i; inp.setAttribute("aria-activedescendant", `${list.id}-${i}`); };
  inp.addEventListener("input", () => {
    clearTimeout(timer);
    const q = inp.value.trim();
    if (q.length < 2) { seq++; return close(); }
    timer = setTimeout(async () => {
      const n = ++seq; let hits = [];
      try {
        const r = await fetch(`/suche/live?bereich=${encodeURIComponent(inp.dataset.live)}&q=${encodeURIComponent(q)}`, {headers: {Accept: "application/json"}});
        if (r.ok) hits = await r.json();
      } catch { return; }
      if (n !== seq) return;
      list.replaceChildren(...hits.map((h, i) => {
        const li = document.createElement("li"), a = document.createElement("a"), t = document.createElement("b"), m = document.createElement("span"), s = document.createElement("small");
        li.id = `${list.id}-${i}`; li.setAttribute("role", "option"); li.setAttribute("aria-selected", "false");
        a.href = h.url; a.tabIndex = -1; t.textContent = h.title; m.className = "meta"; m.textContent = h.meta; s.textContent = h.sub;
        a.append(t, m); if (h.sub) a.append(s); li.append(a); return li;
      }));
      if (!hits.length) { const li = document.createElement("li"); li.className = "none"; li.setAttribute("role", "option"); li.setAttribute("aria-disabled", "true"); li.textContent = "Nichts gefunden"; list.append(li); }
      list.hidden = false; inp.setAttribute("aria-expanded", "true"); active = -1;
      list.classList.toggle("end", wrap.getBoundingClientRect().left + list.offsetWidth > document.documentElement.clientWidth - 8);
    }, 150);
  });
  inp.addEventListener("keydown", e => {
    const items = options();
    if (e.key === "Escape") return close();
    if (list.hidden || !items.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); mark((active + 1) % items.length); }
    else if (e.key === "ArrowUp") { e.preventDefault(); mark((active - 1 + items.length) % items.length); }
    else if (e.key === "Enter" && active >= 0) { e.preventDefault(); location.assign($("a", items[active]).href); }
  });
  inp.addEventListener("blur", () => setTimeout(close, 200));
});
const openHash = () => { const d = location.hash.length > 1 && document.getElementById(location.hash.slice(1)); if (d && d.tagName === "DETAILS") { d.open = true; d.scrollIntoView({block: "center"}); } };
openHash(); addEventListener("hashchange", openHash);
$$(".hit img").forEach(i => { const hide = () => { i.style.visibility = "hidden"; }; if (i.complete && !i.naturalWidth) hide(); else i.addEventListener("error", hide); });

/* Neue Version auf dem Server: die installierte App bleibt oft tagelang offen, deshalb nachfragen */
(() => {
  const mine = document.querySelector("meta[name=sk-version]")?.content;
  if (!mine) return;
  let shown = false, last = 0;
  const check = async () => {
    if (shown || document.hidden || Date.now() - last < 60000) return;
    last = Date.now();
    try {
      const r = await fetch("/version", {cache: "no-store", headers: {Accept: "application/json"}});
      const v = r.ok && (await r.json()).version;
      if (!v || v === mine) return;
      shown = true;
      const bar = document.createElement("div"), b = document.createElement("button");
      bar.className = "update"; bar.setAttribute("role", "status");
      bar.textContent = `Version ${v} ist da. `; b.textContent = "Jetzt neu laden"; b.className = "primary";
      b.addEventListener("click", () => location.reload()); bar.append(b); document.body.append(bar);
    } catch { /* ohne Netz: beim nächsten Mal */ }
  };
  document.addEventListener("visibilitychange", check); addEventListener("focus", check); setInterval(check, 30 * 60000);
})();

/* Menü einklappen: merkt sich die Wahl je Gerät in einem Cookie, damit nichts springt */
$("#fold")?.addEventListener("click", e => {
  const small = $("#shell").classList.toggle("klein"), b = e.currentTarget;
  document.cookie = `sk_nav=${small ? "klein" : "gross"}; max-age=31536000; path=/; samesite=lax`;
  b.setAttribute("aria-expanded", !small); b.title = small ? "Menü ausklappen" : "Menü einklappen";
});
/* Benutzermenü schließt bei Klick daneben und mit Escape */
document.addEventListener("click", e => $$("details.who[open]").forEach(d => { if (!d.contains(e.target)) d.open = false; }));
document.addEventListener("keydown", e => { if (e.key === "Escape") $$("details.who[open]").forEach(d => { d.open = false; $("summary", d).focus(); }); });
