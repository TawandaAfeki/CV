import {createClient} from '@supabase/supabase-js';
export const supabase=createClient(import.meta.env.VITE_SUPABASE_URL,import.meta.env.VITE_SUPABASE_ANON_KEY);
export const API = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
export async function api(path: string, options: RequestInit = {}) {
  const { data, error } = await supabase.auth.getSession();
  const token = data.session?.access_token;

  console.log("Supabase session exists:", Boolean(data.session));
  console.log("Access token exists:", Boolean(token));
  console.log("Session error:", error?.message || "None");

  const r = await fetch(API + path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers || {}),
    },
  });

  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    throw new Error(e.detail || "Request failed");
  }

  return r;
}
export const lines=(s:string)=>s.split('\\n').map(x=>x.trim()).filter(Boolean);
