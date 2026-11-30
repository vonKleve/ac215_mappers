import { useOutletContext } from "react-router-dom";
import type { Dispatch, SetStateAction } from "react";
import type { ChatMessage, RecordItem } from "@/api/types";

/**
 * What one login keeps while the user moves between tabs: the chat and the records loaded so far.
 * AppPage holds it, so it lives as long as the session's layout and is gone after logout.
 */
export interface LoadedRecords {
  records: RecordItem[];
  nextOffset: number | null;
}

export interface SessionData {
  messages: ChatMessage[];
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
  recordTypes: string[] | null; // null until loaded
  setRecordTypes: Dispatch<SetStateAction<string[] | null>>;
  loadedRecords: Record<string, LoadedRecords>;
  setLoadedRecords: Dispatch<SetStateAction<Record<string, LoadedRecords>>>;
  lastRecordType: string; // shown when the Records tab opens without ?type=
  setLastRecordType: Dispatch<SetStateAction<string>>;
}

export function useSessionData(): SessionData {
  return useOutletContext<SessionData>();
}
