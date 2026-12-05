# 名称索引三方案测量工具

配套评审文档：[`../docs/name-index-refactor-decision.md`](../docs/name-index-refactor-decision.md)。

本目录只有一个零依赖脚本（仅用 Python 标准库与仓库自身的 `nametide` 包）：

```bash
# 完整测量，写出 bench-results.json 与 bench-report.md（约 2–6 分钟）
python3 tools/name_index_bench.py

# 快速冒烟（只测 20k 档、减少重复、跳过 200k 扇出）
python3 tools/name_index_bench.py --quick

# 单独跑某个内存场景（干净子进程，输出一行 RSSWORKER JSON）
python3 -I tools/name_index_bench.py rss-worker fanout-s2-200k

# 只跑三实现差分等价 + 潮线 ENT 场景（CI 门禁可直接用；有不一致时退出码 1）
python3 tools/name_index_bench.py equiv

# 只跑 200k 并发微基准
python3 tools/name_index_bench.py concurrency
```

## 测了什么

| 编号 | 内容 | 用到的仓库真实代码 |
| --- | --- | --- |
| 1 | 20k/200k RRset 区的 JSON 体积、SQLite 读回+`read_image` 校验、`ZoneIndex.build`、冷请求全路径（`at_station`→新 `AuthorityLens`→`ask`）、单次 `lookup` 延迟 | `store/view.py`、`store/archive.py`、`zone/image.py`、`zone/index.py`、`authority/lookup.py` |
| 1b | 新鲜映像首次 `image.identity`（规范化 JSON + SHA-256）成本 | `zone/image.py`、`canonical.py` |
| 2 | 独立子进程的 VmRSS/VmHWM：单版本、30×20k 全量驻留、200k 基准+24 候选的 S1 全量重建扇出 vs S2 path-copy 共享扇出、S3 可变树 | `ZoneIndex` 与脚本内 S2/S3 原型 |
| 3 | ≤100 次变更的 S1 全量重建 / S2 路径复制 / S3 原地更新成本 | 同上 |
| 4 | 随机区+随机编辑序列的差分等价：同一 `lookup()` 分别配 `ZoneIndex`、全新 `TreeIndex`、增量 `TreeIndex`，逐答案比较；外加潮线 `parent-old` 删除 `mark.dock` 的空非终端坍缩实证 | `authority/lookup.py`（未改一行）、`examples/tideline.json` |
| 5 | 8 读线程并发：不可变共享根（无锁）vs 可变树+全局锁+写线程 | 脚本原型 |
| 6 | 20k 真实 HTTP：`/api/benches/.../compare`（100 探针，含命中被改所有者的查询）、`/handoffs`、第二个空库实例上的 `/api/verify` 摘要与结果摘要核对、>8 MiB 请求闸门 | `web/server.py`、`routes.py`、`lab/receipt.py`、回环 HTTP |
| 7 | 200k 类交接胶囊体积与 8 MiB 封存/请求闸门 | `canonical.MAX_DOCUMENT_BYTES` |

## 容量闸门说明

仓库现行契约有三个与规模直接相关的常量：`read_image` 每映像最多 **2000 RRset**
（`nametide/zone/image.py` 的 `sequence(..., 2000, ...)`）、HTTP 请求体与交接件
**8 MiB**（`nametide/canonical.py`）、交接件最多 64 个区/100 探针。目标档位
（20k、200k）超出的是**准入契约**而非索引算法。测量脚本通过只替换
`nametide.zone.image.sequence` 这个模块级名字来抬高记录数闸门，从而让真实的
视图/对照/交接调用路径能跑到目标规模；报告中把“放宽/改造这些闸门”列为配套
前置项。HTTP 8 MiB 闸门保持原样并单独验证。

## 结果文件

- `bench-results.json`：全部原始指标（机器可读，评审可复核）。
- `bench-report.md`：由脚本生成的 Markdown 表格（每次运行覆盖）。

脚本内的 S2 `TreeIndex` 只实现 `ZoneIndex` 的同形接口（`apex/existing/records/
encloser/delegation`），答案完全由仓库的 `lookup()` 产生；它是方案原型，不是
生产代码。
