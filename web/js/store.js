// Client state: one snapshot from /api/state kept current by SSE events (SPEC §4.4),
// plus a tiny pub/sub so views re-render only on what they care about.
//
// Topics: 'bots' (any change to the list), 'bot' (Bot), 'bot.deleted' (id), 'providers',
// 'approvals', 'kill', 'conn', 'route', 'resync', 'brain' ({bot_id}), 'resources' ({bot_id};
// null: the shared list),
// and the raw message events 'message.created' | 'message.delta' | 'message.updated'.

const listeners = new Map();

export const state = {
  ready: false,
  version: '',
  hostname: '',
  browser: '',
  auth: '', // 'none' (no login) | 'password'
  bind: '', // address the server listens on
  allowFrom: [], // CYBERTRON_ALLOW_FROM: who may connect besides the grid machine itself
  kill: false,
  conn: 'connecting', // connecting | live | offline
  bots: new Map(), // id → Bot
  providers: [],
  approvals: new Map(), // id → pending Approval
  route: { view: 'bot', botId: null, tab: 'chat' },
};

export function on(topic, fn) {
  if (!listeners.has(topic)) listeners.set(topic, new Set());
  listeners.get(topic).add(fn);
  return () => listeners.get(topic)?.delete(fn);
}

export function emit(topic, payload) {
  const set = listeners.get(topic);
  if (!set) return;
  for (const fn of Array.from(set)) {
    try {
      fn(payload);
    } catch (err) {
      console.error(`listener for "${topic}" failed`, err);
    }
  }
}

/** Collects unsubscribe functions so a view can drop all its listeners at once. */
export function scope() {
  const offs = [];
  return {
    on(topic, fn) {
      offs.push(on(topic, fn));
    },
    add(off) {
      offs.push(off);
    },
    dispose() {
      while (offs.length) {
        try {
          offs.pop()();
        } catch (err) {
          console.error('cleanup failed', err);
        }
      }
    },
  };
}

export const getBot = (id) => state.bots.get(Number(id)) || null;

/** Bots in creation order: stable, so the sidebar never reshuffles under the pointer. */
export function botList() {
  return Array.from(state.bots.values()).sort((a, b) => a.id - b.id);
}

export function pendingApprovals(botId = null) {
  const all = Array.from(state.approvals.values()).sort((a, b) => a.id - b.id);
  return botId == null ? all : all.filter((a) => a.bot_id === Number(botId));
}

export function defaultProvider() {
  return state.providers.find((p) => p.is_default) || state.providers[0] || null;
}

export const getProvider = (id) => state.providers.find((p) => p.id === Number(id)) || null;

export function applySnapshot(snap) {
  state.version = snap.version || '';
  state.hostname = snap.hostname || '';
  state.browser = snap.browser || '';
  state.auth = snap.auth === 'none' || snap.auth === 'password' ? snap.auth : '';
  state.bind = typeof snap.bind === 'string' ? snap.bind : '';
  state.allowFrom = Array.isArray(snap.allow_from) ? snap.allow_from.filter((x) => typeof x === 'string') : [];
  const killChanged = state.kill !== Boolean(snap.kill);
  state.kill = Boolean(snap.kill);

  const before = new Set(state.bots.keys());
  state.bots = new Map((snap.bots || []).map((bot) => [bot.id, bot]));
  for (const id of before) {
    if (!state.bots.has(id)) emit('bot.deleted', id);
  }
  state.providers = Array.isArray(snap.providers) ? snap.providers : [];
  state.approvals = new Map(
    (snap.pending_approvals || []).filter((a) => a.status === 'pending' || !a.status).map((a) => [a.id, a]),
  );
  const first = !state.ready;
  state.ready = true;

  emit('bots');
  for (const bot of state.bots.values()) emit('bot', bot);
  emit('providers');
  emit('approvals');
  if (killChanged || first) emit('kill', state.kill);
}

export function setProviders(providers) {
  state.providers = providers;
  emit('providers');
}

export function setConn(conn) {
  if (state.conn === conn) return;
  state.conn = conn;
  emit('conn', conn);
}

export function setRoute(route) {
  state.route = route;
  emit('route', route);
}

export function upsertBot(bot) {
  if (!bot || bot.id == null) return;
  const isNew = !state.bots.has(bot.id);
  state.bots.set(bot.id, bot);
  if (isNew) emit('bots');
  emit('bot', bot);
}

export function removeBot(id) {
  const key = Number(id);
  if (!state.bots.delete(key)) return;
  let touched = false;
  for (const [aid, approval] of state.approvals) {
    if (approval.bot_id === key) {
      state.approvals.delete(aid);
      touched = true;
    }
  }
  emit('bot.deleted', key);
  emit('bots');
  if (touched) emit('approvals');
}

/** Apply one SSE event. Unknown types are ignored (forward compatible). */
export function applyEvent(type, data) {
  switch (type) {
    case 'bot.updated':
      upsertBot(data.bot);
      break;
    case 'bot.deleted':
      removeBot(data.id);
      break;
    case 'approval.created':
      if (data.approval && (data.approval.status || 'pending') === 'pending') {
        state.approvals.set(data.approval.id, data.approval);
        emit('approvals');
      }
      break;
    case 'approval.resolved':
      if (data.approval && state.approvals.delete(data.approval.id)) emit('approvals');
      break;
    case 'grid.updated':
      if (state.kill !== Boolean(data.kill)) {
        state.kill = Boolean(data.kill);
        emit('kill', state.kill);
      }
      break;
    case 'providers.updated':
      emit('providers.stale');
      break;
    case 'brain.updated':
      emit('brain', { bot_id: data.bot_id ?? null });
      break;
    case 'resources.updated':
      emit('resources', { bot_id: data.bot_id ?? null });
      break;
    case 'message.created':
    case 'message.delta':
    case 'message.updated':
    case 'message.deleted':
      emit(type, data);
      break;
    default:
      break;
  }
}
