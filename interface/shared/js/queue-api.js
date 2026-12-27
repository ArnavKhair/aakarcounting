/**
 * The processing queue, which lives on the server (see core/video_queue.py).
 * Every call resolves to the queue as it is afterwards, and rejects with a
 * message that can be shown to the user.
 */
async function call(method, path, body) {
  const resp = await fetch(path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!resp.ok) {
    let message = `The server answered with an error (${resp.status}).`;
    try {
      const { detail } = await resp.json();
      if (typeof detail === 'string') message = detail;
    } catch (e) { /* not JSON; keep the general message */ }
    throw new Error(message);
  }
  return resp.json();
}

export const queueApi = {
  get: () => call('GET', '/api/queue'),
  saveAnnotations: (id, annotations) => call('PUT', `/api/queue/${id}/annotations`, annotations),
  setHighAccuracy: (on) => call('PUT', '/api/queue/accuracy', { high_accuracy: on }),
  setPrediction: (on) => call('PUT', '/api/queue/prediction', { prediction: on }),
  submit: () => call('POST', '/api/queue/submit'),
  reorder: (ids) => call('POST', '/api/queue/order', ids),
  start: () => call('POST', '/api/queue/start'),
  stopAll: () => call('POST', '/api/queue/stop'),
  pause: () => call('POST', '/api/queue/pause'),
  resume: () => call('POST', '/api/queue/resume'),
  stopVideo: (id) => call('POST', `/api/queue/${id}/stop`),
  retry: (id) => call('POST', `/api/queue/${id}/retry`),
  countRest: (id) => call('POST', `/api/queue/${id}/count-rest`),
  remove: (id) => call('DELETE', `/api/queue/${id}`),
};

export const firstFrameUrl = (id) => `/api/video/${id}/frame`;

export const withStatus = (queue, ...statuses) =>
  queue.items.filter(item => statuses.includes(item.status));

/** The switches a video was added with, for the line under its name. */
export const optionNames = (item) =>
  [item.high_accuracy && 'Higher accuracy', item.prediction && 'Prediction'].filter(Boolean);

/** True when the queue has something running or waiting to run. */
export const isActive = (queue) => withStatus(queue, 'processing', 'waiting').length > 0;

/** One ZIP holds every finished video, so all download buttons say the same:
 *  how many of the queue's videos are in it. Null when there are none yet. */
export function downloadLabel(queue) {
  const ready = queue.items.filter(item => item.has_report).length;
  const total = queue.items.filter(item => item.status !== 'draft').length;
  return ready ? `Download results (${ready} of ${total})` : null;
}

export function plural(count, noun) {
  return `${count.toLocaleString()} ${noun}${count === 1 ? '' : 's'}`;
}

export function formatLength(seconds) {
  if (!seconds) return '';
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.round(seconds % 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

/** An estimate, no more exact than it deserves: "about 25 min", or "about 35 to
 *  45 min" when this computer has not shown yet what it can keep up. */
export function formatEstimate(seconds, range = null) {
  if (range && range[1] > range[0] && range[1] >= 120) {
    const minutes = range.map(end => Math.max(1, Math.round(end / 60)));
    if (minutes[1] < 60) return `about ${minutes[0]} to ${minutes[1]} min`;
    return `${formatEstimate(range[0])} to ${formatEstimate(range[1]).replace('about ', '')}`;
  }
  if (seconds < 60) return 'under a minute';
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `about ${minutes} min`;
  const rounded = Math.round(minutes / 5) * 5;
  const h = Math.floor(rounded / 60);
  const m = rounded % 60;
  return m ? `about ${h}h ${m}m` : `about ${h}h`;
}

/** Processing time still ahead for these videos together, in seconds. Null
 *  while any of them has no estimate: a total without it would mislead. */
export function timeLeft(items, estimate = item => item.estimate_seconds) {
  if (items.some(item => item.estimate_seconds === null)) return null;
  return items.reduce((sum, item) => {
    const progress = item.progress || { percent: 0, eta_seconds: null };
    // The video being processed is timed as it goes, which beats an estimate.
    const live = item.status === 'processing' ? progress.eta_seconds : null;
    return sum + (live ?? estimate(item) * (1 - progress.percent / 100));
  }, 0);
}

/** The least and the most that can be, for formatEstimate(). */
export function timeLeftRange(items) {
  if (items.some(item => item.estimate_seconds === null)) return null;
  return [0, 1].map(end => timeLeft(items, item => item.estimate_range[end]));
}

/** A time of day: "6:05 PM". */
export function formatClock(date) {
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true });
}

/** The time of day it will be after this many seconds: "6:05 PM",
 *  "tomorrow 2:15 AM", "Thu 2:15 AM". */
export function clockAfter(seconds, now = new Date()) {
  // To the minute when it is close, to five when it is not.
  const step = (seconds < 3600 ? 1 : 5) * 60000;
  const then = new Date(Math.ceil((now.getTime() + seconds * 1000) / step) * step);
  const time = formatClock(then);
  const midnight = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((midnight(then) - midnight(now)) / 86400000);
  if (days === 0) return time;
  if (days === 1) return `tomorrow ${time}`;
  return `${then.toLocaleDateString('en-GB', { weekday: 'short', day: days > 6 ? 'numeric' : undefined, month: days > 6 ? 'short' : undefined })} ${time}`;
}

/** Build an element. Text is always set as text, never as markup, because
 *  file names and road names come from the user. */
export function el(tag, { className, text, title, html, onClick, ...attrs } = {}, children = []) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (html) node.innerHTML = html;            // only for icons written in the code
  if (text !== undefined) node.textContent = text;
  if (title) { node.title = title; node.setAttribute('aria-label', title); }
  if (onClick) node.addEventListener('click', onClick);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  node.append(...children.filter(Boolean));
  return node;
}

const svg = (body, size = 14) =>
  `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

export const icons = {
  up: svg('<polyline points="18 15 12 9 6 15"/>'),
  down: svg('<polyline points="6 9 12 15 18 9"/>'),
  close: svg('<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>'),
  check: svg('<polyline points="20 6 9 17 4 12"/>'),
  grip: svg('<circle cx="9" cy="6" r="1"/><circle cx="15" cy="6" r="1"/><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/><circle cx="9" cy="18" r="1"/><circle cx="15" cy="18" r="1"/>'),
};
