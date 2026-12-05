import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Checkbox, Form, Input, Popconfirm, Space, Tag, Typography, message } from "antd";
import { EyeInvisibleOutlined, EyeOutlined, LinkOutlined, ReloadOutlined, SaveOutlined } from "@ant-design/icons";
import { Navigate, Link } from "react-router-dom";
import { fetchGitLabSettings, fetchGitLabToken, saveGitLabSettings, testGitLabSettings } from "../api";
import { useAuth } from "../auth";
import type { GitLabSettings, GitLabSettingsInput } from "../types";

interface FormValues {
  base_url?: string;
  projects?: string;
  allow_token_projects?: boolean;
  access_token?: string;
}

export default function GitLabSettingsPage() {
  const { user } = useAuth();
  const [form] = Form.useForm<FormValues>();
  const [saved, setSaved] = useState<GitLabSettings>();
  const [busy, setBusy] = useState<"save" | "test" | "clear" | "reveal">();
  const [tokenVisible, setTokenVisible] = useState(false);
  const [revealedToken, setRevealedToken] = useState("");
  const [loadError, setLoadError] = useState("");
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; message: string }>();
  const [revision, reload] = useState(0);
  const tokenInput = Form.useWatch("access_token", form);
  const projectInput = Form.useWatch("projects", form);
  const allowTokenProjects = Form.useWatch("allow_token_projects", form);

  const applySettings = useCallback((data: GitLabSettings) => {
    setSaved(data);
    setTokenVisible(false);
    setRevealedToken("");
    form.setFieldsValue({
      base_url: data.base_url,
      projects: data.projects.join("\n"),
      allow_token_projects: data.allow_token_projects,
      access_token: "",
    });
  }, [form]);

  useEffect(() => {
    if (user?.role !== "admin") return;
    const controller = new AbortController();
    setLoadError("");
    void fetchGitLabSettings(controller.signal).then(data => {
      if (controller.signal.aborted) return;
      applySettings(data);
    }).catch(error => {
      if (!controller.signal.aborted) setLoadError((error as Error).message);
    });
    return () => controller.abort();
  }, [applySettings, revision, user?.role]);

  if (user?.role !== "admin") return <Navigate to="/dashboard" replace />;

  function payload(values: FormValues): GitLabSettingsInput {
    const token = values.access_token?.trim();
    return {
      base_url: values.base_url?.trim(),
      projects: values.projects?.split(/[\r\n,]+/).map(item => item.trim()).filter(Boolean),
      allow_token_projects: values.allow_token_projects,
      access_token: token && token !== revealedToken ? token : undefined,
    };
  }

  async function save(values: GitLabSettingsInput, clearing = false) {
    setBusy(clearing ? "clear" : "save");
    setFeedback(undefined);
    try {
      const data = await saveGitLabSettings(values);
      applySettings(data);
      message.success(clearing ? "GitLab 令牌已清除" : "GitLab 配置已保存");
    } catch (error) {
      setFeedback({ type: "error", message: (error as Error).message });
    } finally {
      setBusy(undefined);
    }
  }

  async function verify() {
    const values = await form.validateFields().catch(() => undefined);
    if (!values) return;
    setBusy("test");
    setFeedback(undefined);
    try {
      await testGitLabSettings(payload(values));
      setFeedback({ type: "success", message: "GitLab API 可访问，令牌有效" });
    } catch (error) {
      setFeedback({ type: "error", message: (error as Error).message });
    } finally {
      setBusy(undefined);
    }
  }

  async function toggleToken() {
    const current = form.getFieldValue("access_token");
    if (tokenVisible) {
      if (current?.trim() === revealedToken) form.setFieldValue("access_token", "");
      setRevealedToken("");
      setTokenVisible(false);
      return;
    }
    if (!current?.trim() && saved?.token_configured) {
      setBusy("reveal");
      setFeedback(undefined);
      try {
        const { secret } = await fetchGitLabToken();
        setRevealedToken(secret);
        form.setFieldValue("access_token", secret);
      } catch (error) {
        setFeedback({ type: "error", message: (error as Error).message });
        return;
      } finally {
        setBusy(undefined);
      }
    }
    setTokenVisible(true);
  }

  return <div className="page-card">
    <Card title="GitLab 连接配置" loading={!saved && !loadError} extra={<Link to="/code-reviews">前往代码审查</Link>}>
      {loadError ? <Alert type="error" showIcon message={loadError}
        action={<Button icon={<ReloadOutlined />} onClick={() => reload(value => value + 1)}>重试</Button>} /> :
        <Form form={form} layout="vertical" disabled={!!busy} style={{ maxWidth: 650 }}
          onValuesChange={() => setFeedback(undefined)} onFinish={values => void save(payload(values))}>
          {saved && <Typography.Paragraph type="secondary">
            当前生效的实例 {saved.effective_base_url || "未配置"}
            <br />
            当前审查范围 {saved.effective_projects === null
              ? "令牌可访问的所有项目" : saved.effective_projects?.join("、") || "未配置"}
          </Typography.Paragraph>}
          <Form.Item label="GitLab 实例地址（选填）" name="base_url"
            extra={saved?.default_base_url ? `留空使用平台默认地址 ${saved.default_base_url}` : "可使用部署端配置的默认地址。"}>
            <Input placeholder={saved?.default_base_url || "https://gitlab.example.com"} maxLength={500} />
          </Form.Item>
          <Form.Item label="允许审查的项目或群组（选填）" name="projects"
            extra="每行填写一个项目或群组。留空时，使用平台默认实例对应的项目范围。">
            <Input.TextArea rows={4} disabled={!!busy || allowTokenProjects}
              placeholder={saved?.default_projects?.join("\n") || "group/project\ngroup/*"} />
          </Form.Item>
          <Form.Item name="allow_token_projects" valuePropName="checked"
            extra="开启后，有代码审查、安全检查或性能检查权限的用户可提交令牌能够读取的仓库。">
            <Checkbox disabled={!!busy || !!projectInput?.trim()}>允许审查令牌可访问的所有项目</Checkbox>
          </Form.Item>
          <Form.Item label={<Space>GitLab 访问令牌{saved?.token_configured && <Tag color="success">已配置</Tag>}</Space>}
            name="access_token" extra={saved?.token_configured ? "点击眼睛查看已保存令牌。留空保留，输入新令牌可替换。"
              : "填写具有 read_api 和 read_repository 权限的令牌。"}>
            <Input type={tokenVisible ? "text" : "password"} autoComplete="new-password" maxLength={512}
              placeholder={saved?.token_configured ? "••••••••" : "粘贴个人、项目或群组访问令牌"}
              suffix={<span hidden={!saved?.token_configured && !tokenInput}><Button type="text" size="small"
                aria-label={tokenVisible ? "隐藏明文" : "查看明文"} title={tokenVisible ? "隐藏明文" : "查看明文"}
                icon={tokenVisible ? <EyeOutlined /> : <EyeInvisibleOutlined />} loading={busy === "reveal"}
                onClick={() => void toggleToken()} /></span>} />
          </Form.Item>
          <Space wrap>
            <Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={busy === "save"}>保存配置</Button>
            <Button icon={<LinkOutlined />} onClick={() => void verify()} loading={busy === "test"}>验证令牌</Button>
            {saved?.token_configured && <Popconfirm title="清除已保存的 GitLab 令牌？" okText="清除" cancelText="取消"
              onConfirm={() => save({ base_url: saved.base_url, projects: saved.projects,
                allow_token_projects: saved.allow_token_projects, clear_token: true }, true)}>
              <Button danger loading={busy === "clear"}>清除令牌</Button>
            </Popconfirm>}
          </Space>
          {feedback && <Alert {...feedback} showIcon style={{ marginTop: 16 }} />}
        </Form>}
    </Card>
  </div>;
}
