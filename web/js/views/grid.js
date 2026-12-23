// Grid view: a tile per program with a live thumbnail (SPEC §5 "Grid view").
// Thumbnails come from /api/bots/{id}/screenshot and refresh every 3 s while the view is
// visible; each new frame is preloaded off-screen so tiles never flash.

import { imageUrl } from '../api.js';
import { add, h, button, icon, clear, statusLabel, statusClass, relTime, truncate, setBlobImage } from '../dom.js';
import { avatar } from '../avatars.js';
import { state, scope, botList, pendingApprovals } from '../store.js';

const REFRESH_MS = 3000;

export function mountGrid(container, ctx) {
  const subs = scope();
  const tiles = new Map(); // bot id → {node, img, veil, parts, loading, fails}
  const wrap = h('div', { class: 'grid-tiles' });
  const summary = h('p', { class: 'grid-summary muted' });
  const root = h('section', { class: 'grid-view scroll-view' },
    h('header', { class: 'grid-head' },
      h('div', null, h('h1', { text: 'The Grid' }), summary),
      button('New program', { icon: 'plus', cls: 'primary', onClick: ctx.newProgram })),
    wrap);
  add(container, root);
  document.title = 'Grid · SPENCETRON';

  function makeTile(bot) {
    const img = h('img', { class: 'tile-img', alt: '', hidden: true });
    const veil = h('div', { class: 'tile-veil' });
    const name = h('span', { class: 'tile-name' });
    const role = h('span', { class: 'tile-role' });
    const status = h('span', { class: 'tile-status' }, h('span', { class: 'dot' }), h('span', { class: 'tile-status-text' }));
    const activity = h('p', { class: 'tile-activity' });
    const badge = h('span', { class: 'count', hidden: true });
    const avatarSlot = h('span', { class: 'tile-avatar' });
    const node = h('a', { class: 'tile', href: `#/bot/${bot.id}/chat` },
      h('div', { class: 'tile-screen' }, img, veil),
      h('div', { class: 'tile-info' },
        avatarSlot,
        h('div', { class: 'tile-text' }, h('div', { class: 'tile-line' }, name, badge), role),
        status),
      activity);
    return { node, img, veil, name, role, status, activity, badge, avatarSlot, loading: false, fails: 0, shown: false };
  }

  function veilFor(tile, bot) {
    clear(tile.veil);
    const running = bot.desktop === 'running';
    if (running && tile.shown) {
      tile.veil.hidden = true;
      return;
    }
    tile.veil.hidden = false;
    if (bot.desktop === 'starting' || (running && tile.fails < 3)) {
      add(tile.veil, h('div', { class: 'spinner small' }), h('span', { text: running ? 'Acquiring signal' : 'Booting' }));
    } else if (running) {
      add(tile.veil, icon('monitor'), h('span', { text: 'No signal' }));
    } else {
      add(tile.veil, icon(bot.desktop === 'failed' ? 'warn' : 'power'),
        h('span', { text: bot.desktop === 'failed' ? 'Desktop failed' : 'Desktop stopped' }));
    }
  }

  function updateTile(bot) {
    const tile = tiles.get(bot.id);
    if (!tile) return;
    tile.node.className = `tile c-${bot.color || 'cyan'} ${statusClass(bot.status)}`;
    tile.node.setAttribute('aria-label', `${bot.name}, ${statusLabel(bot.status)}`);
    add(clear(tile.avatarSlot), avatar(bot, 'sm'));
    tile.name.textContent = bot.name;
    tile.role.textContent = bot.role || '';
    tile.status.querySelector('.tile-status-text').textContent = statusLabel(bot.status);
    const pending = pendingApprovals(bot.id).length;
    tile.badge.hidden = !pending;
    tile.badge.textContent = String(pending);
    tile.activity.textContent = bot.status_detail
      || (bot.last_message ? truncate(bot.last_message, 120) : 'No activity yet')
      + (bot.last_activity_at && !bot.status_detail ? ` · ${relTime(bot.last_activity_at)}` : '');
    if (bot.desktop !== 'running') {
      tile.shown = false;
      tile.img.hidden = true;
      tile.img.removeAttribute('src');
    }
    veilFor(tile, bot);
  }

  function render() {
    const bots = botList();
    const seen = new Set();
    for (const bot of bots) {
      seen.add(bot.id);
      if (!tiles.has(bot.id)) {
        const tile = makeTile(bot);
        tiles.set(bot.id, tile);
        add(wrap, tile.node);
      }
      updateTile(bot);
    }
    for (const [id, tile] of tiles) {
      if (!seen.has(id)) {
        tile.node.remove();
        tiles.delete(id);
      }
    }
    // Same order as the sidebar (botList). A tile moves only when out of place: moving a node
    // restarts its animations.
    bots.forEach((bot, index) => {
      const node = tiles.get(bot.id).node;
      if (wrap.children[index] !== node) wrap.insertBefore(node, wrap.children[index] || null);
    });
    wrap.querySelector('.state-block')?.remove();
    if (!bots.length) {
      add(wrap, h('div', { class: 'state-block' }, icon('grid', 'big'),
        h('h2', { text: state.ready ? 'The grid is empty' : 'Contacting the grid…' }),
        state.ready ? h('p', { class: 'muted', text: 'Create a program to give an AI its own Linux desktop, browser and terminal.' }) : null,
        state.ready ? button('New program', { icon: 'plus', cls: 'primary', onClick: ctx.newProgram }) : null));
    }
    const active = bots.filter((b) => b.status === 'working').length;
    const waiting = bots.filter((b) => b.status === 'waiting_user' || b.status === 'waiting_approval').length;
    summary.textContent = bots.length
      ? `${bots.length} program${bots.length === 1 ? '' : 's'} · ${active} working · ${waiting} waiting for user`
      : '';
  }

  function refreshShots() {
    if (document.hidden) return;
    for (const bot of botList()) {
      const tile = tiles.get(bot.id);
      if (!tile || tile.loading || bot.desktop !== 'running') continue;
      tile.loading = true;
      // Fetched with the session key and shown as a blob: URL (an <img src> cannot send it).
      imageUrl(`/api/bots/${bot.id}/screenshot?t=${Date.now()}`).then((src) => {
        tile.loading = false;
        if (tiles.get(bot.id) !== tile) {
          URL.revokeObjectURL(src);
          return;
        }
        tile.fails = 0;
        tile.shown = true;
        setBlobImage(tile.img, src);
        tile.img.hidden = false;
        tile.veil.hidden = true;
      }, () => {
        tile.loading = false;
        tile.fails += 1;
        if (tile.fails >= 3) {
          tile.shown = false;
          tile.img.hidden = true;
        }
        const now = state.bots.get(bot.id);
        if (now && tiles.get(bot.id) === tile) veilFor(tile, now);
      });
    }
  }

  subs.on('bots', render);
  subs.on('bot', (bot) => {
    if (tiles.has(bot.id)) updateTile(bot);
    else render();
  });
  subs.on('approvals', render);
  const onVisible = () => {
    if (!document.hidden) refreshShots();
  };
  document.addEventListener('visibilitychange', onVisible);
  render();
  refreshShots();
  const timer = window.setInterval(refreshShots, REFRESH_MS);

  return {
    destroy() {
      subs.dispose();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      for (const tile of tiles.values()) setBlobImage(tile.img, null);
      tiles.clear();
      root.remove();
    },
  };
}
