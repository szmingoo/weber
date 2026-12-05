import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Form, Input, Spin, Typography, message } from "antd";
import { LockOutlined, LoginOutlined, SafetyCertificateOutlined, UserOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";

interface DshLoginValues {
  username: string;
  password: string;
}

/** 平台管理员专用入口：用平台账号登录后，自动附带 DSH token 跳转进基座。 */
export default function DshLoginPage() {
  const [checking, setChecking] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  // 拿带 token 的 DSH 地址并跳转。token 由 DSH 进程启动时生成，会话接口会返回最新值。
  const enterDsh = useCallback(async () => {
    const response = await fetch("/api/harness/session", { credentials: "include", cache: "no-store" });
    const data = await response.json().catch(() => ({})) as { url?: string; detail?: string };
    if (!response.ok || !data.url) {
      throw new Error(data.detail || "智能测试基座还没就绪，请稍后重试");
    }
    window.location.assign(data.url);
  }, []);

  // 已经在平台登录且是管理员时，直接进 DSH，不用再输一次密码。
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const response = await fetch("/api/auth/me", { credentials: "include" });
        if (response.ok) {
          const user = await response.json() as { role?: string };
          if (!cancelled && user.role === "admin") {
            await enterDsh();
            return;
          }
        }
      } catch {
        // 未登录或网络异常时展示登录表单
      } finally {
        if (!cancelled) setChecking(false);
      }
    })();
    return () => { cancelled = true; };
  }, [enterDsh]);

  const submit = async (values: DshLoginValues) => {
    setSubmitting(true);
    setError("");
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: values.username.trim(), password: values.password }),
      });
      const data = await response.json().catch(() => ({})) as { role?: string; detail?: string };
      if (!response.ok) throw new Error(data.detail || "登录失败，请检查账号和密码");
      if (data.role !== "admin") {
        await fetch("/api/auth/logout", { method: "POST", credentials: "include" }).catch(() => undefined);
        throw new Error("仅平台管理员（admin）账号可以进入智能测试基座");
      }
      message.success("登录成功，正在进入智能测试基座…");
      await enterDsh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "登录失败，请稍后重试");
    } finally {
      setSubmitting(false);
    }
  };

  if (checking) {
    return (
      <main className="auth-page">
        <div className="dsh-login-checking" role="status">
          <Spin size="large" />
          <Typography.Text>正在检查登录状态…</Typography.Text>
        </div>
      </main>
    );
  }

  return (
    <main className="auth-page">
      <div className="auth-orbit auth-orbit-one" />
      <div className="auth-orbit auth-orbit-two" />
      <Card className="auth-card" bordered={false}>
        <div className="auth-brand-mark"><SafetyCertificateOutlined /></div>
        <div className="auth-kicker">智能测试基座 · DSH</div>
        <h1>管理员登录</h1>
        <Typography.Paragraph type="secondary" className="dsh-login-tip">
          使用平台管理员账号登录，登录后将自动附带访问令牌进入 DSH，无需手动拼接 token。
        </Typography.Paragraph>
        {error ? <Alert className="auth-alert" type="error" showIcon message={error} /> : null}
        <Form layout="vertical" requiredMark={false} onFinish={submit} size="large">
          <Form.Item label="账号" name="username" rules={[{ required: true, whitespace: true, message: "请输入管理员账号" }]}>
            <Input prefix={<UserOutlined />} placeholder="admin" autoComplete="username" maxLength={128} />
          </Form.Item>
          <Form.Item label="密码" name="password" rules={[{ required: true, message: "请输入密码" }]}>
            <Input.Password prefix={<LockOutlined />} placeholder="请输入密码" autoComplete="current-password" />
          </Form.Item>
          <Button type="primary" htmlType="submit" block icon={<LoginOutlined />} loading={submitting}>
            登录并进入 DSH
          </Button>
        </Form>
        <div className="auth-switch">
          <Link to="/login">返回平台登录</Link>
        </div>
      </Card>
    </main>
  );
}
