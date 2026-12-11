/**
 * Where a citation such as Observation/123 leads: the Records tab on the record's type, with the
 * record to find (RecordsPanel loads pages until it has it, then scrolls to it and marks it).
 */
export function recordLink(recordId: string): string {
  const type = recordId.slice(0, recordId.indexOf("/"));
  return `/app/records?type=${encodeURIComponent(type)}&record=${encodeURIComponent(recordId)}`;
}
