import { useCallback, useEffect, useState } from "react";
import { Button, Form, InputNumber, Modal, Popconfirm, Select, Space, Switch, Table, TimePicker, message } from "antd";
import { PlusOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import dayjs, { type Dayjs } from "dayjs";
import customParseFormat from "dayjs/plugin/customParseFormat";
import { createSchedule, deleteSchedule, fetchSchedules, updateSchedule } from "../api";
import {
  SCHEDULE_REPORT_PATHS,
  SCHEDULE_TARGET_OPTIONS,
  SCHEDULE_TYPE_OPTIONS,
  WEEKDAY_OPTIONS,
  type ScheduledJob,
  type ScheduleTarget,
  type ScheduleType,
} from "../types";

dayjs.extend(customParseFormat);

interface ScheduleFormValues {
  target?: ScheduleTarget;
  schedule_type: ScheduleType;
  weekday?: number;
  time?: Dayjs;
  interval_hours?: number;
}

export default function ScheduleListPage() {
  const [form] = Form.useForm<ScheduleFormValues>();
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<ScheduledJob[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(20);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ScheduledJob | null>(null);
  const scheduleType = Form.useWatch("schedule_type", form);

  const load = useCallback(async (nextPage: number) => {
    setLoading(true);
    try {
      const data = await fetchSchedules({ page: nextPage, pageSize });
      setItems(data.items);
      setTotal(data.total);
      setPage(data.page);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "加载定时任务失败");
    } finally {
      setLoading(false);
    }
  }, [pageSize]);

  useEffect(() => {
    void load(1);
  }, [load]);

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({
      schedule_type: "daily",
      time: dayjs("09:00", "HH:mm"),
      interval_hours: 1,
      weekday: 0,
    });
    setModalOpen(true);
  };

  const openEdit = (row: ScheduledJob) => {
    setEditing(row);
    form.setFieldsValue({
      target: row.target ?? undefined,
      schedule_type: row.schedule_type,
      weekday: row.weekday ?? 0,
      interval_hours: row.interval_hours ?? 1,
      time: dayjs(`${String(row.hour ?? 9).padStart(2, "0")}:${String(row.minute ?? 0).padStart(2, "0")}`, "HH:mm"),
    });
    setModalOpen(true);
  };

  const submitForm = async () => {
    const values = await form.validateFields();
    const time = values.time;
    const timing = {
      schedule_type: values.schedule_type,
      hour: values.schedule_type === "interval" ? null : time?.hour() ?? 0,
      minute: values.schedule_type === "interval" ? null : time?.minute() ?? 0,
      weekday: values.schedule_type === "weekly" ? values.weekday ?? 0 : null,
      interval_hours: values.schedule_type === "interval" ? values.interval_hours ?? 1 : null,
    };
    try {
      if (editing) {
        await updateSchedule(editing.id, {
          ...timing,
          enabled: editing.enabled,
        });
        message.success("已保存");
      } else {
        await createSchedule({
          target: values.target as ScheduleTarget,
          ...timing,
          enabled: true,
        });
        message.success("已新建定时任务");
      }
      setModalOpen(false);
      await load(editing ? page : 1);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
    }
  };

  const onToggle = async (row: ScheduledJob, enabled: boolean) => {
    try {
      await updateSchedule(row.id, { enabled });
      setItems((prev) => prev.map((item) => (item.id === row.id ? { ...item, enabled } : item)));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "更新失败");
    }
  };

  const onDelete = async (row: ScheduledJob) => {
    try {
      await deleteSchedule(row.id);
      message.success("已删除");
      await load(page);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "删除失败");
    }
  };

  const columns: ColumnsType<ScheduledJob> = [
    {
      title: "任务名称",
      dataIndex: "task_name",
      key: "task_name",
      render: (value: string, row) => (row.task_deleted ? `${value}（已删除）` : value),
    },
    { title: "定时规则", dataIndex: "rule", key: "rule", width: 200 },
    {
      title: "上次执行",
      dataIndex: "last_run_at",
      key: "last_run_at",
      width: 180,
      render: (value: string | null) => value || "—",
    },
    {
      title: "启用",
      dataIndex: "enabled",
      key: "enabled",
      width: 90,
      render: (value: boolean, row) => (
        <Switch
          checked={value}
          disabled={row.task_deleted}
          onChange={(checked) => void onToggle(row, checked)}
        />
      ),
    },
    {
      title: "操作",
      key: "actions",
      width: 220,
      render: (_, row) => (
        <Space size={4}>
          <Button type="link" onClick={() => openEdit(row)}>
            编辑
          </Button>
          <Button
            type="link"
            onClick={() => {
              const target = (row.target ?? "api_cases") as ScheduleTarget;
              const path = SCHEDULE_REPORT_PATHS[target] || "/schedules/apitest_report";
              const url = `${path}?scheduleId=${row.id}&target=${target}&name=${encodeURIComponent(row.task_name ?? "")}`;
              window.open(url, "_blank", "noopener");
            }}
          >
            查看报告
          </Button>
          <Popconfirm
            title="若正在执行，删除将立即中止本轮执行，确认删除？"
            onConfirm={() => void onDelete(row)}
          >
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
      <div className="toolbar">
        <span />
        <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
          新建定时任务
        </Button>
      </div>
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
          onChange: (nextPage) => {
            void load(nextPage);
          },
        }}
      />
      <Modal
        title={editing ? "编辑定时任务" : "新建定时任务"}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={() => void submitForm()}
        destroyOnClose
        okText="确定"
        cancelText="取消"
      >
        <Form form={form} layout="vertical">
          <Form.Item name="target" label="测试任务" rules={[{ required: true, message: "请选择测试任务" }]}>
            <Select
              placeholder="请选择测试任务"
              options={[...SCHEDULE_TARGET_OPTIONS]}
              disabled={Boolean(editing)}
            />
          </Form.Item>
          <Form.Item name="schedule_type" label="定时方式" rules={[{ required: true, message: "请选择定时方式" }]}>
            <Select options={[...SCHEDULE_TYPE_OPTIONS]} />
          </Form.Item>
          {scheduleType === "weekly" ? (
            <Form.Item name="weekday" label="星期" rules={[{ required: true, message: "请选择星期" }]}>
              <Select options={[...WEEKDAY_OPTIONS]} />
            </Form.Item>
          ) : null}
          {scheduleType === "interval" ? (
            <Form.Item name="interval_hours" label="间隔小时" rules={[{ required: true, message: "请填写间隔小时" }]}>
              <InputNumber<number> min={1} max={168} step={1} precision={0} addonAfter="小时" changeOnWheel parser={(v) => ((v ?? "").replace(/[^\d]/g, "") as unknown as number)} style={{ width: "100%" }} />
            </Form.Item>
          ) : (
            <Form.Item name="time" label="执行时间" rules={[{ required: true, message: "请选择时间" }]}>
              <TimePicker format="HH:mm" minuteStep={1} inputReadOnly style={{ width: "100%" }} />
            </Form.Item>
          )}
        </Form>
      </Modal>
    </div>
  );
}
