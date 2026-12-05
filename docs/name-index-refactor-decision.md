# 名称索引改造决策记录（ADR）：固定区视图下的名称树索引策略

- 状态：**提议，待评审**（r010 / solo-0063-nametide）
- 日期：2026-12-05
- 范围：`nametide/zone/index.py` 的名称索引及其在权威探测、候选对照、交接件重算三条调用路径上的生命周期
- 证据产物：`tools/name_index_bench.py`（可运行测量与三方案原型/差分）、`tools/bench-results.json`、`tools/bench-report.md`、`tools/README.md`
- 复现：`python3 tools/name_index_bench.py`（全量约 3 分钟，写出 `tools/bench-results.json` 与 `tools/bench-report.md`）；快速冒烟 `--quick`；等价门禁 `python3 tools/name_index_bench.py equiv`（约 1 s，不一致退出码 1）；并发单项 `python3 tools/name_index_bench.py concurrency`

---

## 1. 结论（TL;DR）

1. **推荐采用分阶段混合方案**：
   - **基座（两档都做，Phase 1）**：把“每个请求新建 `AuthorityLens`、懒建 `ZoneIndex`、请求结束即丢弃”改为**按区版本内容指纹（`identity`）键控的不可变索引缓存 + 请求级租约 + 字节预算 LRU**。索引仍是仓库现有的 `ZoneIndex`，答案代码一行不改；同时把 SQLite 里已知的主键 `identity` 注入读回的映像，消除每次冷查询重算 SHA-256 的 ~90 ms（20k）/ ~1.13 s（200k）。
   - **B 档扇出（Phase 2）**：在 200k 热区 + 24 个 ≤100 条改动候选的场景，引入**持久 path-copy 共享名称树（做法二）**作为候选版本的索引表示；基准树只建一次，24 个兄弟根共享几乎全部节点与 RRSet 负载。实测 25 个版本共存峰值 **VmHWM 164.4 MiB**（预算 512 MiB 内），每候选增量构建中位 **~1.5 ms**（两次完整运行 1.47/2.55 ms，专用 worker 1.50 ms）。
   - **做法三（单棵可变索引按变更原地维护）不作为版本视图的权威索引**：它与本项目“区版本不可变、身份即指纹、每个消费者固定一个历史视图”的一致性模型冲突，无法天然保留 24 个并行候选和历史交接重算；但其 delta 应用/剪枝原语被做法二的 path-copy 吸收。
   - **做法一的“每版本全量重建”保留为冷启动、远血缘候选和空库交接重算的规范回退与对照预言机**；裸重建（无跨请求共享）在 B 档 24 候选扇出下实测峰值 **VmHWM ~3386 MiB**（两次运行 3380.9/3385.8），是预算的 6.6 倍，不能作为 B 档的驻留策略。

2. **分档结论**：

   | 规模档 | 推荐 | 关键实测（本机 Python 3.11.2 / 10 核 / 16 GB） | 512 MiB 预算判定 |
   | --- | --- | --- | --- |
   | A：30 区 × 2 万 RRset，每分钟数次对照、主要冷查 | **Phase 1 身份缓存 + 有界 LRU（建议 128–256 MiB）**；不需要共享树 | 单 20k 冷请求全路径中位 **~277 ms**（两次完整运行 276.8/278.3；其中解析校验 ~152 ms、指纹重算 ~91 ms、建索引 ~18 ms、查询 3 µs）；30 区映像+索引全量驻留实测 **362 MiB**；单请求 base+候选重叠约 2×13 MiB | 通过。全量驻留也仅 362 MiB；冷重建便宜，LRU 即可 |
   | B：1 个 20 万 RRset 热区，并行保留 24 候选，每批改 <100 条，读写并发 | **Phase 1 + Phase 2 共享树**；S1 全量重建仅用于首建/远版本/校验 | 单 200k 全量建索引 **~300 ms**、读回解析 ~1.65 s、新鲜指纹 ~1.13 s、冷请求 ~3.2 s；S1 扇出 25 版本峰值 **3386 MiB**；S2 扇出峰值 **164 MiB**、每候选 ~1.5 ms（专用 worker）；8 读+1 写并发 S2 聚合 **3.1–5.8 万 ops/s**、p99 22–23 µs、0 错误 | 通过（S2）；S1 不通过 |

3. **三个特别交代的问题都有可运行证据与设计落点**：旧视图靠“不可变身份条目 + 租约钉住 + 预算 LRU 淘汰”释放；最深记录移除引发的空非终端链坍缩由 path-copy 剪枝精确复现重建语义（潮线夹具实测四问前后翻转，62,400 次差分 0 不一致，`tools/name_index_bench.py equiv` 可 1 秒复跑）；交接件换空库的等价核对以“外层摘要 + `result_digest` + 新旧索引双跑逐答案比对 + 真实空库 HTTP”四道闸门完成，20k 真实 HTTP 空库复验已通过。

4. **前置约束**：目标规模超出当前**准入契约**（每映像 ≤2000 RRset、请求/交接件 ≤8 MiB、交接 ≤64 区/100 探针）。索引改造本身不碰这些常量，但 A/B 档要在真实 HTTP 路径使用，必须同步评审放开记录数闸门；200k 交接胶囊实测 **32.5 MiB**，8 MiB 封存闸门下当前无法交接，需另立压缩/限额决策（见 §7.3）。

---

## 2. 现状：从构建与调用路径看索引成本与一致性锚点

### 2.1 三条消费路径（代码级）

```
POST /api/observe  (web/routes.py:52 → lab/inspect.py:14)
  Database.connection(读)
  └─ store/view.py: at_station(db, bench, station, at)
       SQL: releases 窗口函数取每个 apex 在 at 时刻最新 identity   (view.py:10-13)
       └─ store/archive.py: get_image → SELECT body → json.loads → read_image（校验+排序，2000 上限）
       └─ AuthorityLens({apex: ZoneImage})                        (authority/lens.py:7)
            └─ lens.ask → 首次按 apex 懒建 ZoneIndex.build(image)  (lens.py:16-18)
                 └─ authority/lookup.py: lookup(image, index, q)  ← 唯一答案规则
  请求结束：连接关闭；lens / image / index 全部失去引用，CPython 引用计数即时释放

POST /api/compare (routes.py:54 → lab/compare.py:33 comparison_input → compare.matrix)
  comparison_input: at_station(...) 取基准 images；get_image(candidate_id) 取候选
  matrix (compare.py:18-30):
    base     = AuthorityLens(images)                       # 基准视图
    revised  = AuthorityLens({**images, candidate.apex: candidate})  # 同视图换一个不可变版本
    每个探针各跑 follow(base) 与 follow(revised)（最多 100 探针；链最多 16 跳）
  每次 /compare 都是全新 lens → 两个视图的索引各自重建；lens 在 matrix 返回后释放

POST /api/handoffs (routes.py:58 → lab/receipt.py:10 seal)
  seal: 把 station/at/apex、candidate.json()、全部 images[*].json()、queries 封进 capsule
        再调 compare(data) 算 result_digest；receipt = {capsule, digest=sha256(capsule)}
        体积 ≤ 8 MiB；随后持久化到 handoffs 表
POST /api/verify (routes.py:38 → receipt.py:21 verify)
  注意：routes.post 对 ["verify"] 在打开任何数据库连接之前直接 return verify(body)
  verify: 校验外层 digest → read_image 胶囊内全部区（≤64）→ 重建 by_apex + candidate
          → compare(data) 重算 → 比对 capsule.result_digest
  即：空库（只有 schema、无 bench）即可重算；索引同样是一次性重建、进程内释放
```

三个消费者拿到的“固定区视图”本质相同：**一个 `(station, at)` 解析出的 `apex → image.identity` 映射，外加对照时把其中一个 apex 替换为指定候选 identity**。所有 `ZoneImage` 都是不可变规范化 JSON 的内容寻址对象（`ZoneImage.identity = sha256(canonical(json))`，`zone/image.py:19-21`）。因此索引是 `(image 内容)` 的纯函数——这是本次改造可以安全共享/缓存的根本前提。

### 2.2 索引语义契约（改造后必须逐条保持）

`ZoneIndex.build`（`zone/index.py:13-21`）从记录导出四个事实：

- `records: owner → {kind: RRSet}`：仅有 RRset 的所有者；
- `existing`：顶点 + 每个 RRset 所有者 + 其全部祖先名（**空非终端 ENT 由此进入集合**）；
- `cuts`：非顶点且带 NS 的所有者（委派切点）；
- `encloser(owner)`：从查询名向上第一个在 `existing` 中的名字 = **最近祖先/最近封闭者**；
- `delegation(owner)`：沿顶点→查询名方向第一个命中的 cut = **最靠近顶点的外层委派，遮蔽更深切点**（`index.py:26-28`，潮线用例 `shadow.names.relay.tidal.test.` 必须落到 `relay.tidal.test.`）。

`lookup`（`authority/lookup.py:6-32`）的决策顺序是一致性核心：

1. 越区 → `outside`；
2. **先判委派**：命中外层 cut → `referral`（含域内 glue），不再看本区数据——即使同映像在 cut 之下还存在记录（潮线 `ghost.relay.tidal.test.` 在父区映像内有 A，仍只返回 `relay.` 引荐）；
3. 否则求最近封闭者 `closest`，合成源 `source = name` 或 `*.closest`；
4. 源上有请求类型或 CNAME → `answer`/`alias`（区分 exact/wildcard）；
5. 无记录但 `source ∈ existing` → `nodata`：`source` 自身无 RRset 为 `empty_nonterminal`，否则 `missing_type`；
6. `source ∉ existing` → `nxdomain / no_synthesis_source`（缺合成源）。

同一个历史视图内，最近祖先、委派遮蔽、上述状态/原因/TTL 必须与改造前**逐字段一致**（交接 `result_digest` 覆盖完整 matrix，含这些字段）。

### 2.3 实测发现：当前冷查成本的最大单项不是索引

对 20k/200k 合成区（形状：每区约 200/2000 个分片节点、每片约 100 个主机 RRset，外加顶点 NS+glue、一个委派切点、一个祖先通配；生成器与全部测量在 `tools/name_index_bench.py`，固定随机种子）：

| 指标（中位；两次完整运行偏差 <3%） | 20,000 RRset | 200,000 RRset |
| --- | ---: | ---: |
| 规范化映像 JSON 体积 | 1.59 MiB | 16.04 MiB |
| `get_image`：SQL 取体 + `json.loads` + `read_image` 校验/排序 | 133.3 ms | 1654.3 ms |
| `ZoneIndex.build`（真实生产索引类） | 18.6 ms | 299.4 ms |
| 原型树构建 S2 | 15.9 ms | 425.7 ms |
| 冷请求全路径（`at_station`→新 lens→`ask`，每轮全新映像/lens） | **276.8 ms**（min 253.6） | **3163.5 ms**（min 2902.4） |
| 其中 `at_station` 取映像 | 152.2 ms | 1685.5 ms |
| 其中新 lens 建索引+查询 | 125.1 ms | 1331.9 ms |
| 单次 `lookup`（索引已热、映像 identity 已缓存） | 3.1 µs（p99 ~11 µs） | 3.9 µs |
| 新鲜映像首次 `image.identity`（`image.json()` 逐 RRset `asdict` + 规范化编码 + SHA-256） | **91.0 ms** | **1128.1 ms** |
| `identity` 缓存后读取 | 0.7 µs | 0.5 µs |

机理：`lookup` 应答信封每次都读 `image.identity`（`lookup.py:8`），而 `get_image` 只 `SELECT body` 并 `read_image` 出**新实例**；`identity` 是 `cached_property`，新实例上必然按全量记录重算。SQLite `images` 表的主键 `identity` 本来就是该哈希（`save_image` 以 `image.identity` 写入、body 为同一 `encode(image.json())`），但读回路径没有把它注入。**这意味着现状下每一次冷请求都在为同一个不可变版本重复支付“解析 + 全量指纹 + 建索引”三笔 O(R) 成本。**

---

## 3. 三种做法的定义、落点与实测对比

三种做法不是互斥的口号，而是索引在“版本维度”和“变更维度”上的三种生命周期策略。

### 做法一：每个区版本重建（S1，现状）

- **做法**：每个固定视图在每个消费者请求内对其引用的 `ZoneImage` 调用一次 `ZoneIndex.build`；不跨请求、不跨 lens 共享；lens 死亡即释放。
- **成本模型**：单版本构建 O(R)（实测 20k ~18 ms、200k ~300 ms；主要花在每条记录的 owner→内层 dict 与每个祖先名的 `split` 字符串分配）；驻留 = 单版本索引容器 + 它引用的 RRSet 图，实测单 20k 进程 VmHWM 38.6 MiB（含 25.5 MiB 解释器基线，边际 ~13 MiB），单 200k VmHWM 147.6 MiB（边际 ~122 MiB）。
- **优点**：语义最简单、零一致性风险（索引是映像的纯函数，永远与版本同代）；空非终端/剪枝/委派规则全部由“从剩余记录重新导出 `existing`”天然保证；交接空库重算天然适用。
- **缺点**：同一版本在每分钟数次对照、24 候选扇出、多请求并发下被反复重建；若把重叠版本都保留（B 档前提），内存随版本数线性爆炸（见 §4.2）。

### 做法二：不可变版本间共享名称树结构（S2，持久 path-copy 树）

- **做法**：把名称树建成持久 trie：节点 `TNode(children, payload(kind→RRSet), cut)`；每个版本是一个不可变根。新版本由基准根按变更集做**路径复制**（path-copy）：只复制受影响 owner 路径上的节点与受影响 owner 的 payload dict，未触及的子树、payload 与 RRSet 对象全部共享；删除导致空链时递归剪枝（§6.2）。脚本中的 `TreeIndex` 实现了与 `ZoneIndex` 同形的 `apex/existing/records/encloser/delegation` 接口，**直接喂给仓库真实的 `lookup()`**，因此测的是同一套答案规则。
- **成本模型（实测 200k 形状，Δ=100）**：基准树构建 ~430–455 ms（一次性，与 S1 同量级）；每个候选应用变更中位 **~1.5 ms**（进程内 24 批中位 1.47–2.55 ms、最大 5.2–7.7 ms），每候选新建节点中位 ~252–257 个（本形状路径深度 2–3）；24 个兄弟根全部保留后进程 **VmRSS=VmHWM=164.4 MiB**（含解释器基线），即 25 版本相对单棵 200k 树（~155 MiB）只增加约 10 MiB 量级。
- **优点**：重叠版本峰值与 `R + ΣΔ·depth` 成正比而非 `版本数×R`；不可变根使并发读无锁、视图固定性由根引用本身保证；与内容寻址版本模型同构。
- **代价/风险**：需要新的树实现与剪枝正确性证明；path-copy 复制中间节点的 children dict 在高扇出层有 O(扇出) 的常数（本形状每变更 ~复制一个百键分片 dict，仍为毫秒级）；若候选与基准差异很大（远血缘），共享率下降，应回退全量构建。

### 做法三：按变更维护索引（S3，可变增量索引）

- **做法**：索引是一棵（或一套）可变树，记录增删改时原地更新节点、payload 与 cut 标记，O(Δ·depth)。原型实测 100 次变更原地应用 **0.30 ms**（比 S2 还快，因为不复制路径）；单棵 200k 树驻留 154.8 MiB。
- **为什么不能作为本项目的主索引**：
  1. **视图一致性模型是版本固定的**。权威探测、对照、交接重算各自要求“同一历史视图内最近祖先/遮蔽/应答一致”，而系统的版本单位是不可变 `ZoneImage` + 发布时间线。一棵随变更原地更新的索引只代表“当前状态”；要同时服务基准视图与 24 个候选，就必须为每个候选维护独立可变树（内存退化为 S1 扇出）或加 MVCC/快照/写时复制——后者在工程上就是做法二。
  2. **读写并发**：`ThreadingHTTPServer` 每请求一线程；可变树需要锁。实测 8 读 + 1 写（每 2 ms 改 20 条、全局 RLock）聚合 18.5k ops/s、读中位 10.3 µs 但 **p99 14.2 ms**（锁尾）；不可变根无锁方案 3.1–5.8 万 ops/s、p99 22–23 µs、0 错误（§4.4）。
  3. **历史重算与空库交接**要求从封存 JSON 确定性重建任意历史版本；可变维护索引无法从交接件恢复出“当时的索引状态”，除非把索引变更日志也封存——那等于重建一套版本树。
  4. 原地删除的 ENT 剪枝/ cut 重算一旦有 bug，会污染所有读者且难以按版本追溯；不可变结构的错误只影响新根，旧根与摘要仍可核对。
- **可吸收的部分**：S3 的 delta 应用与“删后递归回收空节点”逻辑是 S2 path-copy 内部的同一个算法；脚本中两套实现共用剪枝规则并互相差分。

### 3.1 三方案总览

| 维度 | S1 每版本重建 | S2 不可变共享树 | S3 可变增量维护 |
| --- | --- | --- | --- |
| 单版本构建成本（200k） | ~300 ms（+解析 ~1.65 s 若从体读） | 首建 ~430–455 ms；之后 Δ=100 仅 ~1.5 ms/候选 | 首建同 S2；Δ=100 0.3–0.4 ms |
| 25 版本重叠峰值（200k，实测 VmHWM） | **~3386 MiB** | **164 MiB** | 单树 155 MiB，但只含 1 个状态；24 候选需另建 |
| A 档 30×20k 全量驻留（实测） | 362 MiB（映像+索引） | 未单独测；结构同量级或略高 | 不适用多版本 |
| 历史视图固定/快照隔离 | 天然（每版本独立索引） | 天然（不可变根+租约） | 需要 MVCC/锁，否则读穿混合状态 |
| 并发读 | 每请求自建，无共享（现状） | 无锁读 | 需锁，p99 尾延迟实测 14 ms |
| 空库交接重算 | 直接适用（现状即此） | 可用同一 `lookup` 接口重建 | 不适用（无历史状态） |
| 语义风险 | 最低（生产代码） | 中（新树，需差分闸门） | 高（剪枝/并发/版本） |
| 与内容寻址/审计模型契合 | 高 | 最高 | 低 |

---

## 4. 测量结果（可复现）

> 全部数字来自 `tools/name_index_bench.py`（标准库 + 仓库 `nametide` 真实代码）；原始值见 `tools/bench-results.json`，表格由脚本生成于 `tools/bench-report.md`（文档表格与第二次完整运行的产物对齐；计时类数字两次运行偏差 <3%，内存/等价/摘要类数字完全稳定）。测量机 Python 3.11.2、Linux、10 核、16 GB；RSS 取 `/proc/self/status` 的 VmRSS/VmHWM（每个内存场景在独立子进程中构建并保留，避免相互污染）。

### 4.1 冷查成本（A 档主路径）

见 §2.3 表。对 A 档的含义：20k 区一次冷请求今天约 0.28 s，其中真正的索引构建仅 ~18 ms；即使把解析/指纹/建索引全部计入，每分钟数次对照的 CPU 占用也可忽略（单次 100 探针 HTTP 对照实测 ~0.81–0.83 s，含基准+候选两套解析/指纹/建索引与 200 次 `follow`）。Phase 1 后冷未命中约 133+18 ≈ **0.15 s**，缓存命中为毫秒级。

### 4.2 重叠版本峰值占用（512 MiB 预算的核心证据）

| 场景（独立进程，保留全部结构） | VmRSS | VmHWM | 解读 |
| --- | ---: | ---: | --- |
| 解释器+导入 nametide 基线 | 25.5 MiB | 25.5 MiB | 所有场景的公共底 |
| 1×20k 映像+`ZoneIndex`（S1） | 36.9 MiB | 38.6 MiB | 单区边际 ~11–13 MiB |
| 30×20k 仅映像记录图 | 206.2 MiB | 206.2 MiB | 60 万 RRset 的记录图 |
| **30×20k 映像+S1 索引全量驻留（A 档全缓存假设）** | **362.2 MiB** | **362.2 MiB** | 预算内，余 ~150 MiB |
| 1×200k 映像+S1 索引 | 139.8 MiB | 147.6 MiB | 单热区版本边际 ~115–122 MiB |
| 1×200k S3 可变树（应用 100 改） | 154.8 MiB | 154.8 MiB | 单状态 |
| **200k 基准+24 候选，S1：每候选 JSON 独立往返解析+全量 `ZoneIndex`** | **3343.6 MiB** | **3385.8 MiB** | **超预算 6.6 倍**；24 次重建中位 189.6 ms |
| **200k 基准 S2 共享树+24 个 ≤100 改兄弟根** | **164.4 MiB** | **164.4 MiB** | **预算内，余 ~348 MiB**；每候选应用中位 1.50 ms、新节点中位 257 |

透明系数推导（与 RSS 互相印证）：

- RRSet 图 memoized 递归 `sizeof`：20k 为 12.2 MiB、200k 为 122.5 MiB → **≈640 B/RRset**（RRSet 实例 56 B + `__dict__` 296 B + owner 串 ~74 B + 值元组/IP 串等；TTL/kind 常量多为共享）。
- `ZoneIndex` 容器：20k 合计 outer dict 0.40 + 内层 kind dict 3.51（2 万个单键 dict × 184 B）+ existing frozenset 1.00 ≈ **4.9 MiB（≈260 B/RRset）**；200k 为 7.33 + 35.10 + 8.00 ≈ **50.4 MiB（≈252 B/RRset）**。
- 即 S1 每版本对象账 ≈ 900 B/RRset；RSS 边际（含分配器）实测 ~570–610 B/RRset。25×200k 的对象账约 25×(122.5+50.4) ≈ 4.3 GiB，与实测 3.38 GiB 同量级（解释器/共享页/分配器口径差异）。
- S2 把 24 个候选的新增占用压到每候选约 0.6 MiB（~257 个新节点 ×56 B + 复制的路径 dict/payload），因为 Δ 只触及 ≤100 个所有者的路径。

### 4.3 单次变更成本（200k，每批 ≤100 RRset）

| 策略 | 成本/批 | 说明 |
| --- | ---: | --- |
| S1 全量重建索引 | ~300 ms（两次完整运行中位 299.4/303.0；扇出 worker 内 24 次中位 189.6 ms） | O(R)，与改动量无关；若候选来自封存 JSON，另加读回解析 ~1.65 s 与（未注入 identity 时）指纹 ~1.13 s |
| S2 path-copy | **专用 worker 中位 1.50 ms**；进程内 24 批两次运行中位 1.47/2.55 ms、最大 5.2/7.7 ms | O(Δ·深度·路径 dict 复制)；若候选以整映像到达，需先做 O(R) 有序归并 diff（约数十 ms 量级，可用已排序 `records` 二路归并避免建 dict）再 path-copy |
| S3 原地 | 0.30–0.44 ms | 最快，但只服务单状态（§3） |

### 4.4 读写并发微基准（8 读线程，2 s；S2 另有 1 个每 10 ms 发布新根的写线程；S3 写线程每 2 ms 改 20 条并持全局锁）

| 方案 | 聚合吞吐（完整产物运行） | 读中位 | p99 | 错误 |
| --- | ---: | ---: | ---: | ---: |
| S2 不可变根、读无锁 | 58,373 ops/s（单独 `concurrency` 模式复跑为 30,886 ops/s） | 7.8 µs | 22.2 µs | 0 |
| S3 可变树 + 全局 RLock | 18,479 ops/s | 10.3 µs | **14,187.5 µs** | 0 |

两次运行量级一致：不可变根方案吞吐为锁方案的 1.7–3.2 倍且尾延迟低三个数量级（锁排队）。实验室的真实流量是人工/低频，但该结果说明：不可变根交换把“写”完全移出读路径，尾延迟稳定；锁方案在写批期间让读者排队。生产中 `ThreadingHTTPServer` 的请求线程 + 每请求 SQLite 连接模型与该结论一致。

### 4.5 等价性差分（同一 `lookup()`，只换索引实现）

- 随机生成 40 个小区（链深 2–5、ENT 链、切点、通配、多类型所有者），每区 120 个随机探针（精确所有者/任意祖先节点/深层合成名/区外名），再做 12 步随机编辑（增/删/改），每步把**真实 `ZoneIndex.build(新映像)`**、**全新 `TreeIndex.build(新映像)`**、**从上一版增量 path-copy 的 `TreeIndex`** 三者与同一个 `ZoneImage` 配对，调用仓库真实 `lookup()` 逐字段比较：**62,400 次答案比较，0 不一致**。
- 潮线夹具实证（`examples/tideline.json` 的 `parent-old`）：删除 `mark.dock.tidal.test.` 的 TXT（父区中 `dock.tidal.test.` 下唯一后代）后——

  | 查询 | 改造前（重建索引） | 删除最深记录后（重建） | S2 新树/增量树 |
  | --- | --- | --- | --- |
  | `dock.tidal.test. A` | `nodata/empty_nonterminal`，closest=`dock.`，source=`dock.` | **`answer/wildcard`**，closest=`tidal.test.`，source=`*.tidal.test.`（192.0.2.10） | 与重建逐字段一致 |
  | `missing.dock.tidal.test. A` | `nxdomain/no_synthesis_source` | **`answer/wildcard`**（被顶点通配接管） | 一致 |
  | `mark.dock.tidal.test. TXT` | `answer/exact` | `nodata/missing_type`（closest 已退回顶点，source 为顶点通配但类型 TXT 缺失） | 一致 |
  | `g.dock.tidal.test. A` | `nxdomain/no_synthesis_source` | **`answer/wildcard`** | 一致 |

  即“删掉一条最深记录”会让整条仅由它支撑的 ENT 链消失，进而改变 NODATA/NXDOMAIN 与通配阻挡关系；S2 的递归剪枝复现了这一翻转（详见 §6.2）。

### 4.6 真实 HTTP：20k 对照/交接/空库复验

用真实 `Database` + `install` 装入 20k 区（测量脚本仅抬高记录数闸门），经回环 HTTP：

- `POST /api/benches/scale20k/compare`（100 探针，其中 40 个瞄准被改所有者）：**~0.81–0.83 s**，100 行中 `dns` 40、`evidence` 60（身份/序列变化但 DNS 投影相同 → 现有 `compare.dns_projection` 分类正确）。
- `POST /api/.../handoffs`：**~1.2–1.5 s**（两次完整运行 1222/1547 ms，含再次 `compare` 与胶囊序列化），receipt 编码 **3.22 MiB ≤ 8 MiB**。
- 同进程 `receipt.verify`：462–835 ms，`valid=true`。
- 第二个**全新临时库**（`create_server(db2, 0, demo=False)`，只有 schema）上 `POST /api/verify` 同一 receipt：**~0.93–0.95 s，`valid=true`，`fingerprint(result) == capsule.result_digest`**。
- >8 MiB 请求体在读取体之前被闸门拒绝（客户端表现为连接重置；400 语义由 `nametide/web/http.py:45` 与既有 `check verification` 的篡改用例覆盖）。
- 仓库既有验收 `python3 -m nametide.check all` 十个工作流在本次工作开始时全绿；`check verification` 在测量期间再次单独跑绿（未修改 `nametide/` 包）。

### 4.7 200k 交接件体积

类交接胶囊（1 个 200k 基准映像 + 1 个 100 改候选 + 100 探针，结构同 `receipt.seal`）规范化编码 **32.5 MiB**，超过 `MAX_DOCUMENT_BYTES = 8 MiB` 与 HTTP 体闸门。当前契约下 200k 档**无法封存交接件**（§7.3 给选项）。

---

## 5. 两档规模的结论与 512 MiB 预算分配

### 5.1 A 档：30 × 20k，每分钟数次对照、主要冷查

**结论：采用 Phase 1（身份键不可变索引缓存 + 租约 + 有界 LRU）即可，不需要上 S2 树。**

预算核算（索引预算 512 MiB，按“索引结构 + 被索引持有的 RRSet 图”口径）：

- 若把 30 个当前版本的 S1 映像+索引全部常驻：实测进程 VmHWM **362 MiB**（fleet30 场景，600k RRset），占预算 71%；索引容器口径仅 ~147 MiB。
- 但工作负载是低频冷查，全量常驻没有收益：20k 建索引只要 ~18 ms，冷请求全路径 ~277 ms。建议 `IndexStore` 字节预算设 **192 MiB**（约可驻留 ~14–16 个 20k 版本的映像+索引；纯索引口径可容纳全部 30 区的容器），LRU 淘汰最久未用且无租约的条目；正在服务的视图由租约钉住、不计淘汰。
- 重叠版本峰值：一次对照同时持有基准与候选两个版本（同一 20k apex），边际 ~2×13 MiB；若别名链触及额外区，按每跳一个 apex 的双版本计，留 4 个触达 apex 的保守上界 ≈ 100 MiB；即使 4 个对照请求并发（远超“每分钟几次”的到达率），租约内工作集 + LRU 仍 < 350 MiB。
- 冷查成本预测（Phase 1 后）：未命中 ≈ 取体解析 133 ms + 建索引 18 ms ≈ **0.15 s**（且该版本随后进入 LRU）；命中 ≈ 视图 SQL（主键/窗口查询，毫秒级）+ 3 µs 级查询。按每分钟 4 次对照、每次 100 探针估算，新增 CPU 远低于单核 5%。
- 旧视图释放见 §6.1；A 档没有 24 候选扇出，S2 的结构共享收益不抵新增树实现的验证成本，**明确放弃在 A 档引入 S2**（但 Phase 2 的树后端可作为同一接口的可选实现，不强制）。

### 5.2 B 档：200k 热区、24 并行候选、<100 改/批、读写并发

**结论：Phase 1 打底 + Phase 2 采用 S2 共享树作为候选扇出的索引表示；S1 全量重建作为首建/远血缘/校验回退；S3 否决为主索引。**

预算分配（512 MiB 硬预算，建议索引子系统软上限 384 MiB，给应答构造、HTTP/SQLite 缓冲、Python 分配器与进程基线留余量）：

| 占用项 | 实测/推导 | 说明 |
| --- | ---: | --- |
| 基准热区共享树（含 RRSet 负载） | ~150–165 MiB | fanout-s2 进程总 VmHWM 164.4 MiB（含 25 MiB 基线） |
| 24 个 ≤100 改候选兄弟根增量 | ~10–15 MiB | 实测 25 根总和 164.4；每候选 ~0.6 MiB |
| Phase 1 元数据/缓存账本、per-key 锁、LRU 估算表 | < 5 MiB | |
| 请求内应答/`record.json()` 副本、100 探针矩阵、HTTP 缓冲 | 数 MiB～数十 MiB | 单 RRSet JSON 很小；100 行矩阵实测无压力 |
| **合计峰值** | **≈ 180–220 MiB** | 对 512 MiB 预算有 ~300 MiB 余量 |
| 对照（S1 反例） | 25 版本 **~3386 MiB** | 不可接受；即使只缓存索引容器也 ~1.3 GiB |

变更成本：每批 <100 条改动，S2 候选根 **~1.5 ms**（+ 可选 O(R) 归并 diff，预计数十 ms）；24 候选整批扇出的索引增量构建 ≈ 36 ms 量级（专用 worker 实测 24 次 apply 中位 1.50 ms）。S1 路径每候选 ~0.3 s 建索引（若从封存 JSON 全量读回则 ~1.9 s），24 个串行 ~7–46 s 且峰值 3.4 GiB——这正是现状架构在 B 档会失效的方式（当前 `/compare` 一次只收一个候选；24 并行需要 24 次请求或新扇出接口，而每次请求都重建）。

并发：索引根不可变，读路径无锁（实测 p99 23 µs、0 错误）；写入在本系统中表现为**新映像行 + 新 identity + 发布事务**，不修改任何已发布根；候选根由扇出批持有租约，批结束释放。需要在 `IndexStore` 内为同一 identity 的首次构建加 per-key 锁，避免 24 个请求同时冷建同一基准（thundering herd）。

---

## 6. 三个必须交代的专题

### 6.1 旧视图如何释放（生命周期与内存回收）

**现状**：没有跨请求索引缓存。`AuthorityLens.indices` 是实例 dict，lens 只存在于一次 `observe`/`compare`/`verify` 调用栈；`routes.post` 用 `with database.connection(...) as db` 管理连接，请求返回后连接关闭、lens 与 `ZoneImage`/`ZoneIndex` 引用归零，CPython 立即回收。今天“旧视图释放”是隐式的、即时的，代价是每次冷查重复构建。

**改造后的显式生命周期（建议接口）**：

```python
# nametide/store/index_store.py（新增；伪代码即设计契约）
class VersionEntry:
    identity: str
    apex: str
    serial: int
    index: ZoneIndex | NameTreeIndex      # 发布后不可变
    bytes_est: int                         # 插入时按校准系数/ memoized sizeof 估算
    pins: int = 0

class IndexStore:
    def __init__(self, budget_bytes: int = 384 * MiB, backend: str = "zone"): ...
    @contextmanager
    def lease(self, refs: list[tuple[str, str]]):   # refs: (apex, identity)
        handles = [self._acquire(apex, identity) for ...]   # pins++；miss 则 per-key 锁内构建
        try:
            yield FixedView(handles)                    # 提供 ask(apex, question) / images 元数据
        finally:
            for h in handles: self._release(h)         # pins--；触发 LRU 淘汰

    def _evict(self):
        # 仅淘汰 pins==0；按 LRU 顺序删除直到 total_bytes <= budget*0.9
        # 条目是 identity 的纯函数，淘汰后可从 images.body（或交接胶囊）无损重建
```

接线点：

- `store/view.py:at_station` 增加可选 `store` 参数，返回的 `AuthorityLens`/`FixedView` 持有租约；`lab/inspect.observe` 与 `web/routes.py` 的 observe/compare/handoffs 用 `with store.lease(resolved_refs)` 包住整个业务调用，**保证异常路径也释放**（沿用 `database.connection` 的 try/rollback/close 风格）。
- 候选对照的 24 候选扇出（B 档新批量入口或 24 个并发请求共享同一进程 store）：基准视图 + 全部候选 identity 在批开始一次性 `_acquire`（候选若是 ≤100 改的近血缘版本，用 S2 delta 构建兄弟根并与基准共享），矩阵完成后统一 `_release`；若做流式候选，可在每个候选行计算完后释放该候选钉住，但基准钉住到批末。
- 长驻 HTTP 服务：store 为进程内单例（`web/server.py` 挂到 `server.index_store`），线程共享；条目不可变，构建用 per-key 锁、发布后无锁读。**不需要失效协议**：新变更永远产生新 `identity`（内容哈希）与新行，旧 identity 被历史发布/交接引用时仍可被租约钉住，无人引用时由 LRU 回收。这比“按变更维护的可变索引 + 失效通知”简单且安全得多。
- 多进程/多实例：同一 SQLite 可被多个 `python3 -m nametide` 进程打开（WAL）；索引缓存是进程本地的，各进程独立预算与回收，DB 是共享持久事实源；不引入跨进程索引内存。
- 空库交接验证：`/api/verify` 不经过 bench DB；使用**请求级一次性 store**（或直接沿用 `ZoneIndex.build`），随请求结束回收；交接胶囊内的映像就是构建输入，不依赖全局缓存。
- 可观测：暴露 `entries/pinned/bytes_est/evictions/build_ms/hit_miss` 计数（可挂到现有工作台或日志），供验证计划的内存门禁与灰度观察。

**与 512 MiB 预算的关系**：预算是索引子系统的驻留上限，不是整个进程 RSS 上限；建议 `budget_bytes` 默认取 384 MiB（B 档实测扇出工作集 ~180 MiB，A 档 LRU 192 MiB 即可），并在 CI 用 `VmHWM` 做进程级断言（§8）。

### 6.2 移除一条最深记录如何影响空非终端（ENT 坍缩）

`existing` 不是独立维护的“节点表”，而是每次从**当前剩余记录的所有者及其全部祖先**导出（`ZoneIndex.build` 第 16-19 行）。因此删除一条记录的语义后果分三种：

1. **删除的是某所有者的一个 RRset 类型，但该所有者还有其他 RRset**：节点保留，`records[owner]` 少一个键；查询缺失类型仍为 `nodata/missing_type`，cut 仅在删掉的是该非顶点所有者唯一 NS 时改变。
2. **删除的是某所有者最后一个 RRset，而该所有者名下还有更深的所有者**：该名字从“有记录”变为**空非终端**（节点必须保留，因为它仍是后代的祖先）；其查询原因从 `missing_type` 变为 `empty_nonterminal`（状态仍是 NODATA，但 `reason/source` 变化，交接摘要会反映）。
3. **删除的是最深叶子所有者的最后一条记录**（题目所指）：该所有者从 `existing` 消失；若其父节点因此既无 RRset 又无任何子节点，父节点也不再是任何现存所有者的祖先，必须一并消失——**ENT 链自底向上连锁坍缩**，直到遇到仍有记录或仍有后代的节点（或顶点）。坍缩后，链上原 ENT 对祖先通配的“阻挡”消失，查询可能从 `NODATA(empty_nonterminal)` / `NXDOMAIN(no_synthesis_source)` 翻转为更近的上层通配 `answer/wildcard`（或在无通配时保持 NXDOMAIN 但 `closest` 上移）。

潮线实测（§4.5 表）正是情形 3：`parent-old` 中 `dock.tidal.test.` 之所以存在为 ENT，唯一原因是后代 `mark.dock.tidal.test.` 的 TXT；删掉这条最深记录后，`dock.` 从新索引 `existing` 中变为 False，`dock. A` 从 NODATA 翻转为顶点通配 `*.tidal.test.` 的答案。若增量索引只删 RRset 而保留节点（或不递归剪枝），就会错误地保留 ENT 阻挡、给出 NODATA——这是“按变更维护索引”最容易出错、也最必须用差分测试锁住的点。

S2 原型的剪枝规则（`tools/name_index_bench.py:_set`）与重建语义同构：终端 payload 清空且无 children → 返回 `None`；上层路径复制时若子节点返回 `None` 则从 children 移除该键，随后若本节点 `payload` 为空且 children 为空也返回 `None`（递归回收）；payload 清空但仍有 children 的节点保留为 ENT；根（顶点）永不剪枝且强制 `cut=False`。随机差分中包含大量随机删除（含最深链），62,400 次比较 0 不一致；潮线四问的新树与增量树均与重建逐字段相等。**生产实现必须把这套剪枝规则连同该回归用例一起落入仓库检查（§8）。**

### 6.3 交接件换到空库后怎样核对等价

现状机制（已验证）：交接件是自包含胶囊（站点/时刻/起始 apex、候选完整映像、视图内全部区映像、探针序列、外层摘要与结果摘要）；`POST /api/verify` 在空库实例上不打开任何 bench 连接即可重算（`nametide/web/routes.py:38-39` 先于数据库分支）；`nametide/check.py:verify_handoff` 用 `demo=False` 的临时 HTTP 实例验证“空库可核验 + 改探针顺序/重签外层仍被拒”，本会话 `python3 -m nametide.check verification` 跑绿；20k 生成档的空库 HTTP 复验在测量中通过（§4.6）。

**索引改造后，等价核对应分四道闸门，全部通过才算改造安全：**

1. **完整性闸门（不变）**：`raw.digest == fingerprint(capsule)`；任何胶囊改动（含探针顺序）在重算前就被拒；重签外层但结果未改时，第 3 道闸门拦截。
2. **重算闸门（不变）**：空库 `/api/verify` 重算 `compare(data)`，`capsule.result_digest == fingerprint(result)`；这要求新索引后端对胶囊内映像产生的 matrix 与封存时一致。
3. **双索引差分闸门（新增，针对本次改造）**：对同一胶囊的同一探针集，分别用生产 `ZoneIndex.build`（预言机）与新 `TreeIndex`/`IndexStore` 后端跑 `compare`，要求 `dns_projection` 全等且完整 reply 字典相等；再把探针集扩展为“胶囊内全部所有者 + 全部祖先节点（ENT）+ 每个节点的深层合成名 + 每个 cut 下的遮蔽名 + 区外名”的穷举/随机扫描（`tools/name_index_bench.py:differential_property_check` 即模板，固定种子可复现）。
4. **真实空库 HTTP 闸门（CI）**：用 `nametide.check` 的临时回环实例模式，把 20k 档生成交接件（3.22 MiB，现行 8 MiB 内）经第二个 `demo=False` 服务器 `POST /api/verify`，断言 `valid` 与结果摘要匹配；并保留篡改用例（现有 `verify_handoff` 已覆盖两种篡改）。

交接路径的架构约束：**verify 不得依赖全局 IndexStore 中可能被淘汰的条目或源数据库**；它只以胶囊映像为输入，使用纯构建函数（Phase 1 直接用 `ZoneIndex`；Phase 2 可在双跑闸门通过后切到 `TreeIndex`）。这样“交接件换到空库”核对的是证据本身，而不是本机缓存状态。

**200k 交接的规模缺口**：实测胶囊 32.5 MiB，超过 8 MiB。可选方向（需另立 ADR，不在本索引决策内强行解决）：(a) 提高 `MAX_DOCUMENT_BYTES` 与 HTTP 体上限（注意 JSON 解析+规范化的瞬时内存约为体的数倍，需与 512 MiB 索引预算分开核算请求峰值）；(b) 交接胶囊改用 gzip + version=2 信封（摘要仍对规范化 JSON 计算，压缩只影响传输/存储编码）；(c) 胶囊内区映像改为内容寻址引用 + 随件附带差异包——但这会削弱“脱离原库自包含重算”的产品承诺，不推荐作为首选。在该决策落地前，B 档 200k 的交接重算验证以“从归档库导出映像 → 工具差分/`receipt.verify` 进程内重算”的方式进行，CI 用 20k 自包含件覆盖空库链路。

---

## 7. 决策记录（ADR）

### 7.1 决策

**采纳：**

- **D1（Phase 1，立即）**：新增 `nametide/store/index_store.py`——进程内、内容身份键控、不可变条目、请求租约 + 字节预算 LRU（默认 384 MiB，A 档部署可配 192 MiB）；`at_station`/`AuthorityLens`/`compare.matrix` 接入可选 store，缺省行为退化为现状每 lens 构建（零风险开关）。
- **D2（Phase 1，配套小改）**：`store/archive.get_image` 把 SQL 主键 identity 注入读回的 `ZoneImage`（`cached_property` 写入实例 `__dict__["identity"]`）。由于 `save_image` 的 identity 就是 `sha256(encode(image.json()))`、body 正是同一编码，注入值与内容重算严格相等；消除每冷请求 ~90 ms/1.13 s 的指纹重算。
- **D3（Phase 2，B 档）**：新增 `nametide/zone/tree.py` 持久 path-copy 名称树与 `TreeIndex` 适配器（接口同 `ZoneIndex`，答案仍走 `lookup`）；候选扇出对近血缘版本（Δ≤100）从基准根 delta 构建兄弟根并共享负载；远血缘/首建/校验回退 `ZoneIndex.build`；`IndexStore` 以 backend 选择器在 `zone`/`tree`/`shadow` 间切换。
- **D4（验证先行）**：把 `tools/name_index_bench.py` 的差分等价与 ENT 场景沉淀为 `nametide.check` 的新工作流 `indexdiff`（固定种子、小规模、秒级），并在 CI/ nightly 跑全量测量的内存/并发门禁。
- **D5（契约配套，另单评审）**：把每映像 2000 RRset 的准入上限与 8 MiB 体/交接上限的调整作为独立变更评审（索引改造的收益在目标档位只有放开闸门后才能经真实 HTTP 兑现）；200k 交接压缩/限额另立 ADR（§6.3）。

**放弃/缓用：**

- **拒绝把 S3 可变原地索引作为生产索引**：依据 §3、§4.4、§6.1——它破坏固定历史视图与 24 候选快照隔离、需要锁且尾延迟差、无法支持空库历史重算与审计；其 delta/剪枝算法以纯函数形式并入 D3。
- **拒绝“只做 S1 裸重建 + 不做缓存”维持现状于 B 档**：24 候选重叠实测 ~3386 MiB（预算 6.6 倍），且每请求重复 O(R) 解析/指纹/建索引（200k 冷请求 ~3.2 s）。
- **拒绝“一步到位用 S2 替换 `ZoneIndex`”**：S2 原型虽 62,400 差分 0 不一致，但生产路径（HTTP、交接、链跟随、glue）尚未在新后端上跑过完整 `check all`；先以 `shadow` 双跑（同一请求两后端各算一次并比对）一个发布周期，再切默认。`ZoneIndex` 永久保留为预言机与回退。
- **A 档不引入 S2**：30×20k 的低频冷查下 S1+LRU 实测 362 MiB 全量驻留仍在预算内，S2 的额外复杂度没有对应收益。

### 7.2 采用各方案的依据（证据-结论链）

- 选 D1 的依据：索引是内容寻址映像的纯函数（代码事实 `index.py:13-21` + `image.py:19-21`）→ 跨请求共享无一致性风险；20k 冷请求 ~277 ms 中索引仅 ~18 ms、指纹/解析占大头且均可被“身份注入 + 缓存条目”消除（实测分解）；fleet30 全量驻留 362 MiB < 512；现有 `check all` 十工作流全绿证明语义基线明确。
- 选 D3 的依据：B 档 S1 扇出 ~3386 MiB vs S2 扇出 164 MiB（同机同形状实测，差约 20 倍）；S2 每候选 ~1.5 ms 满足“每次改不到百条”的变更节奏；62,400 次真实 `lookup` 差分 0 不一致 + 潮线 ENT 翻转用例一致；并发无锁 p99 ~22 µs/0 错误。
- 拒绝 S3 的依据：并发实测锁尾 p99 14 ms；模型层面对“固定视图/历史重算/多候选”的不适配是结构性的，测量只是佐证。
- 分档差异化的依据：A 档规模系数（600k RRset 总量、低频）使简单方案在预算与延迟上都成立；B 档单区 200k + 24 重叠使版本线性成本不可接受，而 Δ 小的工作负载正好匹配 path-copy 的渐近优势。

### 7.3 后果与未决事项

- API/JSON 契约、`receipt` 版本与摘要格式、前端均不变；变化集中在索引实现与进程内缓存生命周期。
- 需要评审决定：`IndexStore` 默认预算（建议 384 MiB）与部署是否按档配置；是否新增批量候选对照入口（当前 `/compare` 单候选；24 并行可由 24 个 HTTP 请求 + 共享 store 获得大部分收益，批量接口可后置）。
- 准入常量放开后的校验成本：`read_record` 对每条 A/AAAA 做 `ipaddress` 解析（200k 解析 1.6 s 的主要来源之一）；若后续要进一步降冷查，可对 `images.body` 增加解析后缓存（D1 的条目缓存已覆盖跨请求；单请求内的校验可考虑放宽为结构化校验，但不在本次范围）。
- 交接 200k 体积问题待 ADR（压缩信封优先）。

---

## 8. 验证计划（评审通过后执行）

### 8.1 立即可以运行的证据（本次已执行）

```bash
python3 -m compileall -q nametide
python3 -m nametide.check all                 # 10 个 HTTP 工作流，基线全绿（本会话已跑）
python3 -m nametide.check verification        # 空库重算+篡改拒绝，本会话复跑绿
python3 tools/name_index_bench.py             # 全量测量 → tools/bench-results.json + bench-report.md
python3 tools/name_index_bench.py equiv        # 三实现差分 + 潮线 ENT（62,400 比较，0 不一致，约 1 s）
python3 tools/name_index_bench.py concurrency # 并发单项
```

### 8.2 改造后的分层验证门禁

1. **语义等价（必须全绿）**
   - 现有 `python3 -m nametide.check all` 十个工作流保持全绿（权威/委派/别名/对照/缓存/交接/空库核验覆盖了最近祖先、外层遮蔽、ENT、否定种类、投影分类、摘要）。
   - 把工具的差分器固化为 `nametide/check.py indexdiff`（或 `tools/run_index_diff.py`）：固定种子随机区 + 随机编辑序列 + 潮线 `mark.dock` 删除场景；断言三实现答案相等、`dock/missing.dock` 前后状态翻转符合 §4.5 表。纳入 `check all` 与 CI。
   - Phase 2 影子模式：服务端对每个 `ask` 同时跑 `ZoneIndex` 与 `TreeIndex`（实验室流量小，可全量），不一致计数必须为 0；连续一个发布周期（或规定的演练批次）无差异后才切默认后端；保留 `--index-backend=zone|tree|shadow` 回退开关。
2. **ENT/剪枝专项**：除潮线用例外，增加参数化用例——深度 1..6 的纯链、链上有旁支、删除中间节点最后 RRset（节点转 ENT 保留）、删除带 NS 的最深切点（委派消失后查询落到 encloser/通配）、删除通配所有者（`*.x` 与其 EN 父节点链回收）。每条都与重建索引比对 `lookup` 全字段。
3. **内存预算门禁（nightly/发布前）**：运行测量脚本并断言：
   - `fanout-s2-200k` 的 `vmhwm_mib ≤ 256`（实测 164.4，留余量；512 是硬预算，门禁取更紧的子系统线）；
   - `fleet30` 的 `vmhwm_mib ≤ 512`（实测 362）；
   - `fanout-s1-200k` 仅作对照记录（~3386 MiB），防止有人把 S1 扇出当成推荐路径；
   - 服务级 soak：导入 30×20k 工作区，循环 4 次/分钟对照 + 随机探测 30 分钟，进程 VmHWM 稳定在预算内、LRU 淘汰计数正常、无 pin 泄漏（`pins` 归零）。
4. **变更与并发**：`concurrency` 模式断言 S2 阶段 `errors == 0`、p99 < 100 µs（实测 23）；新增 24 候选扇出批处理测试：24 个 ≤100 改候选并发/串行构建后，每个候选的 matrix 与独立 `ZoneIndex` 对照结果一致，批后 store 中对应 pin 释放。
5. **交接空库等价（端到端）**：把测量脚本 §4.6 的 20k HTTP 循环固化为检查工作流：生成 20k 区与候选 → `/handoffs` 取件 → 全新临时库 `demo=False` 起服务 → `POST /api/verify` → 断言 `valid` 与 `result_digest`；并在新后端启用后，用双索引差分闸门（§6.3 第 3 道）重算同一胶囊。
6. **调用路径回归**：通过真实 HTTP 验证 observe（authority/chain）、compare（dns/evidence/same 分类）、handoffs 幂等（等价封存同摘要，`check handoff` 已覆盖）在新 store 下响应 JSON 与改造前快照一致（可对 `examples/probes.json` + 潮线固定时刻做响应快照比对）。
7. **容量契约决策联动**：若放开 2000 记录闸门，补一个 20k/200k 映像经 `POST /api/images` 与 `/compare` 的 HTTP 冒烟（测量脚本目前以补丁方式绕过闸门，生产路径需要常量修改后的真实通过证据）；200k 交接在压缩 ADR 落地前保持“自包含件 ≤8 MiB”的明确限制与 400 行为。

### 8.3 验收标准（对应题目三条一致性要求）

- 同一历史视图内：对任意固定 `(station, at)` 解析出的视图与候选覆盖，改造前后 `follow` 完整 hops（含每跳 status/reason/closest/source/referral/record/ttl/指纹）逐字段相等；
- 最近祖先：`encloser` 在随机/夹具探针上与 `ZoneIndex` 一致（62,400 差分已证原型可行，固化后持续执行）；
- 委派遮蔽：外层 cut 优先于深层 cut、cut 下数据不混入父区回答（`delegation` 专项 + `check delegation`）；
- 应答一致：交接 `result_digest` 在空库重算匹配，且新索引后端双跑投影全等；
- 资源：A 档稳态 < 256 MiB、B 档 24 候选峰值 < 512 MiB（实测 S2 ~164–220 MiB），单次 ≤100 变更的候选索引构建 < 10 ms（实测 1.5 ms）。

---

## 附录 A：测量参数与复现要点

- 合成区形状（`tools/name_index_bench.py:make_zone`，种子固定）：顶点 NS + `ns1` glue；切点 `cut1.<apex>` NS（含域内 `ns-cut.cut1` glue 与外部 NS）；通配 `*.wild.<apex>` A；其余为 `h{0..H-1}.s{h mod S:04d}.<apex>` A，`S=H//100`（20k → 199 分片；200k → 2000 分片），IP 由序号确定性生成且合法。
- 候选编辑（`make_edits`，种子按候选编号）：45% 删除随机主机 A、30% 替换值、25% 新增所有者，每候选恰好 ≤100 个 op。
- 内存场景每个在 `python3 -I tools/name_index_bench.py rss-worker <scenario>` 独立进程执行；`VmRSS/VmHWM` 读 `/proc/self/status`；S1 扇出中每个候选经 `read_image(encode(cand.json()))` 得到独立对象图再建索引（模拟 24 个独立封存版本同时驻留的最坏口径）；S2 扇出从同一基准根做 24 个兄弟 path-copy（对应“基准 + 近血缘小改候选”的目标 workload，未改 RRSet 共享不可变负载）。
- 时间均为 `time.perf_counter` 中位/最小；冷请求经真实 `Database` + SQLite 发布行 + `at_station` + 全新 `AuthorityLens`。
- 测量机：Python 3.11.2（项目要求 3.11+）、Linux 7.2 内核、10 vCPU、16 GiB RAM；无第三方依赖。
- 注意：`ru_maxrss` 在本沙箱对子进程的上报存在异常常量（轻量场景恒为 ~662 MiB），报告以 `/proc` 的 VmRSS/VmHWM 为准（重场景两者与 rusage 一致，如 fanout-s1 VmHWM 3385.8 MiB）。

## 附录 B：建议的评审检查点

1. 是否认可“身份键不可变缓存 + 租约/LRU”为两档共同基座（D1/D2）；
2. 是否认可 B 档采用 S2 path-copy、S3 不进生产路径（D3、拒绝项）；
3. 预算口径（是否把缓存持有的 RRSet 图计入 512 MiB；默认预算取值 384/192 MiB）；
4. 2000 RRset 与 8 MiB 闸门的放开/压缩排期（D5 与 §6.3）；
5. 验证门禁与 `indexdiff` 固化方式、影子双跑周期；
6. 是否需要本评审通过后直接在 `nametide/` 内实施 Phase 1（当前交付为决策记录 + 可运行测量，未改动包代码）。
