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
4. 打开**缓存回放**，直接运行默认事件。118 秒从 `firth` 取到的完整旧链，到 158 秒才改从请求站点取数。缓存行的查询展开后显示原始回答。请求的站点和源站点可以不同。
5. 打开**委派引导**，点「安装环潮衍生工作区」再点「填入环潮剧本」并运行。环潮是潮线的衍生工作区（`examples/ringline.json`）：`relay` 的新引荐把 NS 指向 `ring.tidal.test.` 的主机，而 `ring` 的引荐又指回 `relay`，冷启动在 400–900000 秒陷入引导环；持有旧引荐（`ns-a.relay.tidal.test.` / `198.51.100.53`，NS 与地址各自 TTL 1000000 秒）的观察者全程可走。900000 秒父区发布 `ring-fixed`，环上新增一条带 glue 的独立 NS 路径 `ns-indep.ring.tidal.test. → 198.51.100.77`，冷启动沿已建立的 ring 权威路径取到 `ns-r1.ring` 地址并命中当秒 relay 端点，两条线都恢复。结果按半开时间段着色，可把起止收窄到任一边界秒直接复验；跨度一百万秒只在版本/端点/TTL 边界上求值。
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
| 递归回放 | `POST /api/benches/{bench}/replay` | `examples/paced.json` 同格式 |
| 委派引导演练 | `POST /api/benches/{bench}/bootstrap`（别名 `bootstrap-drill`） | `examples/bootstrap-ring.json` 同格式：`parent`、`delegation`、`station`、`start`、`end`、`endpoints`、可选 `old_referral`、可选 `parent_address` |
| 引导剧本样例 | `GET /api/bootstrap-sample` | 环潮演练请求体 `examples/bootstrap-ring.json` |
| 环潮衍生工作区 | `GET /api/ringline-bundle` | 潮线衍生导入包 `examples/ringline.json` |
| 交接封存 | `POST /api/benches/{bench}/handoffs` | 与变更对照同格式。`GET .../handoffs/{digest}` 下载 |
| 重算交接 | `POST /api/verify` | 下载的完整交接件 |

`mode` 可为 `authority` 或 `chain`。查询对象为 `{ "name": "www.tidal.test.", "kind": "A" }`。`at` 是相对演练秒，不引用本机时间。信号使用保留域和文档 IP。响应 `400` 表示载荷或域规则不符，`404` 表示对象或可用权威不存在，`409` 表示代次或发布历史冲突。HTTP 仅监听本机。外层交接摘要用于内容完整性校核。

## 本地验证

```bash
python3 -m compileall -q nametide
python3 -m nametide.check all
python3 -m nametide.check bootstrap
```

`bootstrap` 工作流通过临时 HTTP 实例安装 `examples/ringline.json`，用 `examples/bootstrap-ring.json` 复算百万秒分段、边界窄窗口复验、旧 NS/地址独立 TTL 到期、环死锁与独立路径恢复，并确认演练不写入工作区。环潮两份样例由 `scripts/build_ringline.py` 从 `examples/tideline.json` 派生，修改剧本后可重新生成。

工作流验证使用临时 SQLite 和回环 HTTP。持续集成测试套件延后。名称合成与否定 TTL 的背景分别见 RFC 4592 §3 和 RFC 2308 §3，序列回绕见 RFC 1982 §3。如需改变样例，用浏览器导入或复制 `examples/tideline.json`。
