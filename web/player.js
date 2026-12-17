// Shared audio player (Import and Track Editor): prev / beat jumps / play / next, waveform scrubber,
// tap tempo, auto-next, drop preview and volume. Lives in the dark bar at the bottom of the page.
//   const P = DJPlayer.create(el, {list, src, wave, title, bpm, tapExtra, onMark, onError, store});
//   P.play(id) toggles / starts a track; P.handleKey(e) for the shared shortcuts.
(function () {
  const fmt = s => isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}` : "0:00";
  const HTML = `
    <button type="button" data-p="prev" title="Previous track (P)" aria-label="Previous track">⏮</button>
    <button type="button" data-p="back" title="Back 16 beats (←), 4 beats with Shift; 30 s / 5 s without a BPM" aria-label="Back">«</button>
    <button type="button" data-p="play" class="pp" title="Play / pause (Space)" aria-label="Play or pause">▶</button>
    <button type="button" data-p="fwd" title="Forward 16 beats (→), 4 beats with Shift; 30 s / 5 s without a BPM" aria-label="Forward">»</button>
    <button type="button" data-p="next" title="Next track (N)" aria-label="Next track">⏭</button>
    <span class="np"><b data-p="title">Press ▶ on a track</b><span data-p="time">0:00 / 0:00</span></span>
    <input type="range" id="scrub" min="0" max="1000" value="0" step="1" aria-label="Seek">
    <button type="button" data-p="tap" class="tap" title="Tap tempo (T): tap along with the beat to check the BPM">Tap</button>
    <span class="tapv" data-p="tapv" aria-live="polite"></span>
    <button type="button" data-p="auto" class="tgl on" aria-pressed="true" title="Play the next track when this one ends (A)">Auto</button>
    <button type="button" data-p="drops" class="tgl" aria-pressed="false" title="Drop preview (D): start each track at its first drop, play 30 s, then go to the next">Drops</button>
    <input type="range" data-p="vol" class="vol" min="0" max="100" value="100" aria-label="Volume" title="Volume">
    <button type="button" class="keys" data-p="keys" title="Keyboard shortcuts (?)" aria-label="Keyboard shortcuts">?</button>
    <audio preload="metadata"></audio>`;

  function create(root, o) {
    root.classList.add("player"); root.innerHTML = HTML;
    const q = k => root.querySelector(`[data-p="${k}"]`), A = root.querySelector("audio"), scrub = root.querySelector("#scrub");
    const store = o.store || "player";
    let cur = null, dragging = false, lastK = null, autoNext = true, dropMode = false, dropAt = null, dropEnd = null, taps = [], tapBpm = 0;

    function mark() {
      q("play").textContent = A.paused ? "▶" : "⏸";
      o.onMark && o.onMark(cur, !A.paused);
    }
    function play(id) {
      if (cur === id) { A.paused ? A.play().catch(() => {}) : A.pause(); return; }
      cur = id; A.src = o.src(id); A.play().catch(() => {});
      dropAt = dropEnd = null; taps = []; showTap();
      Waveform.load(o.wave(id));
      const list = o.list(), k = list.indexOf(id), down = lastK !== null && k === lastK + 1; lastK = k;   // stepping down: next 3 ahead; a jump: only the next one
      Waveform.prefetch(list.slice(k + 1, k + (down ? 4 : 2)).map(o.wave));
      q("title").textContent = o.title(id);
      mark();
    }
    function stop() {
      A.pause(); A.removeAttribute("src"); A.load(); cur = null;
      q("title").textContent = "Press ▶ on a track"; q("time").textContent = "0:00 / 0:00"; scrub.value = 0; Waveform.clear(); mark();
    }
    function step(d) {
      const list = o.list();
      let k = list.indexOf(cur); k = k < 0 ? (d > 0 ? 0 : list.length - 1) : k + d;
      if (k >= 0 && k < list.length) play(list[k]);
    }
    function seek(dt) { if (cur !== null && isFinite(A.duration)) A.currentTime = Math.min(Math.max(A.currentTime + dt, 0), A.duration); }
    const curBpm = () => cur === null ? 0 : (tapBpm || (o.bpm && o.bpm(cur)) || 0);
    function beatJump(dir, fine) { const b = curBpm(); seek(dir * (b ? (fine ? 4 : 16) * 60 / b : (fine ? 5 : 30))); }
    function tap() {
      const t = performance.now();
      if (taps.length && t - taps[taps.length - 1] > 2000) taps = [];
      taps.push(t); if (taps.length > 16) taps.shift();
      tapBpm = taps.length >= 4 ? Math.round(600000 / ((taps[taps.length - 1] - taps[0]) / (taps.length - 1))) / 10 : 0;
      showTap();
    }
    function showTap() {
      if (!taps.length) tapBpm = 0;
      const box = q("tapv"); box.replaceChildren();
      if (!taps.length) return;
      if (!tapBpm) { box.textContent = `tap ${4 - taps.length} more…`; return; }
      const known = cur !== null && o.bpm ? o.bpm(cur) : 0;
      box.append(`${tapBpm} BPM` + (known ? ` · tag ${known}` : ""));
      o.tapExtra && o.tapExtra(box, tapBpm, cur, known);
    }
    function findDrop(pk, dur) {   // first loud part after the intro
      const n = pk.length, w = Math.max(1, Math.round(n / 60)), sm = [];
      for (let i = 0; i < n; i++) { let s = 0, c = 0; for (let k = Math.max(0, i - w); k <= Math.min(n - 1, i + w); k++) { s += pk[k]; c++; } sm.push(s / c); }
      const max = Math.max(...sm), from = Math.floor(n * 0.08);
      for (let i = from; i < n; i++) if (sm[i] >= max * 0.85) return Math.max(0, i / n * dur - 1);
      return dur * 0.3;
    }
    function dropTick() {
      if (!dropMode || cur === null || !A.duration) return;
      if (dropAt === null) { const pk = Waveform.peaks(); if (!pk) return; dropAt = findDrop(pk, A.duration); A.currentTime = dropAt; dropEnd = dropAt + 30; return; }
      if (A.currentTime >= dropEnd) step(1);
    }
    function setAuto(on) { autoNext = on; q("auto").classList.toggle("on", on); q("auto").setAttribute("aria-pressed", on); try { localStorage.setItem(store + "-auto", on ? "1" : "0"); } catch (e) {} }
    function setDrops(on) { dropMode = on; dropAt = null; q("drops").classList.toggle("on", on); q("drops").setAttribute("aria-pressed", on); if (on && cur !== null) dropTick(); UI.toast(on ? "Drop preview: 30 s from each track's first drop" : "Drop preview off"); }
    function jumpPct(n) { if (cur === null || !A.duration) return false; A.currentTime = A.duration * n / 10; return true; }

    A.onplay = A.onpause = mark;
    A.onended = () => { if (autoNext || dropMode) step(1); };
    A.onerror = () => { if (cur !== null) (o.onError || (m => { q("title").textContent = m; }))("Cannot play this file (moved, renamed or not readable)."); };
    A.ontimeupdate = A.onloadedmetadata = () => {
      if (!dragging && A.duration) scrub.value = Math.round(A.currentTime / A.duration * 1000);
      Waveform.update(); dropTick();
      q("time").textContent = `${fmt(A.currentTime)} / ${fmt(A.duration)}`;
    };
    scrub.onpointerdown = () => dragging = true;
    scrub.onchange = scrub.onpointerup = () => dragging = false;
    Waveform.init(scrub, A);
    scrub.oninput = e => { if (A.duration) A.currentTime = e.target.value / 1000 * A.duration; };
    q("play").onclick = () => cur === null ? step(1) : play(cur);
    q("prev").onclick = () => step(-1); q("next").onclick = () => step(1);
    q("back").onclick = e => beatJump(-1, e.shiftKey); q("fwd").onclick = e => beatJump(1, e.shiftKey);
    q("tap").onclick = tap;
    q("auto").onclick = () => setAuto(!autoNext); q("drops").onclick = () => setDrops(!dropMode);
    q("keys").onclick = () => UI.openShortcuts();
    const vol = q("vol");
    try { setAuto(localStorage.getItem(store + "-auto") !== "0"); const v = localStorage.getItem(store + "-vol"); if (v !== null) { vol.value = v; A.volume = v / 100; } } catch (e) {}
    vol.oninput = () => { A.volume = vol.value / 100; try { localStorage.setItem(store + "-vol", vol.value); } catch (e) {} };

    // shared shortcuts; returns true when the key was used
    function handleKey(e) {
      const k = e.key;
      return k === " " ? (q("play").onclick(), true)
        : k === "ArrowLeft" ? (beatJump(-1, e.shiftKey), true)
        : k === "ArrowRight" ? (beatJump(1, e.shiftKey), true)
        : (k === "n" || k === "N") ? (step(1), true)
        : (k === "p" || k === "P") ? (step(-1), true)
        : e.shiftKey && /^Digit[0-9]$/.test(e.code) ? jumpPct(+e.code.slice(5))
        : (k === "t" || k === "T") ? (tap(), true)
        : (k === "a" || k === "A") ? (setAuto(!autoNext), UI.toast(autoNext ? "Auto-play next track on" : "Auto-play off"), true)
        : (k === "d" || k === "D") ? (setDrops(!dropMode), true) : false;
    }
    const SHORTCUTS = [["Space", "Play / pause"], ["← →", "Back / forward 16 beats (30 s without a BPM)"], ["Shift ← →", "Back / forward 4 beats (5 s)"],
      ["N", "Next track"], ["P", "Previous track"], ["Shift 0 … 9", "Jump to 0–90 % of the track"], ["T", "Tap tempo"],
      ["A", "Auto-play next track on / off"], ["D", "Drop preview on / off"]];
    return {play, stop, step, seek, beatJump, handleKey, SHORTCUTS, audio: A, cur: () => cur, rerenderTap: showTap};
  }
  window.DJPlayer = {create};
})();
