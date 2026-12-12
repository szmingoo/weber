import { createContext, useCallback, useContext, useEffect, useMemo, useState, type PropsWithChildren } from "react";
import { Alert, Button, Card, Form, Input, Spin, message } from "antd";
import { LockOutlined, LoginOutlined, MobileOutlined, UserOutlined } from "@ant-design/icons";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";

export interface AuthUser {
  username: string;
  display_name?: string | null;
  role: "admin" | "user";
  modules: string[];
}

interface AuthContextValue {
  user: AuthUser | null;
  loading: boolean;
  refresh: () => Promise<void>;
  login: (username: string, password: string) => Promise<void>;
  register: (phone: string, username: string, password: string) => Promise<void>;
  resetPassword: (phone: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function normalizeUser(value: unknown): AuthUser | null {
  const raw = (value && typeof value === "object" && "user" in value
    ? (value as { user?: unknown }).user
    : value) as Record<string, unknown> | null;
  if (!raw || typeof raw.username !== "string" || !raw.username.trim()) return null;
  return {
    username: raw.username,
    display_name: typeof raw.display_name === "string" ? raw.display_name : null,
    role: raw.role === "admin" ? "admin" : "user",
    modules: Array.isArray(raw.modules)
      ? raw.modules.filter((module): module is string => typeof module === "string")
      : [],
  };
}

const DEFAULT_MODULES = [
  "/dashboard",
  "/tasks",
  "/schedules",
  "/apitest",
  "/apitest/interfaces",
  "/integration-tests",
  "/performancetest",
  "/smart-test",
  "/security-test",
  "/benchmark",
  "/benchmark/data",
  "/benchmark/comparisons",
  "/business-tests",
  "/business-tests/requirements",
  "/business-tests/generation",
  "/business-tests/review",
  "/business-tests/weak-network",
  "/design-comparison",
  "/exploratory-tests",
  "/sql-generator",
  "/business-tests/automation",
  "/project-config",
  "/project-config/database-connections",
  "/project-config/comparison-environments",
];

type RegisterField = "phone" | "username";

class AuthRequestError extends Error {
  readonly fields: Partial<Record<RegisterField, string>>;

  constructor(message: string, fields: Partial<Record<RegisterField, string>> = {}) {
    super(message);
    this.name = "AuthRequestError";
    this.fields = fields;
  }
}

function conflictFields(data: Record<string, unknown>): Partial<Record<RegisterField, string>> {
  const detail = data.detail;
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return {};
  const raw = detail as Record<string, unknown>;
  const fields: Partial<Record<RegisterField, string>> = {};
  if (typeof raw.username === "string" && raw.username.trim()) fields.username = raw.username.trim();
  if (typeof raw.phone === "string" && raw.phone.trim()) fields.phone = raw.phone.trim();
  return fields;
}

function errorDetail(data: Record<string, unknown>, fallback: string): string {
  if (typeof data.detail === "string" && data.detail.trim()) return data.detail;
  if (Array.isArray(data.detail)) {
    const first = data.detail[0] as { msg?: unknown } | undefined;
    if (first && typeof first.msg === "string" && first.msg.trim()) {
      return first.msg.replace(/^Value error,\s*/, "");
    }
  }
  return fallback;
}

async function parseResponse(response: Response, fallback: string): Promise<Record<string, unknown>> {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(errorDetail(data as Record<string, unknown>, fallback));
  return data as Record<string, unknown>;
}

export function AuthProvider({ children }: PropsWithChildren) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [authEnabled, setAuthEnabled] = useState(true);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const configResponse = await fetch("/api/auth/config", { credentials: "include" });
      const config = await configResponse.json().catch(() => ({})) as { enabled?: boolean };
      if (config.enabled === false) {
        // Local/dev deployments may intentionally omit AUTH_*; keep the
        // pre-login behavior instead of trapping the app on an unusable login page.
        setAuthEnabled(false);
        setUser({ username: "local", role: "user", modules: DEFAULT_MODULES });
        return;
      }
      setAuthEnabled(true);
      const response = await fetch("/api/auth/me", { credentials: "include" });
      if (!response.ok) {
        setUser(null);
        return;
      }
      setUser(normalizeUser(await response.json()));
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const onExpired = () => setUser(null);
    window.addEventListener("auth:expired", onExpired);
    return () => window.removeEventListener("auth:expired", onExpired);
  }, [refresh]);

  const value = useMemo<AuthContextValue>(() => ({
    user,
    loading,
    refresh,
    async login(username, password) {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      const data = await parseResponse(response, "登录请求失败");
      const nextUser = normalizeUser(data);
      if (!nextUser) throw new Error("登录响应缺少用户信息");
      setUser(nextUser);
    },
    async register(phone, username, password) {
      const response = await fetch("/api/auth/register", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone, username, password }),
      });
      const data = await response.json().catch(() => ({})) as Record<string, unknown>;
      if (!response.ok) {
        const fields = conflictFields(data);
        const fieldMessage = (["username", "phone"] as const)
          .map((key) => fields[key])
          .filter((item): item is string => Boolean(item))
          .join("；");
        throw new AuthRequestError(fieldMessage || errorDetail(data, "注册失败"), fields);
      }
      const nextUser = normalizeUser(data);
      if (!nextUser) throw new Error("注册响应缺少用户信息");
      setUser(nextUser);
    },
    async logout() {
      if (!authEnabled) return;
      await fetch("/api/auth/logout", { method: "POST", credentials: "include" }).catch(() => undefined);
      setUser(null);
    },
    async resetPassword(phone, password) {
      const response = await fetch("/api/auth/reset-password", {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone, new_password: password }),
      });
      if (!response.ok) await parseResponse(response, "修改密码失败，请稍后重试");
    },
  }), [authEnabled, loading, refresh, user]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}

export function AuthGuard() {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return <div className="auth-loading"><Spin size="large" tip="正在验证登录状态…" /></div>;
  }
  if (!user) {
    return <Navigate to="/login" replace state={{ from: `${location.pathname}${location.search}` }} />;
  }
  return <Outlet />;
}

interface LoginFormValues {
  username: string;
  password: string;
}

interface RegisterFormValues {
  phone: string;
  username: string;
  password: string;
  confirm: string;
}

interface ResetPasswordFormValues {
  phone: string;
  password: string;
  confirm: string;
}

const englishAccountRule = {
  pattern: /^[A-Za-z]{3,32}$/,
  message: "登录账号只限英文字母，长度为 3-32 位",
};

export function LoginPage() {
  const { user, loading, login, register, resetPassword } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [mode, setMode] = useState<"login" | "register" | "reset">("login");
  const [loginIdentifier, setLoginIdentifier] = useState("");
  const [registerForm] = Form.useForm<RegisterFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  if (loading) return <div className="auth-loading"><Spin size="large" /></div>;
  if (user) {
    const from = (location.state as { from?: string } | null)?.from || "/dashboard";
    return <Navigate to={from} replace />;
  }

  const goAfterAuth = () => {
    const from = (location.state as { from?: string } | null)?.from || "/dashboard";
    navigate(from, { replace: true });
  };

  const submitLogin = async (values: LoginFormValues) => {
    setSubmitting(true);
    setError("");
    try {
      await login(values.username.trim(), values.password);
      message.success("登录成功");
      goAfterAuth();
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败，请检查手机号、账号和密码");
    } finally {
      setSubmitting(false);
    }
  };

  const submitRegister = async (values: RegisterFormValues) => {
    setSubmitting(true);
    setError("");
    try {
      await register(values.phone.trim(), values.username.trim(), values.password);
      message.success("注册成功");
      goAfterAuth();
    } catch (err) {
      if (err instanceof AuthRequestError) {
        const entries = (["phone", "username"] as const)
          .filter((name) => err.fields[name])
          .map((name) => ({ name, errors: [err.fields[name] as string] }));
        if (entries.length) registerForm.setFields(entries);
      }
      setError(err instanceof Error ? err.message : "注册失败，请稍后重试");
    } finally {
      setSubmitting(false);
    }
  };

  const submitResetPassword = async (values: ResetPasswordFormValues) => {
    setSubmitting(true);
    setError("");
    try {
      const phone = values.phone.trim();
      await resetPassword(phone, values.password);
      setLoginIdentifier(phone);
      setMode("login");
      message.success("密码已修改，请使用新密码登录");
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改密码失败，请稍后重试");
    } finally {
      setSubmitting(false);
    }
  };

  const switchMode = (next: "login" | "register" | "reset") => {
    setMode(next);
    setError("");
    registerForm.resetFields();
  };

  return (
    <main className="auth-page">
      <div className="auth-orbit auth-orbit-one" />
      <div className="auth-orbit auth-orbit-two" />
      <Card className="auth-card" bordered={false}>
        <div className="auth-brand-mark"><LoginOutlined /></div>
        <div className="auth-kicker">智能测试平台</div>
        <h1 className={mode !== "login" ? "auth-title-tight" : undefined}>{mode === "login" ? "欢迎回来" : mode === "register" ? "注册账号" : "重置密码"}</h1>
        {mode === "register" ? <p className="auth-subtitle">填写手机号和登录账号，注册后即可进入平台</p> : null}
        {mode === "reset" ? <p className="auth-subtitle">填写注册手机号，设置新的登录密码</p> : null}
        {error ? <Alert className="auth-alert" type="error" showIcon message={error} /> : null}
        {mode === "login" ? (
          <Form key="login" layout="vertical" requiredMark={false} onFinish={submitLogin} size="large" initialValues={{ username: loginIdentifier }}>
            <Form.Item label="手机号 / 账号" name="username" rules={[{ required: true, whitespace: true, message: "请输入手机号或账号" }]}>
              <Input prefix={<UserOutlined />} placeholder="请输入手机号或账号" autoComplete="username" maxLength={128} />
            </Form.Item>
            <Form.Item label="密码" name="password" rules={[{ required: true, message: "请输入密码" }]}>
              <Input.Password prefix={<LockOutlined />} placeholder="请输入密码" autoComplete="current-password" />
            </Form.Item>
            <div className="auth-forgot"><Button type="link" disabled={submitting} onClick={() => switchMode("reset")}>忘记密码？</Button></div>
            <Button type="primary" htmlType="submit" block loading={submitting}>
              登录
            </Button>
          </Form>
        ) : mode === "register" ? (
          <Form key="register" form={registerForm} className="auth-form-compact" layout="vertical" requiredMark={false} onFinish={submitRegister} size="large">
            <Form.Item
              label="手机号码"
              name="phone"
              rules={[
                { required: true, message: "请输入手机号码" },
                { pattern: /^1[3-9]\d{9}$/, message: "请输入有效的手机号码" },
              ]}
            >
              <Input prefix={<MobileOutlined />} placeholder="请输入手机号码" autoComplete="tel" maxLength={11} />
            </Form.Item>
            <Form.Item
              label="登录账号"
              name="username"
              rules={[{ required: true, message: "请输入登录账号" }, englishAccountRule]}
            >
              <Input prefix={<UserOutlined />} placeholder="只限英文字母" autoComplete="username" maxLength={32} />
            </Form.Item>
            <Form.Item
              label="登录密码"
              name="password"
              rules={[
                { required: true, message: "请输入登录密码" },
                { min: 6, max: 64, message: "密码长度为 6-64 位" },
              ]}
            >
              <Input.Password prefix={<LockOutlined />} placeholder="请输入登录密码" autoComplete="new-password" />
            </Form.Item>
            <Form.Item
              label="确认密码"
              name="confirm"
              dependencies={["password"]}
              rules={[
                { required: true, message: "请再次输入登录密码" },
                ({ getFieldValue }) => ({
                  validator(_, value) {
                    if (!value || getFieldValue("password") === value) return Promise.resolve();
                    return Promise.reject(new Error("两次输入的密码不一致"));
                  },
                }),
              ]}
            >
              <Input.Password prefix={<LockOutlined />} placeholder="请再次输入登录密码" autoComplete="new-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={submitting}>
              注册
            </Button>
          </Form>
        ) : (
          <Form key="reset" className="auth-form-compact" layout="vertical" requiredMark={false} onFinish={submitResetPassword} size="large">
            <Form.Item label="手机号码" name="phone" rules={[{ required: true, message: "请输入注册手机号" }, { pattern: /^1[3-9]\d{9}$/, message: "请输入有效的手机号码" }]}>
              <Input prefix={<MobileOutlined />} placeholder="请输入注册手机号" autoComplete="tel" maxLength={11} />
            </Form.Item>
            <Form.Item label="新密码" name="password" rules={[{ required: true, message: "请输入新密码" }, { min: 6, max: 64, message: "密码长度为 6-64 位" }]}>
              <Input.Password prefix={<LockOutlined />} placeholder="请输入新密码" autoComplete="new-password" maxLength={64} />
            </Form.Item>
            <Form.Item label="确认新密码" name="confirm" dependencies={["password"]} rules={[{ required: true, message: "请再次输入新密码" }, ({ getFieldValue }) => ({
              validator(_, value) { return !value || getFieldValue("password") === value ? Promise.resolve() : Promise.reject(new Error("两次输入的密码不一致")); },
            })]}>
              <Input.Password prefix={<LockOutlined />} placeholder="请再次输入新密码" autoComplete="new-password" maxLength={64} />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={submitting}>重置密码</Button>
          </Form>
        )}
        <div className="auth-switch">
          {mode === "login" ? (
            <>
              还没有账号？
              <Button type="link" disabled={submitting} onClick={() => switchMode("register")}>注册账号</Button>
            </>
          ) : (
            <>
              {mode === "reset" ? "想起密码了？" : "已有账号？"}
              <Button type="link" disabled={submitting} onClick={() => switchMode("login")}>返回登录</Button>
            </>
          )}
        </div>
      </Card>
    </main>
  );
}
