import { useCallback, useEffect, useState } from "react";
import {
  CopyOutlined,
  EditOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  SearchOutlined,
  SendOutlined,
} from "@ant-design/icons";
import { Alert, Button, Drawer, Input, Popconfirm, Select, Space, Table, Tag, message } from "antd";
import type { ColumnsType } from "antd/es/table";
import { useParams, useSearchParams } from "react-router-dom";
import {
  createApiCase,
  deleteApiCase,
  fetchApiCases,
  fetchInterfaceLockStatus,
  generateApiCases,
  runApiCasesNow,
  updateApiCaseName,
} from "../api";
import type { ApiRequestConfig, ApiTestCase, HttpMethod } from "../types";
import { RequestTester } from "./ApiTest";

export default function ApiTestCasesPage() {
  const { interfaceId } = useParams<{ interfaceId: string }>();
  const [searchParams] = useSearchParams();

  const id = Number(interfaceId);
  const validId = Number.isInteger(id) && id > 0;
  const interfaceName = searchParams.get("name") ?? "";
  const interfaceMethod = (searchParams.get("method") ?? "") as HttpMethod | "";
  const interfaceUrl = searchParams.get("url") ?? "";

  const BUSY_TIP = "该接口或用例有人正在操作，请稍后再试";

  const [cases, setCases] = useState<ApiTestCase[]>([]);
  const [keyword, setKeyword] = useState("");
  const [verification, setVerification] = useState<"" | "passed" | "failed" | "unverified">("");
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [runningAll, setRunningAll] = useState(false);
  const [copyingCaseId, setCopyingCaseId] = useState<number | null>(null);
  // 该接口正被别的操作占用：开页面时查一次，把会被后端拒绝的操作直接置灰
  const [busy, setBusy] = useState(false);

  const [runOpen, setRunOpen] = useState(false);
  const [runCase, setRunCase] = useState<ApiTestCase | null>(null);
  const [runCaseName, setRunCaseName] = useState("");
  const [editingRunCaseName, setEditingRunCaseName] = useState(false);
  const [runCaseNameSaving, setRunCaseNameSaving] = useState(false);

  const load = useCallback(async () => {
    if (!validId) return;
    setLoading(true);
    try {
      setCases(await fetchApiCases(id));
      // 只查一次（不做轮询）：命中生成用例这类耗时操作时，用户不用点了才被拒
      setBusy((await fetchInterfaceLockStatus(id).catch(() => ({ busy: false }))).busy);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载用例失败");
    } finally {
      setLoading(false);
    }
  }, [id, validId]);

  useEffect(() => {
    void load();
  }, [load]);

  const onGenerate = async () => {
    setGenerating(true);
    try {
      // 后台自动生成全部 4 类（正向/负向/边界值/安全性）用例，后端默认全选
      const res = await generateApiCases(id);
      message.success(res.created > 0 ? `已生成 ${res.created} 条用例` : "没有新增用例（已存在）");
      await load();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "生成用例失败");
    } finally {
      setGenerating(false);
    }
  };

  const onRunAll = async () => {
    if (cases.length === 0) {
      message.warning("没有可运行的用例");
      return;
    }
    setRunningAll(true);
    try {
      const result = await runApiCasesNow(id);
      message.success(`运行完成：通过 ${result.passed}，失败 ${result.failed}`);
      await load();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "一键运行失败");
    } finally {
      setRunningAll(false);
    }
  };

  const onDeleteCase = async (caseItem: ApiTestCase) => {
    try {
      await deleteApiCase(caseItem.id);
      message.success("已删除用例");
      await load();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "删除用例失败");
    }
  };

  const onCopyCase = async (caseItem: ApiTestCase) => {
    setCopyingCaseId(caseItem.id);
    try {
      const suffix = "（副本）";
      const name = `${Array.from(caseItem.name).slice(0, 128 - suffix.length).join("")}${suffix}`;
      const copied = await createApiCase(id, {
        name,
        config: caseItem.config,
        assertions: caseItem.assertions,
      });
      setCases((prev) => [copied, ...prev]);
      message.success("已复制用例");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "复制用例失败");
    } finally {
      setCopyingCaseId(null);
    }
  };

  const saveRunCaseName = async () => {
    if (!runCase) return;
    const name = runCaseName.trim();
    if (!name) {
      message.warning("用例名不能为空");
      setRunCaseName(runCase.name);
      setEditingRunCaseName(false);
      return;
    }
    if (name === runCase.name) {
      setEditingRunCaseName(false);
      return;
    }

    setRunCaseNameSaving(true);
    try {
      const updated = await updateApiCaseName(runCase.id, name);
      setRunCase(updated);
      setRunCaseName(updated.name);
      setEditingRunCaseName(false);
      setCases((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      message.success("用例名已更新");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "更新用例名失败");
      setRunCaseName(runCase.name);
      setEditingRunCaseName(false);
    } finally {
      setRunCaseNameSaving(false);
    }
  };

  const runCaseConfig = (caseItem: ApiTestCase): ApiRequestConfig => ({
    method: caseItem.config.method ?? (interfaceMethod || "GET"),
    url: caseItem.config.url ?? interfaceUrl,
    params: caseItem.config.params,
    headers: caseItem.config.headers,
    body_mode: caseItem.config.body_mode,
    body_text: caseItem.config.body_text,
    form: caseItem.config.form,
    timeout: caseItem.config.timeout,
    verify_ssl: caseItem.config.verify_ssl,
    post_operations: caseItem.config.post_operations,
    pre_operations: caseItem.config.pre_operations,
  });

  if (!validId) {
    return (
      <div className="page-card">
        <span>接口不存在</span>
      </div>
    );
  }

  const filteredCases = cases.filter((item) => {
    const kw = keyword.trim().toLowerCase();
    if (kw && !item.name.toLowerCase().includes(kw)) return false;
    if (verification === "passed") return item.verification_status === "passed";
    if (verification === "failed") return item.verification_status === "failed";
    if (verification === "unverified") return !item.verification_status;
    return true;
  });

  const columns: ColumnsType<ApiTestCase> = [
    { title: "用例名", dataIndex: "name", key: "name" },
    {
      title: "执行验证",
      dataIndex: "verification_status",
      key: "verification_status",
      width: 120,
      render: (status: ApiTestCase["verification_status"]) => {
        if (status === "passed") return <Tag color="green">通过</Tag>;
        if (status === "failed") return <Tag color="red">未通过</Tag>;
        return <Tag>未验证</Tag>;
      },
    },
    {
      title: "操作",
      key: "actions",
      width: 190,
      render: (_, c) => (
        <Space size={4}>
          <Button
            type="link"
            icon={<SendOutlined />}
            disabled={busy}
            title={busy ? BUSY_TIP : undefined}
            onClick={() => {
              setRunCase(c);
              setRunCaseName(c.name);
              setEditingRunCaseName(false);
              setRunOpen(true);
            }}
          >
            执行
          </Button>
          <Button
            type="link"
            icon={<CopyOutlined />}
            loading={copyingCaseId === c.id}
            disabled={busy || (copyingCaseId != null && copyingCaseId !== c.id)}
            title={busy ? BUSY_TIP : undefined}
            onClick={() => void onCopyCase(c)}
          >
            复制
          </Button>
          <Popconfirm title="确认删除该用例？" onConfirm={() => void onDeleteCase(c)} disabled={busy}>
            <Button type="link" danger disabled={busy} title={busy ? BUSY_TIP : undefined}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <div className="page-card">
      <div className="toolbar toolbar-filters">
        <span style={{ fontWeight: 600 }}>接口名称：{interfaceName || `#${id}`}</span>
        <Space style={{ marginLeft: "auto" }}>
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索用例名"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            style={{ width: 240 }}
          />
          <Select
            allowClear
            placeholder="执行验证"
            value={verification || undefined}
            onChange={(value) => setVerification(value ?? "")}
            style={{ width: 140 }}
            options={[
              { value: "passed", label: "通过" },
              { value: "failed", label: "未通过" },
              { value: "unverified", label: "未验证" },
            ]}
          />
          <Button
            type="primary"
            icon={<PlusOutlined />}
            loading={generating}
            disabled={busy}
            title={busy ? BUSY_TIP : undefined}
            onClick={() => void onGenerate()}
          >
            生成用例
          </Button>
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={runningAll}
            disabled={busy || generating || cases.length === 0}
            title={busy ? BUSY_TIP : cases.length === 0 ? "没有可运行的用例" : undefined}
            onClick={() => void onRunAll()}
          >
            一键运行用例
          </Button>
        </Space>
      </div>

      {busy ? <Alert type="warning" showIcon message={BUSY_TIP} style={{ marginBottom: 12 }} /> : null}

      <Table<ApiTestCase>
        rowKey="id"
        size="middle"
        loading={loading}
        columns={columns}
        dataSource={filteredCases}
        pagination={{
          pageSize: 20,
          showSizeChanger: false,
          showTotal: (total) => `共 ${total} 条`,
        }}
        locale={{
          emptyText:
            keyword.trim() || verification ? "没有符合条件的用例" : "暂无用例，请点击右上角「生成用例」",
        }}
      />

      <Drawer
        title={
          runCase ? (
            <Space size={8}>
              <span>用例名：</span>
              {editingRunCaseName ? (
                <Input
                  value={runCaseName}
                  onChange={(event) => setRunCaseName(event.target.value)}
                  onPressEnter={(event) => event.currentTarget.blur()}
                  onBlur={() => void saveRunCaseName()}
                  disabled={runCaseNameSaving}
                  maxLength={128}
                  autoFocus
                  aria-label="用例名"
                  style={{ width: 240 }}
                />
              ) : (
                <>
                  <span>{runCase.name}</span>
                  <Button
                    type="text"
                    size="small"
                    icon={<EditOutlined />}
                    aria-label="编辑用例名"
                    title="编辑用例名"
                    onClick={() => {
                      setRunCaseName(runCase.name);
                      setEditingRunCaseName(true);
                    }}
                  />
                </>
              )}
            </Space>
          ) : (
            "用例名"
          )
        }
        open={runOpen}
        onClose={() => setRunOpen(false)}
        width={820}
        destroyOnClose
      >
        {runCase ? (
          <RequestTester
            key={runCase.id}
            initial={runCaseConfig(runCase)}
            defaultMethod={interfaceMethod || "GET"}
            defaultUrl={interfaceUrl}
            assertions={runCase.assertions}
            caseId={runCase.id}
            caseName={runCase.name}
            interfaceId={id}
            updatedAtToken={runCase.updated_at_token}
            onCaseUpdated={(updated) => {
              setRunCase(updated);
              setCases((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
            }}
          />
        ) : null}
      </Drawer>
    </div>
  );
}
