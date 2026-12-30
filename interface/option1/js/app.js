import { AppState, States } from './state.js';
import { AnnotationOverlay } from './canvas.js';
import { PenTool } from './pen-tool.js';
import { LineTool } from './line-tool.js';
import { queueApi, firstFrameUrl, withStatus, formatLength } from '/shared/js/queue-api.js';
import { watchForChime } from '/shared/js/chime.js';
import { centroid, distance, pointNearLineSegment } from './utils.js';

const VERTEX_THRESHOLD = 15;
const LINE_THRESHOLD = 10;

class App {
  constructor() {
    this.state = new AppState();
    this.overlay = null;
    this.penTool = null;
    this.lineTool = null;
    this._cursorPos = null;
    this._drawRequested = false;
    this._video = null;
    this._videoId = null;
  }

  async init() {
    this._videoId = new URLSearchParams(window.location.search).get('video_id');
    const queue = await queueApi.get();
    this._drafts = withStatus(queue, 'draft');
    this._item = this._drafts.find(d => d.video_id === this._videoId);
    if (!this._item) {
      // Removed, or already in the queue. The setup page shows what is left.
      window.location.replace('../queue-setup/');
      return;
    }

    document.getElementById('video-name').textContent = this._item.filename;
    document.getElementById('video-position').textContent = [
      `Video ${this._drafts.indexOf(this._item) + 1} of ${this._drafts.length}`,
      formatLength(this._item.duration),
    ].filter(Boolean).join(' · ');
    document.getElementById('btn-save').textContent =
      this._nextUndrawn() ? 'Save and Draw Next Video' : 'Save and Review All';

    this._video = document.getElementById('video-player');
    const canvas = document.getElementById('annotation-canvas');
    const firstFrame = new Image();
    firstFrame.src = firstFrameUrl(this._videoId);
    await firstFrame.decode();

    this.overlay = new AnnotationOverlay(canvas, this._video, firstFrame);
    this.penTool = new PenTool(this.state, this.overlay);
    this.lineTool = new LineTool(this.state, this.overlay);

    this._setupPlayPause();
    this._bindEvents();
    this._bindStateListeners();
    this._updateUI();
    this._restoreRoads();
    this._requestDraw();

    // Drawing does not wait for this: it starts on the first frame.
    this._loadVideo().catch((err) => {
      console.error('Video load error:', err);
      this._setPlayable(false, 'Playback is not available for this video');
    });
  }

  /** The next video that still needs drawing, going round from this one. */
  _nextUndrawn() {
    const here = this._drafts.indexOf(this._item);
    return [...this._drafts.slice(here + 1), ...this._drafts.slice(0, here)]
      .find(d => d.problem);
  }

  /** Show what was saved for this video before. */
  _restoreRoads() {
    if (this._item.annotations.length === 0) {
      this.state.transition(States.IDLE);   // picks up the pen
      return;
    }
    const denorm = (p) => this.overlay.fromNormalized(p);
    this.state.restore(this._item.annotations.map(road => ({
      label: road.label,
      polygon: road.polygon.map(denorm),
      line: road.line ? { start: denorm(road.line.start), end: denorm(road.line.end) } : null,
    })));
    this.state.transition(this._item.problem ? States.POLYGON_COMPLETE : States.PREVIEW);
  }

  /** Load the video for playback, once the server has a copy the browser can
   *  play. Making one of an hour of CCTV takes a while. */
  async _loadVideo() {
    this._setPlayable(false, 'Preparing the video for playback...');
    for (;;) {
      const resp = await fetch(`/api/video/${this._videoId}/status`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const status = await resp.json();
      if (status.preview_failed) throw new Error('The preview could not be made');
      if (status.preview_ready) break;
      await new Promise(r => setTimeout(r, 2000));
    }
    await new Promise((resolve, reject) => {
      this._video.oncanplay = resolve;
      this._video.onerror = () => reject(new Error(this._video.error?.message || 'Could not play the video'));
      this._video.src = `/api/video/${this._videoId}`;
    });
    this._setPlayable(true, 'Play / Pause (Space)');
  }

  _setPlayable(playable, title) {
    const btn = document.getElementById('btn-play-pause');
    btn.disabled = !playable;
    btn.title = title;
    btn.querySelector('span').textContent = playable ? 'Play / Pause' : title;
  }

  _setupPlayPause() {
    const btn = document.getElementById('btn-play-pause');
    const icon = btn.querySelector('svg');
    const updateIcon = () => {
      icon.innerHTML = this._video.paused
        ? '<polygon points="5 3 19 12 5 21 5 3"/>'
        : '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>';
    };

    btn.addEventListener('click', () => {
      if (this._video.paused) {
        this._video.play();
      } else {
        this._video.pause();
      }
    });

    this._video.addEventListener('play', updateIcon);
    this._video.addEventListener('pause', updateIcon);
    updateIcon();
  }

  _showError(msg) {
    const banner = document.getElementById('error-banner');
    banner.textContent = msg;
    banner.classList.add('visible');
    setTimeout(() => banner.classList.remove('visible'), 8000);
  }

  _positionLabelPanel() {
    const road = this.state.getActiveRoad();
    if (!road || road.polygon.length < 3) return;

    const panel = document.getElementById('label-panel');
    const workspace = document.querySelector('.workspace');
    const cent = centroid(road.polygon);
    const screen = this.overlay.canvasToScreen(cent.x, cent.y);

    const panelW = panel.offsetWidth || 240;
    const panelH = panel.offsetHeight || 120;
    const pad = 12;

    const wsRect = workspace.getBoundingClientRect();

    let x = screen.x - wsRect.left;
    let y = screen.y - wsRect.top;

    const minX = pad + panelW / 2;
    const maxX = wsRect.width - pad - panelW / 2;
    const minY = pad + panelH / 2;
    const maxY = wsRect.height - pad - panelH / 2;

    x = Math.max(minX, Math.min(maxX, x));
    y = Math.max(minY, Math.min(maxY, y));

    panel.style.left = x + 'px';
    panel.style.top = y + 'px';
  }

  _handleEraseClick(pos) {
    for (let ri = this.state.roads.length - 1; ri >= 0; ri--) {
      const road = this.state.roads[ri];
      if (!road.isClosed) continue;

      if (road.line) {
        if (pointNearLineSegment(pos, road.line.start, road.line.end, LINE_THRESHOLD)) {
          this.state.removeLine(ri);
          return;
        }
      }

      for (let vi = 0; vi < road.polygon.length; vi++) {
        if (distance(pos, road.polygon[vi]) <= VERTEX_THRESHOLD) {
          this.state.removeVertex(ri, vi);
          return;
        }
      }
    }
  }

  _collectAnnotations() {
    // Points are sent as fractions (0-1) of the video frame box, not pixels.
    // The preview the user drew on may be a smaller copy of the source, so
    // its pixels mean nothing to the server; a fraction of the frame is the
    // same place at any resolution. The server scales it to the real frames.
    const norm = (p) => this.overlay.toNormalized(p);
    return this.state.roads
      .filter(r => r.isClosed)
      .map(r => ({
        polygon: r.polygon.map(norm),
        line: r.line ? { start: norm(r.line.start), end: norm(r.line.end) } : null,
        label: r.label || 'Unnamed Road',
        normalized: true,
      }));
  }

  /**
   * Show or hide the processing view. The image comes from the server, which
   * draws the counting lines with the same code a real run uses, so the
   * preview matches the processing screen 1:1.
   */
  _showModelPreview(show) {
    const img = document.getElementById('model-preview');
    const badge = document.getElementById('model-preview-badge');
    img.classList.toggle('visible', show);
    badge.classList.toggle('visible', show);

    if (!this._previewBound) {
      this._previewBound = true;
      // Refresh on pause and after a seek, and keep refreshing while playing.
      this._video.addEventListener('pause', () => this._refreshModelPreview());
      this._video.addEventListener('seeked', () => this._refreshModelPreview());
      this._video.addEventListener('play', () => this._previewLoop());
    }

    if (show) {
      this._refreshModelPreview();
    }
  }

  _previewLoop() {
    if (this.state.state !== States.PREVIEW || this._video.paused) return;
    this._refreshModelPreview().then(() => {
      setTimeout(() => this._previewLoop(), 150);
    });
  }

  async _refreshModelPreview() {
    if (this.state.state !== States.PREVIEW) return;
    if (this._previewInFlight) return this._previewInFlight;

    const badge = document.getElementById('model-preview-badge');
    this._previewInFlight = (async () => {
      try {
        const resp = await fetch(`/api/line-preview/${this._videoId}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            annotations: this._collectAnnotations(),
            time: this._video.currentTime || 0,
          }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const blob = await resp.blob();
        const img = document.getElementById('model-preview');
        const old = img.src;
        img.src = URL.createObjectURL(blob);
        if (old && old.startsWith('blob:')) URL.revokeObjectURL(old);
        badge.textContent = 'Processing view';
      } catch (err) {
        console.error('[Preview] could not render processing view:', err);
        badge.textContent = 'Processing view unavailable';
      } finally {
        this._previewInFlight = null;
      }
    })();
    return this._previewInFlight;
  }

  // ── Debug snapshot ───────────────────────────────────────────────────────
  // Records where clicks land and, on Preview, saves the drawing canvas next
  // to the server's processing view (see /api/debug/snapshot), so a mismatch
  // on any machine can be inspected from files in the project's debug folder.

  _recordClick(e, pos) {
    const r = this.overlay.canvas.getBoundingClientRect();
    this._clicks = this._clicks || [];
    this._clicks.push({
      state: this.state.state,
      client: [e.clientX, e.clientY],
      offset: [e.offsetX, e.offsetY],
      canvasRect: [r.left, r.top, r.width, r.height],
      videoPx: [pos.x, pos.y],
      normalized: this.overlay.toNormalized(pos),
    });
    if (this._clicks.length > 50) this._clicks.shift();
  }

  _rectOf(el) {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return [r.left, r.top, r.width, r.height];
  }

  _sendDebugSnapshot() {
    try {
      const v = this._video;
      const c = this.overlay.canvas;
      const cs = getComputedStyle(c);
      const client = {
        userAgent: navigator.userAgent,
        window: [window.innerWidth, window.innerHeight],
        screen: [screen.width, screen.height],
        devicePixelRatio: window.devicePixelRatio,
        visualViewportScale: window.visualViewport ? window.visualViewport.scale : null,
        video: { intrinsic: [v.videoWidth, v.videoHeight], rect: this._rectOf(v),
                 currentTime: v.currentTime, src: v.currentSrc },
        canvas: { buffer: [c.width, c.height], rect: this._rectOf(c),
                  cssSize: [cs.width, cs.height], transform: cs.transform },
        frameBox: { rect: this._rectOf(document.getElementById('video-frame')),
                    style: document.getElementById('video-frame').getAttribute('style') },
        container: this._rectOf(document.getElementById('annotation-container')),
        workspace: this._rectOf(document.querySelector('.workspace')),
        stylesheetHasTopLeft: [...document.styleSheets].some(ss => {
          try { return [...ss.cssRules].some(r => r.selectorText === '.video-frame' && r.style.left === '0px'); }
          catch (_) { return false; }
        }),
      };
      // Scaled down: a full 4K picture is 10 MB and holds up the page while it
      // is made. The exact numbers are in the report.
      let canvasJpeg = null;
      try {
        const small = document.createElement('canvas');
        const scale = Math.min(1, 1600 / c.width);
        small.width = Math.round(c.width * scale);
        small.height = Math.round(c.height * scale);
        small.getContext('2d').drawImage(c, 0, 0, small.width, small.height);
        canvasJpeg = small.toDataURL('image/jpeg', 0.85);
      } catch (err) { client.canvasExportError = String(err); }

      fetch(`/api/debug/snapshot/${this._videoId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          client,
          clicks: this._clicks || [],
          annotations: this._collectAnnotations(),
          time: v.currentTime || 0,
          canvas_jpeg: canvasJpeg,
        }),
      }).catch(err => console.error('[Debug] snapshot failed:', err));
    } catch (err) {
      console.error('[Debug] snapshot failed:', err);
    }
  }

  /** Save and go on to the next video that needs drawing, or to the grid. */
  async _save() {
    const annotations = this._collectAnnotations();
    if (annotations.length === 0) {
      this._showError('Draw at least one road with a counting line first.');
      return;
    }
    const unfinished = this.state.roads.findIndex(r => r.isClosed && !r.line);
    if (unfinished >= 0) {
      this._showError(`"${this.state.roads[unfinished].label}" still needs a counting line.`);
      this.state.setActiveRoad(unfinished);
      this.state.transition(States.POLYGON_COMPLETE);
      return;
    }
    const next = this._nextUndrawn();
    await this._saveAndGo(next ? `?video_id=${next.video_id}` : '../queue-setup/', annotations);
  }

  async _saveAndGo(url, annotations = this._collectAnnotations()) {
    try {
      await queueApi.saveAnnotations(this._videoId, annotations);
      window.location.href = url;
    } catch (err) {
      this._showError(err.message);
    }
  }

  _bindEvents() {
    const canvas = this.overlay.canvas;

    // Everything that can change the picture. The drawing itself happens after
    // the handlers below have run.
    const draw = () => this._requestDraw();
    for (const type of ['mousemove', 'mouseleave', 'contextrestored']) canvas.addEventListener(type, draw);
    for (const type of ['click', 'keydown']) document.addEventListener(type, draw);
    for (const type of ['loadeddata', 'play', 'pause', 'seeked']) this._video.addEventListener(type, draw);
    this.state.on('stateChange', draw);

    canvas.addEventListener('mousemove', (e) => {
      const pos = this.overlay.screenToCanvas(e.clientX, e.clientY);
      this._cursorPos = pos;

      if (this.state.state === States.DRAWING_POLYGON) {
        this.penTool.onMouseMove(pos);
      } else if (this.state.state === States.DRAWING_LINE) {
        this.lineTool.onMouseMove(pos);
      }
    });

    canvas.addEventListener('click', (e) => {
      const pos = this.overlay.screenToCanvas(e.clientX, e.clientY);
      this._recordClick(e, pos);

      if (this.state.state === States.DRAWING_POLYGON) {
        this.penTool.onClick(pos);
      } else if (this.state.state === States.DRAWING_LINE) {
        this.lineTool.onClick(pos);
      } else if (this.state.state === States.EDITING) {
        this._handleEraseClick(pos);
      } else if (this.state.state === States.IDLE && this.state.hasRoads) {
        const road = this.state.setActiveRoadByPoint(pos.x, pos.y);
        if (road) {
          this.state.transition(States.POLYGON_COMPLETE);
        }
      }
    });

    canvas.addEventListener('mouseleave', () => {
      this._cursorPos = null;
      if (this.lineTool) this.lineTool.onMouseMove(null);
    });

    document.addEventListener('keydown', (e) => {
      if (e.target.tagName === 'INPUT') return;

      const s = this.state.state;

      if (s === States.DRAWING_POLYGON) {
        if ((e.ctrlKey || e.metaKey) && e.key === 'z') {
          e.preventDefault();
          this.state.removeLastVertex();
        }
        if (e.key === 'Escape') {
          this.state.transition(States.IDLE);
          this.penTool.reset();
        }
      } else if (s === States.DRAWING_LINE) {
        this.lineTool.onKeyDown(e);
      } else if (s === States.IDLE) {
        if ((e.key === 'p' || e.key === 'P') && !document.getElementById('btn-pen-tool').classList.contains('active')) {
          document.getElementById('btn-pen-tool').click();
        }
        if (e.key === ' ') {
          e.preventDefault();
          document.getElementById('btn-play-pause').click();
        }
      } else if (s === States.POLYGON_COMPLETE) {
        if ((e.key === 'l' || e.key === 'L') && !document.getElementById('btn-line-tool').classList.contains('active')) {
          document.getElementById('btn-line-tool').click();
        }
        if (e.key === ' ') {
          e.preventDefault();
          document.getElementById('btn-play-pause').click();
        }
      } else if (s === States.PREVIEW) {
        if (e.key === ' ') {
          e.preventDefault();
          document.getElementById('btn-play-pause').click();
        }
      } else if (s === States.EDITING) {
        if (e.key === 'e' || e.key === 'E') {
          document.getElementById('btn-erase-tool').click();
        }
        if (e.key === 'Escape') {
          this.state.transition(States.PREVIEW);
        }
      }
    });

    document.getElementById('btn-pen-tool').addEventListener('click', () => {
      if (this.state.state === States.IDLE) {
        this._video.pause();
        this.state.addRoad();
        this.state.transition(States.DRAWING_POLYGON);
      }
    });

    document.getElementById('btn-line-tool').addEventListener('click', () => {
      if (this.state.state === States.POLYGON_COMPLETE) {
        this._video.pause();
        this.state.transition(States.DRAWING_LINE);
      }
    });

    document.getElementById('btn-save-label').addEventListener('click', () => {
      const input = document.getElementById('label-input');
      this.state.setLabel(input.value.trim() || 'Unnamed Road');
      this.state.transition(States.POLYGON_COMPLETE);
    });

    document.getElementById('label-input').addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') {
        document.getElementById('btn-save-label').click();
      }
    });

    document.getElementById('btn-mark-more').addEventListener('click', () => {
      this.state.transition(States.IDLE);
    });

    document.getElementById('btn-preview').addEventListener('click', () => {
      this.state.transition(States.PREVIEW);
    });

    document.getElementById('btn-save').addEventListener('click', () => this._save());

    // Leaving part way keeps the roads finished so far.
    document.getElementById('btn-back').addEventListener('click', () => {
      this._saveAndGo('../queue-setup/');
    });

    document.getElementById('btn-make-changes').addEventListener('click', () => {
      this.state.transition(States.EDITING);
    });
  }

  _bindStateListeners() {
    this.state.on('stateChange', (data) => {
      this._updateUI();

      if (data.next === States.LABELING) {
        this._positionLabelPanel();
      }

      if (data.next === States.PREVIEW) {
        this._video.pause();
        this._sendDebugSnapshot();
        this._showModelPreview(true);
      } else if (data.prev === States.PREVIEW) {
        this._video.pause();
        this._showModelPreview(false);
      }

      const container = document.getElementById('annotation-container');
      const penBtn = document.getElementById('btn-pen-tool');
      const lineBtn = document.getElementById('btn-line-tool');

      if (data.next === States.IDLE) {
        if (!penBtn.classList.contains('active')) {
          penBtn.click();
        }
        container.setAttribute('data-mode', 'drawing-polygon');
      } else if (data.next === States.POLYGON_COMPLETE) {
        const activeRoad = this.state.getActiveRoad();
        if (activeRoad && !activeRoad.line) {
          if (!lineBtn.classList.contains('active')) {
            lineBtn.click();
          }
          container.setAttribute('data-mode', 'drawing-line');
        } else {
          container.setAttribute('data-mode', 'idle');
        }
      } else if (data.next === States.DRAWING_POLYGON) {
        container.setAttribute('data-mode', 'drawing-polygon');
      } else if (data.next === States.DRAWING_LINE) {
        container.setAttribute('data-mode', 'drawing-line');
      } else if (data.next === States.EDITING) {
        container.setAttribute('data-mode', 'editing');
      } else {
        container.setAttribute('data-mode', 'idle');
      }
    });
  }

  _updateUI() {
    const s = this.state.state;
    const instruction = this.state.instruction;

    document.getElementById('instruction-icon').innerHTML = this._getIcon(instruction.icon);
    document.getElementById('instruction-text').textContent = instruction.text;

    const penBtn = document.getElementById('btn-pen-tool');
    const lineBtn = document.getElementById('btn-line-tool');
    const eraseBtn = document.getElementById('btn-erase-tool');

    const showPen = s === States.IDLE || s === States.DRAWING_POLYGON;
    const activeRoad = this.state.getActiveRoad();
    const hasLine = activeRoad && activeRoad.line;
    const showLine = s === States.POLYGON_COMPLETE && !hasLine;
    const showErase = s === States.EDITING;

    penBtn.style.display = showPen ? '' : 'none';
    penBtn.classList.toggle('active', s === States.DRAWING_POLYGON);
    lineBtn.style.display = showLine ? '' : 'none';
    lineBtn.classList.toggle('active', s === States.DRAWING_LINE);
    eraseBtn.style.display = showErase ? '' : 'none';
    eraseBtn.classList.toggle('active', s === States.EDITING);

    const labelPanel = document.getElementById('label-panel');
    const actionBar = document.getElementById('action-bar');

    const showLabel = s === States.LABELING;
    labelPanel.classList.toggle('visible', showLabel);
    if (showLabel) {
      this._positionLabelPanel();
    }

    actionBar.classList.toggle('visible', s === States.PREVIEW);

    const markMoreBtn = document.getElementById('btn-mark-more');
    const previewBtn = document.getElementById('btn-preview');
    const showNextCTAs = (s === States.POLYGON_COMPLETE && hasLine) || s === States.EDITING;
    markMoreBtn.style.display = showNextCTAs ? '' : 'none';
    previewBtn.style.display = showNextCTAs ? '' : 'none';
  }

  _getIcon(name) {
    const icons = {
      'mouse-pointer-click': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 9l5 12 1.774-5.226L21 14 9 9z"/><path d="m16.5 12.5 5-5-1.414-1.414L15 9.086l-5-5L8.586 5.5 14 11z"/><path d="M2 2l7.586 7.586"/><circle cx="11" cy="11" r="2"/></svg>',
      'pen-tool': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19l7-7 3 3-7 7-3-3z"/><path d="M18 13l-1.5-7.5L2 2l3.5 14.5L13 18l5-5z"/><path d="M2 2l7.586 7.586"/><circle cx="11" cy="11" r="2"/></svg>',
      'check-circle': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
      'type': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 7 4 4 20 4 20 7"/><line x1="9" y1="20" x2="15" y2="20"/><line x1="12" y1="4" x2="12" y2="20"/></svg>',
      'minus': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="5" y1="12" x2="19" y2="12"/></svg>',
      'eye': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>',
      'eraser': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m7 21-4.3-4.3c-1-1-1-2.5 0-3.4l9.6-9.6c1-1 2.5-1 3.4 0l5.6 5.6c1 1 1 2.5 0 3.4L13 21"/><path d="M22 21H7"/><path d="m5 11 9 9"/></svg>',
      'check': '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
    };
    return icons[name] || '';
  }

  /** Draw the picture once, on the next screen refresh. Only while the video
   *  plays does it go on by itself: drawing keeps the graphics chip busy, and
   *  a video may be being counted on it at the same time. */
  _requestDraw() {
    if (this._drawRequested) return;
    this._drawRequested = true;
    requestAnimationFrame(() => {
      this._drawRequested = false;
      this.overlay.render(this.state, this._cursorPos);
      this.penTool.render();
      this.lineTool.render();
      if (!this._video.paused) this._requestDraw();
    });
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const app = new App();
  app.init().catch(err => {
    console.error('Init failed:', err);
    const el = document.getElementById('error-banner');
    el.textContent = 'Fatal: ' + err.message;
    el.classList.add('visible');
  });
});

watchForChime();
