import { VehicleAIWS } from '/shared/js/ws.js';
import {
  queueApi, firstFrameUrl, withStatus, downloadLabel, plural, formatLength, timeLeft, timeLeftRange,
  clockAfter, optionNames, el, icons,
} from '/shared/js/queue-api.js';
import { chimeFor, onSoundChange } from '/shared/js/chime.js';
import { makeSortable } from '/shared/js/sortable.js';

const $ = (id) => document.getElementById(id);

const statusText = $('status-text');
const videoName = $('video-name');
const progressFill = $('progress-fill');
const progressText = $('progress-text');
const etaText = $('eta-text');
const framesText = $('frames-text');
const fpsText = $('fps-text');
const btnPause = $('btn-pause');
const btnStop = $('btn-stop');
const btnStopAll = $('btn-stop-all');
const btnStart = $('btn-start');
const frameDisplay = $('frame-display');
const framePlaceholder = $('frame-placeholder');
const placeholderText = $('placeholder-text');
const errorBanner = $('error-banner');

// Two bars is pause; a triangle is resume. The stop button keeps a circle
// with a minus, so it never reads as "hold the position".
const ICON_PAUSE = '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>';
const ICON_PLAY = '<polygon points="6 4 20 12 6 20 6 4"/>';

let queue = { revision: -1, items: [], running: false, halted: false, run_state: null };
let currentId = null;     // the video being processed
let watchedId = null;     // the last video seen processing on this page
let connected = false;

function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.add('visible');
  clearTimeout(showError.timer);
  showError.timer = setTimeout(() => errorBanner.classList.remove('visible'), 8000);
}

function pad(n) {
  return String(n).padStart(2, '0');
}

function formatEta(seconds) {
  if (seconds === null) return '';
  if (seconds >= 3600) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    return `ETA: ${h}h ${pad(m)}m`;
  }
  if (seconds >= 60) {
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return `ETA: ${m}m ${pad(s)}s`;
  }
  return `ETA: ${Math.round(seconds)}s`;
}

function showQuicksavedToast(frame, total) {
  let toast = $('quicksaved-toast');
  if (!toast) {
    toast = el('div', { className: 'quicksaved-toast', id: 'quicksaved-toast', html: icons.check }, [el('span')]);
    document.body.append(toast);
  }
  toast.querySelector('span').textContent =
    `Quicksaved at ${frame.toLocaleString()} / ${total.toLocaleString()} frames`;
  // Shown on the next frame, so the first one fades in like the rest.
  requestAnimationFrame(() => toast.classList.add('visible'));
  clearTimeout(toast._hideTimer);
  toast._hideTimer = setTimeout(() => toast.classList.remove('visible'), 3000);
}

/** Run a queue action. The answer is the new queue, so the page is right
 *  even before the server's own update arrives. */
async function act(action) {
  try {
    showQueue(await action());
  } catch (err) {
    showError(err.message);
    queueApi.get().then(showQueue, () => {});
  }
}

// ── The queue panel ──

const sortable = makeSortable($('list-waiting'), {
  onReorder: (ids) => act(() => queueApi.reorder(ids)),
  onEnd: () => renderQueue(),   // whatever changed during the drag
});

function row(item, { detail, before, after }) {
  return el('li', { className: `queue-row ${item.status}`, 'data-id': item.video_id }, [
    before,
    el('img', { className: 'queue-row__thumb', src: firstFrameUrl(item.video_id), alt: '', draggable: 'false' }),
    el('div', { className: 'queue-row__body' }, [
      el('div', { className: 'queue-row__name', text: item.filename, title: item.filename }),
      el('div', { className: 'queue-row__detail',
        text: [detail, ...optionNames(item)].filter(Boolean).join(' · '),
      }),
    ]),
    ...(after || []),
  ]);
}

const removeButton = (item) => el('button', {
  className: 'icon-btn', title: `Remove ${item.filename} from the queue`, html: icons.close,
  onClick: () => act(() => queueApi.remove(item.video_id)),
});

function waitingRow(item, index, count) {
  const percent = item.progress ? `stopped at ${item.progress.percent}%` : '';
  const step = (by) => sortable.step(item.video_id, by);
  const up = el('button', { className: 'icon-btn', title: `Move ${item.filename} up`, html: icons.up, onClick: () => step(-1) });
  const down = el('button', { className: 'icon-btn', title: `Move ${item.filename} down`, html: icons.down, onClick: () => step(1) });
  up.disabled = index === 0;
  down.disabled = index === count - 1;
  const node = row(item, {
    detail: [formatLength(item.duration), percent].filter(Boolean).join(', '),
    before: count > 1 && el('span', { className: 'queue-row__grip', html: icons.grip }),
    after: [count > 1 && el('span', { className: 'queue-row__moves' }, [up, down]), removeButton(item)],
  });
  node.draggable = count > 1;
  return node;
}

function finishedRow(item) {
  const button = (text, onClick) => el('button', { className: 'btn btn--secondary btn--sm', text, onClick });
  const retry = () => act(() => queueApi.retry(item.video_id));
  if (item.status === 'done') {
    return row(item, {
      detail: item.predicted
        ? `About ${plural(item.total_crossings, 'vehicle')} predicted, not a full count`
        : plural(item.total_crossings, 'vehicle'),
      after: [
        el('a', { className: 'btn btn--secondary btn--sm', text: 'Results', href: `../results/?video_id=${item.video_id}` }),
        removeButton(item),
      ],
    });
  }
  if (item.status === 'failed') {
    return row(item, { detail: `Failed: ${item.error}`, after: [button('Try Again', retry), removeButton(item)] });
  }
  return row(item, {
    detail: item.progress ? `Stopped at ${item.progress.percent}%` : 'Stopped',
    after: [button('Resume', retry), removeButton(item)],
  });
}

function renderQueue() {
  if (sortable.dragging) return;   // redrawn when the drag ends
  const fill = (name, items, build) => {
    $(`section-${name}`).hidden = items.length === 0;
    $(`list-${name}`).replaceChildren(...items.map((item, i) => build(item, i, items.length)));
  };
  const waiting = withStatus(queue, 'waiting');
  fill('current', withStatus(queue, 'processing'), item => row(item, { detail: formatLength(item.duration) }));
  fill('waiting', waiting, waitingRow);
  fill('finished', withStatus(queue, 'done', 'failed', 'stopped'), finishedRow);
  $('drag-hint').hidden = waiting.length < 2;

  const drafts = withStatus(queue, 'draft');
  $('drafts-link').hidden = drafts.length === 0;
  $('drafts-link').textContent = `${plural(drafts.length, 'new video')} not in the queue yet. Continue setup`;
  $('queue-empty').hidden = queue.items.length > drafts.length;

  const label = downloadLabel(queue);
  $('queue-footer').hidden = !label;
  $('download-label').textContent = label || '';
}

// ── The video being processed ──

function showProgress(progress) {
  const { frame, total, percent, fps, eta_seconds } = progress
    || { frame: 0, total: 0, percent: 0, fps: null, eta_seconds: null };
  progressFill.style.width = percent + '%';
  progressText.textContent = `${percent}%`;
  framesText.textContent = progress ? `${frame.toLocaleString()} / ${total.toLocaleString()} frames` : '';
  fpsText.textContent = fps === null ? '' : `${fps} fps`;
  etaText.textContent = formatEta(eta_seconds);
}

/** When this video and the whole queue will be done. Neither can be said
 *  while the queue is held. */
function showDoneBy() {
  const running = currentId !== null && queue.run_state === 'running';
  const current = withStatus(queue, 'processing');
  const waiting = withStatus(queue, 'waiting');
  const say = (node, seconds, text) => {
    node.hidden = !running || seconds === null;
    if (!node.hidden) node.textContent = `${text} ${clockAfter(seconds)}`;
  };
  say($('done-by-text'), timeLeft(current), 'Done by about');
  say($('queue-done-by'), waiting.length ? (timeLeftRange([...current, ...waiting]) || [null, null])[1] : null, 'All videos done by about');
}

function idleMessage() {
  const waiting = withStatus(queue, 'waiting').length;
  if (waiting && queue.halted) return `Queue stopped. ${plural(waiting, 'video')} waiting.`;
  if (waiting) return 'Starting...';
  const counts = ['done', 'failed', 'stopped']
    .map(status => [withStatus(queue, status).length, status])
    .filter(([count]) => count > 0)
    .map(([count, status]) => `${count} ${status}`);
  return counts.length ? `Queue finished: ${counts.join(', ')}` : 'Nothing to process';
}

function renderControls() {
  const state = queue.run_state;
  const processing = currentId !== null;
  const held = state === 'pausing' || state === 'paused';

  btnPause.hidden = !processing;
  btnStop.hidden = !processing;
  btnStopAll.hidden = !processing || withStatus(queue, 'waiting').length === 0;
  btnStart.hidden = processing || !queue.halted || withStatus(queue, 'waiting').length === 0;
  for (const button of [btnPause, btnStop, btnStopAll]) {
    button.disabled = !connected || state === 'stopping';
  }
  $('btn-pause-label').textContent = held ? 'Resume Processing' : 'Pause Processing';
  $('btn-pause-icon').innerHTML = held ? ICON_PLAY : ICON_PAUSE;
}

const STATE_TEXT = { pausing: 'Pausing...', paused: 'Paused', stopping: 'Stopping...' };

function showQueue(next) {
  // An answer to a click can arrive after a newer live update.
  if (next.revision < queue.revision) return;
  queue = next;
  const current = withStatus(queue, 'processing')[0];
  const id = current ? current.video_id : null;

  const ended = chimeFor(queue);

  // A lone video goes straight to its results, as there is no queue to watch.
  const finished = queue.items.find(i => i.video_id === watchedId && i.status === 'done');
  if (ended && finished && !id && queue.items.length === 1) {
    // Leaving at once would cut the chime short.
    setTimeout(() => { window.location.href = `../results/?video_id=${finished.video_id}`; }, 1000);
  }

  if (id !== currentId) {
    currentId = id;
    frameDisplay.classList.remove('visible');
    framePlaceholder.classList.remove('hidden');
    showProgress(current ? current.progress : null);
  }
  if (id) watchedId = id;

  videoName.textContent = current ? current.filename : '-';
  statusText.textContent = current
    ? STATE_TEXT[queue.run_state] || current.status_text
    : idleMessage();
  placeholderText.textContent = current ? 'Waiting for frames...' : idleMessage();
  renderControls();
  renderQueue();
  showDoneBy();
}

btnPause.addEventListener('click', () => {
  const held = queue.run_state === 'pausing' || queue.run_state === 'paused';
  act(held ? queueApi.resume : queueApi.pause);
});
btnStop.addEventListener('click', () => act(() => queueApi.stopVideo(currentId)));
btnStopAll.addEventListener('click', () => act(queueApi.stopAll));
btnStart.addEventListener('click', () => act(queueApi.start));

// ── Live updates ──

onSoundChange((on) => { $('sound-hint').hidden = on; });

const ws = new VehicleAIWS();

ws.on('_open', () => {
  connected = true;
  queue.revision = -1;   // the server may have restarted and count from zero
  errorBanner.classList.remove('visible');
  renderControls();
});

ws.on('_close', () => {
  connected = false;
  renderControls();
  showError('Connection to the server lost. Trying to reconnect...');
});

ws.on('queue', showQueue);

// Messages about a video that is no longer the current one are out of date.
ws.on('status', (data) => {
  if (data.video_id === currentId && !STATE_TEXT[queue.run_state]) statusText.textContent = data.text;
});

ws.on('progress', (data) => {
  if (data.video_id !== currentId) return;
  withStatus(queue, 'processing')[0].progress = data;
  showProgress(data);
  showDoneBy();
});

ws.on('frame', (data) => {
  if (data.video_id !== currentId) return;
  frameDisplay.src = `data:image/jpeg;base64,${data.jpeg}`;
  frameDisplay.classList.add('visible');
  framePlaceholder.classList.add('hidden');
});

ws.on('quicksaved', (data) => showQuicksavedToast(data.frame, data.total));

const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
ws.connect(`${protocol}//${window.location.host}/ws`);
