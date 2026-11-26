"use client";

import { useCallback, useEffect, useRef, useState, type DependencyList } from "react";
import { ApiError, api, isTaskActive, type TaskStatusEvent, type TaskStatus, type TranslationTaskResponse } from "@/lib/api";

export function getErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.detail;
  if (error instanceof TypeError) {
    return "Не удалось подключиться к серверу. Убедитесь, что backend запущен.";
  }
  if (error instanceof Error) return error.message;
  return String(error);
}

export interface ApiData<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
}

interface FetchState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
}

/** Minimal fetch-on-mount hook with manual refresh. */
export function useApiData<T>(
  fetcher: () => Promise<T>,
  deps: DependencyList,
  enabled = true
): ApiData<T> {
  const [state, setState] = useState<FetchState<T>>({
    data: null,
    error: null,
    loading: enabled,
  });
  const fetcherRef = useRef(fetcher);
  useEffect(() => {
    fetcherRef.current = fetcher;
  });
  const [tick, setTick] = useState(0);

  const refresh = useCallback(() => {
    setTick((t) => t + 1);
    setState((s) => ({ ...s, loading: true }));
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    fetcherRef
      .current()
      .then((result) => {
        if (!cancelled) setState({ data: result, error: null, loading: false });
      })
      .catch((e: unknown) => {
        if (!cancelled)
          setState((s) => ({
            data: s.data,
            error: getErrorMessage(e),
            loading: false,
          }));
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick, enabled]);

  return {
    data: state.data,
    loading: enabled && state.loading,
    error: state.error,
    refresh,
  };
}

interface TaskState {
  taskId: string | null;
  task: TranslationTaskResponse | null;
  error: string | null;
  loading: boolean;
  /** Last seen non-terminal status — used to locate where a failure hit. */
  lastActiveStatus: TaskStatus | null;
}

export interface TranslationTaskState {
  task: TranslationTaskResponse | null;
  loading: boolean;
  error: string | null;
  /** True while a live SSE connection to the task event stream is open. */
  liveConnected: boolean;
  /** Last seen active status before the task became failed/cancelled. */
  lastActiveStatus: TaskStatus | null;
  refetch: () => Promise<void>;
}

function mergeTask(prev: TaskState, task: TranslationTaskResponse): TaskState {
  return {
    taskId: task.task_id,
    task,
    error: null,
    loading: false,
    lastActiveStatus: isTaskActive(task.status)
      ? task.status
      : prev.lastActiveStatus,
  };
}

/**
 * Tracks a translation task: initial fetch, live updates over native
 * EventSource (GET /api/translations/{id}/events), and a 3s polling fallback
 * used while the SSE connection is down and the task is still active.
 */
export function useTranslationTask(taskId: string | null): TranslationTaskState {
  const [state, setState] = useState<TaskState>({
    taskId: null,
    task: null,
    error: null,
    loading: false,
    lastActiveStatus: null,
  });
  const [live, setLive] = useState<{ taskId: string | null; connected: boolean }>({
    taskId: null,
    connected: false,
  });
  const taskIdRef = useRef(taskId);
  useEffect(() => {
    taskIdRef.current = taskId;
  });

  const refetch = useCallback(async () => {
    const id = taskIdRef.current;
    if (!id) return;
    try {
      const fresh = await api.getTranslation(id);
      if (taskIdRef.current === id)
        setState((prev) => mergeTask({ ...prev }, fresh));
    } catch (e: unknown) {
      if (taskIdRef.current === id)
        setState((prev) => ({
          ...prev,
          taskId: id,
          error: getErrorMessage(e),
          loading: false,
        }));
    }
  }, []);

  useEffect(() => {
    if (!taskId) return;
    let cancelled = false;
    api
      .getTranslation(taskId)
      .then((fresh) => {
        if (!cancelled)
          setState((prev) => mergeTask({ ...prev, lastActiveStatus: null }, fresh));
      })
      .catch((e: unknown) => {
        if (!cancelled)
          setState({
            taskId,
            task: null,
            error: getErrorMessage(e),
            loading: false,
            lastActiveStatus: null,
          });
      });
    return () => {
      cancelled = true;
    };
  }, [taskId]);

  const current = state.taskId === taskId ? state : null;
  const task = current?.task ?? null;
  const active = task ? isTaskActive(task.status) : false;

  // Live SSE subscription while the task is active.
  useEffect(() => {
    if (!taskId || !active) return;
    const es = new EventSource(
      `/api/translations/${encodeURIComponent(taskId)}/events`
    );

    const applySnapshot = (data: TaskStatusEvent) => {
      setState((prev) => {
        if (prev.taskId !== data.task_id || !prev.task) return prev;
        return {
          ...prev,
          task: {
            ...prev.task,
            status: data.status,
            progress_percent: data.progress_percent,
            status_message: data.status_message ?? prev.task.status_message,
          },
          lastActiveStatus: isTaskActive(data.status)
            ? data.status
            : prev.lastActiveStatus,
        };
      });
    };

    es.onopen = () => setLive({ taskId, connected: true });
    es.onerror = () => setLive({ taskId, connected: false });

    es.addEventListener("status", (ev) => {
      try {
        applySnapshot(
          JSON.parse((ev as MessageEvent<string>).data) as TaskStatusEvent
        );
      } catch {
        // malformed payload — ignore, polling will catch up
      }
    });

    // Server-sent `done` / `error` events end the stream; re-fetch the final
    // task state (result, cost, error fields live only in the REST response).
    const onServerTerminal = (ev: Event) => {
      if (ev instanceof MessageEvent && typeof ev.data === "string" && ev.data) {
        try {
          const data = JSON.parse(ev.data) as Partial<TaskStatusEvent>;
          if (data.status) applySnapshot(data as TaskStatusEvent);
        } catch {
          // ignore
        }
      }
      es.close();
      setLive({ taskId, connected: false });
      void refetch();
    };
    es.addEventListener("done", onServerTerminal);

    // Note: connection failures also dispatch type "error" on EventSource;
    // distinguish by absence of `data` (server events always carry JSON).
    es.addEventListener("error", (ev) => {
      if (ev instanceof MessageEvent) onServerTerminal(ev);
      // otherwise: connection error — native EventSource keeps retrying
    });

    return () => {
      es.close();
      setLive({ taskId, connected: false });
    };
  }, [taskId, active, refetch]);

  // Polling fallback while SSE is disconnected and the task is still running.
  useEffect(() => {
    if (!taskId || !active || (live.taskId === taskId && live.connected)) return;
    const timer = setInterval(() => {
      void refetch();
    }, 3000);
    return () => clearInterval(timer);
  }, [taskId, active, live, refetch]);

  return {
    task,
    loading: current ? current.loading : true,
    error: current?.error ?? null,
    liveConnected: live.taskId === taskId && live.connected,
    lastActiveStatus: current?.lastActiveStatus ?? null,
    refetch,
  };
}
