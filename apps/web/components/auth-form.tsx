'use client';
import { FormEvent, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { apiUrl, organisationStorageKey } from '@/lib/api';

export default function AuthForm({ mode }: { mode: 'login' | 'register' }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const router = useRouter();
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError(''); setBusy(true);
    const values = Object.fromEntries(new FormData(event.currentTarget).entries());
    try {
      const response = await fetch(apiUrl('/api/v1/auth/' + (mode === 'login' ? 'login' : 'register')), {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values),
      });
      const result = await response.json();
      if (!response.ok) { setError(result?.error?.message ?? 'We could not complete sign in.'); return; }
      const organisations = result.organisations ?? (result.organisation ? [{ id: result.organisation.id }] : []);
      if (organisations[0]?.id) window.localStorage.setItem(organisationStorageKey, organisations[0].id);
      router.push('/');
      router.refresh();
    } catch { setError('The service is unavailable. Try again shortly.'); }
    finally { setBusy(false); }
  }
  return <main className="page-shell auth-shell"><section className="card auth-card">
    <span className="eyebrow">AtlasOps secure access</span>
    <h1>{mode === 'login' ? 'Welcome back' : 'Create your workspace'}</h1>
    <p>{mode === 'login' ? 'Sign in to your organisation workspace.' : 'Start with an owner account and invite your team when they are ready.'}</p>
    <form className="auth-form" onSubmit={submit}>
      {mode === 'register' && <><label>Full name<input name="display_name" autoComplete="name" required maxLength={255} /></label><label>Organisation name<input name="organisation_name" autoComplete="organization" required minLength={2} maxLength={255} /></label></>}
      <label>Work email<input type="email" name="email" autoComplete="email" required maxLength={255} /></label>
      <label>Password<input type="password" name="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} required minLength={mode === 'login' ? 1 : 12} maxLength={256} />{mode === 'register' && <small>At least 12 characters with upper-case, lower-case, and a number.</small>}</label>
      {error && <p role="alert" className="auth-error">{error}</p>}
      <button className="button primary" disabled={busy}>{busy ? 'Please wait...' : mode === 'login' ? 'Sign in' : 'Create account'}</button>
    </form>
    <p className="auth-switch">{mode === 'login' ? 'New to AtlasOps?' : 'Already have an account?'} <Link href={mode === 'login' ? '/register' : '/login'}>{mode === 'login' ? 'Create account' : 'Sign in'}</Link></p>
  </section></main>;
}
