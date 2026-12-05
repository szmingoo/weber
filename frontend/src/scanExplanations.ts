import type { ScanDetail, ScanExplanation, ScanFinding } from "./codeScan";

// A complete Chinese sentence is a displayable unit. Never strip a code identifier out of a sentence.
export function chineseProse(value: unknown): value is string {
  return typeof value === "string" && /\p{Script=Han}/u.test(value)
    && !/\p{Script=Latin}/u.test(value.normalize("NFKC"));
}

type Guide = [RegExp, string, string, string, string];
const guides: Guide[] = [
  [/eval-detected/, "动态执行表达式", "若表达式可由外部输入控制，程序可能执行超出预期的操作。",
    "沿调用链确认输入来源，优先改为结构化解析或显式分派。", "验证合法输入仍可处理，未授权的表达式会被拒绝。"],
  [/insecure-hash-algorithm-(sha1|md5)/, "使用抗碰撞能力不足的摘要算法", "用于完整性校验或签名时，不同内容可能产生相同摘要。",
    "先区分安全校验与普通标识用途，对安全校验迁移到抗碰撞能力足够的算法。", "验证新摘要能识别内容修改，并核对旧记录迁移结果。"],
  [/dynamic-urllib/, "网络请求的目标地址动态生成", "若地址来自不受信任的输入，请求可能访问预期范围以外的资源。",
    "限定协议和允许访问的目的地，并复核重定向后的地址。", "分别验证允许和禁止的目标地址，确认访问边界有效。"],
  [/disabled-cert-validation|unverified-ssl-context/, "加密连接未验证对端证书", "证书验证关闭时，客户端难以确认连接的服务身份。",
    "启用证书链和主机名验证，内部服务使用受信任的证书。", "验证受信证书可连接，未知证书或主机名不符时连接被拒绝。"],
  [/subprocess-shell-true/, "子进程通过命令解释器启动", "外部输入参与拼接时，参数可能被解释为额外的命令。",
    "采用可执行文件与参数分开传递的方式，并限制可接受的参数。", "验证特殊字符按普通参数处理，功能结果与预期一致。"],
  [/insecure-use-gets/, "读取输入时未限定缓冲区容量", "输入长度超过可用空间时，可能覆盖相邻内存。",
    "改用能显式指定剩余容量的读取方式，并检查截断和结束标记。", "验证空输入、容量边界和超长输入的处理。"],
  [/wildcard-cors/, "允许任意来源的跨域访问", "在接口允许凭据或返回敏感数据时，开放来源可能扩大数据暴露范围。",
    "将允许的来源、方法和凭据范围缩小到业务所需。", "验证受信来源可用，其他来源无法读取受限响应。"],
  [/^(PERF401|PERF403)$/, "在循环中逐项构造集合", "对较大输入，逐项追加或赋值可能增加循环开销。",
    "在保持顺序、条件和副作用一致的前提下，比较推导式与现有写法。", "用相同输入比较耗时，确认输出内容与顺序一致。"],
  [/^PERF203$/, "循环内部逐次处理异常", "在部分运行环境中，反复进入异常处理区间可能增加热点循环的开销。",
    "先确认运行环境与实际异常频率。只有允许整段循环共用处理逻辑时才调整异常边界。", "分别覆盖正常输入和中途异常，比较耗时并核对后续元素的处理行为。"],
  [/^PERF102$/, "遍历映射时读取了多余的键或值", "只使用键或值的路径仍同时取出两者，可能产生额外的迭代开销。",
    "直接遍历实际需要的键或值。", "对照新旧遍历结果，并用代表性数据量测量循环耗时。"],
  [/^PERF101$/, "遍历前复制了整个序列", "建立中间列表可能增加内存峰值和遍历前等待时间。",
    "若循环不依赖快照且不会修改原集合，直接遍历原对象。", "核对集合变更时的行为，并比较峰值内存和耗时。"],
  [/^PERF402$/, "使用逐项追加来复制序列", "逐项复制会引入循环开销。", "确认浅复制符合要求后，使用内置复制方式。",
    "核对复制后的元素顺序和引用关系，并比较不同规模输入的耗时。"],
  [/array-copy-in-reduce|object-copy-in-reduce/, "每轮迭代都复制累计结果", "随着集合变大，重复复制会增加内存分配和总处理时间。",
    "在新建的累计集合中直接追加元素或更新字段，避免反复复制已有内容。", "增加输入规模，比较总耗时和峰值内存，核对输出与原实现一致。"],
  [/regex-in-loop/, "循环内重复编译固定正则表达式", "相同模式的多次编译可能增加处理耗时。",
    "将固定模式移到循环外编译并复用。", "比较高频匹配场景的编译次数和耗时，核对匹配结果。"],
  [/cpp-vector-erase-front-in-loop/, "循环内反复移除容器首元素", "若使用顺序容器，后续元素可能在每次删除后整体搬移。",
    "确认容器类型及访问顺序，评估索引遍历或双端队列。", "扩大元素规模并比较运行耗时，验证处理顺序一致。"],
];

export function explainFinding(scan: ScanDetail, finding: ScanFinding): ScanExplanation {
  const model = scan.result.interpretations?.[finding.rule];
  if (model && [model.标题, model.影响, model.建议, model.验证].every(chineseProse)) return model;
  const guide = guides.find(([pattern]) => pattern.test(finding.rule));
  if (guide) return { 标题: guide[1], 影响: guide[2], 建议: guide[3], 验证: guide[4] };
  return {
    标题: chineseProse(finding.message) ? finding.message : "静态规则命中，具体类型待复核",
    影响: "现有记录不足以确定业务影响，需结合命中位置的调用条件判断。",
    建议: "打开下方源码位置，核对触发条件、调用方和现有保护，再决定是否调整。",
    验证: scan.kind === "security" ? "记录复核结论，对确认的风险补充回归用例并重新扫描。"
      : "对命中路径建立基线，用相同输入和环境比较调整前后的耗时及内存。",
  };
}
