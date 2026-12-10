import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import {
  Button,
  Checkbox,
  Drawer,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Upload,
  message,
} from "antd";
import {
  BugOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  ExportOutlined,
  PlusOutlined,
  SearchOutlined,
  SendOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import type { TextAreaRef } from "antd/es/input/TextArea";
import { DynamicValueInput, DynamicValuePicker, insertDynamicValue } from "../components/DynamicValuePicker";
import AllApiCasesRun from "../components/AllApiCasesRun";
import SwaggerImportModal from "../components/SwaggerImportModal";
import PostOperationsEditor from "../components/PostOperationsEditor";
import PreOperationsEditor, { preOperationError } from "../components/PreOperationsEditor";
import { initialPostOperations, postOperationError } from "../components/postOperations";
import {
  ApiError,
  createApiInterface,
  deleteApiInterface,
  fetchInterfaces,
  generateApiCases,
  parseApiInterfaceHar,
  sendApiTest,
  notifyAuthExpired,
  uploadApiTestFile,
  updateApiCase,
  updateApiInterface,
  type ApiTestFilePart,
  type ApiTestResult,
} from "../api";
import {
  HTTP_METHOD_COLOR,
  HTTP_METHOD_OPTIONS,
  type ApiAssertions,
  type ApiBodyMode,
  type ApiPreOperation,
  type ApiFormField,
  type ApiFormValueType,
  type ApiInterface,
  type ApiKeyValue,
  type ApiRequestConfig,
  type ApiTestCase,
  type ApiPostOperation,
  type HttpMethod,
} from "../types";

const newId = () => Math.random().toString(36).slice(2, 10);
const fileToBase64 = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result;
      if (typeof result !== "string") {
        reject(new Error("无法读取导入文件"));
        return;
      }
      resolve(result.split(",")[1] ?? "");
    };
    reader.onerror = () => reject(new Error("读取文件失败，可能是文件权限问题。请重新选择文件后重试。"));
    reader.readAsDataURL(file);
  });
const truncateFileName = (filename: string, maxLength = 15) => {
  const characters = Array.from(filename);
  return characters.length > maxLength ? `${characters.slice(0, maxLength).join("")}....` : filename;
};

/** 自有接口导入时可替换的通用令牌；在前端 .env 里配置 VITE_API_TEST_TOKEN，留空则不替换 */
const API_TEST_TOKEN = (import.meta.env.VITE_API_TEST_TOKEN ?? "").trim();

/** 导入 cURL 时丢弃的浏览器/传输噪音头（不区分大小写） */
const NOISE_HEADERS = new Set([
  "accept-language", "accept-encoding", "accept-charset",
  "connection", "content-length", "host", "origin", "referer", "referrer",
  "user-agent", "pragma", "cache-control", "dnt",
]);
const NOISE_HEADER_PREFIXES = ["sec-fetch-", "sec-ch-ua"];
function isNoiseHeader(key: string): boolean {
  const k = key.trim().toLowerCase();
  return NOISE_HEADERS.has(k) || NOISE_HEADER_PREFIXES.some((p) => k.startsWith(p));
}

interface KVRow {
  id: string;
  key: string;
  value: string;
  enabled: boolean;
}

interface FormRow {
  id: string;
  key: string;
  value: string;
  enabled: boolean;
  type: ApiFormValueType;
  values: string[];
  fileName?: string;
  filePath?: string;
  fileContentType?: string;
  /** 本地选中的文件（仅存在于内存中，刷新即失效）；接口维度不上传，发送时直发 base64 */
  pendingFile?: File;
}

/** 单个文件大小上限，需与后端保持一致 */
const MAX_UPLOAD_FILE_BYTES = 5 * 1024 * 1024;

const emptyRow = (): KVRow => ({ id: newId(), key: "", value: "", enabled: true });

/** config 里 params/headers/form 的值类型上都是字符串，但生成器产出的负向用例
 *  （如「类型错误」「语义非法」）会把值写成数字/对象；这里统一转成文本，
 *  否则后面的 value.trim() 会直接抛错，导致「发送」静默不发请求。 */
const toText = (value: unknown): string => {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
};

const pairsToRows = (pairs: ApiKeyValue[] | undefined): KVRow[] => {
  const rows = (pairs ?? []).map((p) => ({ id: newId(), key: p.key, value: toText(p.value), enabled: p.enabled !== false }));
  return rows.length ? rows : [emptyRow()];
};

const formFieldsToRows = (fields: ApiFormField[] | undefined): FormRow[] => {
  const rows = (fields ?? []).map((field) => ({
    id: newId(),
    key: field.key,
    value: toText(field.value),
    enabled: field.enabled !== false,
    type: field.type ?? "string",
    values: field.type === "array"
      ? (field.values?.length ? field.values.map(toText) : [toText(field.value)])
      : [],
    fileName: field.file_name,
    filePath: field.file_path,
    fileContentType: field.file_content_type,
  }));
  return rows.length
    ? rows
    : [{ id: newId(), key: "", value: "", enabled: true, type: "string", values: [] }];
};

const formRowsToConfig = (rows: FormRow[]): ApiFormField[] =>
  rows.map((row) => ({
    key: row.key,
    value: row.type === "array" ? "" : row.value,
    enabled: row.enabled,
    type: row.type,
    ...(row.type === "array" ? { values: [...row.values] } : {}),
    ...(row.type === "file" && row.fileName ? { file_name: row.fileName } : {}),
    ...(row.type === "file" && row.filePath ? { file_path: row.filePath } : {}),
    ...(row.type === "file" && row.fileContentType ? { file_content_type: row.fileContentType } : {}),
  }));

const formRowsToPairs = (rows: FormRow[]): ApiKeyValue[] =>
  rows
    .filter((row) => row.enabled && row.key.trim())
    .flatMap((row) => {
      if (row.type === "file") return [];
      const values = row.type === "array" ? row.values : [row.value];
      return values.map((value) => ({ key: row.key, value, enabled: true }));
    });

const rowsToPairs = (rows: KVRow[]): ApiKeyValue[] =>
  rows.filter((r) => r.enabled && r.key.trim()).map((r) => ({ key: r.key, value: r.value, enabled: true }));

const rowsToStoredPairs = (rows: KVRow[]): ApiKeyValue[] =>
  rows.map((r) => ({ key: r.key, value: r.value, enabled: r.enabled }));

const encodeForm = (rows: ApiKeyValue[]): string =>
  rows
    .filter((r) => r.enabled !== false && r.key.trim())
    .map((r) => `${encodeURIComponent(r.key)}=${encodeURIComponent(r.value)}`)
    .join("&");

/** 生成 multipart/form-data 报文（文本字段），返回 body 与 boundary。 */
const encodeMultipart = (rows: ApiKeyValue[]): { body: string; boundary: string } => {
  const boundary = `----APITestBoundary${Math.random().toString(16).slice(2)}${Date.now().toString(16)}`;
  const parts = rows
    .filter((r) => r.enabled !== false && r.key.trim())
    .map(
      (r) =>
        `--${boundary}\r\nContent-Disposition: form-data; name="${r.key}"\r\n\r\n${r.value}\r\n`,
    );
  const body = `${parts.join("")}--${boundary}--\r\n`;
  return { body, boundary };
};

const statusColor = (code: number | null): string => {
  if (code == null) return "default";
  if (code < 300) return "green";
  if (code < 400) return "blue";
  if (code < 500) return "orange";
  return "red";
};

const formatSize = (bytes: number): string => {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
};

const HTTP_METHODS: HttpMethod[] = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"];

/** 把 cURL 文本拆成 token（处理引号、换行续行） */
function tokenizeCurl(input: string): string[] {
  const text = input.replace(/\\\r?\n/g, " ").trim();
  const tokens: string[] = [];
  let cur = "";
  let quote: string | null = null;
  for (const ch of text) {
    if (quote) {
      if (ch === quote) quote = null;
      else cur += ch;
    } else if (ch === "'" || ch === '"') {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (cur) {
        tokens.push(cur);
        cur = "";
      }
    } else {
      cur += ch;
    }
  }
  if (cur) tokens.push(cur);
  return tokens;
}

export interface ParsedCurl {
  method: HttpMethod;
  url: string;
  config: ApiRequestConfig;
  nameHint: string;
}

/** 解析 cURL 命令，提取方法 / 地址 / 参数 / 请求头 / 请求体 */
export function parseCurl(input: string, options?: { useCommonToken?: boolean }): ParsedCurl {
  const tokens = tokenizeCurl(input);
  if (!tokens.length || tokens[0].toLowerCase() !== "curl") {
    throw new Error("不是有效的 cURL 命令（需以 curl 开头）");
  }
  let method: HttpMethod | null = null;
  let rawUrl = "";
  const headers: ApiKeyValue[] = [];
  const form: ApiKeyValue[] = [];
  let bodyText = "";
  let hasData = false;

  const dataFlags = new Set(["-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode"]);
  const skipValueFlags = new Set([
    "-u", "--user", "-A", "--user-agent", "-e", "--referer", "--cookie", "-b",
    "-o", "--output", "-x", "--proxy", "--connect-timeout", "--max-time", "--retry",
  ]);

  for (let i = 1; i < tokens.length; i++) {
    const t = tokens[i];
    const next = () => tokens[++i] ?? "";
    if (t === "-X" || t === "--request") {
      const m = next().toUpperCase();
      if (HTTP_METHODS.includes(m as HttpMethod)) method = m as HttpMethod;
    } else if (t === "--url") {
      rawUrl = next();
    } else if (t === "-H" || t === "--header") {
      const h = next();
      const idx = h.indexOf(":");
      if (idx > 0) {
        const key = h.slice(0, idx).trim();
        if (!isNoiseHeader(key)) headers.push({ key, value: h.slice(idx + 1).trim(), enabled: true });
      }
    } else if (dataFlags.has(t)) {
      const piece = next();
      bodyText = bodyText ? `${bodyText}&${piece}` : piece;
      hasData = true;
    } else if (t === "-F" || t === "--form") {
      const piece = next();
      hasData = true;
      // -F "key=value"（或 key=@file，此处仅取文本字段）
      const eq = piece.indexOf("=");
      if (eq > 0) {
        const k = piece.slice(0, eq).trim();
        let v = piece.slice(eq + 1);
        if (v.startsWith("@")) v = ""; // 文件占位，文本模式下留空
        if (k) form.push({ key: k, value: v, enabled: true });
      }
    } else if (skipValueFlags.has(t)) {
      next();
    } else if (t.startsWith("-")) {
      // 其余无值开关（-k -i -I -s -L 等）忽略
    } else if (!rawUrl) {
      rawUrl = t;
    }
  }

  if (!rawUrl) throw new Error("未从 cURL 中解析出请求地址");
  rawUrl = rawUrl.replace(/^['"]|['"]$/g, "").trim();
  if (!/^https?:\/\//i.test(rawUrl)) throw new Error("请求地址需以 http:// 或 https:// 开头");

  let url = rawUrl;
  const params: ApiKeyValue[] = [];
  try {
    const u = new URL(rawUrl);
    u.searchParams.forEach((value, key) => params.push({ key, value, enabled: true }));
    u.search = "";
    url = u.toString().replace(/\?$/, "");
  } catch {
    url = rawUrl;
  }

  // Content-Type 需在清 header 之前取（自有接口也可能是 form/xml）
  const ct = (headers.find((h) => h.key.toLowerCase() === "content-type")?.value ?? "").toLowerCase();

  // 配置了 VITE_API_TEST_TOKEN 时，导入 cURL 可统一替换 x-access-token；关闭时保留 cURL 中导入的 header。
  if (options?.useCommonToken !== false && API_TEST_TOKEN) {
    const preservedHeaders = headers.filter((header) => {
      const key = header.key.toLowerCase();
      return key === "accept" || key === "content-type";
    });
    headers.length = 0;
    headers.push(...preservedHeaders);
    headers.push({ key: "x-access-token", value: API_TEST_TOKEN, enabled: true });
  }

  if (!method) method = hasData ? "POST" : "GET";

  // 以 Content-Type 为准判定请求体模式
  let bodyMode: ApiBodyMode = "none";
  let formRows: ApiKeyValue[] = form.slice();
  const parseUrlencoded = (s: string): ApiKeyValue[] =>
    s
      .split("&")
      .filter(Boolean)
      .map((kv) => {
        const i = kv.indexOf("=");
        const k = i >= 0 ? kv.slice(0, i) : kv;
        const v = i >= 0 ? kv.slice(i + 1) : "";
        return { key: decodeURIComponent(k.replace(/\+/g, " ")), value: decodeURIComponent(v.replace(/\+/g, " ")), enabled: true };
      })
      .filter((r) => r.key.trim());

  if (ct.includes("multipart/form-data") || form.length) {
    bodyMode = "multipart";
  } else if (ct.includes("/xml") || ct.includes("+xml")) {
    bodyMode = "xml";
  } else if (ct.includes("x-www-form-urlencoded")) {
    bodyMode = "form";
    formRows = parseUrlencoded(bodyText);
  } else if (bodyText) {
    try {
      JSON.parse(bodyText);
      bodyMode = "json";
    } catch {
      bodyMode = "text";
    }
  }

  const config: ApiRequestConfig = {
    method,
    url,
    params,
    headers,
    body_mode: bodyMode,
    body_text: bodyText,
    form: formRows,
    timeout: 30,
    verify_ssl: false,
  };

  let nameHint = `${method} ${url}`;
  try {
    const u = new URL(url);
    nameHint = `${method} ${u.host}${u.pathname === "/" ? "" : u.pathname}`;
  } catch {
    /* keep fallback */
  }

  return { method, url, config, nameHint };
}

interface PairEditorProps {
  dynamicValues?: boolean;
  rows: KVRow[];
  onChange: (rows: KVRow[]) => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  required?: boolean;
  invalidRows?: Set<string>;
  onBlurRow?: (id: string) => void;
  onAddRow?: (id: string) => void;
  onRowsCommit?: (rows: KVRow[]) => void;
}

function PairEditor({
  rows,
  onChange,
  keyPlaceholder = "Key",
  valuePlaceholder = "Value",
  required = false,
  invalidRows,
  onBlurRow,
  onAddRow,
  onRowsCommit,
  dynamicValues,
}: PairEditorProps) {
  const update = (id: string, patch: Partial<KVRow>) =>
    onChange(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  const remove = (id: string) => {
    const next = rows.filter((r) => r.id !== id);
    onChange(next);
    onRowsCommit?.(next);
  };
  const addAfter = (id: string) => {
    const idx = rows.findIndex((r) => r.id === id);
    const next = [...rows];
    const added = emptyRow();
    next.splice(idx + 1, 0, added);
    onChange(next);
    onRowsCommit?.(next);
    onAddRow?.(added.id);
  };
  return (
    <div className="apitest-kv">
      {rows.map((row) => (
        <div className="apitest-kv-row" key={row.id}>
          <Checkbox
            checked={row.enabled}
            onChange={(e) => {
              const next = rows.map((current) =>
                current.id === row.id ? { ...current, enabled: e.target.checked } : current,
              );
              onChange(next);
              onRowsCommit?.(next);
            }}
            onBlur={() => onBlurRow?.(row.id)}
          />
          <Input
            value={row.key}
            placeholder={keyPlaceholder}
            status={required && invalidRows?.has(row.id) ? "error" : undefined}
            onChange={(e) => update(row.id, { key: e.target.value })}
            onBlur={() => onBlurRow?.(row.id)}
          />
          <DynamicValueInput
            value={row.value}
            dynamicValues={dynamicValues}
            onDynamicValue={(value) => {
              const next = rows.map((item) => item.id === row.id ? { ...item, value } : item);
              onChange(next); onRowsCommit?.(next);
            }}
            placeholder={valuePlaceholder}
            status={required && invalidRows?.has(row.id) ? "error" : undefined}
            onChange={(e) => update(row.id, { value: e.target.value })}
            onBlur={() => onBlurRow?.(row.id)}
          />
          <span style={{ marginLeft: "auto", display: "inline-flex" }}>
            <Button type="text" danger icon={<DeleteOutlined />} disabled={rows.length === 1} onClick={() => remove(row.id)} />
            <Button type="text" icon={<PlusOutlined />} onClick={() => addAfter(row.id)} />
          </span>
        </div>
      ))}
    </div>
  );
}

interface FormParamEditorProps {
  dynamicValues?: boolean;
  rows: FormRow[];
  uploadingFiles: Set<string>;
  invalidRows: Set<string>;
  allowFile: boolean;
  onChange: (rows: FormRow[]) => void;
  onCommit: (rows: FormRow[]) => void;
  onAddRow: (id: string) => void;
  onRemoveRow: (id: string) => void;
  onBlurRow: (id: string) => void;
  onFileChange: (id: string, file?: File) => void;
}

const FORM_VALUE_TYPE_OPTIONS: { value: ApiFormValueType; label: string }[] = [
  { value: "number", label: "number" },
  { value: "string", label: "string" },
  { value: "array", label: "array" },
  { value: "boolean", label: "boolean" },
  { value: "file", label: "file" },
];

function FormParamEditor({
  rows,
  uploadingFiles,
  invalidRows,
  allowFile,
  onChange,
  onCommit,
  onAddRow,
  onRemoveRow,
  onBlurRow,
  onFileChange,
  dynamicValues,
}: FormParamEditorProps) {
  const update = (id: string, patch: Partial<FormRow>) => {
    const next = rows.map((row) => (row.id === id ? { ...row, ...patch } : row));
    onChange(next);
  };
  const commit = (next: FormRow[]) => {
    onChange(next);
    onCommit(next);
  };
  const addRow = (afterId?: string) => {
    const row: FormRow = { id: newId(), key: "", value: "", enabled: true, type: "string", values: [] };
    const next = [...rows];
    const index = afterId ? next.findIndex((item) => item.id === afterId) : next.length - 1;
    next.splice(index + 1, 0, row);
    commit(next);
    onAddRow(row.id);
  };
  const removeRow = (id: string) => {
    if (rows.length <= 1) return;
    commit(rows.filter((row) => row.id !== id));
    onRemoveRow(id);
  };
  const setType = (row: FormRow, type: ApiFormValueType) => {
    const next = rows.map((item) => item.id === row.id ? {
      ...item,
      type,
      values: type === "array" ? (row.values.length ? row.values : [row.value]) : [],
      value: type === "array" || type === "file" ? "" : row.value,
      // 切走 file 类型时一并丢弃本地缓存的文件，服务端旧文件由保存时的 diff 清理
      ...(type === "file"
        ? {}
        : { fileName: undefined, filePath: undefined, fileContentType: undefined, pendingFile: undefined }),
    } : item);
    commit(next);
  };

  return (
    <div className="apitest-form-params">
      {rows.map((row) => (
        <div className="apitest-form-param" key={row.id}>
          <Checkbox
            checked={row.enabled}
            onChange={(event) => {
              const next = rows.map((item) => item.id === row.id ? { ...item, enabled: event.target.checked } : item);
              commit(next);
            }}
          />
          <Input
            value={row.key}
            placeholder="参数名"
            status={invalidRows.has(row.id) && !row.key.trim() ? "error" : undefined}
            onChange={(event) => update(row.id, { key: event.target.value })}
            onBlur={() => onBlurRow(row.id)}
          />
          <div className="apitest-form-value">
            {row.type === "array" ? (
              <div className="apitest-form-array">
                {row.values.map((value, index) => (
                  <div className="apitest-form-array-item" key={`${row.id}-${index}`}>
                    <DynamicValueInput
                      value={value}
                      dynamicValues={dynamicValues}
                      onDynamicValue={(inserted) => {
                        const values = row.values.map((item, itemIndex) => itemIndex === index ? inserted : item);
                        commit(rows.map((item) => item.id === row.id ? { ...item, values } : item));
                      }}
                      placeholder="参数值"
                      status={invalidRows.has(row.id) && !value.trim() ? "error" : undefined}
                      onChange={(event) => {
                        const values = [...row.values];
                        values[index] = event.target.value;
                        update(row.id, { values });
                      }}
                      onBlur={() => onBlurRow(row.id)}
                    />
                    <Button
                      type="text"
                      aria-label="添加数组子参数"
                      title="添加数组子参数"
                      icon={<PlusOutlined />}
                      onClick={() => commit(rows.map((item) => item.id === row.id
                        ? { ...item, values: [...row.values.slice(0, index + 1), "", ...row.values.slice(index + 1)] }
                        : item))}
                    />
                    <Button
                      type="text"
                      danger
                      aria-label="删除数组子参数"
                      title="删除数组子参数"
                      disabled={row.values.length <= 1}
                      icon={<DeleteOutlined />}
                      onClick={() => commit(rows.map((item) => item.id === row.id
                        ? { ...item, values: row.values.filter((_, itemIndex) => itemIndex !== index) }
                        : item))}
                    />
                  </div>
                ))}
              </div>
            ) : row.type === "file" ? (
              <Tooltip title={row.fileName || "未选择文件"}>
                <Input
                  className="apitest-form-file-input"
                  readOnly
                  value={row.fileName ? truncateFileName(row.fileName) : ""}
                  placeholder="请上传文件"
                  status={invalidRows.has(row.id) && !row.filePath && !row.pendingFile ? "error" : undefined}
                  suffix={(
                    <Space size={4}>
                      <Upload
                        accept="*"
                        maxCount={1}
                        showUploadList={false}
                        disabled={uploadingFiles.has(row.id)}
                        beforeUpload={(file) => {
                          if (file.size > MAX_UPLOAD_FILE_BYTES) {
                            message.error(`文件不能超过 ${MAX_UPLOAD_FILE_BYTES / (1024 * 1024)} MB`);
                            return Upload.LIST_IGNORE;
                          }
                          return false;
                        }}
                        onChange={({ fileList }) => {
                          const selected = fileList[fileList.length - 1]?.originFileObj;
                          if (selected instanceof File) onFileChange(row.id, selected);
                        }}
                      >
                        <Button
                          type="text"
                          size="small"
                          icon={<UploadOutlined />}
                          loading={uploadingFiles.has(row.id)}
                        >
                          上传文件
                        </Button>
                      </Upload>
                      {row.filePath || row.pendingFile ? (
                        <Button
                          type="text"
                          danger
                          size="small"
                          icon={<DeleteOutlined />}
                          aria-label="移除文件"
                          disabled={uploadingFiles.has(row.id)}
                          onClick={() => onFileChange(row.id)}
                        />
                      ) : null}
                    </Space>
                  )}
                />
              </Tooltip>
            ) : row.type === "boolean" ? (
              <Select
                value={row.value || undefined}
                placeholder="请选择"
                status={invalidRows.has(row.id) && !row.value.trim() ? "error" : undefined}
                options={[{ value: "true", label: "true" }, { value: "false", label: "false" }]}
                onChange={(value) => update(row.id, { value })}
                onBlur={() => onBlurRow(row.id)}
                style={{ width: "100%" }}
              />
            ) : (
              <DynamicValueInput
                value={row.value}
                dynamicValues={dynamicValues}
                onDynamicValue={(value) => commit(rows.map((item) => item.id === row.id ? { ...item, value } : item))}
                placeholder="参数值"
                type={row.type === "number" ? "number" : "text"}
                status={invalidRows.has(row.id) && !row.value.trim() ? "error" : undefined}
                onChange={(event) => update(row.id, { value: event.target.value })}
                onBlur={() => onBlurRow(row.id)}
              />
            )}
          </div>
          <Select<ApiFormValueType>
            value={row.type}
            options={allowFile
              ? FORM_VALUE_TYPE_OPTIONS
              : FORM_VALUE_TYPE_OPTIONS.filter((option) => option.value !== "file")}
            status={invalidRows.has(row.id) ? "error" : undefined}
            onChange={(value) => setType(row, value)}
            style={{ width: 120 }}
          />
          <Space className="apitest-form-actions" size={0}>
            <Button type="text" danger icon={<DeleteOutlined />} disabled={rows.length <= 1} onClick={() => removeRow(row.id)} />
            <Button type="text" icon={<PlusOutlined />} onClick={() => addRow(row.id)} />
          </Space>
        </div>
      ))}
    </div>
  );
}

interface RequestTesterProps {
  initial: ApiRequestConfig;
  defaultMethod: HttpMethod;
  defaultUrl: string;
  assertions?: ApiAssertions;
  caseId?: number;
  caseName?: string;
  interfaceId?: number;
  onSave?: (config: ApiRequestConfig) => void;
  saveLabel?: string;
  saving?: boolean;
  urlPlaceholder?: string;
  onCaseUpdated?: (testCase: ApiTestCase) => void;
  onInterfaceUpdated?: (item: ApiInterface) => void;
  /** 乐观锁基准值（含微秒）：打开时的 updated_at_token，保存时回传给后端比对 */
  updatedAtToken?: string;
}

export function RequestTester({
  initial,
  defaultMethod,
  defaultUrl,
  assertions,
  caseId,
  caseName,
  interfaceId,
  onSave,
  saveLabel,
  saving = false,
  urlPlaceholder,
  onCaseUpdated,
  onInterfaceUpdated,
  updatedAtToken,
}: RequestTesterProps) {
  const [postOperations, setPostOperations] = useState<ApiPostOperation[]>(() => initialPostOperations(initial, assertions, caseName));
  const [preOperations, setPreOperations] = useState<ApiPreOperation[]>(() => (initial.pre_operations ?? []).map((item) => ({ ...item })));
  const [invalidPreOperationIds, setInvalidPreOperationIds] = useState<Set<string>>(() => new Set());
  const [requestTab, setRequestTab] = useState("params");
  const [savingDraft, setSavingDraft] = useState(false);
  const [method, setMethod] = useState<HttpMethod>(initial.method ?? defaultMethod);
  const [url, setUrl] = useState(initial.url ?? defaultUrl);
  const [urlInvalid, setUrlInvalid] = useState(false);
  const [params, setParams] = useState<KVRow[]>(() => pairsToRows(initial.params));
  const [headers, setHeaders] = useState<KVRow[]>(() => pairsToRows(initial.headers));
  const [newFormRowIds, setNewFormRowIds] = useState<Set<string>>(() => new Set());
  const [newParamRowIds, setNewParamRowIds] = useState<Set<string>>(() => new Set());
  const [newHeaderRowIds, setNewHeaderRowIds] = useState<Set<string>>(() => new Set());
  const [invalidFormRowIds, setInvalidFormRowIds] = useState<Set<string>>(() => new Set());
  const [invalidParamRowIds, setInvalidParamRowIds] = useState<Set<string>>(() => new Set());
  const [invalidHeaderRowIds, setInvalidHeaderRowIds] = useState<Set<string>>(() => new Set());
  const [invalidOperationIds, setInvalidOperationIds] = useState<Set<string>>(() => new Set());
  const [bodyMode, setBodyMode] = useState<ApiBodyMode>(initial.body_mode ?? "none");
  const [bodyText, setBodyText] = useState(initial.body_text ?? "");
  const bodyTextarea = useRef<TextAreaRef>(null);
  const [formRows, setFormRows] = useState<FormRow[]>(() => formFieldsToRows(initial.form));
  const [uploadingFiles, setUploadingFiles] = useState<Set<string>>(() => new Set());
  const [downloading, setDownloading] = useState(false);
  // 超时 / 校验证书 UI 已暂时移除，沿用默认值参与发送
  const timeout = initial.timeout ?? 30;
  const verifySsl = initial.verify_ssl ?? false;

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<ApiTestResult | null>(null);
  const [prettyBody, setPrettyBody] = useState<{ text: string; isJson: boolean }>({ text: "", isJson: false });

  const paramCount = useMemo(() => params.filter((r) => r.enabled && r.key.trim()).length, [params]);
  const headerCount = useMemo(() => headers.filter((r) => r.enabled && r.key.trim()).length, [headers]);

  const saveQueue = useRef<Promise<unknown>>(Promise.resolve());
  // 乐观锁基准时间：必须原样透传后端返回值，禁止转为 Date（JS Date 只到毫秒，会丢精度）
  const baselineRef = useRef<string | null>(updatedAtToken ?? null);
  // 检测到冲突后暂停自动保存，避免用户每次失焦都弹一次提示
  const conflictRef = useRef(false);
  const [conflictOpen, setConflictOpen] = useState(false);
  useEffect(() => {
    baselineRef.current = updatedAtToken ?? null;
    conflictRef.current = false;
    setConflictOpen(false);
  }, [updatedAtToken]);
  const storedConfig = (overrides: Partial<ApiRequestConfig> = {}): ApiRequestConfig => ({
    method,
    url: url.trim(),
    params: rowsToStoredPairs(params),
    headers: rowsToStoredPairs(headers),
    body_mode: bodyMode,
    body_text: bodyText,
    form: formRowsToConfig(formRows),
    timeout,
    verify_ssl: verifySsl,
    ...(caseId != null ? { pre_operations: preOperations, post_operations: postOperations } : {}),
    ...overrides,
  });

  const saveDraft = (
    config: ApiRequestConfig = storedConfig(),
  ): Promise<boolean> => {
    if (caseId == null && interfaceId == null) return Promise.resolve(true);
    // 已检测到冲突且用户尚未处理：暂停保存，等其在弹窗中选择「刷新」或「覆盖」
    if (conflictRef.current) return Promise.resolve(false);
    const save = async () => {
      setSavingDraft(true);
      try {
        const baseUpdatedAt = baselineRef.current;
        if (caseId != null) {
          const updated = await updateApiCase(caseId, {
            config,
            base_updated_at: baseUpdatedAt,
          });
          baselineRef.current = updated.updated_at_token;
          onCaseUpdated?.(updated);
        } else if (interfaceId != null) {
          const updated = await updateApiInterface(interfaceId, {
            method: config.method ?? method,
            url: config.url ?? url.trim(),
            config: { ...config },
            base_updated_at: baseUpdatedAt,
          });
          baselineRef.current = updated.updated_at_token;
          onInterfaceUpdated?.(updated);
        }
        return true;
      } catch (error) {
        // 数据已被他人修改（乐观锁冲突）：交给用户决定，而不是继续覆盖或刷 toast
        if (error instanceof ApiError && error.code === "stale") {
          conflictRef.current = true;
          setConflictOpen(true);
          return false;
        }
        message.error(error instanceof Error ? error.message : "自动保存失败");
        return false;
      } finally {
        setSavingDraft(false);
      }
    };
    const pending = saveQueue.current.then(save, save);
    saveQueue.current = pending.then(() => undefined, () => undefined);
    return pending;
  };

  const validatePairRow = (
    id: string,
    rows: KVRow[],
    newRowIds: Set<string>,
    setInvalid: Dispatch<SetStateAction<Set<string>>>,
  ) => {
    const row = rows.find((candidate) => candidate.id === id);
    if (!row || (!row.enabled && !newRowIds.has(id))) {
      setInvalid((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
      return;
    }
    const shouldValidate = newRowIds.has(id) || (row.enabled && (!!row.key.trim() || !!row.value.trim()));
    const invalid = shouldValidate && (!row.key.trim() || !row.value.trim());
    setInvalid((previous) => {
      const next = new Set(previous);
      if (invalid) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const validatePairs = (
    rows: KVRow[],
    newRowIds: Set<string>,
    setInvalid: Dispatch<SetStateAction<Set<string>>>,
  ) => {
    const invalid = new Set(
      rows
        .filter((row) => newRowIds.has(row.id) || (row.enabled && (!!row.key.trim() || !!row.value.trim())))
        .filter((row) => !row.key.trim() || !row.value.trim())
        .map((row) => row.id),
    );
    setInvalid(invalid);
    return invalid.size > 0;
  };

  const validateFormRow = (id: string) => {
    const row = formRows.find((item) => item.id === id);
    const required = !!row && (
      newFormRowIds.has(id) ||
      (row.enabled && (!!row.key.trim() || row.type === "file" || row.type === "array" || !!row.value.trim()))
    );
    const invalid = !!row && required && (
      !row.key.trim() ||
      (row.type === "array"
        ? row.values.length === 0 || row.values.some((value) => !value.trim())
        : row.type === "file"
          ? (!row.filePath && !row.pendingFile) || uploadingFiles.has(id)
          : !row.value.trim())
    );
    setInvalidFormRowIds((previous) => {
      const next = new Set(previous);
      if (invalid) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const validateFormRows = () => {
    const invalid = new Set(
      formRows
        .filter((row) => newFormRowIds.has(row.id) || (
          row.enabled && (!!row.key.trim() || row.type === "file" || row.type === "array" || !!row.value.trim())
        ))
        .filter((row) =>
          !row.key.trim() ||
          (row.type === "array"
            ? row.values.length === 0 || row.values.some((value) => !value.trim())
            : row.type === "file"
              ? (!row.filePath && !row.pendingFile) || uploadingFiles.has(row.id)
              : !row.value.trim()),
        )
        .map((row) => row.id),
    );
    setInvalidFormRowIds(invalid);
    return invalid.size > 0;
  };

  const handleFormRowBlur = (id: string) => {
    validateFormRow(id);
    void saveDraft();
  };

  const commitFormRows = (rows: FormRow[]) => {
    setFormRows(rows);
    void saveDraft(storedConfig({ form: formRowsToConfig(rows) }));
  };

  /** 该行的服务端文件是否已失效（需要用户重新选择） */
  const handleFormFileChange = async (id: string, file?: File) => {
    // 清除/移除文件：丢掉服务端引用，后端在保存草稿时会 diff 删除对应文件
    if (!file) {
      const nextRows = formRows.map((row) =>
        row.id === id
          ? { ...row, fileName: undefined, filePath: undefined, fileContentType: undefined, pendingFile: undefined }
          : row,
      );
      setFormRows(nextRows);
      void saveDraft(storedConfig({ form: formRowsToConfig(nextRows) }));
      setInvalidFormRowIds((previous) => new Set(previous).add(id));
      return;
    }

    if (file.size > MAX_UPLOAD_FILE_BYTES) {
      message.error(`文件不能超过 ${MAX_UPLOAD_FILE_BYTES / (1024 * 1024)} MB`);
      return;
    }

    const patch = {
      fileName: file.name,
      fileContentType: file.type || "application/octet-stream",
    };

    // 接口维度（无 caseId）：文件只留在浏览器内存里，不落服务端；
    // 下次打开该行留空，发送时才以 base64 直发。
    if (caseId == null) {
      const nextRows = formRows.map((row) =>
        row.id === id ? { ...row, ...patch, filePath: undefined, pendingFile: file } : row,
      );
      setFormRows(nextRows);
      void saveDraft(storedConfig({ form: formRowsToConfig(nextRows) }));
      setInvalidFormRowIds((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
      return;
    }

    // 用例维度：先上传到暂存区，写进草稿后由后端转正为该用例专属文件
    setUploadingFiles((previous) => new Set(previous).add(id));
    try {
      const uploaded = await uploadApiTestFile(file.name, file.type || "application/octet-stream", await readFileBase64(file));
      const nextRows = formRows.map((row) =>
        row.id === id ? { ...row, ...patch, filePath: uploaded.stored_path, pendingFile: undefined } : row,
      );
      setFormRows(nextRows);
      await saveDraft(storedConfig({ form: formRowsToConfig(nextRows) }));
      setInvalidFormRowIds((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    } catch (error) {
      message.error(error instanceof Error ? error.message : "文件上传失败");
    } finally {
      setUploadingFiles((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    }
  };

  const handleFormRowRemove = (id: string) => {
    setInvalidFormRowIds((previous) => {
      const next = new Set(previous);
      next.delete(id);
      return next;
    });
    setNewFormRowIds((previous) => {
      const next = new Set(previous);
      next.delete(id);
      return next;
    });
  };

  const buildHeaders = (): KVRow[] => {
    const merged = [...headers];
    const hasCT = merged.some((r) => r.enabled && r.key.trim().toLowerCase() === "content-type");
    if (bodyMode === "form" && !hasCT) {
      merged.push({ id: newId(), key: "Content-Type", value: "application/x-www-form-urlencoded", enabled: true });
    }
    if (bodyMode === "json" && bodyText.trim() && !hasCT) {
      merged.push({ id: newId(), key: "Content-Type", value: "application/json", enabled: true });
    }
    if (bodyMode === "xml" && bodyText.trim() && !hasCT) {
      merged.push({ id: newId(), key: "Content-Type", value: "application/xml", enabled: true });
    }
    return merged;
  };

  const computePretty = (text: string | null) => {
    if (text == null) {
      setPrettyBody({ text: "", isJson: false });
      return;
    }
    try {
      setPrettyBody({ text: JSON.stringify(JSON.parse(text), null, 2), isJson: true });
    } catch {
      setPrettyBody({ text, isJson: false });
    }
  };

  // 把 File 读成 base64（dataURL 去掉前缀）
  const readFileBase64 = (file: File): Promise<string> =>
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const r = reader.result as string;
        resolve(r.includes(",") ? r.split(",")[1] : r);
      };
      reader.onerror = () => reject(new Error("读取文件失败，可能是文件权限问题。请重新选择文件后重试。"));
      reader.readAsDataURL(file);
    });

  // 构造发送载荷（发送 / 下载复用）
  const buildPayload = async () => {
    const mergedHeaders = buildHeaders();
    const hasCT = mergedHeaders.some((r) => r.enabled && r.key.trim().toLowerCase() === "content-type");
    let body: string | null = null;
    let multipartFields: ApiKeyValue[] | undefined;
    let files: ApiTestFilePart[] | undefined;
    const bodyPairs = formRowsToPairs(formRows);

    if (bodyMode === "form") {
      body = encodeForm(bodyPairs);
    } else if (bodyMode === "multipart") {
      const fileRows = formRows.filter((row) => row.enabled && row.type === "file" && (row.filePath || row.pendingFile));
      if (fileRows.length > 0) {
        // 携带文件：服务端已保存的用 stored_path；接口维度新选的文件随请求直发 base64
        body = null;
        multipartFields = bodyPairs;
        files = await Promise.all(
          fileRows.map(async (row) => {
            const filePart: ApiTestFilePart = {
              name: row.key.trim(),
              filename: row.fileName ?? "uploaded-file",
              content_type: row.fileContentType ?? "application/octet-stream",
            };
            if (row.filePath) {
              filePart.stored_path = row.filePath;
            } else if (row.pendingFile) {
              if (row.pendingFile.size > MAX_UPLOAD_FILE_BYTES) {
                throw new Error(`文件 ${row.fileName ?? ""} 超过 ${MAX_UPLOAD_FILE_BYTES / (1024 * 1024)} MB`);
              }
              filePart.content_b64 = await readFileBase64(row.pendingFile);
            }
            return filePart;
          }),
        );
        // 后端会设置带 boundary 的 Content-Type，去掉用户手填的避免冲突
        for (const r of mergedHeaders) {
          if (r.key.trim().toLowerCase() === "content-type") r.enabled = false;
        }
      } else {
        const mp = encodeMultipart(bodyPairs);
        body = mp.body;
        if (!hasCT) {
          mergedHeaders.push({ id: newId(), key: "Content-Type", value: `multipart/form-data; boundary=${mp.boundary}`, enabled: true });
        }
      }
    } else if (bodyMode !== "none") {
      body = bodyText; // json / text / xml
    }

    return {
      method,
      url: url.trim(),
      params: rowsToPairs(params),
      headers: rowsToPairs(mergedHeaders),
      body,
      body_mode: bodyMode,
      timeout,
      verify_ssl: verifySsl,
      multipart_fields: multipartFields,
      files,
      interface_id: interfaceId,
      post_operations: caseId != null ? postOperations : [],
      pre_operations: caseId != null ? preOperations : [],
    };
  };

  const handleSend = async () => {
    if (!(await saveDraft())) return;
    const target = url.trim();
    const missingUrl = !target;
    setUrlInvalid(missingUrl);
    const hasInvalidParams = validatePairs(params, newParamRowIds, setInvalidParamRowIds);
    const hasInvalidHeaders = validatePairs(headers, newHeaderRowIds, setInvalidHeaderRowIds);
    const hasInvalidForm =
      (bodyMode === "form" || bodyMode === "multipart") &&
      validateFormRows();
    const invalidOperations = new Set(postOperations.filter((item) => postOperationError(item, postOperations)).map((item) => item.id));
    setInvalidOperationIds(invalidOperations);
    const hasInvalidChecks = caseId != null && invalidOperations.size > 0;
    const invalidPreOperations = new Set(preOperations.filter((item) => preOperationError(item)).map((item) => item.id));
    setInvalidPreOperationIds(invalidPreOperations);
    const hasInvalidPrerequisites = caseId != null && invalidPreOperations.size > 0;
    if (hasInvalidChecks) setRequestTab("post_operations");
    if (hasInvalidPrerequisites) setRequestTab("pre_operations");
    if (missingUrl || hasInvalidParams || hasInvalidHeaders || hasInvalidForm || hasInvalidChecks || hasInvalidPrerequisites) {
      message.error(missingUrl ? "请输入请求地址" : "请先补全标红的参数、请求头、请求体或前后置操作");
      return;
    }
    if (!/^https?:\/\//i.test(target)) return message.warning("地址需以 http:// 或 https:// 开头");
    setLoading(true);
    setResult(null);
    try {
      const data = await sendApiTest(await buildPayload(), {
        onMeta: (partial) => {
          setResult(partial);
          setPrettyBody({ text: "", isJson: false });
        },
        onBody: (body) => {
          setPrettyBody({ text: body, isJson: false });
          setResult((prev) => (prev ? { ...prev, body, size: body.length } : prev));
        },
      });
      setResult(data);
      computePretty(data.body);
      if (!data.ok) message.error(data.error || "请求失败");
      const failedPrerequisite = data.pre_operations_passed === false;
      if (failedPrerequisite) setRequestTab("pre_operations");
      if (caseId != null && (failedPrerequisite || (data.ok && !data.error && data.post_operations_passed != null))) {
        try {
          const updated = await updateApiCase(caseId, {
            verification_status: !failedPrerequisite && data.post_operations_passed ? "passed" : "failed",
            base_updated_at: baselineRef.current,
          });
          baselineRef.current = updated.updated_at_token;
          onCaseUpdated?.(updated);
        } catch (error) {
          message.error(error instanceof Error ? error.message : "更新执行验证失败");
        }
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : "请求失败");
    } finally {
      setLoading(false);
    }
  };

  const handleSave = () => {
    if (!onSave) return;
    onSave(storedConfig());
  };

  // 乐观锁冲突：让用户明确二选一，避免静默覆盖他人的改动
  const reloadOnConflict = () => {
    setConflictOpen(false);
    conflictRef.current = false;
    window.location.reload();
  };
  const overwriteOnConflict = async () => {
    // 清空基准值 → 后端跳过比对，本次写入以我为准；成功后会拿到新的 token
    baselineRef.current = null;
    conflictRef.current = false;
    setConflictOpen(false);
    const ok = await saveDraft();
    if (ok) message.success("已覆盖保存");
  };

  const handleDownload = async () => {
    const target = url.trim();
    if (!target) return message.warning("请输入请求地址");
    setDownloading(true);
    try {
      const payload = await buildPayload();
      const resp = await fetch("/api/apitest/download", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        notifyAuthExpired(resp);
        let msg = `下载失败 (HTTP ${resp.status})`;
        try { msg = (await resp.json()).error || msg; } catch { /* ignore */ }
        return message.error(msg);
      }
      const blob = await resp.blob();
      const xfn = resp.headers.get("x-filename");
      const filename = xfn
        ? decodeURIComponent(xfn)
        : (() => {
            const cd = resp.headers.get("content-disposition") || "";
            const m = cd.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)/i);
            return m ? decodeURIComponent(m[1]) : target.split("/").pop()?.split("?")[0] || "download";
          })();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(a.href);
      message.success("已开始下载");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "下载失败");
    } finally {
      setDownloading(false);
    }
  };

  const formatJson = () => {
    try {
      const formatted = JSON.stringify(JSON.parse(bodyText), null, 2);
      setBodyText(formatted);
      void saveDraft(storedConfig({ body_text: formatted }));
      message.success("已格式化");
    } catch {
      message.error("不是合法的 JSON");
    }
  };

  const headerRows = result ? Object.entries(result.headers).map(([name, value]) => ({ name, value })) : [];

  return (
    <div>
      <Modal
        open={conflictOpen}
        title="数据已被他人修改"
        closable={false}
        maskClosable={false}
        footer={[
          <Button key="reload" onClick={reloadOnConflict}>
            刷新加载他人修改
          </Button>,
          <Button key="overwrite" type="primary" onClick={() => void overwriteOnConflict()}>
            覆盖保存
          </Button>,
        ]}
      >
        <p>该接口或用例已被他人修改，继续保存会覆盖对方的改动。</p>
        <ul style={{ margin: "8px 0 0", paddingLeft: 20 }}>
          <li>刷新：放弃你的本地改动，重新加载最新数据</li>
          <li>覆盖保存：以你的内容为准</li>
        </ul>
      </Modal>
      <div className="apitest-request-bar">
        <Select<HttpMethod>
          value={method}
          onChange={(value) => {
            setMethod(value);
            void saveDraft(storedConfig({ method: value }));
          }}
          style={{ width: 110 }}
          options={HTTP_METHOD_OPTIONS}
        />
        <Input
          value={url}
          onChange={(e) => {
            setUrl(e.target.value);
            if (e.target.value.trim()) setUrlInvalid(false);
          }}
          onBlur={() => {
            setUrlInvalid(!url.trim());
            void saveDraft();
          }}
          onPressEnter={() => void handleSend()}
          className="apitest-url"
          placeholder={urlPlaceholder ?? "请输入接口地址url"}
          status={urlInvalid ? "error" : undefined}
          aria-invalid={urlInvalid}
          title={urlInvalid ? "请输入接口地址url" : undefined}
        />
        <Button type="primary" icon={<SendOutlined />} loading={loading} onClick={() => void handleSend()}>
          发送
        </Button>
        {onSave && saveLabel ? (
          <Button type="primary" loading={saving} onClick={handleSave}>
            {saveLabel}
          </Button>
        ) : null}
      </div>

      <Tabs
        activeKey={requestTab}
        onChange={setRequestTab}
        items={[
          {
            key: "params",
            label: `Query 参数${paramCount ? ` (${paramCount})` : ""}`,
            children: (
              <PairEditor
                dynamicValues={caseId != null}
                rows={params}
                onChange={setParams}
                valuePlaceholder="参数值"
                required
                invalidRows={invalidParamRowIds}
                onAddRow={(id) => setNewParamRowIds((previous) => new Set(previous).add(id))}
                onRowsCommit={(rows) => void saveDraft(storedConfig({ params: rowsToStoredPairs(rows) }))}
                onBlurRow={(id) => {
                  validatePairRow(id, params, newParamRowIds, setInvalidParamRowIds);
                  void saveDraft();
                }}
              />
            ),
          },
          {
            key: "headers",
            label: `请求头${headerCount ? ` (${headerCount})` : ""}`,
            children: (
              <PairEditor
                rows={headers}
                onChange={setHeaders}
                valuePlaceholder="Header 值"
                required
                invalidRows={invalidHeaderRowIds}
                onAddRow={(id) => setNewHeaderRowIds((previous) => new Set(previous).add(id))}
                onRowsCommit={(rows) => void saveDraft(storedConfig({ headers: rowsToStoredPairs(rows) }))}
                onBlurRow={(id) => {
                  validatePairRow(id, headers, newHeaderRowIds, setInvalidHeaderRowIds);
                  void saveDraft();
                }}
              />
            ),
          },
          {
            key: "body",
            label: "请求体",
            children: (
              <div>
                <div className="apitest-body-toolbar">
                  <Radio.Group
                    value={bodyMode}
                    onChange={(e) => {
                      const nextMode = e.target.value as ApiBodyMode;
                      const nextRows = nextMode === "form" && formRows.some((row) => row.type === "file")
                        ? formRows.map((row) => row.type === "file"
                          ? {
                              ...row,
                              type: "string" as const,
                              value: "",
                              fileName: undefined,
                              filePath: undefined,
                              fileContentType: undefined,
                            }
                          : row)
                        : formRows;
                      setBodyMode(nextMode);
                      if (nextRows !== formRows) {
                        setFormRows(nextRows);
                      }
                      void saveDraft(storedConfig({
                        body_mode: nextMode,
                        ...(nextRows !== formRows ? { form: formRowsToConfig(nextRows) } : {}),
                      }));
                    }}
                    optionType="button"
                    buttonStyle="solid"
                  >
                    <Radio.Button value="none">none</Radio.Button>
                    <Radio.Button value="json">JSON</Radio.Button>
                    <Radio.Button value="xml">XML</Radio.Button>
                    <Radio.Button value="text">文本</Radio.Button>
                    <Radio.Button value="form">x-www-form</Radio.Button>
                    <Radio.Button value="multipart">form-data</Radio.Button>
                  </Radio.Group>
                  <Space size={8} style={{ marginLeft: "auto" }}>
                  {caseId != null && ["json", "text", "xml"].includes(bodyMode) ? <DynamicValuePicker disabled={loading} label="请求体动态值" onSelect={(token) => {
                    const element = bodyTextarea.current?.resizableTextArea?.textArea;
                    const inserted = insertDynamicValue(bodyText, token, element?.selectionStart ?? bodyText.length, element?.selectionEnd ?? bodyText.length, bodyMode === "json");
                    setBodyText(inserted.value);
                    void saveDraft(storedConfig({ body_text: inserted.value }));
                    requestAnimationFrame(() => { bodyTextarea.current?.focus(); element?.setSelectionRange(inserted.cursor, inserted.cursor); });
                  }} /> : null}
                  {bodyMode === "json" ? (
                    <Button size="small" onClick={formatJson}>
                      格式化 JSON
                    </Button>
                  ) : null}
                  </Space>
                </div>
                <div className="apitest-body">
                  {bodyMode === "none" ? (
                    <Empty description="该请求无请求体" />
                  ) : bodyMode === "form" ? (
                    <FormParamEditor
                      dynamicValues={caseId != null}
                      rows={formRows}
                      uploadingFiles={uploadingFiles}
                      invalidRows={invalidFormRowIds}
                      allowFile={false}
                      onChange={setFormRows}
                      onCommit={commitFormRows}
                      onAddRow={(id) => setNewFormRowIds((previous) => new Set(previous).add(id))}
                      onRemoveRow={handleFormRowRemove}
                      onBlurRow={handleFormRowBlur}
                      onFileChange={handleFormFileChange}
                    />
                  ) : bodyMode === "multipart" ? (
                    <FormParamEditor
                      dynamicValues={caseId != null}
                      rows={formRows}
                      uploadingFiles={uploadingFiles}
                      invalidRows={invalidFormRowIds}
                      allowFile
                      onChange={setFormRows}
                      onCommit={commitFormRows}
                      onAddRow={(id) => setNewFormRowIds((previous) => new Set(previous).add(id))}
                      onRemoveRow={handleFormRowRemove}
                      onBlurRow={handleFormRowBlur}
                      onFileChange={handleFormFileChange}
                    />
                  ) : (
                    <Input.TextArea
                      ref={bodyTextarea}
                      value={bodyText}
                      onChange={(e) => setBodyText(e.target.value)}
                      onBlur={() => void saveDraft()}
                      placeholder={
                        bodyMode === "json"
                          ? '{\n  "key": "value"\n}'
                          : bodyMode === "xml"
                            ? "<root>\n  <key>value</key>\n</root>"
                            : "请输入请求体内容"
                      }
                      autoSize={{ minRows: 8, maxRows: 20 }}
                      className="apitest-textarea"
                    />
                  )}
                </div>
              </div>
            ),
          },
          ...(caseId != null ? [{
            key: "pre_operations",
            label: `前置操作${preOperations.length ? ` (${preOperations.length})` : ""}`,
            children: <>
              <PreOperationsEditor operations={preOperations} results={result?.pre_operation_results} invalidIds={invalidPreOperationIds} disabled={loading}
                onChange={(next) => {
                  setPreOperations(next);
                  setInvalidPreOperationIds((previous) => new Set([...previous].filter((id) => next.some((item) => item.id === id && preOperationError(item)))));
                  setResult((previous) => previous ? { ...previous, pre_operation_results: [], pre_operations_passed: null } : previous);
                }}
                onCommit={(next) => void saveDraft(storedConfig({ pre_operations: next }))} />
              {savingDraft ? <span className="post-operations-hint">自动保存中…</span> : null}
            </>,
          }, {
            key: "post_operations",
            label: `后置操作${postOperations.length ? ` (${postOperations.length})` : ""}`,
            children: <>
              <PostOperationsEditor
                operations={postOperations}
                results={result?.post_operation_results}
                invalidIds={invalidOperationIds}
                disabled={loading}
                onChange={(next) => {
                  setPostOperations(next);
                  setInvalidOperationIds((previous) => new Set([...previous].filter((id) => next.some((item) => item.id === id && postOperationError(item, next)))));
                  setResult((previous) => previous ? { ...previous, post_operation_results: [], variables: {}, post_operations_passed: null } : previous);
                }}
                onCommit={(next) => void saveDraft(storedConfig({ post_operations: next }))}
              />
              {savingDraft ? <span className="post-operations-hint">自动保存中…</span> : null}
            </>,
          }] : []),
        ]}
      />

      <div className="apitest-response">
        <div className="apitest-response-meta">
          <Space size={12}>
            {result ? (
              <>
                <Tag color={statusColor(result.status_code)} className="apitest-status-tag">
                  {result.status_code ?? "--"} {result.reason ?? ""}
                </Tag>
                <span>耗时 {result.elapsed_ms != null ? `${result.elapsed_ms} ms` : "--"}</span>
                <span>
                  大小 {formatSize(result.size)}
                  {result.truncated ? "（已截断）" : ""}
                </span>
                {prettyBody.isJson ? <Tag color="blue">JSON</Tag> : null}
                {result &&
                (result.is_binary ||
                  Object.entries(result.headers).some(
                    ([k, v]) => k.toLowerCase() === "content-disposition" && /attachment/i.test(v),
                  )) ? (
                  <Button
                    type="primary"
                    ghost
                    size="small"
                    icon={<DownloadOutlined />}
                    loading={downloading}
                    onClick={handleDownload}
                    style={{ marginLeft: "auto" }}
                  >
                    下载
                  </Button>
                ) : null}
              </>
            ) : null}
          </Space>
        </div>
        {result?.ok === false ? <div className="apitest-error">{result.error || "请求失败"}</div> : null}
        <Tabs
          items={[
            ...(caseId != null && result?.request ? [{
              key: "request", label: "实际请求",
              children: <pre className="apitest-response-body">{JSON.stringify(result.request, null, 2)}</pre>,
            }] : []),
            {
              key: "body",
              label: "响应体",
              children: result?.is_binary ? (
                <Empty description={`二进制响应，大小 ${formatSize(result.size)}${result.truncated ? "（已截断）" : ""}`} />
              ) : prettyBody.text ? (
                <pre className="apitest-response-body">{prettyBody.text}</pre>
              ) : (
                <Empty description={result ? "响应体为空" : "尚未发送请求"} />
              ),
            },
            {
              key: "headers",
              label: `响应头${result ? ` (${Object.keys(result.headers).length})` : ""}`,
              children: (
                <Table
                  size="small"
                  rowKey="name"
                  pagination={false}
                  columns={[
                    { title: "名称", dataIndex: "name", key: "name", width: "35%" },
                    { title: "值", dataIndex: "value", key: "value" },
                  ]}
                  dataSource={headerRows}
                  locale={{ emptyText: "暂无响应头" }}
                />
              ),
            },
            ...(caseId != null ? [{
              key: "variables",
              label: `提取变量 (${Object.keys(result?.variables ?? {}).length})`,
              children: <Table
                size="small" rowKey="name" pagination={false}
                columns={[
                  { title: "变量名", dataIndex: "name", width: "30%" },
                  { title: "值", dataIndex: "value", render: (value: unknown) => <pre className="post-operation-variable">{JSON.stringify(value, null, 2)}</pre> },
                ]}
                dataSource={Object.entries(result?.variables ?? {}).map(([name, value]) => ({ name, value }))}
                locale={{ emptyText: "尚未提取变量" }}
              />,
            }] : []),
          ]}
        />
      </div>
    </div>
  );
}

export default function ApiTestPage() {
  const [keyword, setKeyword] = useState("");
  const [searchName, setSearchName] = useState("");
  const [urlKeyword, setUrlKeyword] = useState("");
  const [searchUrl, setSearchUrl] = useState("");
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<ApiInterface[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const [curlOpen, setCurlOpen] = useState(false);
  const [curlText, setCurlText] = useState("");
  const [curlUseCommonToken, setCurlUseCommonToken] = useState(true);
  const [parsed, setParsed] = useState<ParsedCurl | null>(null);
  const [nameValue, setNameValue] = useState("");
  const [manualCreateOpen, setManualCreateOpen] = useState(false);
  const [manualName, setManualName] = useState("");
  const [manualSaving, setManualSaving] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [swaggerOpen, setSwaggerOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importingInterfaces, setImportingInterfaces] = useState(false);

  const [debugOpen, setDebugOpen] = useState(false);
  const [debugTarget, setDebugTarget] = useState<ApiInterface | null>(null);
  const [debugName, setDebugName] = useState("");
  const [editingDebugName, setEditingDebugName] = useState(false);
  const [debugNameSaving, setDebugNameSaving] = useState(false);

  const [generating, setGenerating] = useState(false);

  const load = useCallback(async (nextPage: number, nextPageSize: number, name: string, url: string) => {
    setLoading(true);
    try {
      const data = await fetchInterfaces({ name, url, page: nextPage, pageSize: nextPageSize });
      setItems(data.items);
      setTotal(data.total);
      setPage(data.page);
      setPageSize(data.page_size);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载接口失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(1, pageSize, searchName, searchUrl);
  }, [load, pageSize, searchName, searchUrl]);

  const openCreate = () => {
    setCurlText("");
    setCurlOpen(true);
  };

  const openManualCreate = () => {
    setManualName("");
    setManualCreateOpen(true);
  };

  const handleImportInterfaces = async () => {
    if (!importFile) {
      message.warning("请先选择导入文件");
      return;
    }
    setImportingInterfaces(true);
    try {
      const result = await parseApiInterfaceHar(importFile.name, await fileToBase64(importFile));
      let created = 0;
      for (const item of result.items) {
        try {
          await createApiInterface({
            name: item.name,
            method: item.method,
            url: item.url,
            config: item.config,
          });
          created += 1;
        } catch (error) {
          message.error(`第 ${item.entry} 条请求导入失败（已导入 ${created} 条）：${error instanceof Error ? error.message : "保存失败"}`);
          break;
        }
      }
      if (created) await load(1, pageSize, searchName, searchUrl);
      if (created === result.items.length) {
        message.success(`成功导入 ${created} 条接口`);
        setImportOpen(false);
        setImportFile(null);
      } else {
        setImportFile(null);
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : "导入接口失败");
      setImportFile(null);
    } finally {
      setImportingInterfaces(false);
    }
  };

  const handleManualCreate = async (config: ApiRequestConfig) => {
    const name = manualName.trim();
    if (!name) {
      message.warning("请输入接口名称");
      return;
    }
    const url = (config.url ?? "").trim();
    if (!url) {
      message.warning("请输入请求地址");
      return;
    }
    if (!/^https?:\/\//i.test(url)) {
      message.warning("地址需以 http:// 或 https:// 开头");
      return;
    }
    setManualSaving(true);
    try {
      await createApiInterface({
        name,
        method: config.method ?? "GET",
        url,
        config: { ...config },
      });
      message.success("已新建接口");
      setManualCreateOpen(false);
      await load(1, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
    } finally {
      setManualSaving(false);
    }
  };

  /** cURL 弹窗点确定：解析成功则打开「输入接口名」弹窗 */
  const handleCurlConfirm = () => {
    if (!curlText.trim()) {
      message.warning("请粘贴 cURL 命令");
      return false;
    }
    try {
      const p = parseCurl(curlText, { useCommonToken: curlUseCommonToken });
      setParsed(p);
      setNameValue(p.nameHint);
      setCurlOpen(false);
      return undefined;
    } catch (error) {
      message.error(error instanceof Error ? error.message : "cURL 解析失败");
      return false;
    }
  };

  /** 输入接口名弹窗点确定：创建接口入库 */
  const handleNameConfirm = async () => {
    if (!parsed) return;
    const name = nameValue.trim();
    if (!name) {
      message.warning("请输入接口名称");
      return false;
    }
    try {
      await createApiInterface({
        name,
        method: parsed.method,
        url: parsed.url,
        config: parsed.config as unknown as Record<string, unknown>,
      });
      message.success("已新建接口");
      setParsed(null);
      setNameValue("");
      await load(1, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
      return false;
    }
    return undefined;
  };

  const onDelete = async (item: ApiInterface) => {
    try {
      await deleteApiInterface(item.id);
      message.success("已删除");
      await load(page, pageSize, searchName, searchUrl);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "删除失败");
    }
  };

  /** 查看用例：新标签页打开独立用例页（不再用抽屉） */
  const openCasesInNewTab = (item: ApiInterface) => {
    const query = new URLSearchParams({ name: item.name, method: item.method, url: item.url });
    window.open(`/apitest/cases/${item.id}?${query.toString()}`, "_blank", "noopener");
  };

  const openDebug = (item: ApiInterface) => {
    setDebugTarget(item);
    setDebugName(item.name);
    setEditingDebugName(false);
    setDebugOpen(true);
  };

  const saveDebugName = async () => {
    if (!debugTarget) return;
    const name = debugName.trim();
    if (!name) {
      message.warning("接口名称不能为空");
      setDebugName(debugTarget.name);
      setEditingDebugName(false);
      return;
    }
    if (name === debugTarget.name) {
      setEditingDebugName(false);
      return;
    }

    setDebugNameSaving(true);
    try {
      const updated = await updateApiInterface(debugTarget.id, { name });
      setDebugTarget(updated);
      setDebugName(updated.name);
      setEditingDebugName(false);
      setItems((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      message.success("接口名称已更新");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "更新接口名称失败");
      setDebugName(debugTarget.name);
      setEditingDebugName(false);
    } finally {
      setDebugNameSaving(false);
    }
  };

  const onGenerate = async (item: ApiInterface) => {
    setGenerating(true);
    try {
      // 后台自动生成全部 4 类（正向/负向/边界值/安全性）用例，后端默认全选
      const res = await generateApiCases(item.id);
      message.success(res.created > 0 ? `已生成 ${res.created} 条用例` : "没有新增用例（已存在）");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "生成用例失败");
    } finally {
      setGenerating(false);
    }
  };

  const columns: ColumnsType<ApiInterface> = [
    {
      title: "接口名称",
      dataIndex: "name",
      key: "name",
      ellipsis: true,
      render: (name: string) => (
        <Tooltip title={name}>
          <span
            style={{
              display: "block",
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {name}
          </span>
        </Tooltip>
      ),
    },
    {
      title: "接口方法",
      dataIndex: "method",
      key: "method",
      width: 130,
      render: (method: HttpMethod) => <Tag color={HTTP_METHOD_COLOR[method]}>{method}</Tag>,
    },
    {
      title: "接口地址",
      dataIndex: "url",
      key: "url",
      ellipsis: true,
      render: (url: string) => {
        let display = url;
        try {
          const u = new URL(url);
          const path = url.includes("{") ? u.pathname.replace(/%7B/gi, "{").replace(/%7D/gi, "}") : u.pathname;
          display = `${path}${u.search}` || url;
        } catch {
          /* 非标准 URL 时回退显示原值 */
        }
        return (
          <Tooltip title={url}>
            <span style={{ fontFamily: "monospace" }}>{display}</span>
          </Tooltip>
        );
      },
    },
    {
      title: "操作",
      key: "actions",
      width: 340,
      render: (_, item) => (
        <Space size={4}>
          <Button type="link" icon={<BugOutlined />} onClick={() => openDebug(item)}>
            调试
          </Button>
          <Button type="link" icon={<ExportOutlined />} onClick={() => openCasesInNewTab(item)}>
            查看用例
          </Button>
          <Button type="link" loading={generating} onClick={() => void onGenerate(item)}>
            生成用例
          </Button>
          <Popconfirm title="确认删除该接口？" onConfirm={() => void onDelete(item)}>
            <Button type="link" danger>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <div className="page-card">
      <AllApiCasesRun renderToolbar={runButton => <div className="toolbar toolbar-filters">
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索接口名"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onPressEnter={() => setSearchName(keyword.trim())}
          style={{ width: 260 }}
        />
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索接口地址"
          value={urlKeyword}
          onChange={(e) => setUrlKeyword(e.target.value)}
          onPressEnter={() => setSearchUrl(urlKeyword.trim())}
          style={{ width: 300 }}
        />
        <Space wrap style={{ marginLeft: "auto" }}>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            导入 cURL
          </Button>
          {runButton}
          <Button type="primary" icon={<PlusOutlined />} onClick={openManualCreate}>
            新增接口
          </Button>
          <Button
            type="primary"
            icon={<UploadOutlined />}
            onClick={() => {
              setImportFile(null);
              setImportOpen(true);
            }}
          >
            批量导入HAR
          </Button>
          <Button type="primary" icon={<UploadOutlined />} onClick={() => setSwaggerOpen(true)}>
            导入 Swagger
          </Button>
        </Space>
      </div>} />

      <Table
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={items}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 条 · 每页 ${pageSize} 条`,
          onChange: (nextPage) => void load(nextPage, pageSize, searchName, searchUrl),
        }}
      />

      {swaggerOpen && <SwaggerImportModal onClose={() => setSwaggerOpen(false)}
        onImported={() => void load(1, pageSize, searchName, searchUrl)} />}

      <Modal
        title="导入 cURL"
        open={curlOpen}
        onCancel={() => setCurlOpen(false)}
        onOk={handleCurlConfirm}
        destroyOnClose
        okText="确定"
        cancelText="取消"
        width={640}
      >
        <div style={{ marginBottom: 8 }}>
          <span>粘贴 cURL 数据（Bash cURL）</span>
          <Tooltip title="浏览器 F12 → Network → 右键请求 → Copy → Copy as cURL（bash），粘贴到此处即可自动识别方法、地址、参数、请求头和请求体。">
            <a style={{ marginLeft: 8 }}>使用帮助</a>
          </Tooltip>
        </div>
        <Input.TextArea
          value={curlText}
          onChange={(e) => setCurlText(e.target.value)}
          placeholder={"curl --request GET \\\n  --url http://www.google.com"}
          autoSize={{ minRows: 10, maxRows: 20 }}
          className="apitest-textarea"
        />
        <Checkbox
          checked={curlUseCommonToken}
          onChange={(e) => setCurlUseCommonToken(e.target.checked)}
          style={{ marginTop: 8 }}
        >
          是否用固定token
        </Checkbox>
      </Modal>

      <Modal
        title="批量导入HAR"
        open={importOpen}
        onCancel={() => {
          setImportOpen(false);
          setImportFile(null);
        }}
        onOk={() => void handleImportInterfaces()}
        confirmLoading={importingInterfaces}
        closable={!importingInterfaces}
        maskClosable={!importingInterfaces}
        keyboard={!importingInterfaces}
        cancelButtonProps={{ disabled: importingInterfaces }}
        okText="开始导入"
        cancelText="取消"
        destroyOnClose
      >
        <div
          style={{
            border: "1px solid var(--app-line)",
            borderRadius: 8,
            padding: 16,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 8 }}>导入文件</div>
          <div style={{ color: "var(--app-muted)", lineHeight: 1.7, marginBottom: 8 }}>
            <div>仅支持 Charles 导出的 .har 文件。</div>
            <div>每条请求导入为一个接口，接口名称取 URL 路径，不含域名和查询参数。</div>
          </div>
          <Upload.Dragger
            accept=".har"
            maxCount={1}
            showUploadList={false}
            disabled={importingInterfaces}
            beforeUpload={(file) => {
              if (!/\.har$/i.test(file.name)) {
                message.error("仅支持 Charles 导出的 .har 文件");
                return Upload.LIST_IGNORE;
              }
              setImportFile(file);
              return false;
            }}
            onRemove={() => {
              setImportFile(null);
              return true;
            }}
          >
            <p className="ant-upload-drag-icon">
              <UploadOutlined style={{ color: "var(--app-primary)" }} />
            </p>
            {importFile ? (
              <Tooltip title={importFile.name}>
                <p
                  className="ant-upload-text"
                  style={{
                    display: "block",
                    maxWidth: "100%",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {importFile.name}
                </p>
              </Tooltip>
            ) : (
              <p className="ant-upload-text">
                拖拽文件到当前区域，或点击导入文件
              </p>
            )}
          </Upload.Dragger>
        </div>
      </Modal>

      <Drawer
        title="新增接口"
        open={manualCreateOpen}
        onClose={() => setManualCreateOpen(false)}
        width={820}
        destroyOnClose
      >
        <div style={{ marginBottom: 16 }}>
          <Input
            value={manualName}
            onChange={(event) => setManualName(event.target.value)}
            placeholder="请输入接口名称"
            maxLength={128}
          />
        </div>
        <RequestTester
          initial={{ body_mode: "json" }}
          defaultMethod="GET"
          defaultUrl=""
          onSave={(config) => void handleManualCreate(config)}
          saveLabel="保存接口"
          saving={manualSaving}
          urlPlaceholder="请输入接口地址url"
        />
      </Drawer>

      <Modal
        title="输入接口名称"
        open={!!parsed}
        onCancel={() => setParsed(null)}
        onOk={() => void handleNameConfirm()}
        destroyOnClose
        okText="确定"
        cancelText="取消"
      >
        {parsed ? (
          <div style={{ marginBottom: 12 }}>
            <Space size={6} style={{ maxWidth: "100%" }}>
              <Tag color={HTTP_METHOD_COLOR[parsed.method]}>{parsed.method}</Tag>
              <Tooltip title={parsed.url}>
                <span
                  style={{
                    fontFamily: "monospace",
                    color: "var(--app-muted)",
                    display: "inline-block",
                    maxWidth: 470,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    verticalAlign: "middle",
                  }}
                >
                  {parsed.url}
                </span>
              </Tooltip>
            </Space>
          </div>
        ) : null}
        <Input
          value={nameValue}
          onChange={(e) => setNameValue(e.target.value)}
          placeholder="请输入接口名称"
          maxLength={128}
          autoFocus
          onPressEnter={() => void handleNameConfirm()}
        />
      </Modal>

      <Drawer
        title={
          debugTarget ? (
            <Space size={8}>
              <span>接口名称：</span>
              {editingDebugName ? (
                <Input
                  value={debugName}
                  onChange={(event) => setDebugName(event.target.value)}
                  onPressEnter={(event) => event.currentTarget.blur()}
                  onBlur={() => void saveDebugName()}
                  disabled={debugNameSaving}
                  maxLength={128}
                  autoFocus
                  aria-label="接口名称"
                  style={{ width: 240 }}
                />
              ) : (
                <>
                  <span>{debugTarget.name}</span>
                  <Button
                    type="text"
                    size="small"
                    icon={<EditOutlined />}
                    aria-label="编辑接口名称"
                    title="编辑接口名称"
                    onClick={() => {
                      setDebugName(debugTarget.name);
                      setEditingDebugName(true);
                    }}
                  />
                </>
              )}
            </Space>
          ) : "调试"
        }
        open={debugOpen}
        onClose={() => setDebugOpen(false)}
        width={820}
        destroyOnClose
      >
        {debugTarget ? (
          <RequestTester
            initial={debugTarget.config}
            defaultMethod={debugTarget.method}
            defaultUrl={debugTarget.url}
            interfaceId={debugTarget.id}
            updatedAtToken={debugTarget.updated_at_token}
            onInterfaceUpdated={(updated) => {
              setDebugTarget(updated);
              setItems((previous) => previous.map((item) => (item.id === updated.id ? updated : item)));
            }}
          />
        ) : null}
      </Drawer>
    </div>
  );
}
