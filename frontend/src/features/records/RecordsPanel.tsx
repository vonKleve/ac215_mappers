import { useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { getRecordTypes, getRecordPage } from "@/api/records";
import { apiErrorMessage } from "@/api/client";
import { Banner } from "@/components/Banner";
import { Spinner } from "@/components/Spinner";
import { useSessionData } from "@/session/SessionData";
import styles from "./RecordsPanel.module.css";

export function RecordsPanel() {
  const [searchParams, setSearchParams] = useSearchParams();
  const {
    recordTypes, setRecordTypes, loadedRecords, setLoadedRecords, lastRecordType, setLastRecordType,
  } = useSessionData();
  const [typesError, setTypesError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);

  // The URL holds the selected type, so a citation link (/app/records?type=Observation) opens it
  // (the tab link has no type, so it reopens the type chosen last)
  const requestedType = searchParams.get("type") ?? lastRecordType;
  const selectedType = recordTypes?.includes(requestedType) ? requestedType : "";
  const loaded = selectedType ? loadedRecords[selectedType] : undefined;

  useEffect(() => {
    if (selectedType) setLastRecordType(selectedType);
  }, [selectedType, setLastRecordType]);

  // Record types: once per session
  useEffect(() => {
    if (recordTypes !== null) return;
    let cancelled = false;
    getRecordTypes()
      .then((data) => { if (!cancelled) setRecordTypes(data.types); })
      .catch((err) => { if (!cancelled) setTypesError(apiErrorMessage(err)); });
    return () => { cancelled = true; };
  }, [recordTypes, setRecordTypes]);

  // First page of a type: once per session
  useEffect(() => {
    if (!selectedType || loaded) return;
    let cancelled = false;
    setPageError(null);
    setLoading(true);
    getRecordPage(selectedType, 0)
      .then((page) => {
        if (!cancelled) {
          setLoadedRecords((prev) => ({
            ...prev, [selectedType]: { records: page.records, nextOffset: page.next_offset },
          }));
        }
      })
      .catch((err) => { if (!cancelled) setPageError(apiErrorMessage(err)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [selectedType, loaded, setLoadedRecords]);

  const handleTypeChange = (type: string) => {
    setPageError(null);
    setSearchParams(type ? { type } : {});
  };

  const handleLoadMore = async () => {
    if (!loaded || loaded.nextOffset === null) return;
    const type = selectedType;
    setLoadingMore(true);
    try {
      const page = await getRecordPage(type, loaded.nextOffset);
      setLoadedRecords((prev) => ({
        ...prev,
        [type]: { records: [...(prev[type]?.records ?? []), ...page.records], nextOffset: page.next_offset },
      }));
    } catch (err) {
      setPageError(apiErrorMessage(err));
    } finally {
      setLoadingMore(false);
    }
  };

  if (typesError) {
    return <Banner variant="error" message={typesError} />;
  }

  if (recordTypes === null) {
    return (
      <div className={styles.center}>
        <Spinner label="Loading record types..." />
      </div>
    );
  }

  if (recordTypes.length === 0) {
    return <p className={styles.placeholder}>There are no records for this patient.</p>;
  }

  const records = loaded?.records ?? [];

  return (
    <div className={styles.panel}>
      <div className={styles.toolbar}>
        <label htmlFor="record-type" className={styles.label}>Record type</label>
        <select
          id="record-type"
          className={styles.select}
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

      {pageError && (
        <Banner variant="error" message={pageError} onDismiss={() => setPageError(null)} />
      )}

      {!selectedType && (
        <p className={styles.placeholder}>Select a record type to browse.</p>
      )}

      {loading && (
        <div className={styles.center}>
          <Spinner label="Loading records..." />
        </div>
      )}

      {!loading && loaded && records.length === 0 && (
        <p className={styles.placeholder}>
          There are no {selectedType} records.
        </p>
      )}

      {!loading && records.length > 0 && (
        <>
          <p className={styles.caption}>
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
                  <tr key={r.id}>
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
              className={styles.moreButton}
              onClick={handleLoadMore}
              disabled={loadingMore}
            >
              {loadingMore ? "Loading..." : "More"}
            </button>
          )}
        </>
      )}
    </div>
  );
}
