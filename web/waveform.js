/* Waveform for the player. The plain progress bar (input#scrub) stays until the peaks have arrived,
   then a canvas replaces it. Peaks are fetched when a track starts playing, never while a list loads. */
const Waveform = (() => {
  let cv, scrub, audio, peaks = null, token = 0, seeking = false, chain = Promise.resolve();
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  function draw() {
    if (!peaks || cv.hidden) return;
    const dpr = window.devicePixelRatio || 1, w = Math.round(cv.clientWidth * dpr), h = Math.round(cv.clientHeight * dpr);
    if (!w || !h) return;
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    const g = cv.getContext("2d"), step = Math.max(2, Math.round(3 * dpr)), n = Math.floor(w / step);
    const frac = audio.duration ? audio.currentTime / audio.duration : 0, played = css("--accent") || "#2f5bea", rest = css("--line") || "#ccc";
    g.clearRect(0, 0, w, h);
    for (let i = 0; i < n; i++) {
      const a = Math.floor(i * peaks.length / n), b = Math.max(a + 1, Math.floor((i + 1) * peaks.length / n));
      let v = 0; for (let k = a; k < b; k++) v = Math.max(v, peaks[k]);
      const bh = Math.max(2 * dpr, v / 255 * h * 0.94);
      g.fillStyle = (i + 0.5) / n <= frac ? played : rest;
      g.fillRect(i * step, (h - bh) / 2, step - Math.max(1, dpr), bh);
    }
  }
  function seekTo(e) {
    const r = cv.getBoundingClientRect();
    if (audio.duration) audio.currentTime = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * audio.duration;
    draw();
  }
  function init(scrubEl, audioEl) {
    scrub = scrubEl; audio = audioEl;
    const st = document.createElement("style");
    st.textContent = ".player canvas.wave { flex:2 1 220px; min-width:140px; height:44px; cursor:pointer; touch-action:none; }";
    document.head.append(st);
    cv = document.createElement("canvas"); cv.className = "wave"; cv.hidden = true; cv.title = "Click or drag to jump";
    scrub.after(cv);
    cv.onpointerdown = e => { seeking = true; cv.setPointerCapture(e.pointerId); seekTo(e); };
    cv.onpointermove = e => { if (seeking) seekTo(e); };
    cv.onpointerup = cv.onpointercancel = () => { seeking = false; };
    window.addEventListener("resize", draw);
  }
  function clear() { token++; peaks = null; cv.hidden = true; scrub.hidden = false; }
  function load(url) {   // progress bar now, waveform when ready
    clear(); const mine = token;
    fetch(url).then(r => r.ok ? r.json() : null).then(j => {
      if (mine !== token || !j || !j.peaks) return;
      peaks = j.peaks; scrub.hidden = true; cv.hidden = false; draw();
    }).catch(() => {});
  }
  let pf = 0;
  function prefetch(urls) {   // quietly prepare these tracks one at a time; a newer call drops whatever is still waiting
    const mine = ++pf;
    chain = chain.then(async () => { for (const u of urls) { if (mine !== pf) return; await fetch(u).then(r => r.text()).catch(() => {}); } });
  }
  return {init, load, clear, prefetch, update: draw, peaks: () => peaks};
})();
