// Unsaved edits kept in this browser, per file, so a reload, a crash or a restart does not lose them.
// Each draft remembers what the file held ("base"): it is only put back while that is still the case.
window.Drafts = function (page) {
  const key = "djtools-drafts-" + page, MAX = 3000;
  const read = () => { try { return JSON.parse(localStorage.getItem(key)) || {}; } catch (e) { return {}; } };
  const write = all => {
    for (const k of Object.keys(all).slice(0, -MAX)) delete all[k];
    try { localStorage.setItem(key, JSON.stringify(all)); } catch (e) {}
  };
  return {
    get(path, base) { const d = read()[path]; return d && d.base === base ? d.data : null; },
    // entries: [{path, base, data}]; data null = no edit (a draft made for other contents is left alone)
    update(entries) {
      const all = read();
      for (const { path, base, data } of entries) {
        if (data !== null) all[path] = { base, data };
        else if (all[path] && all[path].base === base) delete all[path];
      }
      write(all);
    },
    remove(paths) { const all = read(); paths.forEach(p => delete all[p]); write(all); },
  };
};
