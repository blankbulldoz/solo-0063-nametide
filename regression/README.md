# 权威探测名称树回归验证

一套可以独立运行的回归验证，确认权威探测**按名称树**判断答复，尤其不会把
空非终端、通配源和委派切点吃错。仅依赖 Python 标准库与仓库内的 `nametide`
包，不需要数据库或 HTTP 实例，不修改任何已有权威规则。

## 运行

```bash
# 完整回归（基础矩阵 + 两类区变体 + 变异体自证），在仓库根目录执行
python3 regression/run_regression.py

# 隔离模式（忽略环境变量、用户站点包），从任意目录都可运行
python3 -I /绝对路径/regression/run_regression.py

# 只跑某一套 / 某一个用例
python3 regression/run_regression.py --suite base      # 基础名称树矩阵
python3 regression/run_regression.py --suite equiv     # 等价区变体
python3 regression/run_regression.py --suite semantic  # 语义区变体
python3 regression/run_regression.py --case Q02
python3 regression/run_regression.py --case S1-add-deep-record --suite semantic

# 打印某个语义变体的名称树、预期翻转和规则依据（人工复验入口）
python3 regression/run_regression.py --explain S2-move-ns-deeper
python3 regression/run_regression.py --show-tree BASE

# 注入某类错误实现，观察失败报告长什么样（预期非零退出）
python3 regression/run_regression.py --mutant BUG-W
```

退出码：`0` 全部通过；`1` 探测答复与独立规则不一致（回归）；`2` 用例 id 不存在。

## 预期从哪里来（不取自被测探测）

预期由两条相互独立的路径产生，被测探测的输出从不参与预期生成：

1. **独立规则引擎 `oracle.py`**：不导入 `nametide.zone.index` 或
   `nametide.authority` 的任何代码，名称树的构建、最近封闭祖先、通配合成、
   切点选择和否定种类全部从 RFC 1034 §4.3.2、RFC 4592 §2/§3、RFC 2308
   §2 重新手写。每次断言都由它对同一区映像和查询重算。
2. **可审阅夹具 `fixtures.py`**：区数据、每条查询的规则注释、语义变体的
   改动说明与翻转声明（旧状态 → 新状态 + 依据）都是人工写明的名称树事实；
   运行器还会用基线映像回验「旧状态」，防止夹具自身写错。

## 三类套件

### A. 基础名称树矩阵（`--suite base`，25 个查询）

围绕同一区 `nametree.test.` 覆盖：顶点通配合成与来源所有者改写、通配节点
缺类型的 NODATA、由深层记录产生的空非终端（挡祖先通配）、缺类型
（NODATA）与缺名称（NXDOMAIN）的区分、最浅切点遮蔽更深切点与切点下数据、
引荐 glue 只含域内受托地址、区外问题。每条用例带规则标签（`WILD/ENT/NEG/
CUT/...`）和 `BUG-*` 探针标签。

### B. 等价变体（`--suite equiv`）：换写法不换语义

同一最终区映像的三种输入写法，规范化后指纹必须相同、全部查询逐字段等价：

- `E1` 记录整体逆序；
- `E2` 区顶点、所有者、NS/CNAME 目标改大写（TXT 是不透明字符串，保留原文）；
- `E3` 名称字段大小写混合。

另有查询写法变体：同一问题的小写绝对名、大写名、无尾点混合大小写、小写
类型等不同输入，规范化后必须收敛到同一答复，并同时覆盖通配、空非终端、
委派三类判定。

### C. 语义变体（`--suite semantic`）：一处小改动引起答复翻转

每个变体只做一处可读改动，并附「翻转问法 + 必须不变的对照问法」：

| 变体 | 改动 | 问法翻转（旧 → 新） |
| --- | --- | --- |
| `S1-add-deep-record` | 深层名称加一条 TXT，凭空制造 `well.` 空非终端 | 通配 answer → NODATA；另一问法 answer → NXDOMAIN；新记录自身 NODATA → answer |
| `S2-move-ns-deeper` | 改写 `relay.` 的 NS 目标并新增更深切点 `edge.relay.`，一条路径上出现两个切点 | 引荐状态不变但 NS/glue 整体改写；额外探针验证最浅切点仍遮蔽更深切点 |
| `S3-change-one-type` | `branch.` 的 TXT 改成 A | NODATA → answer；answer → NODATA（不是 NXDOMAIN） |
| `S4-change-wildcard-type` | 顶点通配 A 改成 AAAA | 通配 answer → NODATA；另一类型 NODATA → answer |

每个语义变体还带一组**对照问法**（必须与基线逐字段相同）和可选的
**额外探针** `extra_checks`（变体映像上对预言机的完整响应比对）。例如 S2
的额外探针走同时经过 `relay.` 与 `edge.relay.` 两个切点的路径，确保
「取最深切点」的错误实现无法蒙混过关。

## 三类缺陷的分别自证（变异体）

`mutants.py` 提供三个与生产 `lookup` 同签名的错误实现，每个只破坏一条规则。
每次完整回归都会验证：正确实现全绿，而每个变异体**只**被对应 `BUG-*`
探针抓出：

| 变异体 | 破坏的规则 | 被哪些用例抓出 |
| --- | --- | --- |
| `BUG-W` 错用上层通配（找封闭祖先时跳过空非终端） | RFC 4592 §3.1 | Q02、Q03、Q04、Q19、Q20 |
| `BUG-C` 错选更深委派（取最深而非最浅切点） | 区切点最浅遮蔽 | Q14、Q14b |
| `BUG-N` 把缺类型当缺名称（NODATA 一律报 NXDOMAIN） | RFC 2308 §2 | Q02、Q05、Q07、Q09、Q19、Q24 |

变异体对真正的通配回答、区外问题等无关用例保持正确，证明三类缺陷是被
**分别**抓出的，而不是被某个宽松断言笼统掩盖。

## 失败时如何复验

任何断言失败都会打印：场景与规则依据、查询名/类型、独立预言机与被测探测
的逐字段差异，以及当前区的**完整名称树**（标出空非终端和委派切点）。按
打印出的树从区顶点沿标签向下手工走一遍即可：

1. 路径上是否先遇到委派切点（最浅者优先）；
2. 最近的存在节点是查询名自身还是某个祖先（空非终端也算存在）；
3. 该节点之下有没有 `*.祖先` 通配源，通配节点是否有所问类型；
4. 名称存在但缺类型 → NODATA；名称不存在且无通配源 → NXDOMAIN。

也可用 `--explain <变体id>` 查看基线/变体两棵树与每条翻转的规则依据，
用 `--mutant BUG-W|BUG-C|BUG-N` 复现三类错误的失败报告。

## 文件

| 文件 | 职责 |
| --- | --- |
| `oracle.py` | 独立名称树规则引擎（不依赖生产索引/探测代码） |
| `fixtures.py` | 人工夹具：基础区、查询矩阵、等价与语义变体、规则注释 |
| `mutants.py` | 三个各破坏一条规则的错误实现，用于缺陷自证 |
| `report.py` | 名称树渲染、逐字段比对与失败打印 |
| `run_regression.py` | 运行器与命令行入口 |
