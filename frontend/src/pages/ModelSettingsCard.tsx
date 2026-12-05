import { useEffect, useState } from "react";
import { Alert, Button, Card, Checkbox, Form, Input, Select, Space, Typography, message } from "antd";
import { EyeInvisibleOutlined, EyeOutlined } from "@ant-design/icons";
import {
  fetchRuntimeSecret, testModelSettings, updateModelSettings,
  type ModelConnectionResult, type ModelKind, type ModelProvider, type ModelSettings,
} from "../api";

interface ModelFormValues {
  provider: ModelProvider;
  base_url: string;
  model: string;
  api_key?: string;
}

const SECRET_MASK = "••••••••••••••••";

export default function ModelSettingsCard({ kind, saved, onSaved }: {
  kind: ModelKind;
  saved: ModelSettings | null;
  onSaved: (model: ModelSettings) => void;
}) {
  const textOnly = kind === "text_model";
  const localModel = textOnly ? "qwen3-4b-instruct-2507" : "minicpm-v-4.6";
  const [modelForm] = Form.useForm<ModelFormValues>();
  const [savingModel, setSavingModel] = useState(false);
  const [testingModel, setTestingModel] = useState(false);
  const [connectionResult, setConnectionResult] = useState<ModelConnectionResult>();
  const [clearApiKey, setClearApiKey] = useState(false);
  const [apiKeyVisible, setApiKeyVisible] = useState(false);
  const [loadingApiKey, setLoadingApiKey] = useState(false);
  const [provider, setProvider] = useState<ModelProvider>(saved?.provider ?? "local");
  const [reuseSavedKey, setReuseSavedKey] = useState(true);

  useEffect(() => {
    modelForm.setFieldsValue({
      provider: saved?.provider ?? "local",
      base_url: saved?.base_url ?? "http://host.docker.internal:1234/v1",
      model: saved?.model ?? localModel,
      api_key: saved?.api_key_configured ? SECRET_MASK : undefined,
    });
    setProvider(saved?.provider ?? "local");
  }, [localModel, modelForm, saved]);

  const chooseProvider = (value: ModelProvider) => {
    setProvider(value); setReuseSavedKey(false); setClearApiKey(false); setApiKeyVisible(false);
    const defaults = {
      local: { base_url: "http://host.docker.internal:1234/v1", model: localModel },
      deepseek: { base_url: "https://api.deepseek.com", model: "deepseek-flash" },
      qwen: { base_url: "", model: "qwen-plus" },
      custom: { base_url: "", model: "" },
    }[value];
    modelForm.setFieldsValue({ provider: value, ...defaults, api_key: undefined });
  };
  const modelPayload = (values: ModelFormValues) => ({
    provider: values.provider,
    base_url: values.base_url.trim(),
    model: values.model.trim(),
    api_key: values.api_key && values.api_key !== SECRET_MASK ? values.api_key.trim() || undefined : undefined,
    clear_api_key: clearApiKey,
  });

  const testConnection = async () => {
    setConnectionResult(undefined);
    const values = await modelForm.validateFields().catch(() => undefined);
    if (!values) return;
    setTestingModel(true);
    try {
      setConnectionResult(await testModelSettings(modelPayload(values), kind));
    } catch (error) {
      setConnectionResult({ ok: false, message: error instanceof Error ? error.message : "测试连接失败", elapsed_ms: 0 });
    } finally {
      setTestingModel(false);
    }
  };

  const saveModel = async (values: ModelFormValues) => {
    if (testingModel) return;
    setSavingModel(true);
    setConnectionResult(undefined);
    try {
      const result = await updateModelSettings(modelPayload(values), kind);
      onSaved(result.model);
      setProvider(result.model.provider); setReuseSavedKey(true);
      setClearApiKey(false);
      modelForm.setFieldValue("api_key", result.model.api_key_configured ? SECRET_MASK : undefined);
      setApiKeyVisible(false);
      message.success(textOnly ? "文本模型已保存" : "多模态模型已保存并应用");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存模型配置失败");
    } finally {
      setSavingModel(false);
    }
  };

  const toggleApiKeyVisibility = async () => {
    if (apiKeyVisible) {
      setApiKeyVisible(false);
      if (saved?.api_key_configured) modelForm.setFieldValue("api_key", SECRET_MASK);
      return;
    }
    if (modelForm.getFieldValue("api_key") && modelForm.getFieldValue("api_key") !== SECRET_MASK) {
      setApiKeyVisible(true);
      return;
    }
    if (!saved?.api_key_configured) {
      setApiKeyVisible(true);
      return;
    }
    setLoadingApiKey(true);
    try {
      const { secret } = await fetchRuntimeSecret(kind);
      modelForm.setFieldValue("api_key", secret);
      setApiKeyVisible(true);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "读取 API 密钥失败");
    } finally {
      setLoadingApiKey(false);
    }
  };

  return <Card title={textOnly ? "文本模型" : "多模态模型"}>
    <Typography.Paragraph type="secondary">{textOnly
      ? "代码审查、需求审查、用例生成和智能测试中的纯文本请求优先使用此模型。"
      : "设计图与截图对比、智能测试中的图像请求使用此模型。"}</Typography.Paragraph>
    <Form name={kind} form={modelForm} layout="vertical" disabled={savingModel || testingModel}
      onFinish={saveModel} onValuesChange={(changed, values) => {
      setConnectionResult(undefined);
      if ("base_url" in changed && saved) {
        let same = false;
        try { same = new URL(values.base_url).origin === new URL(saved.base_url).origin; } catch { /* Wait for a complete URL. */ }
        if (!same) { setReuseSavedKey(false); setApiKeyVisible(false); modelForm.setFieldValue("api_key", undefined); }
        else setReuseSavedKey(true);
      }
    }}>
      <Alert
        type="warning"
        showIcon
        style={{ marginBottom: 16 }}
        message="保存模型配置会重启智能测试服务，正在进行的对话可能中断。"
      />
      <Form.Item label="模型服务" name="provider" rules={[{ required: true }]}>
        <Select onChange={chooseProvider} options={[
          { value: "local", label: "本地模型（LM Studio / Ollama 等）" },
          { value: "deepseek", label: "DeepSeek 官方在线" },
          { value: "qwen", label: "Qwen / 阿里云百炼在线" },
          { value: "custom", label: "其他 OpenAI 兼容服务（在线 / 本地）" },
        ]} />
      </Form.Item>
      <Form.Item
        label="服务 URL（OpenAI 兼容）"
        name="base_url"
        extra={provider === "qwen" ? "请填写百炼控制台提供的 OpenAI 兼容地址，地域及业务空间不同，地址可能不同。" : provider === "local" ? "本地 Docker 可使用 host.docker.internal 访问宿主机模型服务。" : "填写该服务的 API 基础地址。"}
        rules={[{ required: true, message: "请输入模型 API 地址" }, { validator: (_, value) => {
          try { if (!["http:", "https:"].includes(new URL(value).protocol)) throw new Error(); return Promise.resolve(); }
          catch { return Promise.reject(new Error("请输入有效的 HTTP 或 HTTPS 地址")); }
        } }]}
      >
        <Input placeholder={provider === "deepseek" ? "https://api.deepseek.com" : provider === "qwen" ? "粘贴百炼控制台的 OpenAI 兼容 URL" : "http://host.docker.internal:1234/v1"} />
      </Form.Item>
      <Form.Item
        label="模型名称"
        name="model"
        rules={[{ required: true, whitespace: true, message: "请输入模型名称" }]}
      >
        <Input placeholder={provider === "deepseek" ? "deepseek-flash / deepseek-v4-pro" : provider === "qwen" ? "例如 qwen-plus，按平台实际模型名称填写" : localModel} />
      </Form.Item>
      <Form.Item
        label={`API Key${saved?.api_key_configured && reuseSavedKey ? "（已配置；留空保持不变）" : provider === "local" ? "（服务未启用认证时可留空）" : ""}`}
        name="api_key"
        rules={[{ validator: (_, value) => {
          if (["deepseek", "qwen"].includes(provider) && (!value || value === SECRET_MASK) && !(reuseSavedKey && saved?.api_key_configured && !clearApiKey)) return Promise.reject(new Error("请输入该模型服务的 API Key"));
          if (["deepseek", "qwen"].includes(provider) && clearApiKey) return Promise.reject(new Error("在线服务需要 API Key"));
          return Promise.resolve();
        } }]}
      >
        <Input
          type={apiKeyVisible ? "text" : "password"}
          autoComplete="new-password"
          placeholder="输入新的 API 密钥"
          disabled={clearApiKey}
          suffix={(
            <Button
              type="text"
              size="small"
              aria-label={apiKeyVisible ? "隐藏 API 密钥" : "查看 API 密钥"}
              icon={apiKeyVisible ? <EyeInvisibleOutlined /> : <EyeOutlined />}
              loading={loadingApiKey}
              disabled={clearApiKey || (!reuseSavedKey && !modelForm.getFieldValue("api_key"))}
              onClick={() => void toggleApiKeyVisibility()}
            />
          )}
        />
      </Form.Item>
      <Checkbox checked={clearApiKey} onChange={(event) => {
        setClearApiKey(event.target.checked);
        setConnectionResult(undefined);
      }}>
        清除已保存的 API 密钥
      </Checkbox>
      <Space wrap style={{ marginTop: 20 }}>
        <Button type="primary" htmlType="submit" loading={savingModel} disabled={testingModel || loadingApiKey}>
          {textOnly ? "保存文本模型" : "保存并应用多模态模型"}
        </Button>
        <Button htmlType="button" loading={testingModel} disabled={savingModel || loadingApiKey}
          onClick={() => void testConnection()}>测试连接</Button>
      </Space>
      {connectionResult && <Alert type={connectionResult.ok ? "success" : "error"} showIcon
        message={connectionResult.message}
        description={connectionResult.elapsed_ms > 0 ? `耗时 ${connectionResult.elapsed_ms} ms` : undefined}
        style={{ marginTop: 12 }} />}
    </Form>
  </Card>;
}
