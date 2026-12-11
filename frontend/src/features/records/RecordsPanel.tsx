import { useState, useEffect, useRef } from "react";
import { useLocation, useSearchParams } from "react-router";
import { getRecordTypes, getRecordPage } from "@/api/endpoints";
import type { RecordPage } from "@/api/endpoints";
import { apiErrorMessage } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Spinner } from "@/components/Spinner";
import { useSessionData } from "@/session/SessionData";
import type { SessionData } from "@/session/SessionData";
import styles from "./RecordsPanel.module.css";

export function RecordsPanel() {
  const [searchParams, setSearchParams] = useSearchParams();
  const {
    recordTypes, setRecordTypes, loadedRecords, setLoadedRecords, lastRecordType, setLastRecordType,
  } = useSessionData();
  const [typesError, setTypesError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // The type the error belongs to, so it does not show on another type; dismissed hides the banner
  // but keeps the failure, so the panel does not start a spinner that nothing will end
  const [pageError, setPageError] = useState<{ type: string; message: string; dismissed: boolean } | null>(null);

  // The URL holds the selected type, so a citation link (/app/records?type=Observation) opens it
  // (the tab link has no type, so it reopens the type chosen last)
  const requestedType = searchParams.get("type") ?? lastRecordType;
  const selectedType = recordTypes?.includes(requestedType) ? requestedType : "";
  const loaded = selectedType ? loadedRecords[selectedType] : undefined;
  const failed = pageError !== null && pageError.type === selectedType;
  // The first page is on its way: a type is selected, nothing loaded yet, and no failure
  const loading = selectedType !== "" && !loaded && !failed;

  // A citation link also names the record (&record=Observation/123): load pages until it is in the
  // list, then scroll to it and mark it
  const requestedRecord = searchParams.get("record");
  const target = selectedType && requestedRecord?.startsWith(`${selectedType}/`) ? requestedRecord : null;
  const found = target !== null && (loaded?.records.some((r) => r.id === target) ?? false);
  const searching = target !== null && !found && loaded?.nextOffset != null && !failed;
  const notFound = target !== null && !found && loaded !== undefined && loaded.nextOffset === null;
  const targetRow = useRef<HTMLTableRowElement>(null);
  // A new click on a citation, even the same one again, scrolls to the record again
  const { key: navigationKey } = useLocation();

  useEffect(() => {
    if (selectedType) setLastRecordType(selectedType);
  }, [selectedType, setLastRecordType]);

  // Record types: once per session
  useEffect(() => {
    if (recordTypes !== null) return;
    let cancelled = false;
    getRecordTypes()
      .then((types) => { if (!cancelled) setRecordTypes(types); })
      .catch((err) => { if (!cancelled) setTypesError(apiErrorMessage(err)); });
    return () => { cancelled = true; };
  }, [recordTypes, setRecordTypes]);

  // First page of a type: once per session
  useEffect(() => {
    if (!selectedType || loaded) return;
    let cancelled = false;
    getRecordPage(selectedType, 0)
      .then((page) => {
        if (!cancelled) {
          setLoadedRecords((prev) => ({
            ...prev, [selectedType]: { records: page.records, nextOffset: page.next_offset },
          }));
          // A page that loads ends an earlier failure of the same type
          setPageError((e) => (e?.type === selectedType ? null : e));
        }
      })
      .catch((err) => {
        if (!cancelled) setPageError({ type: selectedType, message: apiErrorMessage(err), dismissed: false });
      });
    return () => { cancelled = true; };
  }, [selectedType, loaded, setLoadedRecords]);

  // The next page while searching for the cited record
  const searchOffset = searching && loaded ? loaded.nextOffset : null;
  useEffect(() => {
    if (searchOffset === null) return;
    let cancelled = false;
    const type = selectedType;
    getRecordPage(type, searchOffset)
      .then((page) => {
        if (!cancelled) {
          setLoadedRecords((prev) => appendPage(prev, type, searchOffset, page));
          setPageError((e) => (e?.type === type ? null : e));
        }
      })
      .catch((err) => {
        if (!cancelled) setPageError({ type, message: apiErrorMessage(err), dismissed: false });
      });
    return () => { cancelled = true; };
  }, [searchOffset, selectedType, setLoadedRecords]);

  useEffect(() => {
    if (found) targetRow.current?.scrollIntoView({ block: "center" });
  }, [found, target, navigationKey]);

  const handleTypeChange = (type: string) => {
    setPageError(null);
    setSearchParams(type ? { type } : {});
  };

  const handleLoadMore = async () => {
    if (!loaded || loaded.nextOffset === null) return;
    const type = selectedType;
    const offset = loaded.nextOffset;
    setLoadingMore(true);
    try {
      const page = await getRecordPage(type, offset);
      setLoadedRecords((prev) => appendPage(prev, type, offset, page));
      setPageError((e) => (e?.type === type ? null : e));
    } catch (err) {
      setPageError({ type, message: apiErrorMessage(err), dismissed: false });
    } finally {
      setLoadingMore(false);
    }
  };

  if (typesError) {
    return <Banner variant="error" message={typesError} />;
  }

  if (recordTypes === null) {
    return (
      <div className="center">
        <Spinner label="Loading record types..." />
      </div>
    );
  }

  if (recordTypes.length === 0) {
    return <p className="placeholder">There are no records for this patient.</p>;
  }

  const records = loaded?.records ?? [];

  return (
    <div className={styles.panel}>
      <div className={styles.toolbar}>
        <label htmlFor="record-type" className="label">Record type</label>
        <select
          id="record-type"
          className="input"
          value={selectedType}
          onChange={(e) => handleTypeChange(e.target.value)}
        >
          <option value="" disabled>
            Select a record type
          </option>
          {recordTypes.map((t) => (
            <option key={t} value={t}>{t}</option>
          ))}
        </select>
      </div>

      {pageError && failed && !pageError.dismissed && (
        <Banner
          variant="error"
          message={pageError.message}
          onDismiss={() => setPageError({ ...pageError, dismissed: true })}
        />
      )}

      {!selectedType && (
        <p className="placeholder">Select a record type to browse.</p>
      )}

      {loading && (
        <div className="center">
          <Spinner label="Loading records..." />
        </div>
      )}

      {!loading && loaded && records.length === 0 && (
        <p className="placeholder">
          There are no {selectedType} records.
        </p>
      )}

      {searching && (
        <div className="center">
          <Spinner label={`Finding ${target} (${records.length} records loaded)...`} />
        </div>
      )}

      {notFound && (
        <Banner variant="warning" message={`${target} is not among this patient's ${selectedType} records.`} />
      )}

      {!loading && records.length > 0 && (
        <>
          <p className={`caption ${styles.caption}`}>
            {records.length} records loaded, newest first.
          </p>
          <div className={styles.tableWrapper}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Record</th>
                  <th>ID</th>
                </tr>
              </thead>
              <tbody>
                {records.map((r) => (
                  <tr
                    key={r.id}
                    ref={r.id === target ? targetRow : undefined}
                    className={r.id === target ? styles.cited : undefined}
                    aria-current={r.id === target ? "true" : undefined}
                  >
                    <td className={styles.dateCell}>{r.date || "—"}</td>
                    <td>{r.text}</td>
                    <td className={styles.idCell}>{r.id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {loaded?.nextOffset != null && (
            <button
              className={`button secondary ${styles.more}`}
              onClick={handleLoadMore}
              disabled={loadingMore || searching}
            >
              {loadingMore ? "Loading..." : "More"}
            </button>
          )}
        </>
      )}
    </div>
  );
}

/** Add a page to a type's records, unless it was already added (the More button and the search for a
 * cited record can ask for the same page) */
function appendPage(
  prev: SessionData["loadedRecords"],
  type: string,
  offset: number,
  page: RecordPage,
): SessionData["loadedRecords"] {
  const current = prev[type];
  if (!current || current.nextOffset !== offset) return prev;
  return { ...prev, [type]: { records: [...current.records, ...page.records], nextOffset: page.next_offset } };
}
