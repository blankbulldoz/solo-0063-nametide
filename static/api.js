export async function api(path, data) {
  const init = data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  };
  const response = await fetch(`/api/${path}`, init);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `请求失败（${response.status}）`);
  return result;
}

export function asJSON(source) {
  try { return JSON.parse(source); }
  catch { throw new Error('JSON 格式有误，请检查括号、引号与逗号'); }
}

export const pretty = value => JSON.stringify(value, null, 2);

export function parseRows(source, columns) {
  const rows = source.trim().split(/\r?\n/).filter(line => line.trim());
  return rows.map((line, index) => {
    const values = line.trim().split(/\s+/);
    if (values.length !== columns) throw new Error(`第 ${index + 1} 行需要 ${columns} 列`);
    return values;
  });
}
