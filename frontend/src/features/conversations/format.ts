import type { SiteAiJobState } from '@/features/site_ai/types';

export const activeStates = new Set<SiteAiJobState>([
  'queued', 'waiting_dependency', 'draining', 'cancelling', 'generating', 'validating', 'publishing',
]);

const states: Record<string, string> = {
  queued: '等待执行', waiting_dependency: '等待关联任务', draining: '等待当前运行结束',
  cancelling: '正在停止', generating: '正在执行', validating: '正在验证',
  awaiting_review: '待审核', publishing: '正在发布', succeeded: '已完成',
  failed: '失败', cancelled: '已取消', rejected: '已拒绝',
};

const scenes: Record<string, string> = {
  discovery: '选包', initial_generation: '生成', validation_repair: '验证返修',
  review_revision: '审核后修改', activation_repair: '发布返修', manual_repair: '手动对话',
  runtime_diagnosis: '运行修复', review: '审核', authoring: '生成 / 修复',
};

export const stateLabel = (state: string | null) => state ? states[state] ?? state : '尚未执行';
export const sceneLabel = (scene: string | null) => scene ? scenes[scene] ?? scene : '执行';
export const timestamp = (value: string | null) => value ? new Date(value).toLocaleString() : '—';
export const contentText = (value: unknown) => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
export const conversationHref = (id?: number | null, packageId?: number | null) => {
  const path = id == null ? '/conversations' : `/conversations/${id}`;
  return packageId == null ? path : `${path}?package_id=${packageId}`;
};
