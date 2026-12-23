/**
 * A quiet chime when a video finishes, on whichever screen is open.
 *
 * Two soft rising notes for a finished video, two falling ones for a failed
 * one. Nothing plays for a video the user stopped.
 */
import { queueApi } from '/shared/js/queue-api.js';

const VOLUME = 0.08;
const NOTES = { done: [659.25, 880], failed: [440, 329.63] };   // Hz
const CHECK_EVERY = 3000;
const SEEN = 'chime-seen';     // this tab: the status each video had last
const PLAYED = 'chime-played'; // all tabs: the last chime, so only one plays it

let audio = null;

/** Browsers keep a page silent until it has been clicked. */
function unlock() {
  audio = audio || new AudioContext();
  if (audio.state === 'suspended') audio.resume().catch(() => {});
}
document.addEventListener('pointerdown', unlock);
document.addEventListener('keydown', unlock);

function play(notes) {
  // A sound scheduled on a silent page would play at the next click instead.
  if (!audio || audio.state !== 'running') return;
  notes.forEach((frequency, i) => {
    const at = audio.currentTime + i * 0.18;
    const tone = audio.createOscillator();
    const gain = audio.createGain();
    tone.frequency.value = frequency;
    gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(VOLUME, at + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.7);
    tone.connect(gain).connect(audio.destination);
    tone.start(at);
    tone.stop(at + 0.7);
  });
}

function playedByAnotherTab(key) {
  const last = JSON.parse(localStorage.getItem(PLAYED) || '{}');
  if (last.key === key && Date.now() - last.at < 2 * CHECK_EVERY) return true;
  localStorage.setItem(PLAYED, JSON.stringify({ key, at: Date.now() }));
  return false;
}

/** Compare the queue with how this tab last saw it, and chime for a video
 *  that has ended since. Kept across pages, so one that ends while a page is
 *  loading is not missed. Returns true if a video ended. */
export function chimeFor(queue) {
  const seen = JSON.parse(sessionStorage.getItem(SEEN) || '{}');
  const now = Object.fromEntries(queue.items.map(i => [i.video_id, i.status]));
  sessionStorage.setItem(SEEN, JSON.stringify(now));
  const ended = Object.keys(now).filter(
    id => NOTES[now[id]] && id in seen && seen[id] !== now[id]);
  if (ended.length === 0) return false;
  const id = ended[ended.length - 1];
  if (!playedByAnotherTab(`${id}:${now[id]}`)) play(NOTES[now[id]]);
  return true;
}

/** For the screens that do not follow the queue live. */
export function watchForChime() {
  const check = () => queueApi.get().then(chimeFor, () => {});
  check();
  setInterval(check, CHECK_EVERY);
}

/** Calls back with whether the browser lets this page make a sound. */
export function onSoundChange(callback) {
  audio.addEventListener('statechange', () => callback(audio.state === 'running'));
  callback(audio.state === 'running');
}

// Works at once when the page was reached by clicking through the app.
unlock();
