# 名称索引三方案测量报告（由 `tools/name_index_bench.py` 生成）

环境：Python 3.11.2 / linux / 10 核；`--quick=False`。

## 1. 单版本构建与冷查询（真实 `ZoneIndex` + 真实 `lookup` + 真实 `at_station` 路径）

| RRset | 规范化 JSON | 读库+解析校验 | 建索引中位 | 建树(S2)中位 | 冷请求(含取映像+建索引+查询)中位 | lookup 中位(参考/S2) |
|---:|---:|---:|---:|---:|---:|---:|
| 20,000 | 1.59 MiB | 133.3 ms | 18.6 ms | 15.9 ms | 276.8 ms (min 253.6) | 3.1 / 6.5 µs |
| 200,000 | 16.04 MiB | 1654.3 ms | 299.4 ms | 425.7 ms | 3163.5 ms (min 2902.4) | 3.9 / 7.5 µs |

- 20,000 冷请求分解：`at_station` 取映像（SQL+JSON 解析+校验）中位 152.2 ms；新 lens 建索引+查询中位 125.1 ms；整请求（含连接开关）中位 276.8 ms。
- 200,000 冷请求分解：`at_station` 取映像（SQL+JSON 解析+校验）中位 1685.5 ms；新 lens 建索引+查询中位 1331.9 ms；整请求（含连接开关）中位 3163.5 ms。
索引容器占用（200k 档实测）：
- 20,000 RRset：outer dict 0.40 MiB；内层 kind dict 合计 3.51 MiB；existing frozenset 1.00 MiB；RRSet 图递归估算 12.2 MiB。
- 200,000 RRset：outer dict 7.33 MiB；内层 kind dict 合计 35.10 MiB；existing frozenset 8.00 MiB；RRSet 图递归估算 122.5 MiB。


## 1b. 新鲜映像的内容指纹成本（当前每次冷查询都会在应答信封里读 `image.identity`）

| RRset | `image.json()` | 规范化编码 | 首次 `identity` | 缓存后 |
|---:|---:|---:|---:|---:|
| 20,000 | 69.3 ms | 22.1 ms | 91.0 ms | 0.709 µs |
| 200,000 | 848.4 ms | 217.7 ms | 1128.1 ms | 0.5 µs |

`get_image()` 只 SELECT body，未把 SQLite 主键 identity 注入新实例，因此每个请求都按全量记录重算 SHA-256；这是冷查成本的最大单项。

## 2. 子进程峰值占用（独立进程；VmRSS 为结束时驻留，VmHWM 为峰值驻留）

| 场景 | VmRSS | VmHWM | ru_maxrss | 说明 |
|---|---:|---:|---:|---|
| baseline | 25.5 MiB | 25.5 MiB | 662.4 MiB | 解释器+导入 nametide； |
| s1-20k | 36.9 MiB | 38.6 MiB | 662.4 MiB | 1 个 20k 区映像+ZoneIndex 保留； |
| fleet30-images | 206.2 MiB | 206.2 MiB | 662.4 MiB | 30 个 20k 区映像（仅记录图）保留； |
| fleet30 | 362.2 MiB | 362.2 MiB | 662.4 MiB | 30 个 20k 区各自重建并保留映像+索引（一档全量驻留假设）； |
| s3-200k | 154.8 MiB | 154.8 MiB | 662.4 MiB | 单个可变树应用 100 次变更；100 次变更 0.32 ms |
| s1-200k | 139.8 MiB | 147.6 MiB | 662.4 MiB | 1 个 200k 区映像+ZoneIndex 保留； |
| fanout-s1-200k | 3343.6 MiB | 3385.8 MiB | 3385.8 MiB | 基准+24 候选，各自 JSON 往返独立解析并全量重建索引；24 次重建中位 189.6 ms |
| fanout-s2-200k | 164.4 MiB | 164.4 MiB | 662.4 MiB | 基准共享树+24 个 ≤100 改动的 path-copy 兄弟根；每候选应用中位 1.502 ms，新节点中位 257.0 |

## 3. 单次变更成本（200k 热区，每批 ≤100 RRset）

- S1 全量重建：299.4 ms/版本（O(R)，与改动量无关）。
- S2 共享树 path-copy：2.546 ms/候选（max 7.7），每候选新建节点约 252。
- S3 原地可变：0.31 ms/批。

## 4. 等价性差分（同一 `lookup()` 换索引实现）

- 共执行 62400 次答案比较，不一致 0 处。
- 潮线夹具 `parent-old` 删除 `mark.dock.tidal.test.` TXT 后，`dock.tidal.test.` 在旧索引 existing 中=True，新重建索引中=False。
  - `dock.tidal.test. A`：before=nodata/empty_nonterminal closest=dock.tidal.test. source=dock.tidal.test. → after=answer/wildcard closest=tidal.test. source=*.tidal.test.；tree 一致=True，增量树一致=True
  - `missing.dock.tidal.test. A`：before=nxdomain/no_synthesis_source closest=dock.tidal.test. source=None → after=answer/wildcard closest=tidal.test. source=*.tidal.test.；tree 一致=True，增量树一致=True
  - `mark.dock.tidal.test. TXT`：before=answer/exact closest=mark.dock.tidal.test. source=mark.dock.tidal.test. → after=nodata/missing_type closest=tidal.test. source=*.tidal.test.；tree 一致=True，增量树一致=True
  - `g.dock.tidal.test. A`：before=nxdomain/no_synthesis_source closest=dock.tidal.test. source=None → after=answer/wildcard closest=tidal.test. source=*.tidal.test.；tree 一致=True，增量树一致=True

## 5. 读写并发微基准（8 读线程 + 写线程，每阶段 2 s）

- S2 不可变根、读无锁：58373.0 ops/s，中位 7.8 µs，p99 22.2 µs，错误 0。
- S3 可变树+全局锁（含写线程）：18479.0 ops/s，中位 10.3 µs，p99 14187.5 µs。

## 6. 真实 HTTP 路径（20k 区，100 探针，容量闸门已按改造前提放宽）

- `compare_http_ms_100q`: 814.5
- `compare_rows`: 100
- `change_classes`: {'dns': 40, 'evidence': 60}
- `handoff_http_ms`: 1547.1
- `receipt_bytes_mib`: 3.22
- `receipt_within_8mib`: True
- `verify_inproc_ms`: 461.5
- `result_digest_ok`: True
- `empty_db_verify_http_ms`: 947.6
- `empty_db_valid`: True
- `empty_db_result_digest_matches`: True
- `oversize_body_gate`: connection reset (BrokenPipeError)

## 7. 交接件体积与 8 MiB 闸门（200k）

- 类交接胶囊（1 个基准映像+1 个候选+100 探针）：32.5 MiB （上限 8 MiB，可封存=False）。receipt wraps capsule + digest; HTTP body gate and seal() cap both use 8 MiB。
