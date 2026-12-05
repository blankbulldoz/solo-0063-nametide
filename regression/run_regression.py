#!/usr/bin/env python3
"""权威探测名称树回归验证（可独立运行，仅依赖 Python 标准库）。

用法：
    python3 regression/run_regression.py                # 完整回归 + 变异体验证
    python3 regression/run_regression.py --suite base   # 只跑基础名称树矩阵
    python3 regression/run_regression.py --suite equiv  # 只跑等价变体
    python3 regression/run_regression.py --suite semantic
    python3 regression/run_regression.py --case Q02     # 只跑某个用例/变体
    python3 regression/run_regression.py --explain S1-add-deep-record
    python3 regression/run_regression.py --show-tree S3-change-one-type
    python3 regression/run_regression.py --no-mutants   # 跳过变异体自证

预期来源独立于被测代码：``oracle.py`` 直接按 RFC 1034/4592/2308 的名称树
规则重算，夹具中的注释与 flips 声明给出人工规则依据。套件从不读取被测探测
的历史输出当作预期。退出码 0 表示全部通过，非 0 表示发现回归。
"""

import argparse
import sys
from pathlib import Path

# 以脚本自身位置定位仓库根目录，保证从任意工作目录、python -I 下都能导入。
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nametide.authority.lookup import lookup as production_lookup
from nametide.authority.query import Question, read_question
from nametide.zone.image import read_image
from nametide.zone.index import ZoneIndex

from regression import fixtures
from regression.mutants import MUTANTS
from regression.oracle import reference_answer
from regression.report import (compare_answers, render_answer, render_diff,
                               render_query, render_tree)


class Failure(Exception):
    def __init__(self, title, context, image, name, kind, expected, observed, note):
        super().__init__(title)
        self.title = title
        self.context = context
        self.image = image
        self.name = name
        self.kind = kind
        self.expected = expected
        self.observed = observed
        self.note = note


def probe(lookup_fn, image, index, name, kind):
    """统一入口：查询名走生产规范化，再调用指定的（正确或变异的）lookup。"""
    question = Question(name.lower(), kind.upper())
    return lookup_fn(image, index, question), question


def expect(context, image, index, lookup_fn, name, kind, note, case_id, tags):
    expected = reference_answer(image, name.lower(), kind.upper())
    observed, question = probe(lookup_fn, image, index, name, kind)
    diffs = compare_answers(expected, observed)
    # 输入回显字段也要一致，防止规范化悄悄漂移。
    if observed.get("question") != expected["question"]:
        diffs.append(("question", expected["question"], observed.get("question")))
    if observed.get("zone") != expected["zone"] or observed.get("serial") != expected["serial"]:
        diffs.append(("zone/serial", (expected["zone"], expected["serial"]),
                      (observed.get("zone"), observed.get("serial"))))
    if diffs:
        raise Failure("名称树答复与独立规则预言机不一致", context, image,
                      question.name, question.kind, expected, observed,
                      f"[{case_id}] 标签 {sorted(tags)} · {note}")


# ---------------------------------------------------------------------------
# 套件 A：基础名称树矩阵（空非终端、通配源、委派、否定种类、区外）。
# ---------------------------------------------------------------------------
def suite_base(lookup_fn, only_case=None):
    image = read_image(fixtures.BASE_IMAGE)
    index = ZoneIndex.build(image)
    ran = 0
    for case_id, name, kind, tags, note in fixtures.BASE_QUERIES:
        if only_case and only_case != case_id:
            continue
        expect("套件A 基础名称树矩阵", image, index, lookup_fn,
               name, kind, note, case_id, tags)
        ran += 1
    return ran


# ---------------------------------------------------------------------------
# 套件 B：等价变体——同一最终区映像，顺序/大小写/查询写法不改变任何答复。
# ---------------------------------------------------------------------------
def suite_equivalence(lookup_fn, only_case=None):
    base = read_image(fixtures.BASE_IMAGE)
    ran = 0

    for variant_id, title, transform, apex_transform in fixtures.EQUIV_VARIANTS:
        if only_case and only_case != variant_id:
            continue
        shuffled = fixtures.image_dict(
            transform(fixtures.BASE_RECORDS),
            apex=apex_transform(fixtures.APEX))
        variant = read_image(shuffled)
        if variant.identity != base.identity:
            raise Failure("等价变体规范化后指纹漂移",
                          f"套件B {variant_id} {title}", variant,
                          "(映像指纹)", "-", {"identity": base.identity},
                          {"identity": variant.identity},
                          "记录顺序与名称大小写不得参与区映像身份")
        # 同一规范化映像上，全部基础查询必须与预言机一致。
        index = ZoneIndex.build(variant)
        for case_id, name, kind, tags, note in fixtures.BASE_QUERIES:
            expect(f"套件B {variant_id} {title}", variant, index, lookup_fn,
                   name, kind, note, f"{variant_id}/{case_id}", tags)
            ran += 1

    if not only_case or only_case == "QUESTION-SPELLINGS":
        index = ZoneIndex.build(base)
        seen = set()
        for label, raw_name, raw_kind in fixtures.QUESTION_SPELLINGS:
            # read_question 是生产查询规范化入口（小写化、补绝对点、类型大写）。
            question = read_question({"name": raw_name, "kind": raw_kind})
            expected = reference_answer(base, question.name, question.kind)
            observed = lookup_fn(base, index, question)
            diffs = compare_answers(expected, observed)
            if diffs:
                raise Failure("查询写法变体答复不等价",
                              f"套件B 写法 {label}", base, question.name,
                              question.kind, expected, observed,
                              f"原始输入 {raw_name} {raw_kind}")
            seen.add((observed["status"], observed.get("reason"),
                      observed.get("source"),
                      observed.get("referral", {}).get("cut")))
        ran += len(fixtures.QUESTION_SPELLINGS)
        # 拼写变体里同时含通配、空非终端与委派问法，至少应观察到三种语义结果，
        # 证明规范化确实把不同写法收敛到了同一名称树判定。
        if len(seen) < 3:
            raise Failure("查询写法变体未覆盖多种名称树判定", "套件B 写法",
                          base, "(多查询)", "-", {"distinct_outcomes": ">=3"},
                          {"distinct_outcomes": len(seen)},
                          "需要同时覆盖通配、空非终端与委派问法")
    return ran


# ---------------------------------------------------------------------------
# 套件 C：语义变体——一处小改动引起 wildcard/NODATA/NXDOMAIN/referral 翻转。
# ---------------------------------------------------------------------------
def _variant_image(spec):
    records = list(fixtures.BASE_RECORDS)
    records = [r for r in records if (r[0], r[1]) not in
               {(o, k) for o, k in spec["remove"]}]
    records.extend(spec["add"])
    return read_image(fixtures.image_dict(records, serial=7))


def suite_semantic(lookup_fn, only_case=None):
    base = read_image(fixtures.BASE_IMAGE)
    base_index = ZoneIndex.build(base)
    ran = 0
    for spec in fixtures.SEMANTIC_VARIANTS:
        if only_case and only_case != spec["id"]:
            continue
        image = _variant_image(spec)
        index = ZoneIndex.build(image)

        for key, (old_status, new_status, rule_note) in spec["flips"].items():
            name, kind = key.split("/")
            expected = reference_answer(image, name, kind)
            observed, question = probe(lookup_fn, image, index, name, kind)
            if observed.get("status") != new_status:
                raise Failure(f"语义翻转不符：{spec['id']}",
                              f"套件C {spec['title']} · {rule_note}",
                              image, name, kind,
                              {"status": new_status}, observed,
                              f"改动：{spec['change']}；基线状态 {old_status}")
            diffs = compare_answers(expected, observed)
            if diffs:
                raise Failure("翻转后的完整响应与独立规则不一致",
                              f"套件C {spec['id']} · {rule_note}",
                              image, name, kind, expected, observed,
                              f"改动：{spec['change']}")
            # 再用基线映像证明同一问法的旧状态，坐实「翻转」确实发生。
            before, _ = probe(lookup_fn, base, base_index, name, kind)
            if before.get("status") != old_status:
                raise Failure("基线状态与夹具声明不符（夹具规则可能写错）",
                              f"套件C {spec['id']} 基线复验", base, name, kind,
                              {"status": old_status}, before, rule_note)
            ran += 1

        for name, kind, rule_note in spec.get("extra_checks", []):
            # 完整引荐（切点、NS、glue）逐字段对预言机；最深切点实现会在此露馅。
            expected = reference_answer(image, name, kind)
            observed, question = probe(lookup_fn, image, index, name, kind)
            diffs = compare_answers(expected, observed)
            if diffs:
                raise Failure("额外探针与独立规则不一致（切点选择或引荐内容错误）",
                              f"套件C {spec['id']} · {rule_note}",
                              image, question.name, question.kind, expected,
                              observed, f"改动：{spec['change']}")
            ran += 1

        for name, kind, rule_note in spec["controls"]:
            before, _ = probe(lookup_fn, base, base_index, name, kind)
            after, question = probe(lookup_fn, image, index, name, kind)
            if compare_answers(before, after):
                raise Failure("对照问法发生了不应有的变化",
                              f"套件C {spec['id']} 对照组", image,
                              question.name, question.kind, before, after,
                              rule_note)
            expected = reference_answer(image, question.name, question.kind)
            if compare_answers(expected, after):
                raise Failure("对照问法与独立规则不一致",
                              f"套件C {spec['id']} 对照组", image,
                              question.name, question.kind, expected, after,
                              rule_note)
            ran += 1
    return ran


SUITES = {"base": suite_base, "equiv": suite_equivalence,
          "semantic": suite_semantic}


# ---------------------------------------------------------------------------
# 变异体自证：正确实现全绿；每个变异体必须被对应 BUG-* 标签的用例抓出。
# ---------------------------------------------------------------------------
def run_mutant_proof():
    lines = []
    canary_index = {}
    for case_id, _, _, tags, _ in fixtures.BASE_QUERIES:
        for tag in tags:
            if tag.startswith("BUG-"):
                canary_index.setdefault(tag, set()).add(case_id)

    for mutant_id, title, tag, mutant_fn in MUTANTS:
        caught_by = []
        for case_id, name, kind, tags, note in fixtures.BASE_QUERIES:
            if tag not in tags:
                continue
            image = read_image(fixtures.BASE_IMAGE)
            index = ZoneIndex.build(image)
            expected = reference_answer(image, name, kind)
            observed, _ = probe(mutant_fn, image, index, name, kind)
            if compare_answers(expected, observed):
                caught_by.append(case_id)
        if not caught_by:
            lines.append(f"  ✗ {mutant_id} {title}: 未被任何 {tag} 用例抓出，"
                         f"回归套件存在漏检！")
        else:
            lines.append(f"  ✓ {mutant_id} {title}: 被 {sorted(caught_by)} 抓出"
                         f"（{tag} 探针 {sorted(canary_index[tag])}）")
    return lines


def explain(spec_id):
    for spec in fixtures.SEMANTIC_VARIANTS:
        if spec["id"] == spec_id:
            image = _variant_image(spec)
            base = read_image(fixtures.BASE_IMAGE)
            out = [f"== {spec['id']}：{spec['title']} ==",
                   f"改动：{spec['change']}", "",
                   "【基线区名称树】", render_tree(base), "",
                   "【变体区名称树】", render_tree(image), "",
                   "【预期翻转（独立规则 + 人工依据）】"]
            for key, (old, new, note) in spec["flips"].items():
                name, kind = key.split("/")
                answer = reference_answer(image, name, kind)
                out.append(f"  {name} {kind}: {old} → {new}")
                out.append(f"    依据：{note}")
                out.append(render_answer("预言机响应", answer))
            out.append("")
            out.append("【对照问法（必须保持不变）】")
            for name, kind, note in spec["controls"]:
                out.append(f"  {name} {kind}: {note}")
            return "\n".join(out)
    raise SystemExit(f"未知变体：{spec_id}")


def show_tree(case):
    for spec in fixtures.SEMANTIC_VARIANTS:
        if spec["id"] == case:
            return render_tree(_variant_image(spec))
    if case == "BASE":
        return render_tree(read_image(fixtures.BASE_IMAGE))
    raise SystemExit("可用 --show-tree BASE 或任一语义变体 id")


def print_failure(failure):
    print("\n" + "=" * 78)
    print(f"✗ {failure.title}")
    print(f"  场景：{failure.context}")
    print(f"  {render_query(failure.name, failure.kind)}")
    print(f"  规则依据：{failure.note}")
    print(render_answer("预期（独立预言机）", failure.expected))
    print(render_answer("实测（被测探测）  ", failure.observed))
    if isinstance(failure.expected, dict) and isinstance(failure.observed, dict):
        diffs = compare_answers(failure.expected, failure.observed)
        if diffs:
            print("  字段差异：")
            print(render_diff(diffs))
    print("")
    print("  可据此名称树手工复验（从区顶点沿标签向下：先切点，再最近封闭祖先，")
    print("  再判断确切名/通配源，最后区分缺类型与缺名称）：")
    for line in render_tree(failure.image).splitlines():
        print("  " + line)
    print("=" * 78)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=sorted(SUITES),
                        help="只运行指定套件（默认全部）")
    parser.add_argument("--case", help="只运行指定用例 id（如 Q02、E1-records-reversed、S1-...）")
    parser.add_argument("--explain", metavar="VARIANT_ID",
                        help="打印某语义变体的名称树、翻转与规则依据后退出")
    parser.add_argument("--show-tree", metavar="VARIANT_ID",
                        help="打印 BASE 或某变体的名称树后退出")
    parser.add_argument("--no-mutants", action="store_true",
                        help="跳过变异体自证")
    parser.add_argument("--mutant", choices=[m[0] for m in MUTANTS],
                        help="对指定变异体跑套件，观察失败报告（演示复验输出，预期失败）")
    args = parser.parse_args()

    if args.explain:
        print(explain(args.explain))
        return 0
    if args.show_tree:
        print(show_tree(args.show_tree))
        return 0

    lookup_under_test = production_lookup
    if args.mutant:
        lookup_under_test = next(m[3] for m in MUTANTS if m[0] == args.mutant)
        print(f"!! 已注入变异体 {args.mutant}，以下断言预期失败，用于演示复验输出\n")

    if args.suite:
        chosen = [(args.suite, SUITES[args.suite])]
    else:
        chosen = list(SUITES.items())
    total = 0
    try:
        for group, runner in chosen:
            ran = runner(lookup_under_test, only_case=args.case)
            total += ran
            print(f"✓ 套件 {group}: {ran} 项断言全部与独立名称树规则一致")
    except Failure as failure:
        print_failure(failure)
        print("\n复验入口：python3 regression/run_regression.py "
              "--explain <变体id> 或 --show-tree BASE")
        return 1

    if args.case and total == 0:
        print(f"✗ 未找到用例 {args.case}；可用 id 见 fixtures.py（Qxx / Ex-* / Sx-*）")
        return 2

    if not args.no_mutants and not args.case and not args.mutant:
        print("\n变异体自证（验证套件能分别抓出三类缺陷）：")
        proof_lines = run_mutant_proof()
        for line in proof_lines:
            print(line)
        if any(line.startswith("  ✗") for line in proof_lines):
            print("\n✗ 变异体自证失败：存在漏检的缺陷类别")
            return 1

    print(f"\n全部通过：{total} 项名称树断言，被测权威探测与独立规则等价。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
