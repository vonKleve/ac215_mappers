import { apiClient } from "./client";
import type { RecordPage, RecordTypesResponse } from "./types";

export async function getRecordTypes(): Promise<RecordTypesResponse> {
  const { data } = await apiClient.get<RecordTypesResponse>("/me/records");
  return data;
}

export async function getRecordPage(
  resourceType: string,
  offset: number = 0
): Promise<RecordPage> {
  const { data } = await apiClient.get<RecordPage>(
    `/me/records/${resourceType}`,
    { params: { offset } }
  );
  return data;
}
