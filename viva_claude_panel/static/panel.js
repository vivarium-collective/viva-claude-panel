/* claude-panel: a real Claude Code terminal docked in the workbench.
 *
 * Output arrives as base64 SSE frames from GET /stream and is written to xterm.js;
 * keystrokes go back as POST /input; the fit addon + a ResizeObserver keep the PTY's
 * window size in step via POST /resize. Toolbar: New / Continue / Resume / Stop.
 */
window.ClaudePanelPanel = function (ctx) {
  var el = ctx.el;
  var api = ctx.apiBase;                 // "/api/plugins/claude-panel"
  var TerminalCtor = window.Terminal;
  var FitCtor = (window.FitAddon && (window.FitAddon.FitAddon || window.FitAddon)) || null;

  el.innerHTML =
    '<div class="cp-wrap">' +
    '  <div class="cp-bar">' +
    '    <button class="cp-btn" data-act="new">＋ New</button>' +
    '    <button class="cp-btn" data-act="continue" title="claude --continue (latest here)">⤻ Continue</button>' +
    '    <div class="cp-menu"><button class="cp-btn" data-act="resume">⟳ Resume ▾</button>' +
    '      <div class="cp-drop" id="cp-drop" hidden></div></div>' +
    '    <span class="cp-sp"></span>' +
    '    <button class="cp-btn cp-danger" data-act="stop" title="Terminate this session">■ Stop</button>' +
    '    <span class="cp-status" id="cp-status"></span>' +
    '  </div>' +
    '  <div class="cp-term" id="cp-term"></div>' +
    '</div>';

  var termEl = el.querySelector('#cp-term');
  var statusEl = el.querySelector('#cp-status');
  var dropEl = el.querySelector('#cp-drop');

  if (!TerminalCtor) {
    statusEl.textContent = 'xterm.js failed to load';
    return;
  }

  var term = new TerminalCtor({
    cursorBlink: true, fontSize: 13, scrollback: 10000,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
    theme: { background: '#1b2230', foreground: '#e6edf3', cursor: '#e6edf3' }
  });
  var fit = FitCtor ? new FitCtor() : null;
  if (fit) term.loadAddon(fit);
  term.open(termEl);
  try { if (fit) fit.fit(); } catch (e) {}

  var sid = null;
  var es = null;
  var disposed = false;

  function setStatus(s, cls) {
    statusEl.textContent = s;
    statusEl.className = 'cp-status' + (cls ? ' ' + cls : '');
  }

  function post(path, body) {
    return ctx.api(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
  }

  function b64ToBytes(b64) {
    var bin = atob(b64);
    var len = bin.length, out = new Uint8Array(len);
    for (var i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function closeStream() {
    if (es) { try { es.close(); } catch (e) {} es = null; }
  }

  function openStream() {
    closeStream();
    es = new EventSource(api + '/stream?sid=' + encodeURIComponent(sid));
    es.onmessage = function (ev) {
      try { term.write(b64ToBytes(ev.data)); } catch (e) {}
    };
    es.addEventListener('end', function () {
      setStatus('session ended', 'cp-dim');
      closeStream();
    });
    es.onerror = function () {
      // EventSource auto-retries; only note it if the session is actually gone
      setStatus('reconnecting…', 'cp-dim');
    };
  }

  function startSession(mode, resumeId) {
    closeStream();
    term.reset();
    var dims = (fit && term.cols) ? { cols: term.cols, rows: term.rows } : { cols: 80, rows: 24 };
    setStatus('starting…');
    post('/sessions', { mode: mode, resume_id: resumeId || null, cols: dims.cols, rows: dims.rows })
      .then(function (s) {
        sid = s.sid;
        setStatus(s.title || 'claude', 'cp-ok');
        openStream();
        term.focus();
      })
      .catch(function (e) {
        setStatus('could not start: ' + (e && e.message ? e.message : e), 'cp-err');
      });
  }

  // user keystrokes → PTY
  term.onData(function (d) {
    if (sid) post('/input', { sid: sid, data: d }).catch(function () {});
  });

  // keep the PTY window size in step
  function doResize() {
    if (!fit) return;
    try { fit.fit(); } catch (e) { return; }
    if (sid && term.cols) post('/resize', { sid: sid, cols: term.cols, rows: term.rows }).catch(function () {});
  }
  var ro = (typeof ResizeObserver !== 'undefined') ? new ResizeObserver(function () { doResize(); }) : null;
  if (ro) ro.observe(termEl);

  // toolbar
  el.querySelector('.cp-bar').addEventListener('click', function (ev) {
    var btn = ev.target.closest('[data-act]');
    if (!btn) return;
    var act = btn.dataset.act;
    if (act === 'new') { dropEl.hidden = true; startSession('new'); }
    else if (act === 'continue') { dropEl.hidden = true; startSession('continue'); }
    else if (act === 'stop') { dropEl.hidden = true; if (sid) post('/kill', { sid: sid }).catch(function () {}); setStatus('stopped', 'cp-dim'); closeStream(); }
    else if (act === 'resume') { toggleResume(); }
  });

  function toggleResume() {
    if (!dropEl.hidden) { dropEl.hidden = true; return; }
    dropEl.innerHTML = '<div class="cp-drop-h">Loading…</div>';
    dropEl.hidden = false;
    ctx.api('/past-sessions').then(function (d) {
      var ss = (d && d.sessions) || [];
      if (!ss.length) { dropEl.innerHTML = '<div class="cp-drop-h">No past sessions for this workspace</div>'; return; }
      dropEl.innerHTML = '';
      ss.forEach(function (s) {
        var when = new Date(s.mtime * 1000).toLocaleString();
        var row = document.createElement('button');
        row.className = 'cp-drop-row';
        row.innerHTML = '<span class="cp-drop-prompt"></span><span class="cp-drop-when"></span>';
        row.querySelector('.cp-drop-prompt').textContent = s.first_prompt || '(no prompt)';
        row.querySelector('.cp-drop-when').textContent = when;
        row.addEventListener('click', function () { dropEl.hidden = true; startSession('resume', s.id); });
        dropEl.appendChild(row);
      });
    }).catch(function (e) {
      dropEl.innerHTML = '<div class="cp-drop-h">Could not list sessions</div>';
    });
  }

  document.addEventListener('click', function (ev) {
    if (dropEl && !dropEl.hidden && !ev.target.closest('.cp-menu')) dropEl.hidden = true;
  });

  // first session
  startSession('new');

  // cleanup when the panel element is removed from the DOM
  if (typeof MutationObserver !== 'undefined') {
    var mo = new MutationObserver(function () {
      if (!document.body.contains(el) && !disposed) {
        disposed = true;
        closeStream();
        if (ro) ro.disconnect();
        if (sid) post('/kill', { sid: sid }).catch(function () {});
        mo.disconnect();
      }
    });
    mo.observe(document.body, { childList: true, subtree: true });
  }
};
