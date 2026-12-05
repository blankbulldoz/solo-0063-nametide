# 名汐 · 权威 DNS 发布演练台

在浏览器里核对候选权威区的 DNS 答案、分站发布时间和缓存残留。项目由 Python 标准库、SQLite 和原生 HTML/CSS/JavaScript 构成，示例均可离线复算。

```bash
python3 -m nametide
```

打开 `http://127.0.0.1:8063`。默认把演练数据保存在当前目录的 `.nametide/bench.sqlite3`。可使用 `--db /path/to/bench.sqlite3 --port 8063` 建立独立演练。需要 Python 3.11+，无需安装第三方包。首次启动自动安装「潮线」示例。

## 在潮线里跑一次发布

1. 打开**权威探测**，用 `firth`、130 秒、`tidal.test.` 查询 `www.tidal.test.` 的 `A`。跟随别名可见金库子区的 `203.0.113.20`。切到 `shoal` 重查可见新别名已发布，但金库区的地址要到 155 秒才开始服务。
2. 把名称换成 `dock.tidal.test.`，查看空非终端的 `NODATA`；把名称换成 `missing.dock.tidal.test.`，查看缺少合成源的 `NXDOMAIN`。父区查询 `ghost.relay.tidal.test.` 会得到引荐和地址线索。
3. 用**候选对照**查看基准与候选，以**封存交接件**保存同一组输入。交接页可下载 JSON 或读回 JSON 独立核验。验证器以归档证据重算，可在 `--empty` 实例运行。
4. 在**候选对照**旁的**按后缀检查**里以 `firth`、119 秒、后缀 `relay.tidal.test.`、A 类型检查候选 `tidal.test. · 序列 5`：委派还在时其下 `ghost.relay.tidal.test.`、`ns-a.relay.tidal.test.` 的记录变化不可见，结果把它们列为遮罩的 2 个名称；改用后缀 `mask.mid.tidal.test.` 检查候选 `序列 6`（或直接以 `tidal.test.` 为后缀），可见新增空非终端截断上层通配后受影响的从未登记名称；把候选换成 `序列 6` 再查 `relay.tidal.test.`，撤掉委派后 `ghost.relay.tidal.test.` 等记录才显现。每组差异带一个可直接带回权威探测复验的合法名称、代表范围与例外。
5. 打开**缓存回放**，直接运行默认事件。118 秒从 `firth` 取到的完整旧链，到 158 秒才改从请求站点取数。缓存行的查询展开后显示原始回答。请求的站点和源站点可以不同。
6. 在**版本与发布**载入任意映像并编辑序列和记录，封存后才可选为发布项。整批确认使用页面所见代次，并要求每个站点/区严格递增。刷新浏览器可获取其他会话刚写入的代次。可复制内置文件安装一个独立工作区。

## HTTP 结果

| 操作 | 方法和路径 | 关键输入 |
| --- | --- | --- |
| 安装演练 | `POST /api/benches` | `examples/tideline.json` 同格式 |
| 浏览工作区 | `GET /api/benches/{bench}` | 工作区名称 |
| 区版本 | `POST /api/benches/{bench}/images` | 区映像对象。`GET .../images/{identity}` 下载 |
| 站点发布 | `POST /api/benches/{bench}/releases` | `expected` 和按添加顺序排列的 `releases`，每项用 `station`、`at`、`identity` |
| 单次探测 | `POST /api/benches/{bench}/observe` | `station`、`at`、`apex`、`query`、`mode` |
| 变更对照 | `POST /api/benches/{bench}/compare` | `station`、`at`、`apex`、`candidate`、`queries` |
| 按后缀检查 | `POST /api/benches/{bench}/sweep` | `station`、`at`、`suffix`、`kind`、`candidate` |
| 递归回放 | `POST /api/benches/{bench}/replay` | `examples/paced.json` 同格式 |
| 交接封存 | `POST /api/benches/{bench}/handoffs` | 与变更对照同格式。`GET .../handoffs/{digest}` 下载 |
| 重算交接 | `POST /api/verify` | 下载的完整交接件 |

`mode` 可为 `authority` 或 `chain`。查询对象为 `{ "name": "www.tidal.test.", "kind": "A" }`。`at` 是相对演练秒，不引用本机时间。信号使用保留域和文档 IP。按后缀检查只替换该站点、该秒下候选父区的映像，在该父区内枚举所有者、空非终端、委派切点和派生名称，报告选定类型内可观察的普通权威答复差异、每组差异的代表范围与例外，以及本次覆盖范围；没有可见差异时同样说明覆盖范围和遮罩内容。响应 `400` 表示载荷或域规则不符，`404` 表示对象或可用权威不存在，`409` 表示代次或发布历史冲突。HTTP 仅监听本机。外层交接摘要用于内容完整性校核。

## 本地验证

```bash
python3 -m compileall -q nametide
python3 -m nametide.check all
python3 -m nametide.check sweep
```

工作流验证使用临时 SQLite 和回环 HTTP。持续集成测试套件延后。名称合成与否定 TTL 的背景分别见 RFC 4592 §3 和 RFC 2308 §3，序列回绕见 RFC 1982 §3。如需改变样例，用浏览器导入或复制 `examples/tideline.json`。
