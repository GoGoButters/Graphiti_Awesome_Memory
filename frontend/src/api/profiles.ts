import apiClient from './apiClient';
import type {
  Profile,
  ProfileCreateResponse,
  ProfileKeyResponse,
  Preset,
  RouteTestResult,
  RouteLogItem,
} from './types';

export interface ProfilesResponse {
  profiles: Profile[];
}

export interface PresetsResponse {
  presets: Preset[];
}

export interface RouteLogResponse {
  items: RouteLogItem[];
}

export async function getProfiles(): Promise<Profile[]> {
  const res = await apiClient.get<ProfilesResponse>('/admin/profiles');
  return res.data.profiles;
}

export async function createProfile(data: {
  name: string;
  description: string;
  parent_id?: string;
  preset?: string;
}): Promise<ProfileCreateResponse> {
  const res = await apiClient.post<ProfileCreateResponse>('/admin/profiles', data);
  return res.data;
}

export async function updateProfile(
  id: string,
  data: { name?: string; description?: string; parent_id?: string | null; preset?: string }
): Promise<Profile> {
  const res = await apiClient.patch<{ profile: Profile }>(`/admin/profiles/${id}`, data);
  return res.data.profile;
}

export async function issueKey(id: string): Promise<ProfileKeyResponse> {
  const res = await apiClient.post<ProfileKeyResponse>(`/admin/profiles/${id}/key`);
  return res.data;
}

export async function revokeKey(id: string): Promise<void> {
  await apiClient.delete(`/admin/profiles/${id}/key`);
}

export async function deleteProfile(
  id: string,
  deleteData: boolean
): Promise<{ ok: boolean; backup?: string }> {
  const res = await apiClient.delete(`/admin/profiles/${id}`, {
    params: { delete_data: deleteData },
  });
  return res.data;
}

export async function getPresets(): Promise<Preset[]> {
  const res = await apiClient.get<PresetsResponse>('/admin/presets');
  return res.data.presets;
}

export async function routeTest(
  id: string,
  data: {
    text: string;
    descriptions?: Record<string, string>;
    draft_name?: string;
  }
): Promise<RouteTestResult> {
  const res = await apiClient.post<RouteTestResult>(`/admin/profiles/${id}/route-test`, data);
  return res.data;
}

export async function getRouteLog(id: string, limit = 50): Promise<RouteLogItem[]> {
  const res = await apiClient.get<RouteLogResponse>(`/admin/profiles/${id}/route-log`, {
    params: { limit },
  });
  return res.data.items;
}
