import {api, pretty} from './api.js';
import {node, timelineView} from './render.js';
import {appendReleaseItem, assignOptions, imageOptions, inventoryView, option} from './release.js';
import {paintCandidates} from './identify.js';
import {registerActions} from './actions.js';

const id = key => document.getElementById(key);
const screens = [...document.querySelectorAll('.screen')];
const tabs = [...document.querySelectorAll('[data-view]')];
const state = {bench:null, current:null, pending:false};
const probe = id('probe-form');

function notify(text, tone = 'ok') {
  const notice = id('notice');
  notice.textContent = text;
  notice.dataset.tone = tone;
  notice.hidden = !text;
}

async function run(action, button) {
  if (state.pending) return;
  state.pending = true;
  if (button) button.disabled = true;
  notify('');
  try { await action(); }
  catch (error) { notify(error.message || '演练操作失败', 'error'); }
  finally {
    if (button) button.disabled = false;
    state.pending = false;
  }
}

function show(key) {
  for (const screen of screens) screen.hidden = screen.id !== key;
  for (const button of tabs) {
    if (button.dataset.view === key) {
      button.setAttribute('aria-current','page');
      id('screen-title').textContent = button.textContent;
    } else button.removeAttribute('aria-current');
  }
}

function selectEvent(event) {
  for (const key of ['station','apex','at']) probe.elements[key].value = event[key];
  show('probe');
  probe.requestSubmit();
}

function paintTimelines() {
  for (const key of ['timeline','release-timeline']) {
    id(key).replaceChildren(timelineView(state.bench.releases,state.current,selectEvent));
  }
}

function populate(bench) {
  id('bench-name').textContent = bench.title;
  id('facts').textContent = `${bench.stations.length} 个站点  ·  ${bench.images.length} 个区版本  ·  代次 ${bench.generation}`;
  const apices = [...new Set(bench.images.map(image => image.apex))];
  id('known-zones').replaceChildren(...apices.map(value => option(value)));
  for (const select of document.querySelectorAll('[data-stations]')) assignOptions(select,bench.stations.map(name => option(name)));
  for (const select of document.querySelectorAll('[data-images]')) assignOptions(select,imageOptions(bench.images));
  const first = bench.releases[0]?.apex;
  for (const key of ['probe-form','compare-form']) {
    const input = id(key).elements.apex;
    if (first && !apices.includes(input.value)) input.value = first;
  }
  const apex = probe.elements.apex.value;
  const name = probe.elements.name.value;
  if (apex && name !== apex && !name.endsWith(`.${apex}`)) probe.elements.name.value = apex;
  const candidate = id('compare-form').elements.candidate;
  if (!state.current && bench.name === 'tideline') {
    const sample = bench.images.find(image => image.apex === 'tidal.test.' && image.serial === 0);
    if (sample) candidate.value = sample.identity;
  }
  const identifyApex = id('identify-form').elements.apex;
  identifyApex.onchange = () => paintCandidates(state.bench.images, identifyApex.value);
  paintCandidates(bench.images, identifyApex.value);
  id('release-items').replaceChildren();
  appendReleaseItem(id('release-items'),bench);
  id('images').replaceChildren(inventoryView(bench.images, identity => run(async () => {
    id('image-form').elements.image.value = pretty(await api(`benches/${bench.name}/images/${identity}`));
    id('image-form').elements.image.focus();
  })));
  paintTimelines();
}

async function refresh(name) {
  const listing = await api('benches');
  assignOptions(id('bench'),listing.benches.map(bench => option(bench.name,bench.title)));
  const selected = name || id('bench').value;
  if (!selected) {
    show('release');
    for (const button of tabs) button.disabled = button.dataset.view !== 'release';
    id('release-form').hidden = true;
    id('image-form').hidden = true;
    notify('请在版本与发布页导入独立演练。');
    id('import-form').closest('details').open = true;
    return;
  }
  const bench = await api(`benches/${selected}`);
  if (state.bench?.name !== selected) {
    state.current = null;
    state.identify = null;
    for (const key of ['probe-results','matrix-results','cache-results','identify-plan','identify-session']) id(key).replaceChildren(node('p','等待执行。','muted'));
  }
  id('bench').value = selected;
  state.bench = bench;
  for (const button of tabs) button.disabled = false;
  id('release-form').hidden = false;
  id('image-form').hidden = false;
  populate(bench);
}

for (const button of tabs) button.addEventListener('click', () => show(button.dataset.view));
id('bench').addEventListener('change', () => run(() => refresh(id('bench').value)));
registerActions(state,run,refresh,show,notify,paintTimelines);
await run(() => refresh());
if (state.bench) probe.requestSubmit();
