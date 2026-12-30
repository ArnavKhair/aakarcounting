import {
  queueApi, firstFrameUrl, withStatus, isActive, plural, formatLength, formatEstimate,
  timeLeft, timeLeftRange, clockAfter, optionNames, el, icons,
} from '/shared/js/queue-api.js';
import { watchForChime } from '/shared/js/chime.js';
import { makeSortable } from '/shared/js/sortable.js';
import { ROAD_COLORS } from '/option1/js/state.js';

const SVG = 'http://www.w3.org/2000/svg';

const grid = document.getElementById('grid');
const summary = document.getElementById('summary');
const btnStart = document.getElementById('btn-start');
const errorBanner = document.getElementById('error-banner');

function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.add('visible');
  clearTimeout(showError.timer);
  showError.timer = setTimeout(() => errorBanner.classList.remove('visible'), 8000);
}

const failed = (err) => showError(err.message);

/** The roads and counting lines, over the picture. Points are fractions of
 *  the frame, so the drawing fits the picture at any size. */
function drawing(annotations) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 1 1');
  svg.setAttribute('preserveAspectRatio', 'none');
  const shape = (tag, attrs) => {
    const node = document.createElementNS(SVG, tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    node.setAttribute('vector-effect', 'non-scaling-stroke');
    svg.append(node);
  };
  const labels = [];
  annotations.forEach((road, i) => {
    const color = ROAD_COLORS[i % ROAD_COLORS.length];
    shape('polygon', {
      points: road.polygon.map(p => `${p.x},${p.y}`).join(' '),
      fill: color, 'fill-opacity': 0.2, stroke: color, 'stroke-width': 2,
    });
    if (road.line) {
      const { start, end } = road.line;
      const at = { x1: start.x, y1: start.y, x2: end.x, y2: end.y };
      shape('line', { ...at, stroke: '#fff', 'stroke-width': 6 });
      shape('line', { ...at, stroke: '#dc2626', 'stroke-width': 3 });
    }
    const middle = (axis) => road.polygon.reduce((sum, p) => sum + p[axis], 0) / road.polygon.length;
    const label = el('span', { className: 'card__road-label', text: road.label });
    label.style.left = `${middle('x') * 100}%`;
    label.style.top = `${middle('y') * 100}%`;
    label.style.background = color;
    labels.push(label);
  });
  return [svg, ...labels];
}

function card(item, index, count) {
  const ready = !item.problem;
  const image = el('img', { src: firstFrameUrl(item.video_id), alt: '', draggable: 'false' });
  const picture = el('span', { className: 'card__picture' }, [image]);
  image.addEventListener('load', () => {
    const { naturalWidth: w, naturalHeight: h } = image;
    picture.style.aspectRatio = `${w} / ${h}`;
    picture.classList.toggle('wide', w / h > 16 / 9);
    picture.append(...drawing(item.annotations));
  });
  const step = (by) => sortable.step(item.video_id, by);
  const earlier = el('button', { className: 'icon-btn earlier', title: 'Process earlier', html: icons.up, onClick: () => step(-1) });
  const later = el('button', { className: 'icon-btn later', title: 'Process later', html: icons.down, onClick: () => step(1) });
  earlier.disabled = index === 0;
  later.disabled = index === count - 1;

  return el('li', {
    className: ready ? 'card ready' : 'card', 'data-id': item.video_id, draggable: 'true',
  }, [
    el('a', {
      className: 'card__frame', draggable: 'false',
      href: `../option1/?video_id=${item.video_id}`,
      'aria-label': `${ready ? 'Edit' : 'Draw'} the road area and counting line of ${item.filename}`,
    }, [
      picture,
      el('span', { className: 'card__prompt', text: ready ? 'Edit' : 'Draw road area and line' }),
    ]),
    el('div', { className: 'card__info' }, [
      el('span', { className: 'card__number', text: index + 1 }),
      el('span', { className: 'card__name', text: item.filename, title: item.filename }),
      el('span', { className: 'card__moves' }, [
        count > 1 && earlier,
        count > 1 && later,
        el('button', {
          className: 'icon-btn', title: `Remove ${item.filename}`, html: icons.close,
          onClick: () => queueApi.remove(item.video_id).then(render, failed),
        }),
      ]),
      el('span', {
        className: 'card__status',
        text: [
          item.problem || `Ready, ${plural(item.annotations.length, 'road')}`,
          item.duration && `${formatLength(item.duration)} long`,
          item.estimate_seconds !== null && `${formatEstimate(item.estimate_seconds, item.estimate_range)} to process`,
          ...optionNames(item),
        ].filter(Boolean).join(' · '),
      }),
    ]),
  ]);
}

const sortable = makeSortable(grid, {
  onReorder: (ids) => queueApi.reorder(ids).then(render, failed),
  onEnd: () => load(),
});

/** How long processing will take, shown before it is started. */
function showEstimate(queue, drafts) {
  const estimate = document.getElementById('estimate');
  const total = timeLeft(drafts);
  // A computer that has never processed a video is still being timed.
  const waiting = total === null && speedChecks > 0;
  estimate.hidden = total === null && !waiting;
  if (waiting) {
    estimate.textContent = 'Estimating the processing time...';
    speedChecks -= 1;
    clearTimeout(showEstimate.timer);
    showEstimate.timer = setTimeout(load, 2000);
  } else if (total !== null) {
    const queued = withStatus(queue, 'processing', 'waiting');
    const ahead = timeLeft(queued);
    // Rather done before the time that was promised than after it.
    const latest = ahead === null ? null : timeLeftRange([...queued, ...drafts])[1];
    estimate.textContent = `Estimated processing time: ${formatEstimate(total, timeLeftRange(drafts))}`
      + (ahead ? `, after ${formatEstimate(ahead, timeLeftRange(queued))} for the videos already in the queue` : '')
      + (ahead === null ? '' : `. Done by about ${clockAfter(latest)} if you start now.`);
    // The clock moves on while the page is open.
    clearTimeout(showEstimate.timer);
    showEstimate.timer = setTimeout(() => queueApi.get().then((next) => {
      const now = withStatus(next, 'draft');
      if (now.length === drafts.length) showEstimate(next, now);
      else render(next);
    }, failed), 30000);
  }
}

let speedChecks = 15;

function render(queue) {
  if (sortable.dragging) return;   // the drop brings its own update
  const drafts = withStatus(queue, 'draft');
  if (drafts.length === 0) {
    // Nothing left to set up, here or because another tab submitted it.
    window.location.replace(isActive(queue) ? '../processing/' : '../file-input/');
    return;
  }
  const missing = drafts.filter(d => d.problem).length;
  grid.replaceChildren(...drafts.map((item, i) => card(item, i, drafts.length)));

  showEstimate(queue, drafts);

  const active = isActive(queue);
  btnStart.textContent = active ? 'Add to Queue' : 'Start Processing';
  btnStart.disabled = missing > 0;
  if (missing > 0) {
    summary.textContent = `${drafts.length - missing} of ${plural(drafts.length, 'video')} ready. `
      + 'Every video needs a road area and a counting line before processing can start.';
  } else {
    summary.textContent = drafts.length === 1
      ? 'The video is ready. Check the counting line, then start.'
      : `All ${drafts.length} videos are ready. Check the counting lines, then start.`;
    if (active) summary.textContent = `${plural(drafts.length, 'video')} ready to join the end of the queue.`;
  }
}

btnStart.addEventListener('click', async () => {
  btnStart.disabled = true;
  try {
    await queueApi.submit();
    window.location.href = '../processing/';
  } catch (err) {
    failed(err);
    queueApi.get().then(render, failed);
  }
});

// Also when the page comes back from the browser's back button, where it
// would otherwise show the queue as it was.
const load = () => queueApi.get().then(render, failed);
window.addEventListener('pageshow', load);
watchForChime();
