import { useSearchParams } from "react-router-dom";
import { ExecutionHistoryBody } from "../components/ExecutionHistory";

/** 定时巡检「查看报告」独立页面：在新浏览器标签页打开，按任务类型走不同路由。返回按钮在顶部导航行。 */
export default function ScheduleReportPage() {
  const [params] = useSearchParams();
  const scheduleIdParam = params.get("scheduleId");
  const scheduleId = scheduleIdParam ? Number(scheduleIdParam) : undefined;
  const target = params.get("target") || undefined;

  return (
    <div style={{ padding: 16 }}>
      <ExecutionHistoryBody scheduleId={scheduleId} target={target} />
    </div>
  );
}
