import {createClient} from '@supabase/supabase-js';
export const supabase=createClient(import.meta.env.VITE_SUPABASE_URL,import.meta.env.VITE_SUPABASE_ANON_KEY);
export const API = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
export async function api(path: string, options: RequestInit = {}) {
  const { data, error } = await supabase.auth.getSession();

  if (error) {
    throw new Error("Could not retrieve login session: " + error.message);
  }

  const token = data.session?.access_token;

  if (!token) {
    throw new Error("No access token available. Please sign in again.");
  }

  const headers = new Headers(options.headers);
  headers.set("Content-Type", "application/json");
  headers.set("Authorization", `Bearer ${token}`);

  const response = await fetch(API + path, {
    ...options,
    headers,
  });

  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(result.detail || "Request failed");
  }

  return response;
}
export const lines=(s:string)=>s.split('\\n').map(x=>x.trim()).filter(Boolean);
