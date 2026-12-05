import { useState, type Key } from "react";
import { Alert, Button, Input, Modal, Space, Table, Tag, Upload, message } from "antd";
import { UploadOutlined } from "@ant-design/icons";
import { ApiError, importSwaggerInterfaces, parseSwaggerInterfaces, type SwaggerInterface } from "../api";
import { HTTP_METHOD_COLOR } from "../types";

function RequestParameters({ item }: { item: SwaggerInterface }) {
  const { config } = item;
  const groups = [
    ["路径参数", item.path_params.map(row => ({ ...row, value: row.value || "调试时在地址中填写" }))],
    ["查询参数", config.params],
    ["请求头", config.headers],
    ["表单", config.form?.map(field => ({
      key: field.key,
      value: field.type === "file" ? "（文件）" : field.values?.join(", ") ?? field.value,
    }))],
  ] as const;
  return (
    <Space direction="vertical" style={{ width: "100%" }}>
      {groups.map(([label, rows]) => rows?.length ? (
        <div key={label}>
          <strong>{label}</strong>
          {rows.map((row, index) => <div key={index}><code>{row.key}</code> {row.value}</div>)}
        </div>
      ) : null)}
      {config.body_text && <div><strong>请求体</strong><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{config.body_text}</pre></div>}
    </Space>
  );
}

type PreviewRow = SwaggerInterface & { key: number };

export default function SwaggerImportModal({ onClose, onImported }: { onClose: () => void; onImported: () => void }) {
  const [items, setItems] = useState<PreviewRow[]>([]);
  const [selected, setSelected] = useState<Key[]>([]);
  const [filename, setFilename] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const base = baseUrl.trim().replace(/\/+$/, "");
  const urlFor = (item: PreviewRow) => base ? base + item.path : item.url;

  const readFile = async (file: File) => {
    setFilename(file.name);
    setItems([]);
    setSelected([]);
    setError("");
    if (!/\.json$/i.test(file.name)) {
      setError("请选择 .json 格式的 Swagger 或 OpenAPI 文档");
      return;
    }
    setReading(true);
    try {
      const result = await parseSwaggerInterfaces(await file.text());
      const rows = result.items.map((item, key) => ({ ...item, key }));
      setItems(rows);
      setSelected(rows.map(item => item.key));
    } catch (err) {
      setError(err instanceof ApiError && err.status === 422 ? "文件内容必须是有效的 JSON 对象" :
        err instanceof Error ? err.message : "读取 Swagger 文件失败");
    } finally {
      setReading(false);
    }
  };

  const save = async () => {
    setError("");
    if (baseUrl.trim()) {
      try {
        const url = new URL(baseUrl.trim());
        if (!/^https?:\/\//i.test(baseUrl.trim()) || url.search || url.hash) throw new Error();
      } catch {
        setError("基础地址需填写完整的 HTTP 或 HTTPS 地址，可包含路径前缀");
        return;
      }
    }
    const keys = new Set(selected);
    const payload = items.filter(item => keys.has(item.key)).map(item => ({
      name: item.name, method: item.method, url: urlFor(item), config: item.config, schema: item.schema,
    }));
    const invalid = payload.find(item => !item.name || item.name.length > 128 || item.url.length > 2048);
    if (invalid) {
      setError(`${invalid.method} ${invalid.url} 的接口名须为 1～128 个字符，地址最多 2048 个字符`);
      return;
    }
    setSaving(true);
    try {
      const { created } = await importSwaggerInterfaces(payload);
      message.success(`已导入 ${created} 个接口`);
      onImported();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入接口失败");
      setSaving(false);
    }
  };

  return (
    <Modal title="导入 Swagger" open width={840} onCancel={onClose} onOk={() => void save()}
      okText={selected.length ? `导入所选接口（${selected.length}）` : "导入所选接口"} cancelText="取消"
      okButtonProps={{ disabled: !selected.length || reading }} confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }} closable={!saving} maskClosable={!saving} keyboard={!saving}>
      <Space direction="vertical" size="middle" style={{ width: "100%" }}>
        <Space wrap>
          <Upload accept=".json" showUploadList={false} disabled={reading || saving}
            beforeUpload={(file, files) => {
              if (file === files[0]) void readFile(file);
              return false;
            }}>
            <Button icon={<UploadOutlined />} loading={reading} disabled={saving}>{filename ? "重新选择文件" : "选择 JSON 文件"}</Button>
          </Upload>
          <span>{filename || "支持 Swagger 2.0 和 OpenAPI 3.x"}</span>
        </Space>
        {error && <Alert type="error" showIcon message={error} />}
        {items.length > 0 && <>
          <div>
            <label htmlFor="swagger-base-url">基础地址（可选，填写后替换文档中的服务地址）</label>
            <Input id="swagger-base-url" value={baseUrl} disabled={saving} allowClear
              placeholder="例如 https://api.example.com/v1" onChange={event => setBaseUrl(event.target.value)} />
          </div>
          {!base && items.some(item => !/^https?:\/\//i.test(item.url)) &&
            <Alert type="info" showIcon message="文档使用了相对地址。可在这里填写基础地址，也可导入后在调试页补全。" />}
          <Table<PreviewRow> size="small" dataSource={items} pagination={false} scroll={{ y: 310 }}
            rowSelection={{ selectedRowKeys: selected, onChange: setSelected, getCheckboxProps: () => ({ disabled: saving }) }}
            expandable={{
              expandedRowRender: item => <RequestParameters item={item} />,
              rowExpandable: ({ config, path_params }) => !!(path_params.length || config.params?.length || config.headers?.length || config.form?.length || config.body_text),
            }}
            columns={[
              { title: "接口名称", dataIndex: "name" },
              { title: "方法", width: 84, render: (_, item) => <Tag color={HTTP_METHOD_COLOR[item.method]}>{item.method}</Tag> },
              { title: "接口地址", render: (_, item) => <code style={{ overflowWrap: "anywhere" }}>{urlFor(item)}</code> },
            ]} />
        </>}
      </Space>
    </Modal>
  );
}
