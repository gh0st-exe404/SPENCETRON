// Pictures and Word documents attached to a chat message (SPEC §5 "Chat"): the limits, the
// type check, the request body. No DOM in here, so the rules can be tested on their own. The
// server checks everything again (by content, never by the type a browser reports); these
// checks only give the user the answer before megabytes are uploaded.

export const MAX_ATTACHMENTS = 15;
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;   // one picture
export const MAX_DOCUMENT_BYTES = 1024 * 1024 * 1024;   // one Word document or Windows program: 1 GB
export const DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
export const PE_MIME = 'application/vnd.microsoft.portable-executable';
export const ACCEPT = 'image/png,image/jpeg,image/gif,image/webp,application/vnd.openxmlformats-officedocument.wordprocessingml.document,.docx,application/vnd.microsoft.portable-executable,application/x-msdownload,.exe,.dll';
export const NO_VISION_WARNING = 'This program\'s model cannot see images; they will only be saved to its inbox.';

const KINDS = 'PNG, JPEG, GIF or WebP image, a Word (.docx) document or a Windows (.exe/.dll) program';

/** Image type judged by the first bytes (Uint8Array): a mime string, or '' if it is none of the four. */
export function sniffImage(bytes) {
  const b = bytes || [];
  const is = (offset, ...values) => values.every((v, i) => b[offset + i] === v);
  if (is(0, 0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)) return 'image/png';
  if (is(0, 0xff, 0xd8, 0xff)) return 'image/jpeg';
  if (is(0, 0x47, 0x49, 0x46, 0x38) && (b[4] === 0x37 || b[4] === 0x39) && b[5] === 0x61) return 'image/gif';
  if (is(0, 0x52, 0x49, 0x46, 0x46) && is(8, 0x57, 0x45, 0x42, 0x50)) return 'image/webp';
  return '';
}

/** A .docx is a zip archive: the local-file header is the only signature it has up front.
 * The server opens the archive and checks for word/document.xml before accepting it. */
export function sniffDocument(bytes) {
  const b = bytes || [];
  return b.length >= 4 && b[0] === 0x50 && b[1] === 0x4b && b[2] === 0x03 && b[3] === 0x04 ? DOCX_MIME : '';
}

/** Is this file to go in the "file" part (a document) rather than the "image" part? */
export function isDocument(file) {
  const name = String((file && file.name) || '');
  return /\.docx$/i.test(name) || Boolean(file && file.type === DOCX_MIME);
}

/** A Windows program (.exe/.dll) is a PE file: it starts with the DOS "MZ" signature. The server
 * parses the PE header and refuses a file that only claims to be one. */
export function sniffProgram(bytes) {
  const b = bytes || [];
  return b.length >= 2 && b[0] === 0x4d && b[1] === 0x5a ? PE_MIME : '';
}

/** Is this file a Windows program (for binary analysis) for the "file" part? */
export function isProgram(file) {
  const name = String((file && file.name) || '');
  const type = String((file && file.type) || '');
  return /\.(exe|dll)$/i.test(name) || type === PE_MIME || type === 'application/x-msdownload';
}

export function humanSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1).replace(/\.0$/, '')} GB`;
}

/** Why a file cannot be attached ('' = it can). `head` = its first bytes. */
export function attachmentProblem(file, head) {
  const name = file && file.name ? `“${file.name}”` : 'The file';
  if (!file || !file.size) return `${name} is empty.`;
  // Documents and programs get 1 GB, pictures keep their 10 MB cap (same numbers as the server).
  const doc = Boolean(sniffDocument(head)) || isDocument(file);
  const program = !doc && (Boolean(sniffProgram(head)) || isProgram(file));
  const limit = doc || program ? MAX_DOCUMENT_BYTES : MAX_ATTACHMENT_BYTES;
  if (file.size > limit) {
    const what = doc ? 'documents' : program ? 'programs' : 'images';
    return `${name} is ${humanSize(file.size)}; ${what} can be at most ${humanSize(limit)}.`;
  }
  if (sniffImage(head) || sniffDocument(head) || sniffProgram(head)) return '';
  const b = head || [];
  if (b.length >= 4 && b[0] === 0xd0 && b[1] === 0xcf && b[2] === 0x11 && b[3] === 0xe0) {
    return `${name} is an older Word (.doc) file, not .docx; save it as .docx and attach that.`;
  }
  return `${name} is not a ${KINDS}.`;
}

/**
 * Decide which of `files` join the `count` pictures already attached.
 * Resolves with {accepted: File[], errors: string[]}; reads only the first bytes of each file.
 */
export async function vetFiles(files, count = 0) {
  const accepted = [];
  const errors = [];
  let room = MAX_ATTACHMENTS - count;
  let overflow = 0;
  for (const file of Array.from(files || [])) {
    let head = new Uint8Array(0);
    try {
      head = new Uint8Array(await file.slice(0, 16).arrayBuffer());
    } catch {
      /* unreadable: reported as "not an image" below */
    }
    const problem = attachmentProblem(file, head);
    if (problem) {
      errors.push(problem);
    } else if (room <= 0) {
      overflow += 1;
    } else {
      accepted.push(file);
      room -= 1;
    }
  }
  if (overflow) {
    errors.push(`At most ${MAX_ATTACHMENTS} attachments per message; ${overflow} ${overflow === 1 ? 'was' : 'were'} left out.`);
  }
  return { accepted, errors };
}

/** Files carried by a paste or a drop (DataTransfer), whatever their type claims to be. */
export function filesOf(transfer) {
  if (!transfer) return [];
  const direct = Array.from(transfer.files || []);
  if (direct.length) return direct;
  return Array.from(transfer.items || [])
    .filter((item) => item.kind === 'file')
    .map((item) => item.getAsFile())
    .filter(Boolean);
}

function clipboardText(transfer, type) {
  try {
    return Array.from(transfer.types || []).includes(type) ? String(transfer.getData(type) || '') : '';
  } catch {
    return '';
  }
}

/** The text a piece of clipboard HTML shows (none for a lone <img>, which is how browsers copy an image). */
function htmlText(html) {
  return html
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<(style|script|head|title)\b[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<[^>]*>/g, ' ')
    .replace(/&nbsp;|&#160;/gi, ' ')
    .trim();
}

/**
 * The pictures a paste should attach; [] means "leave the paste to the browser" (it inserts
 * the text). A clipboard often carries both: spreadsheet and word-processor apps put a rendered
 * picture next to the copied text, and there the text is what the user copied. So files are
 * only taken when the clipboard has no text of its own: none at all, HTML that is just an image
 * (a picture copied in a browser), or plain text beside a file the browser calls an image and no
 * HTML (a file copied in a file manager, which adds its name).
 */
export function pastedImages(transfer) {
  const files = filesOf(transfer);
  if (!files.length) return [];
  const plain = clipboardText(transfer, 'text/plain').trim();
  const html = clipboardText(transfer, 'text/html');
  if (html) return htmlText(html) ? [] : files;
  if (plain && !files.some((file) => /^image\//.test(file.type || ''))) return [];
  return files;
}

/**
 * `accepted` cut down to the room left beside `count` attached pictures: {accepted, error}.
 * vetFiles() reads files (asynchronously) against the count it was given; this is checked
 * again at the moment the pictures are added, when other files may have got in first.
 */
export function fitToRoom(accepted, count) {
  const room = Math.max(0, MAX_ATTACHMENTS - count);
  const over = accepted.length - room;
  if (over <= 0) return { accepted, error: '' };
  return {
    accepted: accepted.slice(0, room),
    error: `At most ${MAX_ATTACHMENTS} attachments per message; ${over} ${over === 1 ? 'was' : 'were'} left out.`,
  };
}

/**
 * What stays in the text box after `sent` (the box's value when Send was pressed) has gone out:
 * nothing if it is unchanged, otherwise whatever was typed since. Text edited beyond recognition
 * is left as it is: better a repeated sentence than lost words.
 */
export function unsentText(current, sent) {
  const now = String(current || '');
  if (now === sent || now.trim() === sent.trim()) return '';
  if (sent && now.startsWith(sent)) return now.slice(sent.length).replace(/^\s+/, '');
  return now;
}

/**
 * Cache key of a stored picture: a tool call's screenshot, or with `picture` one attached to a
 * user message. Row ids alone do not identify a picture (the server reuses the ids of deleted
 * rows after a conversation reset), so the bot and the message's timestamp are part of it.
 */
export function shotKey(message, picture = null) {
  const base = `${message.bot_id}/${message.id}@${message.created_at || ''}`;
  return picture ? `${base}/a${picture.id}` : base;
}

/**
 * A small LRU of picture URLs: key → Promise<blob URL>. `load(path)` fetches one, `revoke(url)`
 * frees one. forget(botId) drops everything of a bot (its conversation was reset or it is gone).
 */
export function createShotCache(load, revoke, max = 60) {
  const jobs = new Map(); // oldest first
  const release = (job) => job.then((src) => revoke(src), () => {});
  return {
    has: (key) => jobs.has(key),
    get size() {
      return jobs.size;
    },
    url(key, path) {
      let job = jobs.get(key);
      if (job) {
        jobs.delete(key); // refresh its place in the queue
      } else {
        job = load(path);
        job.catch(() => {
          if (jobs.get(key) === job) jobs.delete(key);
        });
      }
      jobs.set(key, job);
      while (jobs.size > max) {
        const [oldKey, oldJob] = jobs.entries().next().value;
        jobs.delete(oldKey);
        // An image already on screen keeps its pixels; only the URL stops working.
        release(oldJob);
      }
      return job;
    },
    forget(botId) {
      const prefix = `${botId}/`;
      for (const [key, job] of Array.from(jobs)) {
        if (!key.startsWith(prefix)) continue;
        jobs.delete(key);
        release(job);
      }
    },
  };
}

/**
 * Can the model this program runs on see images? true / false, or null when no provider is
 * known. Mirrors the server: the program's own provider, else the default, else the first.
 */
export function modelSeesImages(bot, providers) {
  const list = Array.isArray(providers) ? providers : [];
  const provider = list.find((p) => bot && p.id === Number(bot.provider_id))
    || list.find((p) => p.is_default) || list[0] || null;
  return provider ? Boolean(provider.vision) : null;
}

/** The multipart body of POST /api/bots/{id}/messages: field "text", one "image" part per
 * picture and one "file" part per Word document or Windows program. */
export function messageForm(text, files) {
  const form = new FormData();
  form.append('text', text || '');
  for (const file of files) {
    const program = isProgram(file) && !isDocument(file);
    const doc = isDocument(file) || program;
    const fallback = program ? 'program.exe' : 'document.docx';
    form.append(doc ? 'file' : 'image', file, file.name || (doc ? fallback : 'image'));
  }
  return form;
}
