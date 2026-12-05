import { useRef } from "react";
import { Button, Dropdown, Input, Tooltip, type InputProps, type InputRef } from "antd";

const OPTIONS = [
  { key: "{{$timestamp}}", label: "当前时间戳 · 秒级（10 位）" },
  { key: "{{$timestamp_ms}}", label: "当前时间戳 · 毫秒级（13 位）" },
  { key: "{{$timestamp_us}}", label: "当前时间戳 · 微秒级（16 位）" },
];

export function insertDynamicValue(text: string, token: string, start: number, end: number, jsonBody = false) {
  let quoted = false, escaped = false;
  if (jsonBody) {
    for (const character of text.slice(0, start)) {
      if (escaped) escaped = false;
      else if (character === "\\" && quoted) escaped = true;
      else if (character === '"') quoted = !quoted;
    }
  }
  const inserted = jsonBody && !quoted ? JSON.stringify(token) : token;
  return { value: text.slice(0, start) + inserted + text.slice(end), cursor: start + inserted.length };
}

export function DynamicValuePicker({ compact, disabled, onSelect, label = "动态值" }: {
  compact?: boolean; disabled?: boolean; onSelect: (placeholder: string) => void; label?: string;
}) {
  return <Dropdown trigger={["click"]} disabled={disabled} menu={{ items: OPTIONS, onClick: ({ key }) => onSelect(key) }}>
    <Button size="small" type={compact ? "text" : "default"} disabled={disabled} className={compact ? "apitest-dynamic-trigger" : ""}
      aria-label={label} onMouseDown={(event) => event.preventDefault()}>
      <span className="apitest-fx">ƒx</span>{compact ? null : " 动态值 ▾"}
    </Button>
  </Dropdown>;
}

interface DynamicInputProps extends Omit<InputProps, "value"> {
  value: string; dynamicValues?: boolean; onDynamicValue: (value: string) => void;
}

export function DynamicValueInput({ value, dynamicValues, onDynamicValue, ...props }: DynamicInputProps) {
  const input = useRef<InputRef>(null);
  return <Input {...props} value={value} ref={input} type={dynamicValues && props.type === "number" ? "text" : props.type}
    suffix={dynamicValues ? <Tooltip title="插入动态值"><span><DynamicValuePicker compact disabled={props.disabled}
      label={`${props.placeholder || "参数值"}动态值`} onSelect={(token) => {
        const element = input.current?.input;
        const result = insertDynamicValue(value, token, element?.selectionStart ?? value.length, element?.selectionEnd ?? value.length);
        onDynamicValue(result.value);
        requestAnimationFrame(() => { input.current?.focus(); input.current?.input?.setSelectionRange(result.cursor, result.cursor); });
      }} /></span></Tooltip> : props.suffix} />;
}
