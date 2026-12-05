import { Button } from "antd";
import { CloseOutlined, InboxOutlined } from "@ant-design/icons";
import type { UploadFile } from "antd/es/upload/interface";

interface Props {
  files: UploadFile[];
  text: string;
  hint: string;
  onRemove: (uid: string) => void;
  disabled?: boolean;
}

export function BusinessUploadContent({ files, text, hint, onRemove, disabled }: Props) {
  const file = files[0];
  return <>
    <p className="ant-upload-drag-icon"><InboxOutlined /></p>
    <p>{text}</p>
    {file ? <div className="business-upload-file">
      <span className="business-upload-file-name" title={file.name}>{file.name}</span>
      <Button type="text" size="small" danger disabled={disabled} icon={<CloseOutlined />} aria-label={`移除文件：${file.name}`}
        onKeyDown={event => event.stopPropagation()}
        onClick={event => { event.preventDefault(); event.stopPropagation(); onRemove(file.uid); }} />
    </div> : <p className="ant-upload-hint">{hint}</p>}
  </>;
}
