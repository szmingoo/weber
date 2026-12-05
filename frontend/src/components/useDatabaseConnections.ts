import { useCallback, useEffect, useRef, useState } from "react";
import { fetchDatabaseConnections } from "../api";
import type { DatabaseConnectionSummary } from "../types";

export function useDatabaseConnections(required: boolean) {
  const [connections, setConnections] = useState<DatabaseConnectionSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const current = ++sequence.current;
    setLoading(true); setError("");
    try {
      const all: DatabaseConnectionSummary[] = [];
      let page = 1;
      while (true) {
        const response = await fetchDatabaseConnections("", page++, 100);
        all.push(...response.items);
        if (all.length >= response.total || !response.items.length) break;
      }
      if (current === sequence.current) setConnections(all);
    } catch (failure) {
      if (current === sequence.current) setError(failure instanceof Error ? failure.message : "加载数据库连接失败");
    } finally {
      if (current === sequence.current) setLoading(false);
    }
  }, []);
  useEffect(() => { if (required) void refresh(); return () => { sequence.current++; }; }, [required, refresh]);
  return { connections, loading, error, refresh };
}
