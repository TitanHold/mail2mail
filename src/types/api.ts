export interface DiscoveredLogFile {
  file: string;
  name: string;
  directory: string;
  sizeBytes: number;
  updatedAt: string;
  lineCount: number;
  runId: string | null;
  status: string | null;
}

export interface LogContentResponse {
  file: string;
  name: string;
  sizeBytes: number;
  updatedAt: string;
  content: string;
}

export interface DiscoveredBatchFile {
  file: string;
  name: string;
  directory: string;
  sizeBytes: number;
  updatedAt: string;
  queueName: string;
  jobCount: number;
  status: string | null;
}

export interface BatchContentResponse {
  file: string;
  name: string;
  sizeBytes: number;
  updatedAt: string;
  content: string;
}
