import { useEffect, useRef, useState } from "react";
import { CopyOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Col, Empty, Form, Input, Row, Select, Spin, message } from "antd";
import { Link } from "react-router-dom";
import {
  fetchSqlGeneratorConnections, generateSql,
  type SqlGenerationInput, type SqlGenerationResult, type SqlGeneratorConnection,
} from "../api";
import { useAuth } from "../auth";

const databaseLabels = { mysql: "MySQL", postgresql: "PostgreSQL" };

export default function SqlGeneratorPage() {
  const { user } = useAuth();
  const canConfigureConnections = user?.role === "admin" || user?.modules.includes("/project-config/database-connections");
  const [toast, toastContext] = message.useMessage();
  const [connections, setConnections] = useState<SqlGeneratorConnection[]>([]);
  const [loadingConnections, setLoadingConnections] = useState(true);
  const [connectionError, setConnectionError] = useState("");
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState<SqlGenerationResult>();
  const [generationError, setGenerationError] = useState("");
  const [generating, setGenerating] = useState(false);
  const generation = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoadingConnections(true);
    setConnectionError("");
    fetchSqlGeneratorConnections(controller.signal)
      .then(({ items }) => {
        if (!controller.signal.aborted) setConnections(items);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setConnectionError(error.message || "加载数据库连接失败");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingConnections(false);
      });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => () => generation.current?.abort(), []);

  async function submit(values: SqlGenerationInput) {
    if (generation.current) return;
    const controller = new AbortController();
    generation.current = controller;
    setGenerating(true);
    setResult(undefined);
    setGenerationError("");
    try {
      const generated = await generateSql({ ...values, description: values.description.trim() }, controller.signal);
      if (!controller.signal.aborted) setResult(generated);
    } catch (error) {
      if (!controller.signal.aborted) setGenerationError(error instanceof Error ? error.message : "生成 SQL 失败");
    } finally {
      generation.current = null;
      if (!controller.signal.aborted) setGenerating(false);
    }
  }

  async function copySql(sql: string) {
    try {
      await navigator.clipboard.writeText(sql);
      await toast.success("SQL 已复制");
    } catch {
      void toast.error("无法访问剪贴板，请选中 SQL 手动复制");
    }
  }

  return <>
    {toastContext}
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={11}>
        <Card title="生成 SQL">
          {connectionError && <Alert
            type="error" showIcon message={connectionError} style={{ marginBottom: 16 }}
            action={<Button size="small" onClick={() => setReload(value => value + 1)}>重试</Button>}
          />}
          {!loadingConnections && !connectionError && connections.length === 0 && <Alert
            type="info" showIcon style={{ marginBottom: 16 }} message="暂无可用数据库连接"
            description={canConfigureConnections
              ? <Link to="/project-config/database-connections">前往数据库连接配置</Link>
              : "请联系管理员添加数据库连接。"}
          />}
          <Form<SqlGenerationInput>
            layout="vertical" disabled={generating} onFinish={submit}
            onValuesChange={() => { setResult(undefined); setGenerationError(""); }}
          >
            <Form.Item label="数据库连接" name="connection_id" rules={[{ required: true, message: "请选择数据库连接" }]}>
              <Select
                showSearch optionFilterProp="label" loading={loadingConnections}
                disabled={generating || loadingConnections || connections.length === 0}
                placeholder="选择已配置的数据库连接"
                options={connections.map(connection => ({
                  value: connection.id, label: `${connection.name} · ${databaseLabels[connection.database_type]}`,
                }))}
              />
            </Form.Item>
            <Form.Item
              label="需求描述" name="description"
              rules={[{ required: true, whitespace: true, message: "请输入你要生成的 SQL 需求" }]}
            >
              <Input.TextArea rows={5} maxLength={3000} showCount placeholder="例如：统计最近 30 天每天的订单数和销售额，按日期倒序排列。" />
            </Form.Item>
            <Form.Item label="限定表名（可选）" name="tables">
              <Input maxLength={600} placeholder="例如：public.orders, public.customers。留空时自动读取表结构" />
            </Form.Item>
            <Button
              type="primary" htmlType="submit" icon={<ThunderboltOutlined />} loading={generating}
              disabled={loadingConnections || connections.length === 0}
            >
              {generating ? "正在生成" : "生成 SQL"}
            </Button>
          </Form>
        </Card>
      </Col>
      <Col xs={24} lg={13}>
        <Card
          title="生成结果"
          extra={result?.sql && <Button icon={<CopyOutlined />} onClick={() => void copySql(result.sql)}>复制 SQL</Button>}
        >
          {generating && <div role="status" style={{ padding: "32px 0", textAlign: "center" }}>
            <Spin size="small" /> 正在读取表结构并生成 SQL
          </div>}
          {generationError && <Alert type="error" showIcon message={generationError} />}
          {result?.clarification && <Alert type="info" showIcon message="请补充需求" description={result.clarification} />}
          {result?.sql && <Input.TextArea
            aria-label="生成的 SQL" readOnly spellCheck={false} value={result.sql}
            autoSize={{ minRows: 8, maxRows: 28 }} style={{ fontFamily: "Consolas, monospace" }}
          />}
          {!generating && !generationError && !result && <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE} description="生成的 SQL 将显示在这里"
          />}
        </Card>
      </Col>
    </Row>
  </>;
}
