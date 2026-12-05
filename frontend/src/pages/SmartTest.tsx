import { useCallback, useEffect, useState } from "react";
import { Button, Space, Spin, Typography } from "antd";
import { ExportOutlined, ReloadOutlined } from "@ant-design/icons";
import { useLocation } from "react-router-dom";
import { ApiError, fetchHarnessSession } from "../api";

function harnessFrameUrl(launchUrl: string): string {
  const source = new URL(launchUrl);
  const frame = new URL("/dsh/", window.location.origin);
  frame.search = source.search;
  frame.hash = source.hash;
  return frame.toString();
}

export default function SmartTestPage() {
  const location = useLocation();
  const [url, setUrl] = useState("");
  const [ready, setReady] = useState<boolean | null>(null);
  const [frameLoaded, setFrameLoaded] = useState(false);
  const [detail, setDetail] = useState("正在连接基座…");

  const probe = useCallback(async () => {
    setReady(null);
    setUrl("");
    setFrameLoaded(false);
    setDetail("正在连接基座…");
    try {
      const session = await fetchHarnessSession();
      setUrl(harnessFrameUrl(session.url));
      setReady(true);
    } catch (error) {
      setReady(false);
      setDetail(error instanceof ApiError ? error.detail : "智能测试基座还没就绪");
    }
  }, []);

  useEffect(() => {
    void probe();
  }, [location.key, probe]);

  if (ready && url) {
    return (
      <div className="smart-test">
        <div className={`smart-test-loading${frameLoaded ? " smart-test-loading-hidden" : ""}`} role="status">
          <Spin size="large" />
          <Typography.Text>正在加载智能测试…</Typography.Text>
        </div>
        <iframe
          key={`${location.key}:${url}`}
          className={`smart-test-frame${frameLoaded ? " smart-test-frame-loaded" : ""}`}
          title="智能测试"
          src={url}
          onLoad={() => setFrameLoaded(true)}
        />
      </div>
    );
  }

  if (ready === null) {
    return (
      <div className="smart-test">
        <div className="smart-test-loading" role="status">
          <Spin size="large" />
          <Typography.Text>正在连接智能测试…</Typography.Text>
        </div>
      </div>
    );
  }

  return (
    <div className="smart-test">
      <div className="smart-test-offline">
        <div className="page-card">
          <Typography.Title level={4} style={{ marginTop: 0 }}>
            智能测试
          </Typography.Title>
          <Typography.Paragraph>
            左边是 DeepSeek Harness 的会话栏，右边是对话。技能、工具和 MCP 仍由这个服务加载。
          </Typography.Paragraph>
          <Typography.Paragraph>{detail}</Typography.Paragraph>
          <Space>
            <Button icon={<ReloadOutlined />} loading={ready === null} onClick={() => void probe()}>
              重试
            </Button>
            {url ? (
              <Button icon={<ExportOutlined />} href={url} target="_blank">
                新窗口打开
              </Button>
            ) : null}
          </Space>
        </div>
      </div>
    </div>
  );
}
