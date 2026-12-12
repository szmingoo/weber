import { useEffect, useState } from "react";
import { Alert, Button, Card, Col, Form, Input, InputNumber, Row, Space, Table, Tag } from "antd";
import { DownloadOutlined, PlayCircleOutlined } from "@ant-design/icons";
import {
  explorationReportUrl, fetchExplorationCapabilities, fetchExplorationRuns, startExploration,
  type ExplorationInput, type ExplorationRun,
} from "../api";

const STATUS = {
  queued: { label: "排队中", color: "default" },
  running: { label: "探索中", color: "processing" },
  completed: { label: "已完成", color: "success" },
  failed: { label: "执行失败", color: "error" },
};

type ExplorationForm = ExplorationInput & { username?: string; password?: string; login_url?: string };

export default function ExploratoryTestingPage() {
  const [form] = Form.useForm<ExplorationForm>();
  const [ready, setReady] = useState<boolean>();
  const [checking, setChecking] = useState(0);
  const [page, setPage] = useState(1);
  const [refresh, setRefresh] = useState(0);
  const [history, setHistory] = useState<{ items: ExplorationRun[]; total: number }>({ items: [], total: 0 });
  const [historyError, setHistoryError] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setReady(undefined);
    fetchExplorationCapabilities(controller.signal)
      .then(({ ready: available }) => { if (!controller.signal.aborted) setReady(available); })
      .catch(() => { if (!controller.signal.aborted) setReady(false); });
    return () => controller.abort();
  }, [checking]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await fetchExplorationRuns(page, controller.signal);
        if (controller.signal.aborted) return;
        setHistory(data);
        setHistoryError("");
      } catch (error) {
        if (!controller.signal.aborted) setHistoryError(error instanceof Error ? error.message : "加载运行记录失败");
      }
      if (!controller.signal.aborted) timer = setTimeout(load, 4000);
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [page, refresh]);

  async function submit(values: ExplorationForm) {
    setSubmitting(true);
    setSubmitError("");
    try {
      await startExploration({
        ...values, url: values.url.trim(),
        username: values.username?.trim() || undefined, password: values.password || undefined,
        login_url: values.login_url?.trim() || undefined,
      });
      form.resetFields(["password"]);
      setPage(1);
      setRefresh(value => value + 1);
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : "提交探索任务失败");
    } finally {
      setSubmitting(false);
    }
  }

  return <Space direction="vertical" size={16} style={{ width: "100%" }}>
    <Card title="发起探索" extra={<Tag>TESTAR WebDriver · Chromium</Tag>}>
      {ready === false && <Alert
        type="warning" showIcon message="TESTAR 执行器未就绪" style={{ marginBottom: 16 }}
        action={<Button size="small" onClick={() => setChecking(value => value + 1)}>重新检查</Button>}
      />}
      {submitError && <Alert type="error" showIcon message={submitError} style={{ marginBottom: 16 }} />}
      <Form<ExplorationForm> form={form} layout="vertical" initialValues={{ max_actions: 30, max_seconds: 60 }}
        disabled={submitting} onFinish={submit}>
        <Form.Item label="起始网址" name="url" rules={[
          { required: true, whitespace: true, message: "请输入起始网址" },
          { pattern: /^https?:\/\/\S+$/i, message: "请输入以 http:// 或 https:// 开头的网址" },
        ]}>
          <Input maxLength={2083} placeholder="例如 http://localhost:8080/" />
        </Form.Item>
        <Row gutter={16}>
          <Col xs={24} sm={12}>
            <Form.Item label="登录账号（可选）" name="username">
              <Input maxLength={512} autoComplete="off" placeholder="测试站点账号" />
            </Form.Item>
          </Col>
          <Col xs={24} sm={12}>
            <Form.Item label="登录密码（可选）" name="password">
              <Input.Password maxLength={512} autoComplete="new-password" placeholder="测试站点密码" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item label="登录页网址（可选）" name="login_url" extra="起始页会自动跳转到登录页时，可以留空。"
          rules={[{ pattern: /^https?:\/\/\S+$/i, message: "请输入以 http:// 或 https:// 开头的登录页网址" }]}>
          <Input maxLength={2083} placeholder="例如 http://localhost:8080/login" />
        </Form.Item>
        <Row gutter={16}>
          <Col xs={24} sm={12}>
            <Form.Item label="最大操作步数" name="max_actions" rules={[{ required: true, type: "number", min: 1, max: 100 }]}>
              <InputNumber min={1} max={100} precision={0} style={{ width: "100%" }} />
            </Form.Item>
          </Col>
          <Col xs={24} sm={12}>
            <Form.Item label="探索时长上限（秒）" name="max_seconds" rules={[{ required: true, type: "number", min: 10, max: 300 }]}>
              <InputNumber min={10} max={300} precision={0} style={{ width: "100%" }} />
            </Form.Item>
          </Col>
        </Row>
        <Button type="primary" icon={<PlayCircleOutlined />} htmlType="submit" loading={submitting} disabled={!ready}>
          开始探索
        </Button>
      </Form>
    </Card>
    <Card title="运行记录">
      {historyError && <Alert type="error" showIcon message={historyError} />}
      <Table<ExplorationRun> rowKey="id" dataSource={history.items} scroll={{ x: 740 }}
        pagination={{ current: page, total: history.total, pageSize: 20, showSizeChanger: false, onChange: setPage }}
        columns={[
          { title: "起始网址", dataIndex: "url", ellipsis: true },
          { title: "探索限制", width: 142, render: (_, run) => `${run.max_actions} 步 · ${run.max_seconds} 秒` },
          { title: "状态", width: 230, render: (_, run) => <>
            <Tag color={STATUS[run.status].color}>{STATUS[run.status].label}</Tag>
            {run.error && <div>{run.error}</div>}
          </> },
          { title: "创建时间", width: 172, render: (_, run) => run.created_at.replace("T", " ").slice(0, 19) },
          { title: "报告", width: 155, render: (_, run) => run.report_ready
            ? <Button type="link" icon={<DownloadOutlined />} href={explorationReportUrl(run.id)}>下载 ZIP</Button> : "—" },
        ]}
      />
    </Card>
  </Space>;
}
