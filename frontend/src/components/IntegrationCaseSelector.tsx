import { useEffect, useRef, useState } from "react";
import { Alert, Button, Checkbox, Empty, Input, Modal, Pagination, Space, Spin, Tag, Typography } from "antd";
import { ApiOutlined } from "@ant-design/icons";
import { fetchApiCases, fetchInterfaces } from "../api";
import { HTTP_METHOD_COLOR, type ApiInterface, type ApiTestCase } from "../types";

export interface SelectedScenarioCase { testCase: ApiTestCase; api: ApiInterface }

export default function IntegrationCaseSelector({ onCancel, onAdd, saving }: {
  onCancel: () => void; onAdd: (cases: SelectedScenarioCase[]) => void; saving: boolean;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [interfaces, setInterfaces] = useState<ApiInterface[]>([]);
  const [total, setTotal] = useState(0);
  const [active, setActive] = useState<ApiInterface>();
  const [cases, setCases] = useState<ApiTestCase[]>([]);
  const [caseQuery, setCaseQuery] = useState("");
  const [selected, setSelected] = useState<Map<number, SelectedScenarioCase>>(new Map());
  const [loadingInterfaces, setLoadingInterfaces] = useState(false);
  const [loadingCases, setLoadingCases] = useState(false);
  const [interfaceError, setInterfaceError] = useState("");
  const [caseError, setCaseError] = useState("");
  const [reload, setReload] = useState(0);
  const interfaceSequence = useRef(0);
  const caseSequence = useRef(0);

  useEffect(() => {
    const sequence = ++interfaceSequence.current;
    setLoadingInterfaces(true);
    const timer = window.setTimeout(() => {
      void fetchInterfaces({ name: query, page, pageSize: 15 }).then((data) => {
        if (sequence !== interfaceSequence.current) return;
        setInterfaces(data.items); setTotal(data.total); setInterfaceError("");
      }).catch((error: Error) => { if (sequence === interfaceSequence.current) setInterfaceError(error.message); })
        .finally(() => { if (sequence === interfaceSequence.current) setLoadingInterfaces(false); });
    }, 200);
    return () => { window.clearTimeout(timer); interfaceSequence.current++; };
  }, [query, page, reload]);

  useEffect(() => {
    const sequence = ++caseSequence.current;
    setCases([]); setCaseQuery(""); setCaseError("");
    if (!active) return;
    setLoadingCases(true);
    void fetchApiCases(active.id).then((data) => { if (sequence === caseSequence.current) setCases(data); })
      .catch((error: Error) => { if (sequence === caseSequence.current) setCaseError(error.message); })
      .finally(() => { if (sequence === caseSequence.current) setLoadingCases(false); });
    return () => { caseSequence.current++; };
  }, [active, reload]);

  const visibleCases = cases.filter((item) => item.name.toLowerCase().includes(caseQuery.toLowerCase()));
  const choose = (item: ApiTestCase, checked: boolean) => {
    if (!active) return;
    setSelected((previous) => {
      const next = new Map(previous);
      if (checked) next.set(item.id, { testCase: item, api: active }); else next.delete(item.id);
      return next;
    });
  };
  return <Modal open title="添加步骤 · 选择接口用例" width={1040} onCancel={saving ? undefined : onCancel} maskClosable={false}
    footer={<div className="integration-selector-footer"><span>已选择 {selected.size} 个用例，可跨接口选择</span><Space>
      <Button disabled={saving} onClick={onCancel}>取消</Button><Button type="primary" disabled={!selected.size} loading={saving} onClick={() => onAdd([...selected.values()])}>添加到场景</Button>
    </Space></div>}>
    <div className="integration-selector">
      <section className="integration-interface-picker">
        <Typography.Text strong>接口</Typography.Text>
        <Input.Search aria-label="搜索接口" placeholder="搜索接口名称" value={query} allowClear onChange={(event) => { setQuery(event.target.value); setPage(1); }} />
        {interfaceError ? <Alert type="error" message={interfaceError} action={<Button onClick={() => setReload((value) => value + 1)}>重试</Button>} /> : null}
        <Spin spinning={loadingInterfaces}><div className="integration-picker-scroll">
          {interfaces.map((api) => <button key={api.id} type="button" disabled={saving} className={`integration-interface-option ${active?.id === api.id ? "is-active" : ""}`} onClick={() => setActive(api)}>
            <div><Tag color={HTTP_METHOD_COLOR[api.method]}>{api.method}</Tag><span>{api.name}</span></div><small>{api.url}</small>
          </button>)}
          {!loadingInterfaces && !interfaces.length && !interfaceError ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无接口" /> : null}
        </div></Spin>
        <Pagination simple size="small" current={page} total={total} pageSize={15} onChange={setPage} />
      </section>
      <section className="integration-case-picker">
        <Typography.Text strong>{active ? `${active.name} · 接口用例` : "接口用例"}</Typography.Text>
        <Input.Search aria-label="搜索接口用例" placeholder="搜索用例名称" value={caseQuery} allowClear disabled={!active} onChange={(event) => setCaseQuery(event.target.value)} />
        {caseError ? <Alert type="error" message={caseError} action={<Button onClick={() => setReload((value) => value + 1)}>重试</Button>} /> : null}
        <Spin spinning={loadingCases}><div className="integration-picker-scroll">
          {!active ? <Empty image={<ApiOutlined style={{ fontSize: 44, opacity: .45 }} />} description="请先在左侧选择接口" /> : visibleCases.map((item) => <label className={`integration-case-option ${selected.has(item.id) ? "is-active" : ""}`} key={item.id}>
            <Checkbox checked={selected.has(item.id)} disabled={saving} onChange={(event) => choose(item, event.target.checked)} />
            <div><span>{item.name}</span><small>{item.config.method ?? active.method} {item.config.url ?? active.url}</small></div>
          </label>)}
          {active && !loadingCases && !visibleCases.length && !caseError ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={cases.length ? "没有匹配的用例" : "该接口下暂无用例，请先在单接口测试中创建"} /> : null}
        </div></Spin>
      </section>
    </div>
  </Modal>;
}
