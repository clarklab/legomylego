// The builder (/instructions/<slug>/; the page's body names the model): one model's steps, full
// screen, for someone with the pieces in front of them. Nothing to read or buy: the 3D view, the
// pieces the step adds, and the buttons. It keeps the screen awake while it is open and
// remembers the step, so a phone that sleeps or a page reloaded comes back where it was.
import { $, esc, fmtInt, getJSON, hash, humanize, Media, stepPieces } from './site.js';
import { hydrateIcons } from './icons.js';

hydrateIcons();

const slug = document.body.dataset.slug || '';
const KEY = `bricks:build:${slug}`;
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const state = { data: null, media: null, step: 0, done: false, byStep: null, viewer: null };

const remembered = () => { try { return Number(localStorage.getItem(KEY)) || 0; } catch (e) { return 0; } };
const remember = (i) => { try { localStorage.setItem(KEY, String(i)); } catch (e) { /* private mode */ } };

// The screen stays on while the builder is in front (where the browser lets a page ask).
let wake = null;
async function stayAwake() {
  if (wake || document.visibilityState !== 'visible' || !navigator.wakeLock) return;
  try {
    wake = await navigator.wakeLock.request('screen');
    wake.addEventListener('release', () => { wake = null; });
  } catch (e) { wake = null; }
}
document.addEventListener('visibilitychange', stayAwake);

function message(html) {
  const box = $('#b-loading');
  box.innerHTML = html;
  box.hidden = false;
}

function pdfLink() {
  return state.data?.files?.booklet ? `<a href="${esc(state.media.url(state.data.files.booklet))}" download>Download the PDF instructions</a>` : '';
}

function colorFor(index) {
  const code = state.data.variants?.[0]?.colors?.[index];
  return state.data.colors?.[code] || { name: '', hex: '#999999' };
}

function renderParts() {
  const list = $('#b-parts');
  const pieces = state.done ? [] : stepPieces(state.data, state.byStep?.[state.step] || [], colorFor);
  list.hidden = !pieces.length;
  list.innerHTML = pieces.map(({ name, color, quantity }) => {
    const hex = /^#[\da-f]{3,8}$/i.test(color.hex || '') ? color.hex : '#999999';
    return `<li class="b-part"><i class="b-swatch" style="--c:${hex}" aria-hidden="true"></i><span class="b-qty">${fmtInt(quantity)}×</span><span>${esc(name)}${color.name ? `<small>${esc(color.name)}</small>` : ''}</span></li>`;
  }).join('');
}

function show(index, done = false) {
  const steps = state.data.steps, last = steps.length - 1;
  state.step = Math.max(0, Math.min(last, index));
  state.done = done;
  remember(state.step);
  const step = steps[state.step];
  const sub = step.submodel !== steps[last].submodel;
  $('#b-label').textContent = done ? `All ${steps.length} steps` : `Step ${state.step + 1} of ${steps.length}`;
  $('#b-caption').textContent = done ? 'Built!' : (step.caption || (sub ? `Build the ${humanize(step.submodel).toLowerCase()}` : `Step ${state.step + 1}`)).replace(/^\d+\s*[.·]\s*/, '');
  const note = $('#b-note');
  note.textContent = done ? `Your ${state.data.name} is finished. Turn it around and have a look.`
    : sub ? 'Build this bit on its own first; a later step adds it to the model.' : '';
  note.hidden = !note.textContent;
  renderParts();
  $('#b-body').scrollTop = 0;
  $('#b-prev').disabled = state.step === 0 && !done;
  $('#b-next').disabled = done;
  $('#b-next-label').textContent = state.step === last ? 'Done' : 'Next';
  $('#b-jump').value = String(state.step);
  $('#b-progress').style.setProperty('--p', `${done ? 100 : ((state.step + 1) / steps.length) * 100}%`);
  $('#b-tip').hidden = true;
  state.viewer?.select(null);
  state.viewer?.setStep(state.step, { animate: !done && !reduced, highlight: !done });
}

function setupSteps() {
  const steps = state.data.steps, last = steps.length - 1;
  $('#b-jump').innerHTML = steps.map((_, i) => `<option value="${i}">${i + 1} / ${steps.length}</option>`).join('');
  $('#b-prev').addEventListener('click', () => (state.done ? show(last) : show(state.step - 1)));
  $('#b-next').addEventListener('click', () => (state.step === last ? show(last, true) : show(state.step + 1)));
  $('#b-jump').addEventListener('change', (e) => show(Number(e.target.value)));
  document.addEventListener('keydown', (e) => {
    if (e.target.closest?.('select') || e.altKey || e.metaKey || e.ctrlKey) return;
    if (e.key === 'ArrowRight' && !$('#b-next').disabled) $('#b-next').click();
    if (e.key === 'ArrowLeft' && !$('#b-prev').disabled) $('#b-prev').click();
  });
  const at = remembered();
  show(at > 0 && at <= last ? at : 0);
}

async function loadViewer() {
  let mod;
  try { mod = await import('./viewer.js'); }
  catch (e) { message(`<p>The 3D view could not start. The steps and pieces below still work.</p>${pdfLink()}`); return; }
  state.byStep = Array.from({ length: state.data.steps.length }, () => []);
  mod.computeAppear(state.data).forEach((step, index) => state.byStep[step]?.push(index));
  renderParts();
  const gl = mod.webglStatus();
  if (gl === 'blocked') {
    message('<p>Your browser has turned 3D off for this site after the view crashed. Close the browser completely (on a phone, swipe it away from your recent apps), open it again and reload.</p>'
      + `<p>The steps and pieces below still work.</p>${pdfLink()}`);
    return;
  }
  if (gl !== 'ok') { message(`<p>This browser cannot show the 3D model. The steps and pieces below still work.</p>${pdfLink()}`); return; }
  const host = $('#b-view');
  host.addEventListener('viewer-error', () => message(`<p>The 3D view stopped. Reload the page to bring it back; you will be on this step.</p>${pdfLink()}`));
  try {
    const viewer = new mod.ModelViewer(host, {
      insets: () => ({ top: 8, bottom: 8 }),
      onProgress: (p) => { $('#b-loading-text').textContent = `Getting the bricks ready… ${Math.round(p * 100)}%`; },
      onSelect: (index) => {
        const tip = $('#b-tip'), node = index == null ? null : state.data.nodes[index];
        tip.hidden = !node;
        if (node) tip.textContent = [node.name || node.part, colorFor(index).name].filter(Boolean).join(' · ');
      },
    });
    state.viewer = viewer;
    await viewer.load(state.media.url(state.data.files.glb), state.data);
    if (state.viewer !== viewer) return;
    show(state.step, state.done);
    $('#b-loading').hidden = true;
    $('#b-reset').hidden = false;
    $('#b-reset').addEventListener('click', () => viewer.resetView());
    document.addEventListener('themechange', () => viewer.refreshBackground());
  } catch (e) {
    state.viewer = null;
    message(`<p>The 3D model could not load. The steps and pieces below still work.</p>${pdfLink()}`);
  }
}

async function main() {
  let text;
  try {
    const r = await fetch(`/models/${encodeURIComponent(slug)}/model.json`, { cache: 'no-cache' });
    if (!r.ok) throw new Error(String(r.status));
    text = await r.text();
  } catch (e) {
    message('<p>The instructions could not load. Check your connection and reload the page.</p><p><a href="/instructions/">All instructions</a></p>');
    return;
  }
  state.data = JSON.parse(text);
  state.data.steps ||= [];
  state.data.nodes ||= [];
  state.media = new Media(await getJSON('/assets/media.json', { optional: true }), slug, hash(text));
  $('#b-title').textContent = state.data.name;
  document.title = `Build the ${state.data.name} | Bricks`;
  if (!state.data.steps.length) { message(`<p>This model has no steps to follow here.</p>${pdfLink()}`); return; }
  setupSteps();
  stayAwake();
  if (state.data.files?.glb) await loadViewer();
  else message(`<p>There is no 3D model for this one. The steps and pieces below still work.</p>${pdfLink()}`);
}

main();
