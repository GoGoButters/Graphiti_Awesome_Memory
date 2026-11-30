import apiClient from './apiClient';

export interface GraphNode {
  data: {
    id: string;
    label: string;
    degree: number;
    color?: string;
    summary?: string;
    created_at?: string;
  };
}

export interface GraphEdge {
  data: {
    id: string;
    source: string;
    target: string;
    label?: string;
    name?: string;
    invalid?: boolean;
  };
}

export interface GraphResponse {
  nodes: GraphNode[];
  edges: GraphEdge[];
  total_nodes: number;
  total_edges: number;
  truncated: boolean;
  limit: number;
}

export interface Episode {
  uuid: string;
  created_at: string;
  source: string;
  content: string;
}

export interface EpisodesResponse {
  episodes: Episode[];
}

export interface Community {
  uuid: string;
  name: string;
  summary: string;
  members: number;
  created_at?: string | null;
}

export interface CommunitiesResponse {
  communities: Community[];
}

export interface CommunityStatus {
  status: 'idle' | 'running' | 'done' | 'error';
  error?: string | null;
  communities?: number | null;
  built?: number;
  last_built_at?: string | null;
}

export async function getGraph(groupId: string, limit: number): Promise<GraphResponse> {
  const res = await apiClient.get<GraphResponse>(`/admin/users/${groupId}/graph`, {
    params: { limit },
  });
  return res.data;
}

export async function getEpisodes(groupId: string, limit = 100): Promise<Episode[]> {
  const res = await apiClient.get<EpisodesResponse>(`/admin/users/${groupId}/episodes`, {
    params: { limit },
  });
  return res.data.episodes;
}

export async function deleteEpisode(uuid: string): Promise<void> {
  await apiClient.delete(`/admin/episodes/${uuid}`);
}

export async function getCommunities(groupId: string): Promise<Community[]> {
  const res = await apiClient.get<CommunitiesResponse>(`/admin/users/${groupId}/communities`);
  return res.data.communities;
}

export async function getCommunityStatus(groupId: string): Promise<CommunityStatus> {
  const res = await apiClient.get<CommunityStatus>(`/admin/users/${groupId}/communities/status`);
  return res.data;
}

export async function buildCommunities(groupId: string): Promise<void> {
  await apiClient.post(`/admin/users/${groupId}/communities/build`);
}

export async function getCommunityMembers(
  groupId: string,
  communityId: string,
  limit: number
): Promise<GraphResponse> {
  const res = await apiClient.get<GraphResponse>(
    `/admin/users/${groupId}/communities/${communityId}/members`,
    { params: { limit } }
  );
  return res.data;
}
