// Chat tab: message timeline + composer (SPEC §5 "Chat").
//
// Timeline rules:
//  - history pages load upward when the user nears the top; scroll position is preserved;
//  - streaming deltas patch the existing element (markdown re-rendered at most once a frame);
//  - message.updated replaces the element but keeps <details> open state;
//  - the view only follows new output while the user is at the bottom ("stick"); otherwise a
//    NEW ACTIVITY button appears instead of yanking the scroll position.

import { api, errorText, imageUrl } from '../api.js';
import { add, h, button, icon, clear, replace, avatar, clockTime, fullTime, busy } from '../dom.js';
import { state, getBot, scope } from '../store.js';
import { timeline, loadLatest, loadOlder, dropTimeline, addLocal } from '../messages.js';
import { setMarkdown } from '../markdown.js';
import { openModal, confirmDialog, toast, toastError } from '../modal.js';
import { approvalActions } from '../approvals.js';
import { toolIcon, toolLabel, toolSummary, toolStatusLabel, prettyArgs } from '../tools.js';

const STICK_PX = 64;
const TOP_TRIGGER_PX = 240;
const MAX_INPUT_PX = 220;
const drafts = new Map(); // botId → unsent composer text

const ACTIVE = new Set(['working', 'waiting_user', 'waiting_approval']);

// Tool screenshots are fetched with the session key (an <img src> cannot send it) and shown as
// blob: URLs. They load when they come near the viewport; a small cache keeps re-renders of
// the same card (every tool update rebuilds it) from fetching again.
const SHOT_CACHE_MAX = 60;
const shotCache = new Map(); // message id → Promise<blob URL>, oldest first
const shotJobs = new WeakMap(); // <img> waiting to be loaded → () => void

function shotUrl(messageId, path) {
  let job = shotCache.get(messageId);
  if (job) {
    shotCache.delete(messageId); // refresh its place in the queue
  } else {
    job = imageUrl(path, { cache: 'default' });
    job.catch(() => {
      if (shotCache.get(messageId) === job) shotCache.delete(messageId);
    });
  }
  shotCache.set(messageId, job);
  while (shotCache.size > SHOT_CACHE_MAX) {
    const [oldId, oldJob] = shotCache.entries().next().value;
    shotCache.delete(oldId);
    // An image already on screen keeps its pixels; only the URL stops working.
    oldJob.then((src) => URL.revokeObjectURL(src), () => {});
  }
  return job;
}

const shotObserver = typeof IntersectionObserver === 'function'
  ? new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      shotObserver.unobserve(entry.target);
      const run = shotJobs.get(entry.target);
      shotJobs.delete(entry.target);
      if (run) run();
    }
  }, { rootMargin: '600px 0px' })
  : null;

function lazyShot(img, messageId, path, onFail) {
  const run = () => shotUrl(messageId, path).then((src) => {
    img.src = src;
  }, onFail);
  if (shotCache.has(messageId) || !shotObserver) {
    run();
    return;
  }
  shotJobs.set(img, run);
  shotObserver.observe(img);
}

function openImage(src, caption) {
  const img = h('img', { class: 'lightbox-img', src, alt: caption });
  openModal({ title: caption, label: 'Image preview', cls: 'modal-wide lightbox', body: img });
}

function whoHeader(bot, message) {
  return h('header', { class: 'msg-who' },
    avatar(bot, 'sm'),
    h('span', { class: 'who-name', text: bot?.name || 'Program' }),
    h('time', { class: 'msg-time', text: clockTime(message.created_at), title: fullTime(message.created_at) }));
}

function thinkingBlock(message, wasOpen) {
  const text = h('div', { class: 'thinking-text', text: message.reasoning || '' });
  const live = message.streaming && !message.content;
  const details = h('details', { class: ['thinking', live ? 'is-live' : ''] },
    h('summary', null, icon('brain'), h('span', { text: live ? 'Thinking…' : 'Thinking' }),
      h('span', { class: 'muted small thinking-size', text: `${(message.reasoning || '').length} chars` })),
    text);
  details.open = wasOpen ?? false;
  return { details, text };
}

/** Build the element for one message. prev = previous element (to keep UI state on update). */
function renderMessage(message, bot, prev = null) {
  const kind = message.kind || 'text';
  const wasOpen = (selector) => {
    const node = prev?.querySelector(selector);
    return node ? node.open : undefined;
  };
  const refs = {};
  let el;

  if (kind === 'notice') {
    el = h('div', { class: 'msg msg-notice', role: 'note' },
      h('span', { class: 'notice-line' }),
      h('span', { class: 'notice-text', text: message.content || '' , title: fullTime(message.created_at) }),
      h('span', { class: 'notice-line' }));
  } else if (kind === 'error') {
    el = h('article', { class: 'msg msg-error' },
      h('header', { class: 'card-head' }, icon('warn'), h('span', { class: 'label', text: 'Error' }),
        h('time', { class: 'msg-time', text: clockTime(message.created_at) })),
      h('div', { class: 'error-body', text: message.content || 'Unknown error.' }));
  } else if (kind === 'question') {
    const body = h('div', { class: 'md' });
    setMarkdown(body, message.content || '');
    el = h('article', { class: 'msg msg-bot msg-question' },
      whoHeader(bot, message),
      h('div', { class: 'question-card' },
        h('header', { class: 'card-head' }, icon('question'), h('span', { class: 'label', text: 'Program asks' })),
        body,
        h('p', { class: 'hint', text: 'Answer in the message box below. Your reply resumes the run.' })));
  } else if (kind === 'tool_call') {
    const tool = message.tool || {};
    const status = tool.status || 'running';
    const card = h('details', { class: ['tool-card', `ts-${status}`] });
    card.open = wasOpen('.tool-card') ?? status === 'awaiting_approval';
    add(card, h('summary', null,
      h('span', { class: 'tool-icon' }, icon(toolIcon(tool.name))),
      h('span', { class: 'tool-name', text: toolLabel(tool.name) }),
      h('span', { class: 'tool-args', text: toolSummary(tool.name, tool.args) }),
      h('span', { class: 'tool-status' }, h('span', { class: 'dot' }), toolStatusLabel(status))));
    const body = h('div', { class: 'tool-body' },
      h('div', { class: 'label', text: 'Arguments' }),
      h('pre', { class: 'tool-pre', text: prettyArgs(tool.args) }));
    if (tool.result) {
      add(body, h('div', { class: 'label', text: status === 'error' ? 'Error' : 'Result' }),
        h('pre', { class: ['tool-pre', status === 'error' ? 'is-error' : ''], text: tool.result }));
    } else if (status === 'running') {
      add(body, h('p', { class: 'hint', text: 'Running…' }));
    }
    add(card, body);
    el = h('article', { class: 'msg msg-bot msg-tool' }, whoHeader(bot, message), card);
    if (status === 'awaiting_approval' && tool.approval_id != null) {
      add(el, h('div', { class: 'approval-card' },
        h('p', { class: 'approval-text' }, icon('shield'),
          h('span', { text: `${bot?.name || 'The program'} wants to run ${tool.name}. Allow it?` })),
        approvalActions(tool.approval_id, tool.name)));
    }
    if (tool.has_image) {
      const src = `/api/bots/${message.bot_id}/messages/${message.id}/image`;
      const caption = `${toolLabel(tool.name)} · ${clockTime(message.created_at)}`;
      const img = h('img', { class: 'tool-shot', alt: `Screenshot from ${tool.name}` });
      const shot = h('button', {
        type: 'button', class: 'shot-btn', title: 'Enlarge screenshot',
        onClick: () => shotUrl(message.id, src).then((url) => openImage(url, caption), () => {}),
      }, img);
      const failed = () => shot.replaceWith(h('p', { class: 'hint', text: 'Screenshot unavailable.' }));
      img.addEventListener('error', failed);
      lazyShot(img, message.id, src, failed);
      add(el, shot);
    }
  } else if (message.role === 'user') {
    const body = h('div', { class: 'md' });
    setMarkdown(body, message.content || '');
    const source = message.source === 'routine' ? 'Routine' : message.source === 'system' ? 'System' : 'User';
    el = h('article', { class: ['msg', 'msg-user', message.source === 'routine' ? 'from-routine' : ''] },
      h('div', { class: 'bubble' }, body),
      h('div', { class: 'msg-meta' },
        message.source === 'routine' ? icon('clock') : null,
        h('span', { text: source }),
        h('time', { text: clockTime(message.created_at), title: fullTime(message.created_at) })));
  } else if (message.role === 'system') {
    el = h('div', { class: 'msg msg-notice', role: 'note' },
      h('span', { class: 'notice-line' }),
      h('span', { class: 'notice-text', text: message.content || '' }),
      h('span', { class: 'notice-line' }));
  } else {
    // assistant text (possibly streaming)
    el = h('article', { class: ['msg', 'msg-bot', 'msg-text', message.streaming ? 'is-streaming' : ''] }, whoHeader(bot, message));
    if ((message.reasoning || '').trim()) {
      const thinking = thinkingBlock(message, wasOpen('.thinking'));
      refs.thinking = thinking;
      add(el, thinking.details);
    }
    const hasContent = Boolean((message.content || '').trim());
    const hasReasoning = Boolean((message.reasoning || '').trim());
    // A finished message with neither text nor thinking (e.g. a step that only called tools)
    // shows nothing at all; the element stays in the timeline, hidden, so later updates and
    // ordering still find it. Thinking-only messages show just the collapsible row.
    if (!hasContent && !hasReasoning && !message.streaming) el.hidden = true;
    el.classList.toggle('is-thinking-only', hasReasoning && !hasContent);
    const body = h('div', { class: 'md', hidden: !hasContent });
    setMarkdown(body, message.content || '');
    refs.body = body;
    add(el, body);
    if (message.streaming && !hasContent && !hasReasoning) {
      add(el, h('div', { class: 'typing', 'aria-label': 'Program is responding' }, h('i'), h('i'), h('i')));
    }
  }
  el.dataset.mid = String(message.id);
  el.refs = refs;
  return el;
}

function statusLine(bot) {
  if (state.kill) return { cls: 'sl-error', text: 'GRID HALTED — the kill switch is on. Release it to run programs.' };
  if (!bot) return null;
  const detail = bot.status_detail ? ` · ${bot.status_detail}` : '';
  switch (bot.status) {
    case 'working':
      return { cls: 'sl-working', text: `${bot.name} is working${detail}`, tracer: true };
    case 'waiting_user':
      return bot.control === 'user'
        ? { cls: 'sl-waiting', text: 'You have control of the desktop. Hand back when you are done.' }
        : { cls: 'sl-waiting', text: `${bot.name} is waiting for you${detail}` };
    case 'waiting_approval':
      return { cls: 'sl-waiting', text: `${bot.name} needs your approval${detail}` };
    case 'paused':
      return { cls: 'sl-muted', text: `${bot.name} is paused. Resume to let it continue.` };
    case 'error':
      return { cls: 'sl-error', text: `Error${detail || ' · see the last message'}` };
    case 'starting':
      return { cls: 'sl-muted', text: 'Desktop is booting. You can already send a message.' };
    case 'offline':
      return { cls: 'sl-muted', text: 'Desktop is offline. Start it from the computer pane.' };
    default:
      return bot.control === 'user'
        ? { cls: 'sl-waiting', text: 'You have control of the desktop. Screen tools are on hold.' }
        : null;
  }
}

export function mountChat(container, botId) {
  const subs = scope();
  const id = Number(botId);
  const elements = new Map(); // message id → element
  const dirty = new Set(); // message ids whose markdown needs a re-render this frame
  let frame = 0;
  let stick = true;
  let destroyed = false;
  let unseen = 0;

  // --- structure ---
  const top = h('div', { class: 'timeline-top' });
  const items = h('div', { class: 'timeline-items' });
  const scroller = h('div', { class: 'timeline', role: 'log', 'aria-label': 'Conversation', tabIndex: 0 }, top, items);
  const overlay = h('div', { class: 'timeline-state' });
  const jump = button('New activity', { icon: 'download', cls: 'jump-latest', onClick: () => scrollToBottom(true) });
  jump.hidden = true;
  const status = h('div', { class: 'status-line', hidden: true, 'aria-live': 'polite' });

  const input = h('textarea', {
    class: 'composer-input', rows: 1, placeholder: 'Message…', 'aria-label': 'Message',
    spellcheck: true, autocomplete: 'off',
  });
  const sendBtn = button('Send', { icon: 'send', cls: 'primary', type: 'submit' });
  const stopBtn = button('Stop', { icon: 'stop', cls: 'danger', title: 'Stop the current run' });
  const pauseBtn = button('Pause', { icon: 'pause', cls: 'ghost' });
  const resetBtn = button('Reset conversation', { icon: 'reset', cls: 'ghost', iconOnly: true, title: 'Reset conversation (brain is kept)' });
  const form = h('form', { class: 'composer' },
    h('div', { class: 'composer-box' }, input, sendBtn),
    h('div', { class: 'composer-row' },
      h('span', { class: 'hint composer-hint', text: 'Enter sends · Shift+Enter for a new line' }),
      h('span', { class: 'spacer' }), stopBtn, pauseBtn, resetBtn));
  const root = h('section', { class: 'chat' },
    h('div', { class: 'timeline-wrap' }, scroller, overlay, jump), status, form);
  add(container, root);

  // --- scrolling ---
  const atBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < STICK_PX;

  function scrollToBottom(force = false) {
    if (force) stick = true;
    if (!stick) return;
    scroller.scrollTop = scroller.scrollHeight;
    unseen = 0;
    jump.hidden = true;
  }

  function noteActivity() {
    if (stick) {
      scrollToBottom();
    } else {
      unseen += 1;
      jump.hidden = false;
    }
  }

  scroller.addEventListener('scroll', () => {
    stick = atBottom();
    if (stick) {
      unseen = 0;
      jump.hidden = true;
    }
    if (scroller.scrollTop < TOP_TRIGGER_PX) fetchOlder();
  }, { passive: true });

  // Content growing (stream text, images loading, cards expanding) keeps the bottom pinned
  // only while the user is already there.
  const resizeObserver = new ResizeObserver(() => {
    if (stick) scroller.scrollTop = scroller.scrollHeight;
  });
  resizeObserver.observe(items);
  resizeObserver.observe(scroller);

  // --- rendering ---
  function setOverlay(kind, text = '', retry = null) {
    clear(overlay);
    overlay.className = `timeline-state ${kind ? `is-${kind}` : ''}`;
    overlay.hidden = !kind;
    if (kind === 'loading') {
      add(overlay, h('div', { class: 'spinner' }), h('p', { class: 'empty', text: text || 'Loading conversation…' }));
    } else if (kind === 'error') {
      add(overlay, icon('warn', 'big'), h('p', { class: 'error-text', text }),
        retry ? button('Retry', { icon: 'restart', onClick: retry }) : null);
    } else if (kind === 'empty') {
      const bot = getBot(id);
      add(overlay, h('div', { class: 'empty-state' },
        avatar(bot, 'xl'),
        h('h2', { text: bot ? `${bot.name} is on the grid` : 'Program' }),
        h('p', { class: 'muted', text: bot?.role || 'Give this program its first task.' }),
        h('p', { class: 'hint', text: 'Type a task below. Watch the work on the live desktop to the right, and take control any time.' })));
    }
  }

  function renderTop() {
    const cache = timeline(id);
    clear(top);
    if (!cache.loaded || !cache.list.length) return;
    if (cache.hasMore) {
      add(top, button('Load earlier messages', { cls: 'ghost small', onClick: fetchOlder }));
    } else {
      add(top, h('span', { class: 'timeline-origin', text: 'Start of conversation' }));
    }
  }

  /** First visible message and where it sits, so a re-render can put it back. */
  function captureAnchor() {
    const top = scroller.getBoundingClientRect().top;
    for (const [mid, el] of elements) {
      const rect = el.getBoundingClientRect();
      if (rect.bottom > top) return { mid, offset: rect.top - top };
    }
    return null;
  }

  function restoreAnchor(anchor) {
    const el = anchor && elements.get(anchor.mid);
    if (!el) return false;
    const top = scroller.getBoundingClientRect().top;
    scroller.scrollTop += (el.getBoundingClientRect().top - top) - anchor.offset;
    return true;
  }

  function renderAll() {
    const cache = timeline(id);
    const bot = getBot(id);
    // A refresh while the user is reading history must not move what they are looking at.
    const anchor = stick ? null : captureAnchor();
    elements.clear();
    dirty.clear();
    clear(items);
    const fragment = document.createDocumentFragment();
    for (const message of cache.list) {
      const el = renderMessage(message, bot);
      elements.set(message.id, el);
      add(fragment, el);
    }
    add(items, fragment);
    renderTop();
    if (cache.error && !cache.list.length) setOverlay('error', errorText(cache.error), () => reload());
    else if (cache.loaded && !cache.list.length) setOverlay('empty');
    else if (!cache.loaded && !cache.list.length) setOverlay('loading');
    else setOverlay('');
    if (!restoreAnchor(anchor)) scrollToBottom(true);
    maybeFill();
  }

  function appendMessage(message) {
    if (elements.has(message.id)) {
      updateMessage(message);
      return;
    }
    const el = renderMessage(message, getBot(id));
    elements.set(message.id, el);
    // Almost always the newest; keep order if an older id arrives late.
    let after = null;
    for (const node of Array.from(items.children).reverse()) {
      if (Number(node.dataset.mid) < message.id) {
        after = node;
        break;
      }
    }
    if (after) after.after(el);
    else if (items.firstChild && Number(items.firstChild.dataset.mid) > message.id) items.prepend(el);
    else add(items, el);
    setOverlay('');
    noteActivity();
  }

  function updateMessage(message) {
    const prev = elements.get(message.id);
    if (!prev) return;
    dirty.delete(message.id);
    const el = renderMessage(message, getBot(id), prev);
    elements.set(message.id, el);
    prev.replaceWith(el);
    if (stick) scrollToBottom();
  }

  function flushDirty() {
    frame = 0;
    const cache = timeline(id);
    for (const mid of dirty) {
      const message = cache.byId.get(mid);
      const el = elements.get(mid);
      if (!message || !el) continue;
      if (!el.refs?.body) {
        updateMessage(message);
        continue;
      }
      setMarkdown(el.refs.body, message.content || '');
      const hasContent = Boolean((message.content || '').trim());
      el.refs.body.hidden = !hasContent;
      if (hasContent) el.classList.remove('is-thinking-only');
      el.hidden = false;
      el.classList.add('is-streaming');
      el.querySelector('.typing')?.remove();
      if (message.content && el.refs.thinking) {
        el.refs.thinking.details.classList.remove('is-live');
      }
    }
    dirty.clear();
    if (stick) scroller.scrollTop = scroller.scrollHeight;
  }

  function applyDelta(message, field) {
    const el = elements.get(message.id);
    if (!el) return;
    if (field === 'reasoning') {
      if (!el.refs?.thinking) {
        // First reasoning chunk: rebuild once so the thinking block exists.
        updateMessage(message);
      } else {
        el.refs.thinking.text.textContent = message.reasoning;
        const size = el.refs.thinking.details.querySelector('.thinking-size');
        if (size) size.textContent = `${message.reasoning.length} chars`;
      }
      if (!stick) noteActivityQuiet();
      return;
    }
    dirty.add(message.id);
    if (!frame) frame = window.requestAnimationFrame(flushDirty);
    if (!stick) noteActivityQuiet();
  }

  function noteActivityQuiet() {
    jump.hidden = false;
  }

  // --- data ---
  async function reload() {
    const cache = timeline(id);
    if (!cache.list.length) setOverlay('loading');
    try {
      await loadLatest(id, { force: true });
    } catch {
      /* rendered from cache.error by the 'reset' event */
    }
  }

  let olderBusy = false;
  async function fetchOlder() {
    const cache = timeline(id);
    if (olderBusy || destroyed || !cache.loaded || !cache.hasMore) return;
    olderBusy = true;
    replace(top, h('div', { class: 'spinner small' }));
    try {
      await loadOlder(id);
    } catch (err) {
      replace(top, h('span', { class: 'error-text small', text: errorText(err) }),
        button('Retry', { cls: 'ghost small', onClick: fetchOlder }));
      olderBusy = false;
      return;
    }
    olderBusy = false;
    renderTop();
    maybeFill();
  }

  /** If the loaded page does not fill the viewport, keep pulling history. */
  function maybeFill() {
    const cache = timeline(id);
    if (cache.loaded && cache.hasMore && scroller.scrollHeight <= scroller.clientHeight + TOP_TRIGGER_PX) fetchOlder();
  }

  function prepend(messages) {
    if (!messages.length) return;
    const bot = getBot(id);
    const beforeHeight = scroller.scrollHeight;
    const beforeTop = scroller.scrollTop;
    const fragment = document.createDocumentFragment();
    for (const message of messages) {
      if (elements.has(message.id)) continue;
      const el = renderMessage(message, bot);
      elements.set(message.id, el);
      add(fragment, el);
    }
    items.prepend(fragment);
    // Keep what the user was reading exactly where it was.
    scroller.scrollTop = beforeTop + (scroller.scrollHeight - beforeHeight);
  }

  subs.on('timeline', (change) => {
    if (change.botId !== id || destroyed) return;
    switch (change.type) {
      case 'reset':
        renderAll();
        break;
      case 'append':
        appendMessage(change.message);
        break;
      case 'prepend':
        prepend(change.messages);
        break;
      case 'update':
        updateMessage(change.message);
        break;
      case 'remove': {
        // A streamed bubble that turned out to be empty (message.deleted).
        const gone = elements.get(change.messageId);
        elements.delete(change.messageId);
        dirty.delete(change.messageId);
        if (gone) gone.remove();
        if (!timeline(id).list.length) setOverlay('empty');
        break;
      }
      case 'delta':
        applyDelta(change.message, change.field);
        break;
      case 'stale':
        reload();
        break;
      default:
        break;
    }
  });

  // --- composer ---
  function grow() {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight + 2, MAX_INPUT_PX)}px`;
  }

  function refreshControls() {
    const bot = getBot(id);
    const line = statusLine(bot);
    status.hidden = !line;
    if (line) {
      status.className = `status-line ${line.cls}${line.tracer ? ' has-tracer' : ''}`;
      replace(status, h('span', { class: 'dot' }), h('span', { class: 'status-text', text: line.text }));
    }
    if (!bot) return;
    const active = ACTIVE.has(bot.status);
    stopBtn.hidden = !active;
    const paused = Boolean(bot.paused) || bot.status === 'paused';
    replace(pauseBtn, icon(paused ? 'play' : 'pause'), h('span', { class: 'btn-label', text: paused ? 'Resume' : 'Pause' }));
    pauseBtn.classList.toggle('warn', paused);
    input.placeholder = state.kill
      ? 'The grid is halted'
      : bot.status === 'waiting_user' && bot.control !== 'user'
        ? `Answer ${bot.name}…`
        : bot.status === 'working' || bot.status === 'waiting_approval'
          ? `Steer ${bot.name} while it works…`
          : `Message ${bot.name}…`;
    sendBtn.disabled = state.kill;
  }

  async function send() {
    const text = input.value.trim();
    if (!text || sendBtn.classList.contains('is-busy')) return;
    try {
      const res = await busy(sendBtn, () => api.post(`/api/bots/${id}/messages`, { text }));
      input.value = '';
      drafts.delete(id);
      grow();
      stick = true;
      if (res?.message) addLocal(res.message);
      scrollToBottom(true);
    } catch (err) {
      toastError(err, 'Message not sent');
    } finally {
      refreshControls();
      input.focus();
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    send();
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      send();
    }
  });
  input.addEventListener('input', () => {
    drafts.set(id, input.value);
    grow();
  });

  stopBtn.addEventListener('click', async () => {
    try {
      await busy(stopBtn, () => api.post(`/api/bots/${id}/stop`));
    } catch (err) {
      toastError(err, 'Stop failed');
    }
  });
  pauseBtn.addEventListener('click', async () => {
    const bot = getBot(id);
    const paused = Boolean(bot?.paused) || bot?.status === 'paused';
    try {
      await busy(pauseBtn, () => api.post(`/api/bots/${id}/${paused ? 'resume' : 'pause'}`));
    } catch (err) {
      toastError(err, paused ? 'Resume failed' : 'Pause failed');
    }
  });
  resetBtn.addEventListener('click', async () => {
    const bot = getBot(id);
    const yes = await confirmDialog({
      title: 'Reset conversation',
      message: `Start a new conversation with ${bot?.name || 'this program'}?`,
      detail: 'The message history is cleared and any current run stops. Brain files, memory, resources and files on the desktop are kept.',
      confirmLabel: 'Reset',
      danger: true,
    });
    if (!yes) return;
    try {
      await busy(resetBtn, () => api.post(`/api/bots/${id}/reset`));
      dropTimeline(id);
      await reload();
      toast('Conversation reset.', { kind: 'ok' });
    } catch (err) {
      toastError(err, 'Reset failed');
    }
  });

  subs.on('bot', (bot) => {
    if (bot.id === id) refreshControls();
  });
  subs.on('kill', refreshControls);

  // --- start ---
  input.value = drafts.get(id) || '';
  refreshControls();
  const cache = timeline(id);
  if (cache.loaded) {
    renderAll();
  } else {
    setOverlay('loading');
    reload();
  }
  window.requestAnimationFrame(() => {
    if (destroyed) return;
    grow();
    if (!window.matchMedia('(pointer: coarse)').matches) input.focus({ preventScroll: true });
  });

  return {
    destroy() {
      destroyed = true;
      subs.dispose();
      resizeObserver.disconnect();
      if (frame) window.cancelAnimationFrame(frame);
      root.remove();
    },
  };
}
