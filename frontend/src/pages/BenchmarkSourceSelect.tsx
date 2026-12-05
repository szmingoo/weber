import { useEffect, useRef, useState } from "react";
import { Select, Spin } from "antd";
import { fetchBenchmarkSources, type BenchmarkSourceOption } from "../benchmarkComparisonApi";

function label(item: BenchmarkSourceOption) {
  if (item.name !== undefined) return `${item.name} · ${item.kind === "json" ? "JSON" : "图片"}`;
  const status = item.record_status === "recording" ? " · 录制中" : item.record_status === "idle" || item.record_status === "failed" ? " · 待录制" : "";
  return `${item.title}${status}`;
}

export default function BenchmarkSourceSelect({ source, value, onChange, seed, disabled }: {
  source: "data" | "automation"; value?: number; onChange?: (value: number) => void; seed?: BenchmarkSourceOption; disabled?: boolean;
}) {
  const [items, setItems] = useState<BenchmarkSourceOption[]>([]), [total, setTotal] = useState(0);
  const [keyword, setKeyword] = useState(""), [version, setVersion] = useState(0), [loading, setLoading] = useState(false), [error, setError] = useState("");
  const [selected, setSelected] = useState<BenchmarkSourceOption>();
  const page = useRef(1), busy = useRef(false), activeRequest = useRef<AbortController>();
  useEffect(() => {
    const refresh = () => { if (!document.hidden) setVersion(v => v + 1); };
    window.addEventListener("focus", refresh); document.addEventListener("visibilitychange", refresh);
    return () => { window.removeEventListener("focus", refresh); document.removeEventListener("visibilitychange", refresh); };
  }, []);
  useEffect(() => {
    activeRequest.current?.abort();
    const controller = new AbortController(); activeRequest.current = controller; busy.current = true; setLoading(true);
    const timer = window.setTimeout(() => {
      void fetchBenchmarkSources(source, keyword, 1, controller.signal).then(result => {
        if (!controller.signal.aborted) { setItems(result.items); setTotal(result.total); page.current = 1; setError(""); }
      }).catch(reason => { if (!controller.signal.aborted) { setItems([]); setTotal(0); setError((reason as Error).message); } })
        .finally(() => { if (!controller.signal.aborted) { busy.current = false; setLoading(false); } });
    }, 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [source, keyword, version]);
  const more = () => {
    if (busy.current || items.length >= total) return;
    const controller = new AbortController(); activeRequest.current = controller; busy.current = true; setLoading(true);
    void fetchBenchmarkSources(source, keyword, page.current + 1, controller.signal).then(result => {
      if (!controller.signal.aborted) { setItems(old => [...old, ...result.items.filter(item => !old.some(existing => existing.id === item.id))]); setTotal(result.total); page.current++; setError(""); }
    }).catch(reason => { if (!controller.signal.aborted) setError((reason as Error).message); })
      .finally(() => { if (!controller.signal.aborted) { busy.current = false; setLoading(false); } });
  };
  useEffect(() => () => activeRequest.current?.abort(), []);
  const current = seed?.id === value ? seed : selected?.id === value ? selected : undefined;
  const options = [...items, ...(current && !items.some(item => item.id === current.id) ? [current] : [])];
  return <div>
    <Select aria-label={source === "data" ? "选择基准数据" : "选择自动化任务"} style={{ width: "100%" }} value={value} disabled={disabled} showSearch searchValue={keyword} onSearch={setKeyword} filterOption={false}
      placeholder={source === "data" ? "从基准数据列表选择" : "从业务测试的自动化任务列表选择"} loading={loading} options={options.map(item => ({ value: item.id, label: label(item) }))}
      onChange={id => { setSelected(options.find(item => item.id === id)); onChange?.(id); }}
      onDropdownVisibleChange={open => { if (open) { setKeyword(""); setVersion(v => v + 1); } }}
      onPopupScroll={event => { const element = event.target as HTMLElement; if (element.scrollTop + element.clientHeight >= element.scrollHeight - 24) more(); }}
      notFoundContent={loading ? <Spin size="small" /> : error || (source === "data" ? "暂无基准数据" : "暂无自动化任务")} />
    {error && <div role="alert" className="benchmark-comparison-source-error">{error}</div>}
  </div>;
}
