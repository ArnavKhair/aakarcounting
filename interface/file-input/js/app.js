import {
  queueApi, firstFrameUrl, withStatus, isActive, plural, formatLength, formatEstimate, el, icons,
} from '/shared/js/queue-api.js';
import { watchForChime } from '/shared/js/chime.js';

// The same list as EXTENSIONS in core/cctv.py.
const EXTENSIONS = [
  '.mp4', '.avi', '.mov', '.mkv', '.webm', '.m4v', '.3gp', '.asf', '.wmv', '.flv', '.vob', '.dat',
  '.mjpg', '.mjpeg', '.dav', '.h264', '.264', '.avc', '.h265', '.265', '.hevc', '.ts', '.mts', '.m2ts',
  '.ps', '.mpg', '.mpeg', '.ifv', '.lvf',
];
const LARGE_FILE_BYTES = 2 * 1024 * 1024 * 1024;

const fileInput = document.getElementById('file-input');
const dropZone = document.getElementById('drop-zone');
const dropZoneTitle = document.getElementById('drop-zone-title');
const uploadQueue = document.getElementById('upload-queue');
const heading = document.getElementById('upload-queue-heading');
const list = document.getElementById('upload-list');
const btnContinue = document.getElementById('btn-continue');
const highAccuracy = document.getElementById('high-accuracy');
const prediction = document.getElementById('prediction');
const queueLink = document.getElementById('queue-link');
const queueLinkText = document.getElementById('queue-link-text');
const errorBanner = document.getElementById('error-banner');

fileInput.accept = ['video/*', ...EXTENSIONS].join(',');

// Videos already on the server, waiting to be set up.
let drafts = [];
// Files on their way there: { file, state: 'waiting' | 'uploading' | 'failed', percent, error, xhr }
let uploads = [];

function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.add('visible');
  clearTimeout(showError.timer);
  showError.timer = setTimeout(() => errorBanner.classList.remove('visible'), 8000);
}

async function loadVersion() {
  try {
    const { version } = await (await fetch('/api/version')).json();
    if (version) document.getElementById('version').textContent = version;
  } catch (e) {
    console.warn('Failed to load version:', e);
  }
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

// ── Drawing the page ──

function showQueue(queue) {
  drafts = withStatus(queue, 'draft');
  const waiting = withStatus(queue, 'waiting').length;
  highAccuracy.checked = queue.high_accuracy;
  highAccuracy.disabled = false;
  prediction.checked = queue.prediction;
  prediction.disabled = false;
  queueLink.hidden = !isActive(queue);
  queueLinkText.textContent = queue.halted
    ? `The queue is stopped, with ${plural(waiting, 'video')} waiting.`
    : `A video is being processed, with ${waiting} waiting. New videos join the end of the queue.`;
  render();
}

function draftRow(item) {
  return el('li', { className: 'upload-row' }, [
    el('span', { className: 'upload-row__number' }),
    el('img', { className: 'upload-row__thumb', src: firstFrameUrl(item.video_id), alt: '' }),
    el('div', { className: 'upload-row__body' }, [
      el('div', { className: 'upload-row__name', text: item.filename, title: item.filename }),
      el('div', {
        className: 'upload-row__detail',
        text: [
          item.duration && `${formatLength(item.duration)} long`,
          item.estimate_seconds !== null && `${formatEstimate(item.estimate_seconds, item.estimate_range)} to process`,
        ].filter(Boolean).join(' · '),
      }),
    ]),
    el('button', {
      className: 'icon-btn', title: `Remove ${item.filename}`, html: icons.close,
      onClick: () => queueApi.remove(item.video_id).then(showQueue, err => showError(err.message)),
    }),
  ]);
}

function uploadDetail(upload) {
  if (upload.state === 'failed') return upload.error;
  const size = formatSize(upload.file.size);
  const note = upload.file.size > LARGE_FILE_BYTES ? '. Large file: processing may take several hours.' : '';
  if (upload.state === 'waiting') return `${size}, waiting to upload${note}`;
  if (upload.percent < 100) return `Uploading ${Math.round(upload.percent)}% of ${size}${note}`;
  return 'Reading the video...';
}

function uploadRow(upload) {
  upload.detail = el('div', { className: 'upload-row__detail', text: uploadDetail(upload) });
  upload.bar = el('div', { className: 'progress-bar__fill' });
  upload.bar.style.width = `${upload.percent}%`;
  upload.removeButton = el('button', {
    className: 'icon-btn', title: `Remove ${upload.file.name}`, html: icons.close,
    onClick: () => cancelUpload(upload),
  });
  return el('li', { className: `upload-row ${upload.state}` }, [
    el('span', { className: 'upload-row__number' }),
    el('span', { className: 'upload-row__thumb' }),
    el('div', { className: 'upload-row__body' }, [
      el('div', { className: 'upload-row__name', text: upload.file.name, title: upload.file.name }),
      upload.detail,
      upload.state === 'uploading' && el('div', { className: 'progress-bar' }, [upload.bar]),
    ]),
    upload.removeButton,
  ]);
}

function render() {
  list.replaceChildren(...drafts.map(draftRow), ...uploads.map(uploadRow));
  list.querySelectorAll('.upload-row__number').forEach((node, i) => { node.textContent = i + 1; });

  const pending = uploads.filter(u => u.state !== 'failed').length;
  const count = drafts.length + pending;
  uploadQueue.hidden = list.children.length === 0;
  heading.textContent = `${plural(count, 'video')} added`;
  dropZone.classList.toggle('compact', list.children.length > 0);
  dropZoneTitle.textContent = list.children.length > 0 ? 'Add more videos' : 'Add videos to the queue';

  btnContinue.hidden = count === 0;
  btnContinue.disabled = pending > 0;
  btnContinue.textContent = pending > 0
    ? `Uploading, ${pending} to go...`
    : 'Next: Draw Road Areas and Counting Lines';
}

// ── Uploading ──

function addFiles(files) {
  const rejected = [];
  for (const file of files) {
    const known = EXTENSIONS.some(ext => file.name.toLowerCase().endsWith(ext));
    if (known) uploads.push({ file, state: 'waiting', percent: 0 });
    else rejected.push(file.name);
  }
  if (rejected.length) {
    showError(`Not a supported video format: ${rejected.join(', ')}. If it comes from a CCTV recorder, `
      + "open it in the recorder's own player and export it as MP4 or AVI.");
  }
  render();
  uploadNext();
}

// One at a time, so the videos join the queue in the order they were added.
async function uploadNext() {
  if (uploads.some(u => u.state === 'uploading')) return;
  const upload = uploads.find(u => u.state === 'waiting');
  if (!upload) return;

  upload.state = 'uploading';
  render();
  try {
    await send(upload);
    uploads = uploads.filter(u => u !== upload);
    showQueue(await queueApi.get());
  } catch (err) {
    if (uploads.includes(upload)) {
      upload.state = 'failed';
      upload.error = err.message;
    }
    render();
  }
  uploadNext();
}

function send(upload) {
  return new Promise((resolve, reject) => {
    const xhr = upload.xhr = new XMLHttpRequest();
    xhr.upload.addEventListener('progress', (e) => {
      if (!e.lengthComputable) return;
      upload.percent = (e.loaded / e.total) * 100;
      upload.bar.style.width = `${upload.percent}%`;
      upload.detail.textContent = uploadDetail(upload);
      // The server has the whole file now and adds it to the queue whatever
      // happens here. It can be removed as soon as it appears there.
      upload.removeButton.disabled = upload.percent >= 100;
    });
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) return resolve();
      let message = 'Upload failed';
      try { message = JSON.parse(xhr.responseText).detail || message; } catch (e) { /* not JSON */ }
      reject(new Error(message));
    };
    xhr.onerror = () => reject(new Error('Upload failed: could not reach the server'));
    xhr.onabort = () => reject(new Error('Cancelled'));

    // The file on its own, not in a form: the server then writes it only once.
    xhr.open('POST', `/upload?filename=${encodeURIComponent(upload.file.name)}`);
    xhr.send(upload.file);
  });
}

function cancelUpload(upload) {
  uploads = uploads.filter(u => u !== upload);
  if (upload.state === 'uploading') upload.xhr.abort();
  render();
}

// ── Events ──

dropZone.addEventListener('click', () => fileInput.click());

fileInput.addEventListener('change', () => {
  addFiles([...fileInput.files]);
  fileInput.value = '';   // so the same file can be chosen again
});

// The whole page takes a drop: a file that misses the box would otherwise
// replace the page with the video.
const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
document.addEventListener('dragover', (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dropZone.classList.add('over');
});
document.addEventListener('dragleave', (e) => {
  if (!e.relatedTarget) dropZone.classList.remove('over');
});
document.addEventListener('drop', (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dropZone.classList.remove('over');
  addFiles([...e.dataTransfer.files]);
});

for (const [box, save] of [[highAccuracy, queueApi.setHighAccuracy], [prediction, queueApi.setPrediction]]) {
  box.addEventListener('change', () => {
    const on = box.checked;
    box.disabled = true;   // until the server has it
    save(on).then(showQueue, (err) => {
      box.checked = !on;
      box.disabled = false;
      showError(err.message);
    });
  });
}

btnContinue.addEventListener('click', () => {
  window.location.href = '../queue-setup/';
});

window.addEventListener('beforeunload', (e) => {
  if (uploads.some(u => u.state !== 'failed')) e.preventDefault();
});

loadVersion();
// Also when the page comes back from the browser's back button.
window.addEventListener('pageshow', () => {
  queueApi.get().then(showQueue, err => showError(err.message));
});

watchForChime();
