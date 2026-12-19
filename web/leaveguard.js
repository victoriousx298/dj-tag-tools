/* Warns before leaving a page (nav links, closing the tab) while there are unsaved edits.
   LeaveGuard.init({isDirty: () => bool, apply: async () => bool (true = applied OK)})  */
window.LeaveGuard = (() => {
  let cfg = null, skip = false;
  function modal(href) {
    const m = document.createElement("div");
    m.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:100;display:flex;align-items:center;justify-content:center";
    m.innerHTML = `<div style="background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:12px;padding:20px;width:min(520px,92vw)">
      <b style="font-size:16px">You have unsaved edits</b>
      <p style="color:var(--muted)">They will be lost if you leave this tab. What do you want to do?</p>
      <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end">
        <button id="lgDrop" style="color:var(--bad);border-color:var(--bad)">Drop edits and leave</button>
        <button id="lgBack">Go back</button>
        <button id="lgApply" class="primary">Apply edits, then leave</button></div><p id="lgMsg" style="color:var(--muted);font-size:13px;margin:10px 0 0"></p></div>`;
    document.body.append(m);
    const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
    const onKey = e => { if (e.key === "Escape") { e.stopPropagation(); close(); } };
    document.addEventListener("keydown", onKey, true);
    m.onclick = e => { if (e.target === m) close(); };
    m.querySelector("#lgBack").onclick = close;
    m.querySelector("#lgDrop").onclick = () => { if (cfg.drop) cfg.drop(); skip = true; location.href = href; };
    m.querySelector("#lgApply").onclick = async () => {
      m.querySelector("#lgMsg").textContent = "Applying…"; m.querySelectorAll("button").forEach(b => b.disabled = true);
      let ok = false; try { ok = await cfg.apply(); } catch (e) { ok = false; }
      if (ok) { skip = true; location.href = href; }
      else { m.querySelector("#lgMsg").textContent = "Not applied (see the message on the page). You are still on this tab."; m.querySelectorAll("button").forEach(b => b.disabled = false); m.querySelector("#lgApply").hidden = true; }
    };
  }
  document.addEventListener("click", e => {
    const a = e.target.closest && e.target.closest("nav a[href]");
    if (!a || !cfg || skip || e.metaKey || e.ctrlKey || e.shiftKey || !cfg.isDirty()) return;
    e.preventDefault(); modal(a.href);
  }, true);
  window.addEventListener("beforeunload", e => { if (cfg && !skip && cfg.isDirty()) { e.preventDefault(); e.returnValue = ""; } });
  return {init(c) { cfg = c; }};
})();
