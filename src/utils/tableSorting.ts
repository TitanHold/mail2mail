import type { BatchMigrationTask, BatchTaskStatus } from './batchQueueParser';
import type { JmapLogEvent, LogLevel } from './jmapLogParser';

export type SortDirection = 'asc' | 'desc';

export type EventSortColumn = 'line' | 'time' | 'level' | 'event' | 'duration';
export type EventPageSize = 25 | 50 | 100 | 'all';

export type BatchSortColumn = 'order' | 'name' | 'format' | 'status' | 'progress' | 'duration';

const LEVEL_RANK: Record<LogLevel, number> = {
  DEBUG: 0,
  INFO: 1,
  WARN: 2,
  ERROR: 3,
};

const BATCH_STATUS_RANK: Record<BatchTaskStatus, number> = {
  running: 0,
  failed: 1,
  completed: 2,
};

export function toggleSortDirection<T extends string>(
  currentColumn: T,
  currentDirection: SortDirection,
  nextColumn: T,
  defaultDirectionForColumn?: (col: T) => SortDirection
): { column: T; direction: SortDirection } {
  if (currentColumn === nextColumn) {
    return {
      column: nextColumn,
      direction: currentDirection === 'asc' ? 'desc' : 'asc',
    };
  }
  const initial = defaultDirectionForColumn ? defaultDirectionForColumn(nextColumn) : 'asc';
  return { column: nextColumn, direction: initial };
}

export function sortJmapEvents(
  events: JmapLogEvent[],
  column: EventSortColumn,
  direction: SortDirection
): JmapLogEvent[] {
  const dir = direction === 'asc' ? 1 : -1;
  return [...events].sort((a, b) => {
    let cmp = 0;
    if (column === 'line') {
      cmp = a.lineNumber - b.lineNumber;
    } else if (column === 'time') {
      const aMs = Date.parse(a.timestamp_utc);
      const bMs = Date.parse(b.timestamp_utc);
      if (Number.isFinite(aMs) && Number.isFinite(bMs)) {
        cmp = aMs - bMs;
      } else {
        cmp = a.timestamp_utc.localeCompare(b.timestamp_utc);
      }
    } else if (column === 'level') {
      cmp = (LEVEL_RANK[a.level] ?? 1) - (LEVEL_RANK[b.level] ?? 1);
    } else if (column === 'event') {
      cmp = a.event.localeCompare(b.event);
    } else if (column === 'duration') {
      const aDur = typeof a.duration_ms === 'number' && Number.isFinite(a.duration_ms) ? a.duration_ms : null;
      const bDur = typeof b.duration_ms === 'number' && Number.isFinite(b.duration_ms) ? b.duration_ms : null;
      if (aDur === null && bDur === null) {
        cmp = 0;
      } else if (aDur === null) {
        return 1; // Always push missing durations to the end regardless of direction
      } else if (bDur === null) {
        return -1;
      } else {
        cmp = aDur - bDur;
      }
    }
    if (cmp !== 0) return cmp * dir;
    return a.lineNumber - b.lineNumber;
  });
}

export interface PaginatedSlice<T> {
  items: T[];
  page: number;
  totalPages: number;
  startIndex: number;
  endIndex: number;
  totalItems: number;
}

export function paginateItems<T>(
  items: T[],
  requestedPage: number,
  pageSize: EventPageSize
): PaginatedSlice<T> {
  const totalItems = items.length;
  if (totalItems === 0) {
    return {
      items: [],
      page: 1,
      totalPages: 1,
      startIndex: 0,
      endIndex: 0,
      totalItems: 0,
    };
  }

  if (pageSize === 'all') {
    return {
      items,
      page: 1,
      totalPages: 1,
      startIndex: 1,
      endIndex: totalItems,
      totalItems,
    };
  }

  const safeSize = Math.max(1, pageSize);
  const totalPages = Math.max(1, Math.ceil(totalItems / safeSize));
  const clampedPage = Math.min(Math.max(1, Math.floor(requestedPage)), totalPages);
  const offset = (clampedPage - 1) * safeSize;
  const sliced = items.slice(offset, offset + safeSize);

  return {
    items: sliced,
    page: clampedPage,
    totalPages,
    startIndex: offset + 1,
    endIndex: offset + sliced.length,
    totalItems,
  };
}

export function sortBatchTasks(
  tasks: BatchMigrationTask[],
  column: BatchSortColumn,
  direction: SortDirection
): BatchMigrationTask[] {
  const dir = direction === 'asc' ? 1 : -1;
  const indexed = tasks.map((task, index) => ({ task, index }));
  indexed.sort((a, b) => {
    let cmp = 0;
    if (column === 'order') {
      cmp = a.index - b.index;
    } else if (column === 'name') {
      cmp = a.task.name.localeCompare(b.task.name);
    } else if (column === 'format') {
      cmp = a.task.targetFormat.localeCompare(b.task.targetFormat);
    } else if (column === 'status') {
      cmp = (BATCH_STATUS_RANK[a.task.status] ?? 99) - (BATCH_STATUS_RANK[b.task.status] ?? 99);
    } else if (column === 'progress') {
      const aPct = a.task.progressPct ?? -1;
      const bPct = b.task.progressPct ?? -1;
      cmp = aPct - bPct;
    } else if (column === 'duration') {
      const aDur = a.task.durationSec;
      const bDur = b.task.durationSec;
      if (aDur === null && bDur === null) {
        cmp = 0;
      } else if (aDur === null) {
        return 1;
      } else if (bDur === null) {
        return -1;
      } else {
        cmp = aDur - bDur;
      }
    }
    if (cmp !== 0) return cmp * dir;
    return a.index - b.index;
  });
  return indexed.map((entry) => entry.task);
}
