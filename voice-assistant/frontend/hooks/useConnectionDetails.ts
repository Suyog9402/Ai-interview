import { useCallback, useEffect, useState } from "react";
import { ConnectionDetails } from "@/app/api/connection-details/route";
import { getAuthToken } from "@/lib/api";

export default function useConnectionDetails() {
  const [connectionDetails, setConnectionDetails] =
    useState<ConnectionDetails | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const fetchConnectionDetails = useCallback(async () => {
    setConnectionDetails(null);
    setLoading(true);
    setError(null);

    const token = getAuthToken();
    if (!token) {
      setLoading(false);
      setError("Please sign in to start your interview.");
      return;
    }

    const url = new URL(
      process.env.NEXT_PUBLIC_CONN_DETAILS_ENDPOINT ??
        "/api/connection-details",
      window.location.origin,
    );

    try {
      const res = await fetch(url.toString(), {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.error || `Connection failed (${res.status})`);
      }
      const data = (await res.json()) as ConnectionDetails;
      setConnectionDetails(data);
    } catch (err) {
      const message =
        err instanceof Error ? err.message : "Error fetching connection details";
      console.error("Error fetching connection details:", message);
      setError(message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchConnectionDetails();
  }, [fetchConnectionDetails]);

  return {
    connectionDetails,
    loading,
    error,
    refreshConnectionDetails: fetchConnectionDetails,
  };
}
