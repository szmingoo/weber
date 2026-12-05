import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Form, Input, Popconfirm, Space, Tag, Typography, message } from "antd";
import { DeleteOutlined, DiffOutlined, EyeInvisibleOutlined, EyeOutlined, LinkOutlined, ReloadOutlined, SaveOutlined } from "@ant-design/icons";
import { Navigate, useNavigate } from "react-router-dom";
import { fetchFigmaSettings, fetchRuntimeSecret, testFigmaSettings, updateFigmaSettings, type FigmaConnectionResult, type FigmaSettings } from "../api";
import { useAuth } from "../auth";

interface FigmaForm { access_token?: string; figma_url?: string }

export default function FigmaSettingsPage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [form] = Form.useForm<FigmaForm>();
  const token = Form.useWatch("access_token", form) || "";
  const figmaUrl = Form.useWatch("figma_url", form) || "";
  const [saved, setSaved] = useState<FigmaSettings | null>(null);
  const [savedToken, setSavedToken] = useState("");
  const [tokenVisible, setTokenVisible] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [version, setVersion] = useState(0);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [testResult, setTestResult] = useState<FigmaConnectionResult | null>(null);
  const [testError, setTestError] = useState("");
  const busy = useRef(false);
  const hasUnsavedToken = Boolean(token.trim() && token.trim() !== savedToken);

  useEffect(() => {
    if (user?.role !== "admin") return;
    const controller = new AbortController();
    setLoading(true); setLoadError("");
    void fetchFigmaSettings(controller.signal).then(async result => {
      const storedToken = result.figma.access_token_configured ? (await fetchRuntimeSecret("figma", controller.signal)).secret : "";
      if (!controller.signal.aborted) {
        setSaved(result.figma);
        setSavedToken(storedToken);
        setTokenVisible(false);
        form.setFieldsValue({ access_token: storedToken, figma_url: result.figma.figma_url || "" });
      }
    }).catch(error => {
      if (!controller.signal.aborted) setLoadError((error as Error).message);
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [user?.role, version, form]);

  if (user?.role !== "admin") return <Navigate to="/dashboard" replace />;

  const resetTest = () => { setTestError(""); setTestResult(null); };
  const save = async (values: FigmaForm) => {
    if (busy.current) return;
    busy.current = true; setSaving(true);
    try {
      const submittedToken = values.access_token?.trim() || "";
      const submittedUrl = values.figma_url?.trim() || "";
      const result = await updateFigmaSettings({ access_token: submittedToken && submittedToken !== savedToken ? submittedToken : undefined, figma_url: submittedUrl });
      setSaved(result.figma);
      form.setFieldValue("figma_url", submittedUrl);
      const currentToken = submittedToken || savedToken;
      setSavedToken(currentToken);
      form.setFieldValue("access_token", currentToken);
      setTokenVisible(false);
      resetTest(); message.success("Figma 配置已保存并生效");
    } catch (error) { message.error((error as Error).message); }
    finally { busy.current = false; setSaving(false); }
  };
  const test = async () => {
    if (busy.current) return;
    try { await form.validateFields(["access_token", "figma_url"]); }
    catch { return; }
    busy.current = true; setTesting(true); resetTest();
    try {
      const values = form.getFieldsValue();
      const candidateToken = values.access_token?.trim() || "";
      setTestResult(await testFigmaSettings({ access_token: candidateToken && candidateToken !== savedToken ? candidateToken : undefined, figma_url: values.figma_url?.trim() || "" }));
    } catch (error) { setTestError((error as Error).message); }
    finally { busy.current = false; setTesting(false); }
  };
  const clear = async () => {
    if (busy.current) return;
    busy.current = true; setClearing(true);
    try {
      const result = await updateFigmaSettings({ clear_access_token: true });
      setSaved(result.figma); setSavedToken(""); setTokenVisible(false); form.setFieldValue("access_token", ""); resetTest();
      message.success("Figma 配置已清除");
    } catch (error) { message.error((error as Error).message); }
    finally { busy.current = false; setClearing(false); }
  };

  return <div className="page-card">
    <Card loading={loading} title="Figma 连接配置" extra={<Button icon={<DiffOutlined />} onClick={() => navigate("/design-comparison")}>前往UI对比测试</Button>}>
      {loadError ? <Alert type="error" showIcon message="读取 Figma 配置失败" description={loadError} action={<Button icon={<ReloadOutlined />} onClick={() => setVersion(v => v + 1)}>重试</Button>} /> : saved ? <div style={{ maxWidth: 760 }}>
        <Space wrap style={{ marginBottom: 12 }}><Typography.Text strong>配置状态</Typography.Text><Tag color={saved.access_token_configured ? "success" : "default"}>{saved.access_token_configured ? "已配置" : "未配置"}</Tag>{saved.source === "environment" ? <Tag>来自环境变量</Tag> : null}{hasUnsavedToken ? <Tag color="warning">新令牌尚未保存</Tag> : null}</Space>
        <Typography.Paragraph type="secondary">配置后，UI对比测试可自动读取 Figma 画板。保存后立即生效，无需重启服务。</Typography.Paragraph>
        <Form form={form} layout="vertical" initialValues={{ access_token: "", figma_url: "" }} onFinish={save} onValuesChange={resetTest} disabled={saving || testing || clearing} style={{ marginTop: 26 }}>
          <Form.Item name="access_token" label="Figma 访问令牌（Personal Access Token）"
            extra={saved.access_token_configured ? "访问令牌已保存，刷新后默认以掩码显示。点击眼睛查看明文；直接输入新令牌并保存即可更新，留空则保留当前令牌。" : "创建具有 file_content:read 权限的 Figma 个人访问令牌，所属账号需要能访问目标文件。"}
            rules={[{ validator: (_, value: string | undefined) => {
              if (!value?.trim() && !saved.access_token_configured) return Promise.reject(new Error("请输入 Figma 访问令牌"));
              if (value?.trim() && (value.trim().length > 4096 || /[^\x21-\x7e]/.test(value.trim()))) return Promise.reject(new Error("令牌格式无效，请粘贴完整的访问令牌"));
              return Promise.resolve();
            } }]}>
            <Input.Password autoComplete="new-password" placeholder="粘贴 Figma 访问令牌" maxLength={4096}
              visibilityToggle={{ visible: tokenVisible, onVisibleChange: setTokenVisible }}
              iconRender={visible => visible ? <EyeOutlined title="隐藏明文" aria-label="隐藏明文" /> : <EyeInvisibleOutlined title="查看明文" aria-label="查看明文" />} />
          </Form.Item>
          <Form.Item name="figma_url" label="用于验证的画板链接（选填）" extra="选中 Figma 画板后复制链接，用于检查读取权限。点击保存配置会一并保存此链接，重新打开页面可继续验证。"
            rules={[{ validator: (_, value: string | undefined) => {
              if (!value?.trim()) return Promise.resolve();
              try {
                const url = new URL(value.trim());
                if (url.protocol !== "https:" || !["www.figma.com", "figma.com"].includes(url.hostname) || url.username || url.password
                  || (url.port && url.port !== "443") || !/^\/(design|file|proto)\/[a-z0-9]+(?:\/|$)/i.test(url.pathname) || !/^\d+[-:]\d+$/.test(url.searchParams.get("node-id") || "")) throw new Error();
                return Promise.resolve();
              } catch { return Promise.reject(new Error("请输入包含 node-id 的有效 Figma 画板链接")); }
            } }]}>
            <Input prefix={<LinkOutlined />} placeholder="https://www.figma.com/design/…?node-id=…" maxLength={2048} />
          </Form.Item>
          <Space wrap style={{ marginTop: 8 }}><Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={saving}>保存配置</Button>
            <Button icon={<LinkOutlined />} loading={testing} disabled={!figmaUrl.trim() || (!token.trim() && !saved.access_token_configured)} onClick={() => void test()}>验证画板访问</Button>
            {saved.access_token_configured ? <Popconfirm title="清除 Figma 配置？" description="清除后需重新配置，才能读取 Figma 画板。" okText="清除" cancelText="取消" onConfirm={clear} disabled={saving || testing || clearing}>
              <Button danger icon={<DeleteOutlined />} loading={clearing}>清除令牌</Button>
            </Popconfirm> : null}
          </Space>
          {testResult ? <Alert style={{ marginTop: 20 }} type="success" showIcon message={testResult.message} description={<>{testResult.frame_name}{hasUnsavedToken ? "。本次使用新输入的令牌，保存后可用于UI对比测试。" : "。当前配置可读取该画板。"}</>} /> : null}
          {testError ? <Alert style={{ marginTop: 20 }} type="error" showIcon message="验证未通过" description={testError} /> : null}
        </Form>
      </div> : null}
    </Card>
  </div>;
}
