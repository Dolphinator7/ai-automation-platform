export type TenantId = string;
export type WorkflowStatus = 'DRAFT' | 'ACTIVE' | 'PAUSED' | 'ARCHIVED';
export type ExecutionStatus = 'QUEUED' | 'RUNNING' | 'WAITING_APPROVAL' | 'COMPLETED' | 'FAILED' | 'CANCELLED';

export interface Tenant {
  id: TenantId;
  name: string;
  slug: string;
}

export interface WorkflowSummary {
  id: string;
  tenantId: TenantId;
  name: string;
  status: WorkflowStatus;
  trigger: string;
  version: number;
}

export interface ApiErrorResponse {
  error: {
    code: string;
    message: string;
    request_id: string;
    details?: Record<string, unknown>;
  };
}
