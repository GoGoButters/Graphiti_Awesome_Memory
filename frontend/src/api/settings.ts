import apiClient from './apiClient';
import type {
  SettingsResponse,
  TestSlotResponse,
  SaveSettingsResponse,
  ChangePasswordRequest,
} from './types';

export async function getSettings(): Promise<SettingsResponse> {
  const res = await apiClient.get<SettingsResponse>('/admin/settings');
  return res.data;
}

export async function testSlot(data: {
  slot: string;
  base_url: string;
  api_key: string;
  model: string;
}): Promise<TestSlotResponse> {
  const res = await apiClient.post<TestSlotResponse>('/admin/settings/test', data);
  return res.data;
}

export async function saveSettings(
  values: Record<string, string>,
  reembed = false
): Promise<SaveSettingsResponse> {
  const res = await apiClient.put<SaveSettingsResponse>('/admin/settings', {
    values,
    reembed,
  });
  return res.data;
}

export async function restoreSettings(): Promise<void> {
  await apiClient.post('/admin/settings/restore');
}

export async function changePassword(data: ChangePasswordRequest): Promise<void> {
  await apiClient.post('/admin/password', data);
}

export async function getReembedStatus(): Promise<{
  status: string;
  done: number;
  total: number;
  stage?: string;
  error?: string;
}> {
  const res = await apiClient.get('/admin/settings/reembed');
  return res.data;
}
