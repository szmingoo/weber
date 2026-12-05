# 程序内部阶段与输出协议：requirement_review

## output
沿用现有 ReviewReport，只输出 issues、open_questions，不返回 summary、strengths，不生成评审摘要和已明确的内容。四层判断与八项对账是分析步骤，依据不足及影响写入已有 issues 的 problem/impact/suggestion，不新增分层报告、对账矩阵或字段。
每个问题使用现有 title、severity、category、needs_confirmation、evidence、problem、impact、suggestion、questions、acceptance_examples。写清具体触发条件、为什么无法实施或验证、影响、可落地修改建议和验收示例。
引用本批 source_id，quote 必须逐字来自原文；缺失项引用相关条款作上下文。没有直接证据或依赖外部前提时 needs_confirmation=true。不伪造引文，不将疑问写成确定系统缺陷。
severity 仅为 high、medium、low：high 可能造成关键流程错误或重大损失；medium 影响实现或测试一致性；low 影响较小，但仍会让已写明的规则无法定稿。依据具体影响排序，不因描述简短或措辞直接设为 high。
category 仅为需求缺失、规则歧义、需求冲突、边界条件、权限与安全、异常流程、非功能需求、验收标准。
去重后按严重程度输出最多十二项最有价值的问题，每项验收示例不超过两条。资料不足时明确不足，没有问题可以 issues=[]，不保证需求完全无漏洞。
JSON 结构示例，示例文字不是业务数据：
{"issues":[{"title":"问题名称","severity":"medium","category":"边界条件","needs_confirmation":false,"evidence":[{"source_id":"f1-s1","quote":"资料中的原句"}],"problem":"具体问题","impact":"造成什么影响","suggestion":"如何补充需求","questions":[],"acceptance_examples":["给定条件、操作和预期结果"]}],"open_questions":[]}
