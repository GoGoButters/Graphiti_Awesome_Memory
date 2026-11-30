import apiClient from './apiClient';
import type { BackupsResponse, RestoreResponse } from './types';

export async function getBackups(): Promise<BackupsResponse> {
  const res = await apiClient.get<BackupsResponse>('/admin/backups');
  return res.data;
}

export async function runBackup(): Promise<void> {
  await apiClient.post('/admin/backups/run');
}

export async function downloadFullBackup(): Promise<Blob> {
  const res = await apiClient.get('/admin/backup', { responseType: 'blob' });
  return res.data;
}

export async function downloadProfileBackup(groupId: string): Promise<Blob> {
  const res = await apiClient.get(`/admin/users/${groupId}/backup`, {
    responseType: 'blob',
  });
  return res.data;
}

export async function restoreBackup(
  file: File,
  newUserId?: string
): Promise<RestoreResponse> {
  const formData = new FormData();
  formData.append('file', file);
  const params = new URLSearchParams();
  if (newUserId) params.append('new_user_id', newUserId);
  const res = await apiClient.post<RestoreResponse>(
    `/admin/users/restore?${params.toString()}`,
    formData,
    { headers: { 'Content-Type': 'multipart/form-data' } }
  );
  return res.data;
}
