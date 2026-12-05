import { useEffect, useState } from "react";
import { Button, Card, Checkbox, Form, Input, Space, Tree, Typography, message } from "antd";
import { EyeInvisibleOutlined, EyeOutlined } from "@ant-design/icons";
import { Navigate } from "react-router-dom";
import {
  fetchRuntimeSecret,
  fetchRoleModuleVisibility,
  fetchRuntimeSettings,
  updateDingTalkSettings,
  updateRoleModuleVisibility,
  type RoleModuleVisibility,
  type RuntimeSettings,
} from "../api";
import { useAuth } from "../auth";
import ModelSettingsCard from "./ModelSettingsCard";

interface DingTalkFormValues {
  public_base_url: string;
  webhook?: string;
}

const SECRET_MASK = "••••••••••••••••";

export default function SettingsPage({ section = "modules" }: { section?: "modules" | "model" | "notifications" }) {
  const { user } = useAuth();
  const [data, setData] = useState<RoleModuleVisibility | null>(null);
  const [runtime, setRuntime] = useState<RuntimeSettings | null>(null);
  const [modules, setModules] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [savingDingTalk, setSavingDingTalk] = useState(false);
  const [clearWebhook, setClearWebhook] = useState(false);
  const [webhookVisible, setWebhookVisible] = useState(false);
  const [loadingWebhook, setLoadingWebhook] = useState(false);
  const [dingTalkForm] = Form.useForm<DingTalkFormValues>();

  useEffect(() => {
    if (user?.role !== "admin") return;

    let active = true;
    const load = async () => {
      if (section === "modules") {
        const result = await fetchRoleModuleVisibility();
        if (!active) return;
        setData(result); setModules(result.roles.user);
      } else {
        const runtimeResult = await fetchRuntimeSettings();
        if (!active) return;
        setRuntime(runtimeResult);
        if (section === "notifications") dingTalkForm.setFieldsValue({
          public_base_url: runtimeResult.dingtalk.public_base_url,
          webhook: runtimeResult.dingtalk.webhook_configured ? SECRET_MASK : undefined,
        });
      }
    };
    void load().catch((error: unknown) => {
        if (!active) return;
        message.error(error instanceof Error ? error.message : "加载设置失败");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [dingTalkForm, section, user?.role]);

  if (user?.role !== "admin") return <Navigate to="/dashboard" replace />;

  const save = async () => {
    if (!data) return;
    setSaving(true);
    try {
      const result = await updateRoleModuleVisibility("user", modules);
      setData({ ...data, roles: { user: result.modules } });
      setModules(result.modules);
      message.success("模块显示设置已保存");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存模块设置失败");
    } finally {
      setSaving(false);
    }
  };

  const treeData = data?.available_modules.map(({ key, label, children }) => ({ key, title: label,
    ...(children ? { children: children.map(child => ({ key: child.key, title: child.label })) } : {}),
  })) ?? [];
  const parents = new Set(data?.available_modules.filter(item => item.children?.length).map(item => item.key));
  const saveDingTalk = async (values: DingTalkFormValues) => {
    setSavingDingTalk(true);
    try {
      const result = await updateDingTalkSettings({
        public_base_url: values.public_base_url.trim(),
        webhook: values.webhook && values.webhook !== SECRET_MASK ? values.webhook.trim() || undefined : undefined,
        clear_webhook: clearWebhook,
      });
      setRuntime((current) => current ? { ...current, dingtalk: result.dingtalk } : current);
      setClearWebhook(false);
      dingTalkForm.setFieldValue("webhook", result.dingtalk.webhook_configured ? SECRET_MASK : undefined);
      setWebhookVisible(false);
      message.success("钉钉通知配置已保存");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存钉钉配置失败");
    } finally {
      setSavingDingTalk(false);
    }
  };

  const toggleWebhookVisibility = async () => {
    if (webhookVisible) {
      setWebhookVisible(false);
      if (runtime?.dingtalk.webhook_configured) dingTalkForm.setFieldValue("webhook", SECRET_MASK);
      return;
    }
    if (dingTalkForm.getFieldValue("webhook") && dingTalkForm.getFieldValue("webhook") !== SECRET_MASK) {
      setWebhookVisible(true);
      return;
    }
    if (!runtime?.dingtalk.webhook_configured) {
      setWebhookVisible(true);
      return;
    }
    setLoadingWebhook(true);
    try {
      const { secret } = await fetchRuntimeSecret("dingtalk");
      dingTalkForm.setFieldValue("webhook", secret);
      setWebhookVisible(true);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "读取钉钉 Webhook 失败");
    } finally {
      setLoadingWebhook(false);
    }
  };

  return (
    <div className="page-card">
      <Space direction="vertical" size={20} style={{ width: "100%" }}>
        {section === "modules" ? <Card loading={loading}>
          {data ? (
            <Space direction="vertical" size={20} style={{ width: "100%" }}>
              <Typography.Text strong>普通用户展示模块</Typography.Text>
              <Typography.Text type="secondary">勾选大模块可选择全部子模块，也可单独选择需要展示的子模块。</Typography.Text>
              <Tree checkable defaultExpandAll blockNode treeData={treeData}
                checkedKeys={modules.filter(key => !parents.has(key))}
                onCheck={keys => setModules((Array.isArray(keys) ? keys : keys.checked).map(String))}
                style={{ background: "transparent", maxWidth: 650 }} />
              <div>
                <Button type="primary" loading={saving} onClick={() => void save()}>
                  保存设置
                </Button>
              </div>
            </Space>
          ) : null}
        </Card> : null}
        {section === "model" && (runtime ? <>
          <ModelSettingsCard kind="model" saved={runtime.model}
            onSaved={model => setRuntime(current => current && { ...current, model })} />
          <ModelSettingsCard kind="text_model" saved={runtime.text_model}
            onSaved={text_model => setRuntime(current => current && { ...current, text_model })} />
        </> : <Card loading={loading} />)}
        {section === "notifications" ? <Card loading={loading}>
          {runtime ? (
            <Form form={dingTalkForm} layout="vertical" onFinish={saveDingTalk}>
              <Form.Item
                label="钉钉机器人 Webhook"
                name="webhook"
                extra={runtime.dingtalk.webhook_configured ? "已配置；留空保持不变" : "用于推送定时巡检通知"}
              >
                <Input
                  type={webhookVisible ? "text" : "password"}
                  autoComplete="new-password"
                  placeholder="https://oapi.dingtalk.com/robot/send?access_token=..."
                  disabled={clearWebhook}
                  suffix={(
                    <Button
                      type="text"
                      size="small"
                      aria-label={webhookVisible ? "隐藏钉钉 Webhook" : "查看钉钉 Webhook"}
                      icon={webhookVisible ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                      loading={loadingWebhook}
                      disabled={clearWebhook}
                      onClick={() => void toggleWebhookVisibility()}
                    />
                  )}
                />
              </Form.Item>
              <Form.Item
                label="平台访问地址"
                name="public_base_url"
                extra="通知中的报告链接使用此地址"
                rules={[{ required: true, message: "请输入平台访问地址" }, { type: "url", message: "请输入有效的 URL" }]}
              >
                <Input placeholder="https://autotest.example.com" />
              </Form.Item>
              <Checkbox checked={clearWebhook} onChange={(event) => setClearWebhook(event.target.checked)}>
                清除已保存的 Webhook
              </Checkbox>
              <div style={{ marginTop: 16 }}>
                <Button type="primary" htmlType="submit" loading={savingDingTalk}>
                  保存钉钉配置
                </Button>
              </div>
            </Form>
          ) : null}
        </Card> : null}
      </Space>
    </div>
  );
}
