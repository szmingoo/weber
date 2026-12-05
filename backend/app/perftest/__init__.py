"""k6 压测引擎包。

本地模式：由 runner 把 k6 脚本写成临时文件，以子进程方式执行
`k6 run --out json=...`，再实时解析 k6 的 JSON 指标流，回灌到
RunState（与原 asyncio+httpx 引擎同一套统计/落库契约）。

分布式（k8s 多机）扩展位：
    把 runner.run_k6 中「如何启动 k6、指标从哪来」替换为：
      - 在 k8s 上以 Job/Pod 启动 k6（可用 grafana/k6-operator 或裸 Job），
        每个分片带 --execution-segment / --execution-segment-count；
      - 指标统一写到共享后端（Prometheus / k6 output / 各分片回传），
        由本服务聚合。聚合逻辑（分位数、分阶梯桶）保持不变。
    这样 frontend / API / PG 报告层完全不用改。
"""
