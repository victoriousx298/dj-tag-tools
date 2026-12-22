// Shared page helpers: top navigation, (i) help popovers, toasts, keyboard sheet.
(function () {
  const PAGES = [["/queue", "Queue", "queue"], ["/", "Track Editor", "bpm"], ["/gigs", "Gigs", "gigs"], ["/tools", "More Tools", "tools"]];
  const SUB = {tools: [["/tools", "Create Spotify Playlist", "playlist"], ["/tools/genres", "Genres Cleanup", "genres"]]};
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function nav() {
    const el = document.querySelector("nav.topnav");
    if (!el) return;
    const cur = el.dataset.page;
    el.innerHTML = `<div class="brand"><b>DJ Tag Tools</b><a href="/setup"${cur === "setup" ? ' class="on"' : ""}>⚙ Setup</a></div>` +
      (cur === "setup" ? "" : `<div class="tabs" role="tablist">${PAGES.map(([h, t, k]) =>
        `<a href="${h}" role="tab" aria-selected="${k === cur}"${k === cur ? ' class="on"' : ""} data-k="${k}">${t}</a>`).join("")}</div>`) +
      (SUB[cur] ? `<div class="subtabs">${SUB[cur].map(([h, t, k]) => `<a href="${h}"${k === el.dataset.sub ? ' class="on" aria-current="page"' : ""}>${t}</a>`).join("")}</div>` : "");
  }
  // a number badge on a tab (e.g. unsaved changes); 0/empty removes it
  function badge(k, n) {
    const a = document.querySelector(`.topnav .tabs a[data-k="${k}"]`);
    if (!a) return;
    let b = a.querySelector(".badge");
    if (!n) { b && b.remove(); return; }
    if (!b) { b = document.createElement("span"); b.className = "badge"; a.appendChild(b); }
    b.textContent = n;
  }

  // (i) buttons: <button class="help" data-help="text">i</button>, or data-help-for="id of hidden element"
  let pop = null, popBtn = null;
  function closePop() { if (pop) { pop.remove(); pop = null; popBtn && popBtn.setAttribute("aria-expanded", "false"); popBtn = null; } }
  document.addEventListener("click", e => {
    const b = e.target.closest(".help");
    if (!b) { if (pop && !e.target.closest(".helppop")) closePop(); return; }
    e.preventDefault(); e.stopPropagation();
    if (popBtn === b) { closePop(); return; }
    closePop();
    pop = document.createElement("div"); pop.className = "helppop"; pop.setAttribute("role", "tooltip");
    const src = b.dataset.helpFor && document.getElementById(b.dataset.helpFor);
    if (src) pop.innerHTML = src.innerHTML; else pop.textContent = b.dataset.help || "";
    document.body.appendChild(pop);
    const r = b.getBoundingClientRect(), w = pop.offsetWidth;
    pop.style.top = (r.bottom + scrollY + 6) + "px";
    pop.style.left = Math.max(8, Math.min(r.left + scrollX - 12, scrollX + innerWidth - w - 12)) + "px";
    popBtn = b; b.setAttribute("aria-expanded", "true");
  }, true);
  document.addEventListener("keydown", e => { if (e.key === "Escape") { closePop(); sheet(false); } });

  // toasts: UI.toast("Saved", {undo: fn, bad: true, ms: 5000})
  function toast(msg, o = {}) {
    let box = document.getElementById("toasts");
    if (!box) { box = document.createElement("div"); box.id = "toasts"; box.setAttribute("aria-live", "polite"); document.body.appendChild(box); }
    const t = document.createElement("div"); t.className = "toast" + (o.bad ? " bad" : "");
    t.innerHTML = `<span>${esc(msg)}</span>`;
    if (o.undo) {
      const u = document.createElement("button"); u.textContent = "Undo";
      u.onclick = () => { t.remove(); o.undo(); }; t.appendChild(u);
    }
    box.appendChild(t);
    setTimeout(() => t.remove(), o.ms || (o.undo ? 7000 : 3000));
  }

  // keyboard sheet: UI.shortcuts([["Space", "Play / pause"], ...]); "?" opens it
  let keys = [];
  function sheet(open) {
    let s = document.getElementById("kbdSheet");
    if (!open) { s && s.classList.remove("open"); return; }
    if (!s) {
      s = document.createElement("div"); s.id = "kbdSheet";
      s.onclick = e => { if (e.target === s) sheet(false); };
      document.body.appendChild(s);
    }
    s.innerHTML = `<div role="dialog" aria-label="Keyboard shortcuts"><h2>Keyboard shortcuts</h2><table>${
      keys.map(([k, d]) => `<tr><td>${k.split(" ").map(x => `<kbd>${esc(x)}</kbd>`).join(" ")}</td><td>${esc(d)}</td></tr>`).join("")
    }</table><p class="muted" style="margin:10px 0 0;font-size:13px">Shortcuts don't work while you type in a field. Esc closes.</p></div>`;
    s.classList.add("open");
  }
  document.addEventListener("keydown", e => {
    if (e.key !== "?" || !keys.length || e.target.closest("input,textarea,select,[contenteditable]")) return;
    e.preventDefault(); sheet(true);
  });

  // remember a few form fields between visits (ids)
  function remember(key, ids) {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(key) || "{}"); } catch (e) {}
    ids.forEach(id => {
      const el = document.getElementById(id); if (!el) return;
      if (id in saved) {
        if (el.type === "checkbox") el.checked = saved[id]; else el.value = saved[id];
        el.dispatchEvent(new Event("change", { bubbles: true }));
      }
      el.addEventListener("change", () => {
        saved[id] = el.type === "checkbox" ? el.checked : el.value;
        try { localStorage.setItem(key, JSON.stringify(saved)); } catch (e) {}
      });
    });
  }

  // one request to the tool's own server: GET without a body, POST with one; throws with a readable message
  const api = async (path, body, lostNote) => {
    let r;
    try {
      r = await fetch(path, body === undefined ? {} : {method: "POST", headers: {"X-DJ-Tools": "1", "Content-Type": "application/json"}, body: JSON.stringify(body)});
    } catch (e) { throw new Error("Lost the connection to DJ Tag Tools (is it still running in Terminal?)." + (lostNote || "")); }
    const j = await r.json().catch(() => ({error: "unexpected answer from the tool (see the Terminal window)"}));
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  };

  window.UI = { api, toast, badge, shortcuts: k => { keys = k; }, openShortcuts: () => sheet(true), remember, esc };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", nav); else nav();
})();
