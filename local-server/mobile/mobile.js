/* SPENCETRON Mobile UI - simple front end for the local Windows control server. */
(() => {
  'use strict';

  const view = document.getElementById('view');
  const app = document.getElementById('app');
  const sheet = document.getElementById('sheet');
  const sheetPanel = document.getElementById('sheet-panel');
  const toastEl = document.getElementById('toast');
  const connDot = document.getElementById('conn-dot');
  const connLabel = document.getElementById('conn-label');
  const tabPrograms = document.getElementById('tab-programs');
  const tabSettings = document.getElementById('tab-settings');

  const COLORS = ['cyan', 'orange', 'green', 'magenta', 'yellow', 'red'];
  const EVENTS = ['message.created', 'message.updated', 'message.deleted', 'message.delta',
    'bot.updated', 'bot.deleted', 'bots.reordered', 'grid.updated', 'providers.updated',
    'approval.created', 'approval.resolved', 'resources.updated', 'brain.updated'];

  const PRESETS = [
    { key: 'deepseek', label: 'DeepSeek', name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', protocol: 'openai', hint: 'API key from the DeepSeek console' },
    { key: 'openai', label: 'OpenAI', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: '', protocol: 'openai', placeholder: 'e.g. gpt-4o-mini', hint: 'API key from OpenAI' },
    { key: 'claude', label: 'Claude', name: 'Claude', base_url: 'https://api.anthropic.com', model: 'claude-sonnet-5-5', protocol: 'anthropic', hint: 'API key from the Claude console' },
    { key: 'local', label: 'Local (Ollama)', name: 'Local', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b', protocol: 'openai', hint: 'No API key needed for a local server' },
    { key: 'custom', label: 'Custom', name: '', base_url: '', model: '', protocol: 'openai', placeholder: 'https://example.com/v1', hint: 'Any OpenAI-compatible or Anthropic endpoint' },
  ];

  const state = {
    bots: [], providers: [], approvals: [], kill: false, version: '', loaded: false, online: true,
    messages: [], messagesBotId: null, messagesLoading: false,
  };
  const openTools = new Set();
  let current = { screen: 'programs', botId: null, els: {} };
  let es = null;
  let stateTimer = 0, msgTimer = 0, deltaFrame = 0, pollTimer = 0, toastTimer = 0, lastStateKey = '';

  // ---- tiny DOM helpers --------------------------------------------------------------------
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k === 'html') el.innerHTML = v; // only for trusted inline icon markup
        else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k === 'value') el.value = v;
        else if (k === 'checked' || k === 'disabled' || k === 'hidden' || k === 'selected') el[k] = Boolean(v);
        else el.setAttribute(k, v === true ? '' : String(v));
      }
    }
    appendChildren(el, children);
    return el;
  }
  function appendChildren(el, children) {
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      if (Array.isArray(c)) appendChildren(el, c);
      else if (c instanceof Node) el.appendChild(c);
      else el.appendChild(document.createTextNode(String(c)));
    }
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  const SVG_NS = 'http://www.w3.org/2000/svg';
  function icon(paths, size = 22) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', size); svg.setAttribute('height', size);
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('fill', 'none'); svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2'); svg.setAttribute('stroke-linecap', 'round'); svg.setAttribute('stroke-linejoin', 'round');
    for (const d of paths) {
      const p = document.createElementNS(SVG_NS, 'path'); p.setAttribute('d', d); svg.appendChild(p);
    }
    return svg;
  }
  const ICONS = {
    back: ['M15 5l-7 7 7 7'],
    more: ['M12 5h.01', 'M12 12h.01', 'M12 19h.01'],
    send: ['M5 12h13', 'M13 6l6 6-6 6'],
    plus: ['M12 5v14', 'M5 12h14'],
    chev: ['M9 6l6 6-6 6'],
    refresh: ['M20 11a8 8 0 10-2.3 5.7', 'M20 5v6h-6'],
    trash: ['M4 7h16', 'M9 7V4h6v3', 'M6 7l1 13h10l1-13'],
    pause: ['M9 5v14', 'M15 5v14'],
    play: ['M7 5l12 7-12 7z'],
    check: ['M5 12l5 5 9-10'],
    x: ['M6 6l12 12', 'M18 6L6 18'],
    tool: ['M14.5 6.5a3.5 3.5 0 01-4.6 4.6L5 16v3h3l4.9-4.9a3.5 3.5 0 014.6-4.6z'],
    external: ['M14 5h5v5', 'M19 5l-8 8', 'M11 6H6v12h12v-5'],
    reset: ['M4 12a8 8 0 108-8', 'M4 4v5h5'],
    chat: ['M5 6h14v10H9l-4 3z'],
  };

  function toast(message, kind = '') {
    toastEl.textContent = message;
    toastEl.className = 'toast' + (kind === 'err' ? ' err' : '');
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, kind === 'err' ? 4200 : 2400);
  }

  // ---- API ----------------------------------------------------------------------------------
  async function api(path, { method = 'GET', body } = {}) {
    const headers = { 'Accept': 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (method !== 'GET') headers['X-Spencetron'] = '1';
    let res;
    try {
      res = await fetch(path, { method, headers, credentials: 'same-origin', cache: 'no-store', body: body !== undefined ? JSON.stringify(body) : undefined });
    } catch (err) {
      throw new Error('Cannot reach the local SPENCETRON server.');
    }
    let data = null;
    const type = res.headers.get('Content-Type') || '';
    if (type.includes('application/json')) { try { data = await res.json(); } catch (err) { data = null; } }
    if (!res.ok) {
      const msg = (data && (data.error || data.text)) || ('Request failed (' + res.status + ')');
      throw new Error(msg);
    }
    return data;
  }

  function setOnline(ok) {
    state.online = ok;
    connDot.className = 'dot' + (ok ? '' : ' off');
    if (connLabel) connLabel.textContent = ok ? 'Local PC' : 'Offline';
  }

  // ---- formatting ---------------------------------------------------------------------------
  function initials(name) {
    const parts = String(name || '?').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return '?';
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  function colorClass(color) { return 'c-' + (COLORS.includes(color) ? color : 'cyan'); }
  function statusInfo(bot) {
    const s = bot.status || 'idle';
    const map = { working: 'Working', idle: 'Idle', paused: 'Paused', waiting: 'Waiting', error: 'Error', starting: 'Starting', offline: 'Offline' };
    return { cls: 'st-' + s, label: map[s] || s };
  }
  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    const now = new Date();
    const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return time;
    return d.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ' ' + time;
  }
  function botById(id) { return state.bots.find(b => b.id === Number(id)) || null; }
  function providerById(id) { return state.providers.find(p => p.id === Number(id)) || null; }

  // ---- markdown-lite (DOM only, no innerHTML for untrusted text) -----------------------------
  function appendInline(frag, text) {
    const re = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      const tok = m[0];
      if (tok.startsWith('**')) {
        const b = document.createElement('strong'); b.textContent = tok.slice(2, -2); frag.appendChild(b);
      } else {
        const c = document.createElement('code'); c.textContent = tok.slice(1, -1); frag.appendChild(c);
      }
      last = re.lastIndex;
    }
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
  }
  function renderMd(text) {
    const frag = document.createDocumentFragment();
    const parts = String(text || '').split(/```/);
    parts.forEach((part, idx) => {
      if (idx % 2 === 1) {
        let code = part.replace(/^\r?\n/, '');
        const nl = code.indexOf('\n');
        if (nl > 0 && /^[\w+#.-]+$/.test(code.slice(0, nl).trim())) code = code.slice(nl + 1);
        const pre = document.createElement('pre');
        pre.textContent = code.replace(/\s+$/, '');
        frag.appendChild(pre);
      } else if (part) {
        const lines = part.split(/\r?\n/);
        lines.forEach((line, li) => {
          if (li > 0) frag.appendChild(document.createTextNode('\n'));
          if (/^\s*[-*]\s+/.test(line)) line = '• ' + line.replace(/^\s*[-*]\s+/, '');
          appendInline(frag, line);
        });
      }
    });
    return frag;
  }
  function mdEl(text) {
    const div = document.createElement('div');
    div.className = 'md';
    div.appendChild(renderMd(text));
    return div;
  }
  function shortJson(value, max = 70) {
    let s = '';
    try { s = typeof value === 'string' ? value : JSON.stringify(value); } catch (err) { s = String(value); }
    if (!s) return '';
    return s.length > max ? s.slice(0, max - 1) + '…' : s;
  }

  // ---- routing ------------------------------------------------------------------------------
  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, '');
    const parts = raw.split('/');
    if (parts[0] === 'settings') return { screen: 'settings', botId: null };
    if (parts[0] === 'chat' && /^\d+$/.test(parts[1] || '')) return { screen: 'chat', botId: Number(parts[1]) };
    return { screen: 'programs', botId: null };
  }
  function setTab(which) {
    tabPrograms.classList.toggle('is-on', which === 'programs');
    tabSettings.classList.toggle('is-on', which === 'settings');
  }
  function route() {
    closeSheet();
    stopPolling();
    clearTimeout(msgTimer);
    const r = parseHash();
    if (r.screen === 'chat' && !botById(r.botId) && state.loaded) {
      location.hash = '#/programs';
      return;
    }
    current = { screen: r.screen, botId: r.botId, els: {} };
    clear(view);
    scrollViewTop();
    app.classList.toggle('chat-open', r.screen === 'chat');
    setTab(r.screen === 'settings' ? 'settings' : 'programs');
    removeFab();
    if (r.screen === 'chat') mountChat(r.botId);
    else if (r.screen === 'settings') renderSettings();
    else renderPrograms();
    // Entering a list screen always revalidates, so a deleted program can never stay listed.
    if (r.screen !== 'chat') scheduleStateRefresh();
  }
  function scrollViewTop() { view.scrollTop = 0; }
  function go(hash) { if (location.hash === hash) route(); else location.hash = hash; }

  // ---- programs screen ----------------------------------------------------------------------
  function removeFab() { const old = document.getElementById('fab'); if (old) old.remove(); }

  function renderPrograms() {
    if (current.screen !== 'programs') return;
    const scroll = view.scrollTop;
    clear(view);
    removeFab();
    const bots = state.bots;
    const title = h('div', { class: 'screen-title' },
      h('h1', { text: 'Programs' }),
      h('span', { class: 'sub', text: bots.length ? (bots.length + (bots.length === 1 ? ' program' : ' programs')) : 'Local mode' }),
    );
    view.appendChild(title);

    if (state.kill) {
      view.appendChild(h('div', { class: 'setup-card' },
        h('span', { class: 'badge-num', text: '!' }),
        h('div', { class: 'grow' }, h('h3', { text: 'All programs are stopped' }), h('p', { text: 'The kill switch is on. Release it to let programs run again.' })),
        h('button', { class: 'btn btn-small btn-danger', type: 'button', text: 'Release', onClick: releaseKill }),
      ));
    }

    const pending = state.approvals || [];
    if (pending.length) {
      const card = h('div', { class: 'stack' },
        pending.slice(0, 3).map(a => buildApproval(a)),
      );
      view.appendChild(card);
    }

    const hasProvider = state.providers.length > 0;
    if (!hasProvider) {
      view.appendChild(h('div', { class: 'setup-card' },
        h('span', { class: 'badge-num', text: '1' }),
        h('div', { class: 'grow' },
          h('h3', { text: 'Connect an AI model' }),
          h('p', { text: 'Add DeepSeek, OpenAI, Claude or a local Ollama endpoint so your programs can think.' })),
        h('button', { class: 'btn btn-small btn-primary', type: 'button', text: 'Set up', onClick: () => openProviderSheet() }),
      ));
    }

    if (!state.loaded) {
      view.appendChild(h('div', { class: 'empty' }, h('span', { class: 'diamond' }), h('div', { text: 'Loading…' })));
    } else if (!bots.length) {
      view.appendChild(h('div', { class: 'card empty' },
        h('span', { class: 'diamond' }),
        h('h3', { text: 'No programs yet' }),
        h('p', { text: 'A program is an AI worker with a name, a role and its own folder on this PC. Create your first one.' }),
        h('button', { class: 'btn btn-primary', type: 'button', disabled: !hasProvider, text: hasProvider ? 'Create a program' : 'Set up a model first', onClick: () => hasProvider ? openNewBotSheet() : openProviderSheet() }),
      ));
    } else {
      const list = h('div', { class: 'prog-list' });
      for (const bot of bots) list.appendChild(buildBotCard(bot));
      view.appendChild(list);
    }

    if (bots.length) {
      view.appendChild(h('button', { class: 'fab', id: 'fab', type: 'button', onClick: () => openNewBotSheet() },
        icon(ICONS.plus, 20), ' New program'));
    }
    view.scrollTop = scroll;
  }

  function buildBotCard(bot) {
    const st = statusInfo(bot);
    const card = h('button', { class: 'prog-card', type: 'button', onClick: () => go('#/chat/' + bot.id) },
      h('span', { class: 'avatar ' + colorClass(bot.color), text: initials(bot.name) }),
      h('span', { class: 'prog-main' },
        h('span', { class: 'prog-line' },
          h('span', { class: 'prog-name', text: bot.name || bot.slug }),
          h('span', { class: 'status ' + st.cls, text: st.label }),
        ),
        h('span', { class: 'prog-role', text: bot.role || 'AI program' }),
        bot.last_message ? h('span', { class: 'prog-last', text: bot.last_message }) : null,
      ),
      h('span', { class: 'chev' }, icon(ICONS.chev, 18)),
    );
    return card;
  }

  function buildApproval(a) {
    const bot = botById(a.bot_id);
    const card = h('div', { class: 'approval' },
      h('h4', { text: (bot ? bot.name + ' wants to run ' : 'Approval: ') + (a.tool || 'a tool') }),
      h('pre', { text: shortJson(a.args || {}, 400) }),
      h('div', { class: 'approval-actions' },
        h('button', { class: 'btn btn-small btn-primary', type: 'button', text: 'Approve', onClick: () => resolveApproval(a.id, 'approve', false) }),
        h('button', { class: 'btn btn-small', type: 'button', text: 'Always', onClick: () => resolveApproval(a.id, 'approve', true) }),
        h('button', { class: 'btn btn-small btn-danger', type: 'button', text: 'Deny', onClick: () => resolveApproval(a.id, 'deny', false) }),
      ),
    );
    return card;
  }
  async function resolveApproval(id, decision, always) {
    try {
      await api('/api/approvals/' + id, { method: 'POST', body: { decision, always } });
      await refreshState();
    } catch (err) { toast(err.message, 'err'); }
  }
  async function releaseKill() {
    try { await api('/api/kill', { method: 'POST', body: { on: false } }); await refreshState(); }
    catch (err) { toast(err.message, 'err'); }
  }

  // ---- chat screen --------------------------------------------------------------------------
  function mountChat(botId) {
    state.messages = [];
    state.messagesBotId = botId;
    const bot = botById(botId);
    const els = current.els = {};

    els.backBtn = h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Back', onClick: () => go('#/programs') }, icon(ICONS.back));
    els.avatar = h('span', { class: 'avatar sm' });
    els.name = h('span', { class: 'name' });
    els.state = h('span', { class: 'state' });
    els.menuBtn = h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Program menu', onClick: openChatMenu }, icon(ICONS.more));
    const head = h('div', { class: 'chat-head' },
      els.backBtn, els.avatar,
      h('div', { class: 'chat-title' }, els.name, els.state),
      els.menuBtn,
    );

    els.msgs = h('div', { class: 'msgs', id: 'msgs' });
    els.status = h('div', { class: 'chat-status' });

    els.input = h('textarea', { class: 'composer-input', rows: 1, placeholder: 'Message…', enterkeyhint: 'enter', 'aria-label': 'Message' });
    els.send = h('button', { class: 'send-btn', type: 'button', 'aria-label': 'Send', onClick: sendMessage }, icon(ICONS.send));
    els.stop = h('button', { class: 'stop-btn', type: 'button', text: 'Stop', hidden: true, onClick: stopRun });
    const composer = h('div', { class: 'composer' }, els.input, els.stop, els.send);

    els.input.addEventListener('input', () => { els.send.disabled = !els.input.value.trim(); });
    els.input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        sendMessage();
      }
    });
    els.send.disabled = true;

    view.append(head, els.msgs, els.status, composer);
    els.input.style.height = 'auto';
    updateChatHeader();
    els.msgs.appendChild(h('div', { class: 'empty' }, h('span', { class: 'diamond' }), h('div', { text: 'Loading conversation…' })));
    loadMessages().then(renderMessages);
    startPolling();
  }

  function updateChatHeader() {
    if (current.screen !== 'chat' || !current.els.name) return;
    const bot = botById(current.botId);
    if (!bot) return;
    current.els.avatar.className = 'avatar sm ' + colorClass(bot.color);
    current.els.avatar.textContent = initials(bot.name);
    current.els.name.textContent = bot.name || bot.slug;
    const st = statusInfo(bot);
    let detail = st.label;
    if (bot.status === 'working' && bot.status_detail) detail = st.label + ' · ' + bot.status_detail;
    else if (bot.status === 'paused') detail = 'Paused';
    else if (bot.role) detail = bot.role;
    current.els.state.textContent = detail;
    const working = bot.status === 'working' || bot.status === 'waiting';
    current.els.stop.hidden = !working;
    const dot = connDot;
    dot.className = 'dot' + (working ? ' busy' : state.online ? '' : ' off');
    // status strip
    const strip = current.els.status;
    clear(strip);
    if (working) {
      strip.appendChild(h('span', { class: 'grow', text: bot.status === 'waiting' ? 'Waiting for you…' : 'Working…' }));
    } else if (bot.status === 'paused') {
      strip.appendChild(h('span', { class: 'grow', text: 'Paused' }));
      strip.appendChild(h('button', { class: 'btn btn-small', type: 'button', text: 'Resume', onClick: resumeRun }));
    } else if (bot.status === 'error') {
      strip.appendChild(h('span', { class: 'grow', text: bot.status_detail || 'Something went wrong.' }));
    } else if (bot.alerts && bot.alerts.length) {
      strip.appendChild(h('span', { class: 'grow', text: bot.alerts[0] }));
    } else {
      strip.hidden = true;
      return;
    }
    strip.hidden = false;
  }

  async function loadMessages() {
    if (current.screen !== 'chat') return;
    const botId = current.botId;
    if (state.messagesLoading) return;
    state.messagesLoading = true;
    try {
      const res = await api('/api/bots/' + botId + '/messages?limit=200');
      if (current.screen !== 'chat' || current.botId !== botId) return;
      state.messages = (res && res.messages) || [];
      state.messagesBotId = botId;
      setOnline(true);
    } catch (err) {
      if (err && /404|No such program/i.test(err.message)) {
        toast('This program was removed.', 'err');
        refreshState().then(() => go('#/programs'));
      }
    } finally {
      state.messagesLoading = false;
    }
  }
  function scheduleMessagesRefresh() {
    clearTimeout(msgTimer);
    msgTimer = setTimeout(async () => {
      if (current.screen !== 'chat') return;
      await loadMessages();
      renderMessages();
      updateChatHeader();
    }, 120);
  }
  function startPolling() {
    stopPolling();
    pollTimer = setInterval(async () => {
      if (current.screen !== 'chat' || document.hidden) return;
      const bot = botById(current.botId);
      if (bot && (bot.status === 'working' || bot.status === 'waiting')) {
        await loadMessages();
        renderMessages();
      }
    }, 1800);
  }
  function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = 0; } }

  function nearBottom(el) { return el.scrollHeight - el.scrollTop - el.clientHeight < 160; }

  function buildMessage(m, bot) {
    if (m.kind === 'tool_call' && m.tool) return buildToolCard(m);
    if (m.kind === 'notice') return h('div', { class: 'notice', dataset: { mid: m.id }, text: m.content || '' });
    if (m.kind === 'error') return h('div', { class: 'error-msg', dataset: { mid: m.id }, text: m.content || 'Error' });
    if (m.role === 'user') return h('div', { class: 'msg user', dataset: { mid: m.id }, text: m.content || '' });
    if (m.kind === 'question') {
      return h('div', { class: 'msg bot', dataset: { mid: m.id } },
        h('span', { class: 'mini-avatar', text: initials(bot ? bot.name : 'AI') }),
        h('div', { class: 'msg-who' }, (bot ? bot.name : 'Program'), h('span', { class: 'time', text: fmtTime(m.created_at) })),
        h('div', { class: 'error-msg', text: m.content || '' }),
      );
    }
    const wrap = h('div', { class: 'msg bot' + (bot ? ' ' + colorClass(bot.color) : ''), dataset: { mid: m.id } });
    wrap.appendChild(h('span', { class: 'mini-avatar', text: initials(bot ? bot.name : 'AI') }));
    wrap.appendChild(h('div', { class: 'msg-who' }, (bot ? bot.name : 'Program'), h('span', { class: 'time', text: fmtTime(m.created_at) })));
    if (m.reasoning) {
      const think = h('details', { class: 'think' },
        h('summary', { text: m.streaming && !m.content ? 'Thinking…' : 'Thinking' }),
        h('pre', { text: m.reasoning }),
      );
      wrap.appendChild(think);
    }
    if (m.content) {
      const md = mdEl(m.content);
      md.classList.add('md');
      wrap.appendChild(md);
    } else if (m.streaming) {
      wrap.appendChild(h('div', { class: 'typing' }, h('i'), h('i'), h('i')));
    }
    return wrap;
  }

  function buildToolCard(m) {
    const t = m.tool || {};
    const status = t.status || 'running';
    const labels = { running: 'Running', done: 'Done', error: 'Failed', awaiting_approval: 'Needs approval', cancelled: 'Stopped', denied: 'Denied' };
    const cls = status === 'done' ? 'ok' : status === 'running' ? 'run' : status === 'awaiting_approval' ? 'wait' : status === 'error' || status === 'denied' ? 'err' : '';
    const open = openTools.has(m.id);
    const card = h('div', { class: 'tool' + (open ? ' open' : ''), dataset: { mid: m.id } });
    const head = h('button', { class: 'tool-head', type: 'button', 'aria-expanded': open ? 'true' : 'false' },
      h('span', { class: 'tool-ic' }, icon(ICONS.tool, 15)),
      h('span', { class: 'tool-name', text: t.name || 'tool' }),
      h('span', { class: 'tool-arg', text: shortJson(t.args || {}, 48) }),
      h('span', { class: 'tool-st ' + cls, text: labels[status] || status }),
    );
    const body = h('div', { class: 'tool-body' },
      h('p', { class: 'tool-label', text: 'Arguments' }),
      h('pre', { text: JSON.stringify(t.args || {}, null, 2) }),
      h('p', { class: 'tool-label', text: 'Result' }),
      h('pre', { text: t.result ? String(t.result) : (status === 'running' ? 'Working…' : status === 'awaiting_approval' ? 'Waiting for your approval.' : '(no output)') }),
    );
    head.addEventListener('click', () => {
      const nowOpen = !card.classList.contains('open');
      card.classList.toggle('open', nowOpen);
      head.setAttribute('aria-expanded', nowOpen ? 'true' : 'false');
      if (nowOpen) openTools.add(m.id); else openTools.delete(m.id);
    });
    card.append(head, body);
    return card;
  }

  function renderMessages() {
    if (current.screen !== 'chat' || !current.els.msgs) return;
    const box = current.els.msgs;
    const stick = nearBottom(box);
    const bot = botById(current.botId);
    clear(box);

    // approvals for this program first
    const mine = (state.approvals || []).filter(a => a.bot_id === current.botId);
    for (const a of mine) box.appendChild(buildApproval(a));

    if (!state.messages.length) {
      if (!mine.length) {
        box.appendChild(h('div', { class: 'empty' },
          h('span', { class: 'diamond' }),
          h('h3', { text: (bot ? bot.name : 'Program') + ' is ready' }),
          h('p', { text: bot && bot.role ? bot.role : 'Type a message below to get started.' }),
        ));
      }
    } else {
      let lastRole = '';
      let lastDay = '';
      for (const m of state.messages) {
        const day = m.created_at ? new Date(m.created_at).toDateString() : '';
        if (day && day !== lastDay && state.messages.length > 12) {
          box.appendChild(h('div', { class: 'day-sep', text: new Date(m.created_at).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }) }));
          lastDay = day;
        }
        const node = buildMessage(m, bot);
        if (m.role === 'user' && lastRole !== 'user' && node.classList.contains('notice')) { /* noop */ }
        box.appendChild(node);
        lastRole = m.role;
      }
      // typing indicator while working and nothing streaming yet
      if (bot && bot.status === 'working' && !state.messages.some(m => m.streaming)) {
        box.appendChild(h('div', { class: 'msg bot ' + colorClass(bot.color) },
          h('span', { class: 'mini-avatar', text: initials(bot.name) }),
          h('div', { class: 'msg-who' }, bot.name),
          h('div', { class: 'typing' }, h('i'), h('i'), h('i')),
        ));
      }
    }
    if (stick) box.scrollTop = box.scrollHeight;
  }
  function scheduleMessagesRender() {
    if (deltaFrame) return;
    deltaFrame = requestAnimationFrame(() => { deltaFrame = 0; renderMessages(); updateChatHeader(); });
  }

  function upsertMessage(m) {
    if (!m || state.messagesBotId !== current.botId) return;
    const idx = state.messages.findIndex(x => x.id === m.id);
    if (idx >= 0) state.messages[idx] = Object.assign({}, state.messages[idx], m);
    else {
      state.messages.push(m);
      state.messages.sort((a, b) => a.id - b.id);
    }
  }

  function applyDelta(d) {
    if (current.screen !== 'chat' || !d || d.bot_id !== current.botId) return;
    const m = state.messages.find(x => x.id === d.message_id);
    if (!m || (d.offset !== undefined && d.offset > (m[d.field] || '').length)) {
      scheduleMessagesRefresh();
      return;
    }
    const field = d.field === 'reasoning' ? 'reasoning' : 'content';
    const cur = m[field] || '';
    if (d.offset === undefined || d.offset === cur.length) m[field] = cur + (d.text || '');
    else if (d.offset < cur.length) m[field] = cur.slice(0, d.offset) + (d.text || '');
    else m[field] = cur + (d.text || '');
    scheduleMessagesRender();
  }

  async function sendMessage() {
    if (current.screen !== 'chat') return;
    const input = current.els.input;
    const text = (input.value || '').trim();
    if (!text) return;
    const botId = current.botId;
    current.els.send.disabled = true;
    try {
      await api('/api/bots/' + botId + '/messages', { method: 'POST', body: { text } });
      if (current.screen === 'chat' && current.botId === botId) {
        input.value = '';
        input.style.height = 'auto';
        await loadMessages();
        renderMessages();
        scheduleStateRefresh();
        requestAnimationFrame(() => { const box = current.els.msgs; if (box) box.scrollTop = box.scrollHeight; });
      }
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      if (current.els.send) current.els.send.disabled = !(current.els.input && current.els.input.value.trim());
    }
  }
  async function stopRun() {
    try { await api('/api/bots/' + current.botId + '/stop', { method: 'POST', body: {} }); await loadMessages(); renderMessages(); scheduleStateRefresh(); }
    catch (err) { toast(err.message, 'err'); }
  }
  async function resumeRun() {
    try { await api('/api/bots/' + current.botId + '/resume', { method: 'POST', body: {} }); scheduleStateRefresh(); }
    catch (err) { toast(err.message, 'err'); }
  }

  // ---- sheets -------------------------------------------------------------------------------
  function openSheet(title, content, { onClose } = {}) {
    closeSheet();
    clear(sheetPanel);
    sheetPanel.appendChild(h('div', { class: 'sheet-handle' }));
    sheetPanel.appendChild(h('div', { class: 'sheet-head' },
      h('h2', { id: 'sheet-title', text: title }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', onClick: () => closeSheet() }, icon(ICONS.x)),
    ));
    sheetPanel.appendChild(content);
    sheet.hidden = false;
    sheetPanel._onClose = onClose || null;
  }
  function closeSheet() {
    if (!sheet || sheet.hidden) return;
    const cb = sheetPanel._onClose;
    sheetPanel._onClose = null;
    sheet.hidden = true;
    clear(sheetPanel);
    if (cb) cb();
  }
  sheet.addEventListener('click', (ev) => { if (ev.target === sheet) closeSheet(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeSheet(); });

  function toggleRow(title, sub, checked, onChange) {
    const input = h('input', { type: 'checkbox', checked });
    input.addEventListener('change', () => onChange(input.checked));
    return h('label', { class: 'toggle-row' },
      h('span', { class: 'grow' }, h('div', { class: 't-title', text: title }), h('div', { class: 't-sub', text: sub })),
      h('span', { class: 'switch' }, input, h('span', { class: 'track' })),
    );
  }

  function openNewBotSheet() {
    if (!state.providers.length) { openProviderSheet(); return; }
    let color = COLORS[state.bots.length % COLORS.length];
    let ask = false;
    const errorEl = h('div', { class: 'error-msg', hidden: true });
    const nameInput = h('input', { class: 'input', type: 'text', placeholder: 'e.g. Scout', maxlength: '60', autocomplete: 'off', autocapitalize: 'words' });
    const roleInput = h('input', { class: 'input', type: 'text', placeholder: 'e.g. Research assistant', maxlength: '400', autocomplete: 'off' });
    const defaultProv = state.providers.find(x => x.is_default) || state.providers[0];
    const providerSel = h('select', { class: 'input' }, state.providers.map(p => h('option', { value: p.id, selected: Boolean(defaultProv && p.id === defaultProv.id), text: (p.name || 'Provider') + (p.model ? ' · ' + p.model : '') })));
    const dots = h('div', { class: 'color-dots' }, COLORS.map(c => h('button', {
      class: 'color-dot c-' + c + (c === color ? ' is-on' : ''), type: 'button', 'aria-label': c, dataset: { color: c },
      onClick: () => {
        color = c;
        for (const b of dots.children) b.classList.toggle('is-on', b.dataset.color === c);
      },
    })));
    const createBtn = h('button', { class: 'btn btn-primary', type: 'button', text: 'Create program' });
    const form = h('div', { class: 'stack' },
      h('div', { class: 'field' }, h('label', { text: 'Name' }), nameInput),
      h('div', { class: 'field' }, h('label', { text: 'Role (optional)' }), roleInput),
      h('div', { class: 'field' }, h('span', { class: 'field-label', text: 'Colour' }), dots),
      h('div', { class: 'field' }, h('label', { text: 'AI model' }), providerSel),
      toggleRow('Ask before actions', 'Review each command and file change first', ask, (v) => { ask = v; }),
      errorEl,
      h('div', { class: 'sheet-actions' },
        h('button', { class: 'btn btn-ghost', type: 'button', text: 'Cancel', onClick: () => closeSheet() }),
        createBtn,
      ),
    );
    const submit = async () => {
      const name = nameInput.value.trim();
      if (!name) { errorEl.textContent = 'Give the program a name.'; errorEl.hidden = false; nameInput.focus(); return; }
      createBtn.disabled = true; createBtn.textContent = 'Creating…'; errorEl.hidden = true;
      try {
        const res = await api('/api/bots', { method: 'POST', body: {
          name, role: roleInput.value.trim(), color,
          provider_id: Number(providerSel.value), approval_mode: ask ? 'ask' : 'auto',
          allow_internet: true, brain_review: false,
        } });
        const bot = (res && res.bot) || res;
        closeSheet();
        await refreshState();
        toast(name + ' is ready');
        if (bot && bot.id) go('#/chat/' + bot.id);
      } catch (err) {
        errorEl.textContent = err.message; errorEl.hidden = false;
        createBtn.disabled = false; createBtn.textContent = 'Create program';
      }
    };
    createBtn.addEventListener('click', submit);
    nameInput.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); roleInput.focus(); } });
    openSheet('New program', form);
    setTimeout(() => nameInput.focus(), 60);
  }

  function openChatMenu() {
    const bot = botById(current.botId);
    if (!bot) return;
    const working = bot.status === 'working' || bot.status === 'waiting';
    const paused = bot.status === 'paused' || bot.paused;
    const askMode = bot.approval_mode === 'ask';
    const items = [];
    if (working) items.push(h('button', { class: 'menu-item', type: 'button', text: 'Stop the current run', onClick: async () => { closeSheet(); await stopRun(); } }));
    if (paused) items.push(h('button', { class: 'menu-item', type: 'button', text: 'Resume program', onClick: async () => { closeSheet(); await resumeRun(); } }));
    else items.push(h('button', { class: 'menu-item', type: 'button', text: 'Pause program', onClick: async () => {
      closeSheet();
      try { await api('/api/bots/' + bot.id + '/pause', { method: 'POST', body: {} }); scheduleStateRefresh(); } catch (err) { toast(err.message, 'err'); }
    } }));
    items.push(h('button', { class: 'menu-item', type: 'button', text: askMode ? 'Stop asking before actions' : 'Ask before actions', onClick: async () => {
      closeSheet();
      try { await api('/api/bots/' + bot.id, { method: 'PUT', body: { approval_mode: askMode ? 'auto' : 'ask' } }); await refreshState(); toast(askMode ? 'Programs act freely now' : 'You will approve actions first'); }
      catch (err) { toast(err.message, 'err'); }
    } }));
    items.push(h('button', { class: 'menu-item', type: 'button', text: 'Reset conversation', onClick: async () => {
      closeSheet();
      if (!confirm('Clear this conversation? Brain files and files on the PC are kept.')) return;
      try { await api('/api/bots/' + bot.id + '/reset', { method: 'POST', body: {} }); await loadMessages(); renderMessages(); toast('Conversation cleared'); }
      catch (err) { toast(err.message, 'err'); }
    } }));
    items.push(h('button', { class: 'menu-item', type: 'button', text: 'Open in full SPENCETRON UI', onClick: () => { closeSheet(); location.href = '/?ui=full#/bot/' + bot.id + '/chat'; } }));
    items.push(h('button', { class: 'menu-item danger', type: 'button', text: 'Delete program…', onClick: async () => {
      closeSheet();
      if (!confirm('Delete ' + (bot.name || bot.slug) + ' and its folder on this PC? This cannot be undone.')) return;
      try { await api('/api/bots/' + bot.id, { method: 'DELETE' }); toast('Deleted ' + (bot.name || bot.slug)); go('#/programs'); await refreshState(); }
      catch (err) { toast(err.message, 'err'); }
    } }));
    openSheet(bot.name || 'Program', h('div', { class: 'menu-list' }, items));
  }

  // ---- settings screen ----------------------------------------------------------------------
  function renderSettings() {
    if (current.screen !== 'settings') return;
    const scroll = view.scrollTop;
    clear(view);
    removeFab();
    view.appendChild(h('div', { class: 'screen-title' },
      h('h1', { text: 'Settings' }),
      h('span', { class: 'sub', text: 'Local mode · no VM' }),
    ));

    view.appendChild(h('div', { class: 'section-label', text: 'AI models' }));
    if (!state.providers.length) {
      view.appendChild(h('div', { class: 'card empty' },
        h('h3', { text: 'No AI model yet' }),
        h('p', { text: 'Connect DeepSeek, OpenAI, Claude or a local Ollama server.' }),
        h('button', { class: 'btn btn-primary', type: 'button', text: 'Add AI model', onClick: () => openProviderSheet() }),
      ));
    } else {
      for (const p of state.providers) view.appendChild(buildProviderCard(p));
      view.appendChild(h('button', { class: 'btn btn-block', type: 'button', onClick: () => openProviderSheet() }, icon(ICONS.plus, 18), 'Add another model'));
    }

    view.appendChild(h('div', { class: 'section-label', text: 'About' }));
    view.appendChild(h('div', { class: 'card stack' },
      h('div', { class: 'row' },
        h('span', { class: 'diamond' }),
        h('div', { class: 'grow' },
          h('strong', { text: 'SPENCETRON local mode' }),
          h('div', { class: 'hint', text: 'Runs directly on this Windows PC using its own CPU, memory and disk — no VM, no WSL.' }),
        ),
      ),
      h('div', { class: 'hint', text: 'Server version ' + (state.version || '0.1.0') + '. Programs run tools as your Windows user; their file workspace is a folder per program under %LOCALAPPDATA%\\Spencetron-Android\\bots.' }),
      h('button', { class: 'btn btn-block', type: 'button', onClick: () => { location.href = '/?ui=full'; } }, icon(ICONS.external, 18), 'Open full SPENCETRON UI'),
      h('div', { class: 'hint', text: 'The full UI has every advanced tab (brain files, resources, routines, MCP, audit log). Reopen the app to come back to this simple view.' }),
    ));
    view.scrollTop = scroll;
  }

  function isLoopbackUrl(url) {
    try { const h = new URL(url).hostname.toLowerCase(); return h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]'; }
    catch (err) { return false; }
  }
  function keyHelpUrl(presetKey) {
    if (presetKey === 'deepseek') return 'https://platform.deepseek.com/api_keys';
    if (presetKey === 'openai') return 'https://platform.openai.com/api-keys';
    if (presetKey === 'claude') return 'https://console.anthropic.com/settings/keys';
    return '';
  }
  function presetOf(p) {
    const url = String((p && p.base_url) || '').replace(/\/+$/, '').toLowerCase();
    return PRESETS.find(x => x.key !== 'custom' && x.base_url.replace(/\/+$/, '').toLowerCase() === url) || PRESETS[PRESETS.length - 1];
  }

  function buildProviderCard(p) {
    const result = h('div', { class: 'prov-result', hidden: true });
    const testBtn = h('button', { class: 'btn btn-small', type: 'button', text: 'Test' });
    testBtn.addEventListener('click', async () => {
      testBtn.disabled = true; testBtn.textContent = 'Testing…';
      try {
        const r = await api('/api/providers/' + p.id + '/test', { method: 'POST', body: {} });
        result.className = 'prov-result ' + (r.ok ? 'ok' : 'err');
        result.textContent = (r.ok ? 'Reply OK' : 'Failed') + (r.ok && !r.tools_ok ? ' (tools not supported)' : '') +
          (r.latency_ms ? ' · ' + r.latency_ms + ' ms' : '') + (r.detail ? '\n' + r.detail : '');
        result.hidden = false;
      } catch (err) {
        result.className = 'prov-result err'; result.textContent = err.message; result.hidden = false;
      } finally { testBtn.disabled = false; testBtn.textContent = 'Test'; }
    });
    const editBtn = h('button', { class: 'btn btn-small', type: 'button', text: (p.has_key || isLoopbackUrl(p.base_url)) ? 'Edit' : 'Add key', onClick: () => {
      const preset = presetOf(p);
      openProviderSheet(preset.key, p);
    } });
    const delBtn = h('button', { class: 'btn btn-small btn-danger', type: 'button', text: 'Remove' });
    delBtn.addEventListener('click', async () => {
      if (!confirm('Remove ' + (p.name || 'this model') + '? Programs using it will need another model.')) return;
      try { await api('/api/providers/' + p.id, { method: 'DELETE' }); await refreshState(); toast('Removed'); }
      catch (err) { toast(err.message, 'err'); }
    });
    return h('div', { class: 'card prov-card' },
      h('div', { class: 'prov-head' },
        h('div', { class: 'grow' },
          h('div', { class: 'row' },
            h('span', { class: 'prov-name', text: p.name || 'Model' }),
            p.is_default ? h('span', { class: 'tag', text: 'Default' }) : null,
          ),
          h('div', { class: 'prov-model', text: p.model || 'no model chosen' }),
          h('div', { class: 'prov-url', text: (p.protocol === 'anthropic' ? 'Anthropic · ' : 'OpenAI-compatible · ') + (p.base_url || '') }),
        ),
      ),
      (!p.has_key && !isLoopbackUrl(p.base_url)) ? h('div', { class: 'warn-line', text: 'No API key saved — an API key is required for this endpoint. Tap Add key.' }) : null,
      h('div', { class: 'prov-actions' }, testBtn, editBtn, delBtn),
      result,
    );
  }

  function openProviderSheet(presetKey = 'deepseek', existing = null) {
    const editing = Boolean(existing);
    const startPreset = existing ? presetOf(existing) : (PRESETS.find(p => p.key === presetKey) || PRESETS[0]);
    let activePreset = startPreset;
    const errorEl = h('div', { class: 'error-msg', hidden: true });
    const nameInput = h('input', { class: 'input', type: 'text', placeholder: 'Name', maxlength: '80', autocomplete: 'off' });
    const baseInput = h('input', { class: 'input', type: 'url', placeholder: 'https://…/v1', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
    const modelInput = h('input', { class: 'input', type: 'text', placeholder: 'Model name', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
    const keyInput = h('input', { class: 'input', type: 'password', placeholder: 'API key', autocomplete: 'off' });
    const protoSel = h('select', { class: 'input' },
      h('option', { value: 'openai', text: 'OpenAI-compatible' }),
      h('option', { value: 'anthropic', text: 'Anthropic (Claude)' }),
    );
    const hintEl = h('div', { class: 'hint' });
    const testOut = h('div', { class: 'prov-result', hidden: true });
    const chips = h('div', { class: 'preset-chips' });
    for (const preset of PRESETS) {
      chips.appendChild(h('button', {
        class: 'chip' + (preset.key === activePreset.key ? ' is-on' : ''), type: 'button', text: preset.label, dataset: { key: preset.key },
        onClick: () => applyPreset(preset),
      }));
    }
    function applyPreset(preset) {
      activePreset = preset;
      for (const c of chips.children) c.classList.toggle('is-on', c.dataset.key === preset.key);
      if (preset.key !== 'custom' || !editing) nameInput.value = preset.name;
      baseInput.value = preset.base_url;
      baseInput.placeholder = preset.placeholder || 'https://…/v1';
      modelInput.value = preset.model;
      protoSel.value = preset.protocol;
      const helpUrl = keyHelpUrl(preset.key);
      if (preset.key === 'local') {
        hintEl.textContent = 'Local Ollama needs no API key. Start Ollama on this PC (for example qwen2.5:14b) and use its OpenAI endpoint.';
        keyInput.placeholder = 'No API key needed for a local server';
      } else if (helpUrl) {
        hintEl.textContent = 'Paste your own ' + preset.label + ' API key (' + helpUrl + '). Keys must not be shared or taken from others.';
        keyInput.placeholder = 'Paste your ' + preset.label + ' API key';
      } else {
        hintEl.textContent = preset.hint || '';
        keyInput.placeholder = 'API key (leave empty only for a keyless local server)';
      }
    }
    if (editing) {
      nameInput.value = existing.name || '';
      baseInput.value = existing.base_url || '';
      modelInput.value = existing.model || '';
      protoSel.value = existing.protocol || 'openai';
      const helpUrl = keyHelpUrl(startPreset.key);
      hintEl.textContent = existing.has_key
        ? 'A key is already saved (not shown). Leave the key field empty to keep it, or paste a new key to replace it.'
        : (helpUrl ? 'No API key saved yet. Paste your own ' + startPreset.label + ' API key (' + helpUrl + ').' : (startPreset.hint || ''));
      keyInput.placeholder = existing.has_key ? 'Leave blank to keep the saved key' : 'Paste your API key';
      for (const c of chips.children) c.classList.toggle('is-on', c.dataset.key === startPreset.key);
    } else {
      applyPreset(activePreset);
    }

    const needsKeyNow = () => {
      if (activePreset.key === 'deepseek' || activePreset.key === 'openai' || activePreset.key === 'claude') return true;
      if (activePreset.key === 'local') return false;
      return !isLoopbackUrl(baseInput.value.trim()); // custom: keyless only for loopback
    };

    let saved = false;
    const saveBtn = h('button', { class: 'btn btn-primary', type: 'button', text: editing ? 'Save changes' : 'Save model' });
    const doneBtn = h('button', { class: 'btn btn-primary', type: 'button', text: 'Done', hidden: true, onClick: () => closeSheet() });
    saveBtn.addEventListener('click', async () => {
      if (saved) { closeSheet(); return; }
      const body = {
        name: nameInput.value.trim(), protocol: protoSel.value,
        base_url: baseInput.value.trim(), model: modelInput.value.trim(),
      };
      const key = keyInput.value.trim();
      if (!body.name || !body.base_url || !body.model) { errorEl.textContent = 'Name, base URL and model are required.'; errorEl.hidden = false; return; }
      const alreadyHasKey = editing && existing.has_key;
      if (!key && !alreadyHasKey && needsKeyNow()) {
        const help = keyHelpUrl(activePreset.key);
        errorEl.textContent = activePreset.label + ' needs your own API key' + (help ? ' — create one at ' + help : '') +
          '. For a free offline model, choose “Local (Ollama)” above instead.';
        errorEl.hidden = false; keyInput.focus(); return;
      }
      if (key) body.api_key = key;
      saveBtn.disabled = true; saveBtn.textContent = 'Saving…'; errorEl.hidden = true; testOut.hidden = true;
      try {
        const reply = await api(editing ? '/api/providers/' + existing.id : '/api/providers',
          { method: editing ? 'PUT' : 'POST', body });
        const p = (reply && (reply.provider || reply)) || {};
        saved = true;
        await refreshState();
        testOut.className = 'prov-result'; testOut.textContent = 'Saved. Testing the model…'; testOut.hidden = false;
        try {
          const r = await api('/api/providers/' + p.id + '/test', { method: 'POST', body: {} });
          testOut.className = 'prov-result ' + (r.ok ? 'ok' : 'err');
          testOut.textContent = 'Saved. ' + (r.ok ? (r.tools_ok ? 'Model replied and supports tool calls.' : 'Model replied, but tool calls are not supported.')
            : 'Test failed: ' + (r.detail || 'unknown error'));
        } catch (err2) {
          testOut.className = 'prov-result err';
          testOut.textContent = 'Saved, but the test failed: ' + err2.message;
        }
        saveBtn.hidden = true;
        doneBtn.hidden = false;
        toast(editing ? 'AI model updated' : 'AI model added');
      } catch (err) {
        errorEl.textContent = err.message; errorEl.hidden = false;
        saveBtn.disabled = false; saveBtn.textContent = editing ? 'Save changes' : 'Save model';
      }
    });
    const form = h('div', { class: 'stack' },
      h('div', { class: 'field' }, h('span', { class: 'field-label', text: 'Start from a preset' }), chips),
      h('div', { class: 'field' }, h('label', { text: 'Name' }), nameInput),
      h('div', { class: 'field' }, h('label', { text: 'Base URL' }), baseInput),
      h('div', { class: 'field' }, h('label', { text: 'Model' }), modelInput),
      h('div', { class: 'field' }, h('label', { text: 'API key' }), keyInput),
      h('div', { class: 'field' }, h('label', { text: 'Protocol' }), protoSel),
      hintEl, errorEl, testOut,
      h('div', { class: 'sheet-actions' },
        h('button', { class: 'btn btn-ghost', type: 'button', text: 'Cancel', onClick: () => closeSheet() }),
        saveBtn,
        doneBtn,
      ),
    );
    openSheet(editing ? 'Edit AI model' : 'Add AI model', form);
  }

  // ---- state & events -----------------------------------------------------------------------
  function scheduleStateRefresh() {
    clearTimeout(stateTimer);
    stateTimer = setTimeout(() => { refreshState(); }, 140);
  }
  async function refreshState() {
    try {
      const s = await api('/api/state');
      state.bots = s.bots || [];
      state.providers = s.providers || [];
      state.approvals = s.pending_approvals || [];
      state.kill = Boolean(s.kill);
      state.version = s.version || '';
      state.loaded = true;
      setOnline(true);
    } catch (err) {
      setOnline(false);
      if (!state.loaded) { state.loaded = true; }
      return;
    }
    if (current.screen === 'programs') renderPrograms();
    else if (current.screen === 'settings') renderSettings();
    else if (current.screen === 'chat') {
      if (!botById(current.botId)) { go('#/programs'); return; }
      updateChatHeader();
      renderMessages();
    }
  }

  function handleEvent(type, data) {
    if (type !== 'message.delta') setOnline(true);
    if (type === 'message.delta') { applyDelta(data); return; }
    if (type === 'message.created' || type === 'message.updated') {
      const m = data.message;
      if (m && current.screen === 'chat' && m.bot_id === current.botId) {
        upsertMessage(m);
        scheduleMessagesRender();
      }
      scheduleStateRefresh();
      return;
    }
    if (type === 'message.deleted') {
      if (current.screen === 'chat' && data.bot_id === current.botId) {
        state.messages = state.messages.filter(x => x.id !== data.message_id);
        scheduleMessagesRender();
      }
      return;
    }
    if (type === 'bot.updated' || type === 'bot.deleted' || type === 'bots.reordered' || type === 'grid.updated' ||
        type === 'providers.updated' || type === 'approval.created' || type === 'approval.resolved') {
      scheduleStateRefresh();
      if (current.screen === 'chat') scheduleMessagesRefresh();
    }
  }

  function connectEvents() {
    if (es) { try { es.close(); } catch (err) { /* ignore */ } }
    try { es = new EventSource('/api/events'); } catch (err) { return; }
    es.onopen = () => {
      setOnline(true);
      scheduleStateRefresh();
      if (current.screen === 'chat') scheduleMessagesRefresh();
    };
    es.onerror = () => { setOnline(false); };
    for (const type of EVENTS) {
      es.addEventListener(type, (ev) => {
        let data = {};
        try { data = JSON.parse(ev.data); } catch (err) { data = {}; }
        handleEvent(type, data);
      });
    }
  }

  window.addEventListener('hashchange', route);
  window.addEventListener('unhandledrejection', (ev) => { toast((ev.reason && ev.reason.message) || 'Something went wrong', 'err'); });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { scheduleStateRefresh(); if (current.screen === 'chat') scheduleMessagesRefresh(); }
  });

  // ---- boot ---------------------------------------------------------------------------------
  if (!location.hash || location.hash === '#' || location.hash === '#/') {
    history.replaceState(null, '', '#/programs');
  }
  connectEvents();
  refreshState().then(route);
  setInterval(() => { if (document.hidden) return; if (es && es.readyState === 2) connectEvents(); }, 5000);
})();
