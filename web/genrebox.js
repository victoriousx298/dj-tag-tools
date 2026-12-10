/* Genre dropdown: after two typed letters, suggests matching genres from your Music library.
   GenreBox.attach(input, {names: async () => [{name, count}], onPick: name => ...})  */
window.GenreBox = (() => {
  let pop = null, cur = null, items = [], sel = -1, cache = null;
  function ensure() {
    if (pop) return pop;
    pop = document.createElement("div");
    pop.style.cssText = "position:fixed;z-index:200;background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px;box-shadow:0 6px 20px rgba(0,0,0,.2);max-height:260px;overflow:auto;min-width:200px;display:none;font-size:13px";
    document.body.append(pop); return pop;
  }
  function hide() { if (pop) pop.style.display = "none"; items = []; sel = -1; }
  function paint() {
    [...pop.children].forEach((c, i) => c.style.background = i === sel ? "var(--keepbg)" : "");
  }
  function pick(opts, input, name) { hide(); if (opts.onPick) opts.onPick(name); else { input.value = name; input.dispatchEvent(new Event("input", {bubbles: true})); } }
  async function show(input, opts) {
    const q = input.value.trim().toLowerCase();
    if (q.length < 2) return hide();
    const all = cache || (cache = await Promise.resolve(opts.names()).catch(() => []));
    if (input.value.trim().toLowerCase() !== q) return;   // typed on meanwhile
    const starts = all.filter(g => g.name.toLowerCase().startsWith(q)), inside = all.filter(g => !g.name.toLowerCase().startsWith(q) && g.name.toLowerCase().includes(q));
    items = starts.concat(inside).filter(g => g.name.toLowerCase() !== q || g.count).slice(0, 10);
    const p = ensure(); p.replaceChildren();
    if (!items.length) return hide();
    items.forEach(g => {
      const d = document.createElement("div"); d.style.cssText = "padding:5px 10px;cursor:pointer;display:flex;justify-content:space-between;gap:14px";
      const n = document.createElement("span"); n.textContent = g.name; const c = document.createElement("span"); c.style.color = "var(--muted)"; c.textContent = g.count ? g.count : "";
      d.append(n, c); d.onmousedown = e => { e.preventDefault(); pick(opts, input, g.name); }; p.append(d);
    });
    const r = input.getBoundingClientRect(); p.style.left = r.left + "px"; p.style.top = (r.bottom + 2) + "px"; p.style.minWidth = r.width + "px"; p.style.display = "block"; cur = input; sel = -1; paint();
  }
  return {
    attach(input, opts) {
      input.setAttribute("autocomplete", "off");
      input.addEventListener("input", () => show(input, opts));
      input.addEventListener("blur", () => setTimeout(() => { if (cur === input) hide(); }, 120));
      input.addEventListener("keydown", e => {
        if (!items.length || !pop || pop.style.display === "none") return;
        if (e.key === "ArrowDown") { sel = Math.min(sel + 1, items.length - 1); paint(); e.preventDefault(); }
        else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); paint(); e.preventDefault(); }
        else if (e.key === "Escape") { hide(); e.stopPropagation(); }
        else if ((e.key === "Enter" || e.key === "Tab") && sel >= 0) { e.preventDefault(); e.stopImmediatePropagation(); pick(opts, input, items[sel].name); }
      }, true);
    },
    reset() { cache = null; },
  };
})();
