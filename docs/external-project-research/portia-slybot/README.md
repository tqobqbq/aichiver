# Portia / Slybot

调研日期：2026-05-21

官方资料：

- https://github.com/scrapy/slybot
- https://github.com/scrapinghub/portia

## 与 WebArchiver 的关系

Slybot README 说明该项目已经并入 Portia。Portia/Slybot 的价值不在于当前是否适合作为依赖，而在于其 annotated spider / 可视化标注路线：用户通过页面标注产生 spider 规则，规则可以被审查、版本化和运行。

这正好补 WebArchiver 的缺口：AI 生成脚本需要可审查的站点规则、selector artifact、字段证据和 repair lineage，而不是把所有知识藏在生成 Python 里。

## 可直接借鉴的设计

- 抽取规则应能从人工标注、样例诱导、LLM 推断、runtime relocation 四类来源产生。
- 每个字段要有 provenance：selector、DOM region、样例来源、字段质量约束、最近 relocation outcome。
- 可视化标注不是短期目标，但数据模型应先支持 annotated rule artifact。
- 规则 promotion 应基于 trial pass rate、schema validation、selector stability 和 saved-information quality，而不是单次脚本生成成功。

## 本轮落地

`selector_relocation_summary.profile=scrapling-inspired-selector-relocation-summary-v1` 先把 selector drift 从普通 runtime failure 中分离出来：

- 汇总 relocation evidence count、字段 preview、decision counts、similarity buckets 和 candidate count。
- 不返回 raw URL、raw DOM snapshot、raw text 或 raw field values。
- 同时出现在 generated run detail 和 list summary 中，便于 operator 发现需要 selector/rule repair 的站点。

## 后续改进

- 生成脚本时优先改 selector artifact / extraction rule，再由 template 编译为 Python。
- 给 generated repair plan 增加 selector-specific repair instruction，而不是只给泛化 prompt retry。

## 2026-05-21 追加落地：selector artifact contract

Generated Spec v1 已新增 `extraction_spec.selector_artifacts`，把 Portia/Slybot 式 annotated rule artifact 的最小字段落到 schema 中：field、primary selector、fallback selectors、DOM region、fingerprint、confidence threshold 和 relocation strategy。当前还不是可视化标注 runtime，但它让 LLM 推断、人工审查、样例诱导和 runtime relocation 有共同的 selector artifact 载体。
