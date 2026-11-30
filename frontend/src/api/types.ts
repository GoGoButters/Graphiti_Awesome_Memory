// Setup
export interface SetupStatus {
  needs_setup: boolean;
  configured: boolean;
}

export interface SetupResponse {
  access_token: string;
}

// Profiles
export interface Profile {
  id: string;
  group_id: string;
  name: string;
  description: string;
  parent_id: string | null;
  preset: string | null;
  has_key: boolean;
  key_prefix: string | null;
  key_created_at: string | null;
  created_at: string;
  updated_at: string;
  episodes: number;
  pending: number;
  last_activity: string | null;
}

export interface ProfileCreateResponse {
  profile: Profile;
  key: string;
}

export interface ProfileKeyResponse {
  key: string;
  profile: Profile;
}

export interface Preset {
  id: string;
  name: string;
  agents: string;
  description: string;
}

export interface RouteTestResult {
  parts: { group_id: string; memory: string; text: string }[];
  fallback: string;
  ms: number;
}

export interface RouteLogItem {
  at: string;
  text: string;
  parts: { memory: string; group_id: string; text: string }[];
  fallback: string;
  ms: number;
}

// Settings
export interface SettingValue {
  set: boolean;
  hint: string;
}

export interface SettingSlot {
  base_url: string;
  api_key: string;
  model: string;
  kind: string;
  label: string;
  help: string;
}

export interface SettingField {
  key: string;
  group: string;
  type: 'str' | 'text' | 'int' | 'float' | 'bool' | 'select';
  options?: string[];
  label: string;
  help?: string;
  restart?: boolean;
}

export interface SettingsResponse {
  values: Record<string, string | SettingValue>;
  slots: Record<string, SettingSlot>;
  fields: SettingField[];
  groups: Record<string, string>;
  configured: boolean;
  reembed: {
    status: string;
    done: number;
    total: number;
    stage?: string;
    error?: string;
  };
}

export interface TestSlotResponse {
  ok: boolean;
  ms: number;
  reply?: string;
  dimensions?: number;
  top?: number;
  error?: string;
}

export interface SaveSettingsResponse {
  ok: boolean;
  checks?: Record<string, { ok: boolean; error?: string }>;
}

export interface SaveSettingsError {
  message: string;
  checks?: Record<string, { ok: boolean; error?: string }>;
  needs_reembed?: boolean;
  stored_dimensions?: number;
  new_dimensions?: number;
}

// Backups
export interface Backup {
  name: string;
  size: number;
  created_at: string;
}

export interface BackupsResponse {
  dir: string;
  backups: Backup[];
}

export interface RestoreResponse {
  status: string;
  message: string;
}

// Password
export interface ChangePasswordRequest {
  current: string;
  new: string;
}

// Login
export interface LoginResponse {
  access_token: string;
}
