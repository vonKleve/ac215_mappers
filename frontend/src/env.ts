/**
 * Build-time settings. Vite replaces import.meta.env.VITE_* statically.
 *
 * The browser talks only to its own origin: nginx (or the Vite dev server) proxies
 * /api to the backend, so the default base URL is relative. Set VITE_API_BASE_URL
 * only to point the build at a different API origin.
 */
export const API_BASE_URL: string = import.meta.env.VITE_API_BASE_URL || "/api/v1";
export const APP_TITLE: string = import.meta.env.VITE_APP_TITLE || "Medical Assistant Project (MAP)";
