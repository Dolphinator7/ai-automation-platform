'use client';

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? 'http://localhost:8000';
const selectionKey = 'atlasops.activeOrganisationId';

function cookieValue(name: string): string {
  if (typeof document === 'undefined') return '';
  const match = document.cookie.split('; ').find((entry) => entry.startsWith(name + '='));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : '';
}

function isApiOrigin(url: string): boolean {
  try {
    return new URL(url, window.location.href).origin === new URL(apiBase, window.location.href).origin;
  } catch {
    return false;
  }
}

if (typeof window !== 'undefined' && !(window as typeof window & { __atlasFetchPatched?: boolean }).__atlasFetchPatched) {
  const marker = window as typeof window & { __atlasFetchPatched?: boolean };
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    if (!isApiOrigin(url)) return originalFetch(input, init);
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    new Headers(init?.headers).forEach((value, key) => headers.set(key, value));
    const authMode = process.env.NEXT_PUBLIC_AUTH_MODE ?? 'development';
    const selectedOrg = window.localStorage.getItem(selectionKey);
    if (!['development', 'test'].includes(authMode.trim().toLowerCase())) {
      headers.delete('X-Tenant-ID');
      headers.delete('X-Actor-ID');
      if (selectedOrg) headers.set('X-Organisation-ID', selectedOrg);
      else headers.delete('X-Organisation-ID');
    } else if (selectedOrg) {
      headers.set('X-Organisation-ID', selectedOrg);
    }
    const method = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase();
    if (!['GET', 'HEAD', 'OPTIONS', 'TRACE'].includes(method)) {
      const csrf = cookieValue('atlas_csrf');
      if (csrf) headers.set('X-CSRF-Token', csrf);
    }
    return originalFetch(input, { ...init, headers, credentials: 'include' });
  };
  marker.__atlasFetchPatched = true;
}

export const apiUrl = (path: string) => apiBase + path;
export const organisationStorageKey = selectionKey;
