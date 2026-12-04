import {api, asJSON, parseRows, pretty} from './api.js';
import {cacheView, matrixView, node, pathView} from './render.js';
import {appendReleaseItem, readReleaseItems} from './release.js';
import {paintCandidates, planView, sessionView, splitQuery} from './identify.js';

const id = key => document.getElementById(key);
const fields = form => Object.fromEntries(new FormData(form));
const location = data => ({station:data.station, apex:data.apex, at:Number(data.at)});
const query = (name, kind) => ({name, kind});

export function registerActions(state, run, refresh, show, notify, paintTimelines) {
  const benchRoute = tail => `benches/${state.bench.name}/${tail}`;
  function submit(key, action) {
    const form = id(key);
    form.addEventListener('submit', event => {
      event.preventDefault();
      run(() => action(fields(form), event.submitter), event.submitter);
    });
  }

  submit('probe-form', async data => {
    const selected = location(data);
    const report = await api(benchRoute('observe'), {...selected, mode:data.mode, query:query(data.name,data.kind)});
    state.current = selected;
    id('probe-results').replaceChildren(pathView(report.response));
    paintTimelines();
  });
  submit('compare-form', async (data, button) => {
    const payload = {...location(data), candidate:data.candidate,
      queries:parseRows(data.queries,2).map(([name, kind]) => query(name,kind))};
    if (button?.name === 'seal') {
      const receipt = await api(benchRoute('handoffs'), payload);
      id('verify-form').elements.capsule.value = pretty(receipt);
      id('verify-results').replaceChildren(node('p', '交接件已载入，可以独立核验。', 'muted'));
      show('handoff');
      notify(`已封存交接件 ${receipt.digest.slice(0,12)}`);
    } else {
      const result = await api(benchRoute('compare'), payload);
      id('matrix-results').replaceChildren(matrixView(result));
    }
  });
  submit('cache-form', async data => {
    const events = parseRows(data.events,5).map(([at,station,apex,name,kind]) =>
      ({...location({at,station,apex}),query:query(name,kind)}));
    id('cache-results').replaceChildren(cacheView(await api(benchRoute('replay'), {events})));
  });
  async function runIdentify(payload) {
    const report = await api(benchRoute('identify'), payload);
    state.identify = {payload, report};
    id('identify-plan').replaceChildren(planView(report));
    const observe = answer => run(() => runIdentify({...payload,
      observations:[...payload.observations, {query:splitQuery(report.progress.next), answer}]}));
    id('identify-session').replaceChildren(sessionView(report, {
      pick: observe,
      other: () => observe({status:'other'}),
      undo: () => run(() => runIdentify({...payload, observations:payload.observations.slice(0,-1)})),
      restart: () => run(() => runIdentify({...payload, observations:[]})),
    }));
  }
  submit('identify-form', async data => {
    const candidates = [...id('identify-candidates').querySelectorAll('input:checked')]
      .map(box => box.value);
    if (candidates.length < 2) throw new Error('请至少勾选两个候选映像');
    await runIdentify({apex:data.apex, budget:Number(data.budget), candidates,
      queries:parseRows(data.queries,2).map(([name, kind]) => query(name,kind)), observations:[]});
  });
  id('identify-demo').addEventListener('click', () => run(async () => {
    const form = id('identify-form');
    form.elements.apex.value = 'tidal.test.';
    form.elements.budget.value = '2';
    form.elements.queries.value = ['fresh.tidal.test. A','alpha.dock.tidal.test. A','beta.dock.tidal.test. A'].join('\n');
    paintCandidates(state.bench.images, 'tidal.test.');
    const wanted = new Set(state.bench.images
      .filter(image => image.apex === 'tidal.test.' && image.serial >= 1 && image.serial <= 4)
      .map(image => image.identity));
    for (const box of id('identify-candidates').querySelectorAll('input')) box.checked = wanted.has(box.value);
    form.requestSubmit();
  }));
  submit('verify-form', async data => {
    const report = await api('verify',asJSON(data.capsule));
    id('verify-results').replaceChildren(node('p', `摘要及重算一致 · ${report.digest.slice(0,12)}`), matrixView(report.result));
  });
  submit('image-form', async data => {
    const result = await api(benchRoute('images'),asJSON(data.image));
    await refresh(state.bench.name);
    notify(`已封存 ${result.apex} 序列 ${result.serial} · ${result.identity.slice(0,12)}`);
  });
  submit('release-form', async () => {
    const result = await api(benchRoute('releases'), {expected:state.bench.generation,releases:readReleaseItems(id('release-items'))});
    await refresh(state.bench.name);
    notify(`整批发布已写入 · 工作区代次 ${result.generation}`);
  });
  submit('import-form', async data => {
    const result = await api('benches',asJSON(data.document));
    await refresh(result.name);
    notify(`已安装演练 ${result.name}`);
  });
  id('load-import').addEventListener('click', () => run(async () => {
    const document = await api('example');
    document.name = 'tideline-copy';
    document.title = '潮线演练副本';
    id('import-form').elements.document.value = pretty(document);
  }));
  id('add-release').addEventListener('click', () => appendReleaseItem(id('release-items'),state.bench));
  id('download').addEventListener('click', () => run(() => {
    const receipt = asJSON(id('verify-form').elements.capsule.value);
    if (!receipt?.digest || !receipt?.capsule) throw new Error('请先载入一个交接件');
    const url = URL.createObjectURL(new Blob([pretty(receipt)], {type:'application/json'}));
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'nametide-handoff.json';
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url),1000);
  }));
}
