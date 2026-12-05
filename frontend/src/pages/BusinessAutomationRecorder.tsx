import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Alert, App, Button, Input, Modal, Space, Spin, Tag } from "antd";
import { CompressOutlined, ExpandOutlined } from "@ant-design/icons";
import { ApiError } from "../api";
import {
  automationCase,
  cancelAutomationRecord,
  liveRecordInput,
  liveRecordShot,
  liveRecordState,
  stopLiveRecord,
  type AutomationCase,
  type LiveRecordCommand,
} from "../businessAutomationApi";

export function recordingUrl(value: string) {
  try {
    const url = new URL(value.trim());
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

interface RecorderProps {
  item: AutomationCase;
  startUrl: string;
  onClose: () => void;
  onSaved: (saved: AutomationCase) => void;
}

export default function BusinessAutomationRecorder({ item, startUrl, onClose, onSaved }: RecorderProps) {
  const { message, modal } = App.useApp();
  const [url, setUrl] = useState(startUrl);
  const [wide, setWide] = useState(false);
  const [ready, setReady] = useState(false);
  const [actionCount, setActionCount] = useState(0);
  const [ended, setEnded] = useState(false);
  const [hint, setHint] = useState("");
  const [saveError, setSaveError] = useState("");
  const [shot, setShot] = useState("");
  const [closing, setClosing] = useState(false);
  const shotRef = useRef<HTMLImageElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const urlFocused = useRef(false);
  const currentShot = useRef("");
  const previousShot = useRef("");
  const inputQueue = useRef<Promise<void>>(Promise.resolve());
  const pendingWheel = useRef<LiveRecordCommand | null>(null);
  const wheelTimer = useRef<number>();

  const send = useCallback((command: LiveRecordCommand) => {
    const request = inputQueue.current.catch(() => {}).then(() => liveRecordInput(item.id, command)).then(() => {});
    inputQueue.current = request;
    return request;
  }, [item.id]);

  const flushWheel = useCallback(() => {
    window.clearTimeout(wheelTimer.current);
    const pending = pendingWheel.current;
    pendingWheel.current = null;
    return pending ? send(pending) : inputQueue.current.catch(() => {});
  }, [send]);

  const sendAfterWheel = (command: LiveRecordCommand) => {
    void flushWheel().catch((reason: Error) => message.error(reason.message));
    void send(command).catch((reason: Error) => message.error(reason.message));
  };

  const finish = async () => {
    if (closing || ended || !actionCount) return;
    setClosing(true);
    setSaveError("");
    try {
      await flushWheel();
      await stopLiveRecord(item.id);
      for (let attempt = 0; attempt < 80; attempt++) {
        const saved = await automationCase(item.id);
        if (saved.record_status !== "recording") {
          if (saved.record_status === "recorded" && saved.script.trim()) {
            message.success("脚本已保存，已更新历史记录");
            onSaved(saved);
          } else {
            setEnded(true);
            setSaveError(saved.record_error || "本次录制未能保存脚本，请重新录制");
          }
          return;
        }
        await new Promise(resolve => window.setTimeout(resolve, 400));
      }
      setSaveError("等待脚本保存超时，请重试结束录制");
    } catch (reason) {
      setSaveError((reason as Error).message);
    } finally {
      setClosing(false);
    }
  };

  const discardSession = async () => {
    window.clearTimeout(wheelTimer.current);
    pendingWheel.current = null;
    await inputQueue.current.catch(() => {});
    try {
      await cancelAutomationRecord(item.id);
    } catch (reason) {
      if (!(item.is_draft && reason instanceof ApiError && reason.status === 404)) throw reason;
    }
    onClose();
  };

  const returnToHistory = async () => {
    if (!item.is_draft) {
      onClose();
      return;
    }
    setClosing(true);
    try {
      await discardSession();
    } catch (reason) {
      setSaveError((reason as Error).message);
    } finally {
      setClosing(false);
    }
  };

  const discard = () => {
    modal.confirm({
      title: "放弃本次录制？",
      content: "本次录制的内容将丢弃。",
      okText: "放弃录制",
      okButtonProps: { danger: true },
      autoFocusButton: "cancel",
      onOk: async () => {
        try {
          await discardSession();
        } catch (reason) {
          message.error((reason as Error).message);
          throw reason;
        }
      },
    });
  };

  const close = () => {
    if (closing) return;
    if (ended) void returnToHistory();
    else if (!actionCount) discard();
    else modal.confirm({
      title: "结束录制并保存脚本？",
      content: "保存后可在历史记录中查看脚本和回放。",
      okText: "结束并保存",
      cancelText: "继续录制",
      onOk: finish,
    });
  };

  const mapShotPoint = (clientX: number, clientY: number) => {
    const img = shotRef.current;
    if (!img || !img.naturalWidth || !img.naturalHeight) return null;
    const rect = img.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return null;
    if (clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom) return null;
    return {
      x: Math.max(0, Math.min(img.naturalWidth - 1, Math.round((clientX - rect.left) / rect.width * img.naturalWidth))),
      y: Math.max(0, Math.min(img.naturalHeight - 1, Math.round((clientY - rect.top) / rect.height * img.naturalHeight))),
    };
  };

  const onPointer = (event: PointerEvent<HTMLDivElement>) => {
    if (!ready || closing || event.button !== 0) return;
    const point = mapShotPoint(event.clientX, event.clientY);
    if (!point) return;
    event.preventDefault();
    stageRef.current?.focus();
    sendAfterWheel({ op: "click", ...point });
  };

  useEffect(() => {
    const stage = stageRef.current;
    if (!ready || !stage) return;
    const wheel = (event: WheelEvent) => {
      const point = mapShotPoint(event.clientX, event.clientY);
      const image = shotRef.current;
      if (!point || !image || event.ctrlKey) return;
      event.preventDefault();
      if (closing) return;
      const box = image.getBoundingClientRect();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? box.height : 1;
      const dx = Math.max(-10000, Math.min(10000, event.deltaX * unit * image.naturalWidth / box.width));
      const dy = Math.max(-10000, Math.min(10000, event.deltaY * unit * image.naturalHeight / box.height));
      if (!dx && !dy) return;
      const previous = pendingWheel.current;
      if (previous && (Math.abs((previous.x || 0) - point.x) > 12 || Math.abs((previous.y || 0) - point.y) > 12
        || dx * (previous.delta_x || 0) < 0 || dy * (previous.delta_y || 0) < 0
        || Math.abs(dx + (previous.delta_x || 0)) > 10000 || Math.abs(dy + (previous.delta_y || 0)) > 10000)) {
        void flushWheel().catch((reason: Error) => message.error(reason.message));
      }
      const pending = pendingWheel.current;
      pendingWheel.current = { op: "wheel", ...point, delta_x: dx + (pending?.delta_x || 0), delta_y: dy + (pending?.delta_y || 0) };
      if (!pending) {
        wheelTimer.current = window.setTimeout(() => {
          void flushWheel().catch((reason: Error) => message.error(reason.message));
        }, 100);
      }
    };
    stage.addEventListener("wheel", wheel, { passive: false });
    return () => stage.removeEventListener("wheel", wheel);
  }, [ready, closing, flushWheel, message]);

  useEffect(() => () => window.clearTimeout(wheelTimer.current), []);

  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!ready || closing || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key.length === 1) {
      event.preventDefault();
      sendAfterWheel({ op: "type", text: event.key });
    } else if (["Enter", "Tab", "Escape", "Backspace", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
      event.preventDefault();
      sendAfterWheel({ op: "press", key: event.key });
    }
  };

  useEffect(() => {
    let stopped = false;
    let timer: number;
    let waiting = 0;
    const tick = async () => {
      try {
        const state = await liveRecordState(item.id);
        if (stopped) return;
        const currentUrl = recordingUrl(state.url || "");
        if (currentUrl && !urlFocused.current) setUrl(currentUrl);
        setReady(!!state.ready);
        if (state.ready) setActionCount(state.actions?.length || 0);
        setHint(state.error || "");
        if (state.ready) {
          waiting = 0;
          const next = await liveRecordShot(item.id);
          if (stopped) {
            if (next) URL.revokeObjectURL(next);
          } else if (next) {
            if (previousShot.current) URL.revokeObjectURL(previousShot.current);
            previousShot.current = currentShot.current;
            currentShot.current = next;
            setShot(next);
          }
        } else if (++waiting % 4 === 0) {
          const latest = await automationCase(item.id);
          if (!stopped && latest.record_status !== "recording") {
            stopped = true;
            setEnded(true);
            setHint(latest.record_error || "录制已结束，请查看历史记录");
          }
        }
      } catch (reason) {
        if (!stopped) {
          setHint((reason as Error).message);
          if (reason instanceof ApiError && reason.status === 404) {
            stopped = true;
            setEnded(true);
          }
        }
      } finally {
        if (!stopped) timer = window.setTimeout(() => void tick(), 700);
      }
    };
    void tick();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      if (previousShot.current) URL.revokeObjectURL(previousShot.current);
      if (currentShot.current) URL.revokeObjectURL(currentShot.current);
      previousShot.current = "";
      currentShot.current = "";
    };
  }, [item.id]);

  const navigate = () => {
    const target = recordingUrl(url);
    if (target) sendAfterWheel({ op: "goto", url: target });
    else message.warning("请输入有效的 HTTP 或 HTTPS 网址");
  };

  return <Modal
    title={<Space wrap><span className="automation-dialog-title">录制 · {item.title}</span><Tag color={!ended && ready ? "processing" : "default"}>{ended ? "已结束" : closing ? "正在保存" : ready ? "录制中" : "正在连接"}</Tag></Space>}
    open
    wrapClassName={`automation-recorder-modal${wide ? " automation-record-modal-full" : ""}`}
    width={wide ? "100vw" : 1100}
    style={{ top: wide ? 0 : 22 }}
    keyboard={false}
    maskClosable={false}
    closable={!closing}
    onCancel={close}
    footer={null}
  >
    <div className="automation-record-controls">
      <span role="status">{ended ? "可返回历史记录" : closing ? "正在写入脚本…" : actionCount
        ? `已录制 ${actionCount} 个操作 · 可继续操作下方页面`
        : ready ? "请先打开可访问的网址，随后在下方页面操作" : "录制浏览器连接中…"}</span>
      {ended ? <Button loading={closing} onClick={() => void returnToHistory()}>返回历史记录</Button> : <Space wrap>
        <Button disabled={closing} onClick={discard}>放弃录制</Button>
        <Button type="primary" disabled={!actionCount} loading={closing} onClick={() => void finish()}>结束并保存</Button>
      </Space>}
    </div>
    {saveError || hint ? <Alert className="automation-record-warning" type={saveError ? "error" : "warning"} showIcon message={saveError || hint} /> : null}
    <div className="automation-record-browser">
      <div className="automation-record-toolbar">
        <Input
          aria-label="录制浏览器地址"
          placeholder="输入网址"
          value={url}
          disabled={!ready || closing}
          onFocus={() => { urlFocused.current = true; }}
          onBlur={() => { urlFocused.current = false; }}
          onChange={event => setUrl(event.target.value)}
          onPressEnter={navigate}
        />
        <Button disabled={!ready || closing} onClick={navigate}>前往</Button>
        <Button icon={wide ? <CompressOutlined /> : <ExpandOutlined />} onClick={() => setWide(value => !value)}>{wide ? "退出全屏" : "全屏"}</Button>
      </div>
      <div ref={stageRef} className="automation-record-stage" tabIndex={0} aria-label="录制画面" onPointerDown={onPointer} onKeyDown={onKey}>
        {shot ? <img
          ref={shotRef}
          className="automation-record-shot"
          src={shot}
          alt="录制中的浏览器画面"
          draggable={false}
          onLoad={() => {
            if (previousShot.current) URL.revokeObjectURL(previousShot.current);
            previousShot.current = "";
          }}
        /> : !ended ? <Space><Spin size="small" />正在打开录制浏览器…</Space> : null}
      </div>
    </div>
  </Modal>;
}
