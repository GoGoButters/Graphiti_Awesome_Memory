import apiClient from './apiClient';
import type { SetupStatus, SetupResponse, LoginResponse } from './types';

export async function getSetupStatus(): Promise<SetupStatus> {
  const res = await apiClient.get<SetupStatus>('/admin/setup/status');
  return res.data;
}

export async function setup(data: { token: string; password: string }): Promise<SetupResponse> {
  const res = await apiClient.post<SetupResponse>('/admin/setup', data);
  return res.data;
}

export async function login(password: string): Promise<LoginResponse> {
  const res = await apiClient.post<LoginResponse>('/admin/login', { password });
  return res.data;
}
