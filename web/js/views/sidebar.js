// Sidebar: search + program list + NEW PROGRAM (SPEC §5 layout).

import { add, h, button, icon, clear, replace, avatar, relTime, statusLabel, statusClass, truncate } from '../dom.js';
import { state, on, botList, pendingApprovals } from '../store.js';

export function initSidebar(root, { newProgram }) {
  const search = h('input', {
    type: 'search', class: 'side-search-input', placeholder: 'Search programs', 'aria-label': 'Search programs',
    autocomplete: 'off', spellcheck: false,
  });
  const list = h('ul', { class: 'bot-list', 'aria-label': 'Programs' });
  const empty = h('div', { class: 'side-empty', hidden: true });
  const count = h('span', { class: 'side-count', text: '' });
  const addBtn = button('New program', { icon: 'plus', cls: 'primary block', onClick: newProgram });

  add(root, 
    h('div', { class: 'side-search' }, icon('search'), search),
    h('div', { class: 'side-heading' }, h('span', { class: 'label', text: 'Programs' }), count),
    h('nav', { class: 'side-scroll', 'aria-label': 'Programs' }, list, empty),
    h('div', { class: 'side-foot' }, addBtn));

  let scheduled = false;
  const rows = new Map(); // bot id → {li, link, avatarSlot, avatarKey, dot, name, time, preview, status, count}
  let emptyKind = '';

  // Rows are created once and patched in place. Replacing a row's nodes on every bot.updated
  // (several a second while a program works) swallowed clicks that straddled an update and
  // restarted the tracer / status-dot animations; so nothing below writes to the DOM unless
  // the value really changed.
  const setText = (node, value) => {
    if (node.textContent !== value) node.textContent = value;
  };
  const setAttr = (node, name, value) => {
    if (value == null) {
      if (node.hasAttribute(name)) node.removeAttribute(name);
    } else if (node.getAttribute(name) !== value) {
      node.setAttribute(name, value);
    }
  };

  function createRow(bot) {
    const row = {
      avatarSlot: h('span', { class: 'bot-avatar-slot' }),
      avatarKey: '',
      dot: h('span', { class: 'status-dot' }),
      name: h('span', { class: 'bot-name' }),
      time: h('span', { class: 'bot-time' }),
      preview: h('span', { class: 'bot-preview' }),
      status: h('span', { class: 'bot-status' }),
      count: h('span', { class: 'count', hidden: true }),
    };
    row.link = h('a', { class: 'bot-item', dataset: { id: String(bot.id) } },
      h('span', { class: 'bot-avatar' }, row.avatarSlot, row.dot),
      h('span', { class: 'bot-main' },
        h('span', { class: 'bot-row' }, row.name, row.time),
        row.preview,
        h('span', { class: 'bot-row' }, row.status, row.count)));
    row.li = h('li', null, row.link);
    return row;
  }

  function patchRow(row, bot) {
    const active = state.route.view === 'bot' && state.route.botId === bot.id;
    const pending = pendingApprovals(bot.id).length;
    const detail = bot.status === 'working' && bot.status_detail ? ` · ${bot.status_detail}` : '';
    const cls = ['bot-item', `c-${bot.color || 'cyan'}`, statusClass(bot.status), active ? 'is-active' : ''].filter(Boolean).join(' ');
    if (row.link.className !== cls) row.link.className = cls;
    setAttr(row.link, 'href', `#/bot/${bot.id}/${active ? state.route.tab : 'chat'}`);
    setAttr(row.link, 'aria-current', active ? 'page' : null);
    const avatarKey = `${bot.name}\n${bot.color}`;
    if (row.avatarKey !== avatarKey) {
      row.avatarKey = avatarKey;
      replace(row.avatarSlot, avatar(bot));
    }
    setAttr(row.dot, 'title', statusLabel(bot.status));
    setText(row.name, bot.name || '');
    setText(row.time, relTime(bot.last_activity_at) || '');
    setText(row.preview, truncate(bot.last_message || bot.role || 'No messages yet', 90));
    setText(row.status, `${statusLabel(bot.status)}${detail}`);
    if (row.count.hidden !== !pending) row.count.hidden = !pending;
    setText(row.count, pending ? String(pending) : '');
    setAttr(row.count, 'title', pending ? `${pending} pending approval${pending === 1 ? '' : 's'}` : null);
  }

  function renderEmpty(kind) {
    if (empty.hidden !== !kind) empty.hidden = !kind;
    if (kind === emptyKind) return; // same state: keep its nodes (and the Clear search button)
    emptyKind = kind;
    clear(empty);
    if (kind === 'loading') {
      add(empty, h('div', { class: 'spinner small' }), h('p', { class: 'empty', text: 'Contacting the grid…' }));
    } else if (kind === 'none') {
      add(empty, h('p', { class: 'empty', text: 'No programs yet' }),
        h('p', { class: 'hint', text: 'A program is an AI worker with its own Linux desktop, browser and terminal.' }));
    } else if (kind === 'nomatch') {
      add(empty, h('p', { class: 'empty', text: 'No match' }),
        button('Clear search', { cls: 'ghost small', onClick: () => {
          search.value = '';
          render();
          search.focus();
        } }));
    }
  }

  function render() {
    scheduled = false;
    const query = search.value.trim().toLowerCase();
    const all = botList();
    const shown = query
      ? all.filter((b) => `${b.name} ${b.role} ${b.slug}`.toLowerCase().includes(query))
      : all;
    const keep = new Set(shown.map((b) => b.id));
    for (const [id, row] of rows) {
      if (keep.has(id)) continue;
      row.li.remove();
      rows.delete(id);
    }
    shown.forEach((bot, index) => {
      let row = rows.get(bot.id);
      if (!row) {
        row = createRow(bot);
        rows.set(bot.id, row);
      }
      patchRow(row, bot);
      // Move a row only when it is out of place: moving a node restarts its animations too.
      if (list.children[index] !== row.li) list.insertBefore(row.li, list.children[index] || null);
    });
    setText(count, all.length ? String(all.length) : '');
    renderEmpty(shown.length ? '' : !state.ready ? 'loading' : !all.length ? 'none' : 'nomatch');
  }

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    window.requestAnimationFrame(render);
  }

  search.addEventListener('input', render);
  search.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && search.value) {
      search.value = '';
      render();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      list.querySelector('a')?.focus();
    }
  });
  list.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const links = Array.from(list.querySelectorAll('a'));
    const index = links.indexOf(document.activeElement);
    if (index === -1) return;
    e.preventDefault();
    const next = links[index + (e.key === 'ArrowDown' ? 1 : -1)];
    if (next) next.focus();
    else if (e.key === 'ArrowUp') search.focus();
  });

  on('bots', schedule);
  on('bot', schedule);
  on('route', schedule);
  on('approvals', schedule);
  // Relative times ("3m") drift; refresh them once a minute.
  window.setInterval(schedule, 60000);
  render();
}
