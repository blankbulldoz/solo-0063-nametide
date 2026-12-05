import {api, asJSON, parseRows, pretty} from './api.js';
import {cacheView, matrixView, node, pathView, sweepView} from './render.js';
import {appendReleaseItem, readReleaseItems} from './release.js';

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

  function probeAt(target) {
    for (const key of ['station','apex','at']) probe.elements[key].value = target[key];
    probe.elements.name.value = target.name;
    probe.elements.kind.value = target.kind;
    probe.elements.mode.value = 'authority';
    show('probe');
    probe.requestSubmit();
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
  submit('sweep-form', async data => {
    const report = await api(benchRoute('sweep'), {...location(data),
      candidate:data.candidate, suffix:data.suffix, kind:data.kind});
    id('sweep-results').replaceChildren(sweepView(report, probeAt));
  });
  submit('cache-form', async data => {
    const events = parseRows(data.events,5).map(([at,station,apex,name,kind]) =>
      ({...location({at,station,apex}),query:query(name,kind)}));
    id('cache-results').replaceChildren(cacheView(await api(benchRoute('replay'), {events})));
  });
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
