'use client';
import { FormEvent, useCallback, useEffect, useState } from 'react';
import { apiUrl, organisationStorageKey } from '@/lib/api';
type Member = { id: string; email: string; display_name: string; role: string; status: string };
export default function MembersPage() {
  const [orgId, setOrgId] = useState(''); const [role, setRole] = useState(''); const [members, setMembers] = useState<Member[]>([]); const [email, setEmail] = useState(''); const [newRole, setNewRole] = useState('VIEWER'); const [message, setMessage] = useState('');
  const reload = useCallback(async (id = orgId) => { if (!id) return; const response = await fetch(apiUrl('/api/v1/organisations/' + id + '/members')); if (response.ok) setMembers((await response.json()).items); }, [orgId]);
  useEffect(() => { fetch(apiUrl('/api/v1/auth/me')).then(r => r.ok ? r.json() : null).then(me => {
    const selected = window.localStorage.getItem(organisationStorageKey);
    const org = me?.organisations?.find((item: {id:string;role:string}) => item.id === selected) ?? (me?.organisations?.length === 1 ? me.organisations[0] : null);
    if (org) { setOrgId(org.id); setRole(org.role); void reload(org.id); }
  }).catch(() => undefined); }, [reload]);
  async function add(event: FormEvent) { event.preventDefault(); setMessage(''); const response = await fetch(apiUrl('/api/v1/organisations/' + orgId + '/members'), { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({email, role:newRole}) }); setMessage(response.ok ? 'Member added.' : (await response.json()).error?.message ?? 'Could not add member.'); if (response.ok) { setEmail(''); await reload(); } }
  async function update(member: Member, nextRole: string) { const response = await fetch(apiUrl('/api/v1/organisations/' + orgId + '/members/' + member.id), { method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({role:nextRole}) }); setMessage(response.ok ? 'Member role updated.' : 'Could not update member access.'); await reload(); }
  async function remove(member: Member) { const response = await fetch(apiUrl('/api/v1/organisations/' + orgId + '/members/' + member.id), {method:'DELETE'}); setMessage(response.ok ? 'Member access removed.' : (await response.json()).error?.message ?? 'Could not remove member.'); await reload(); }
  const canManage = role === 'OWNER' || role === 'ADMIN';
  const assignableRoles = role === 'OWNER' ? ['OWNER','ADMIN','MEMBER','OPERATOR','DEVELOPER','VIEWER'] : ['ADMIN','MEMBER','OPERATOR','DEVELOPER','VIEWER'];
  return <main className="page-shell"><span className="eyebrow">Workspace access</span><h1>Members</h1><p>Membership and role assignments for the active organisation.</p>
    {canManage && <form className="card member-invite" onSubmit={add}><h2>Add an existing AtlasOps account</h2><p>Invitations are currently handled by account email; outbound email delivery is not configured.</p><label>Email<input type="email" required value={email} onChange={e => setEmail(e.target.value)} /></label><label>Role<select value={newRole} onChange={e => setNewRole(e.target.value)}>{assignableRoles.map(item => <option key={item}>{item}</option>)}</select></label><button className="button primary">Add member</button></form>}
    {message && <p role="status">{message}</p>}
    <section className="card member-list"><h2>Organisation members</h2>{members.length ? members.map(member => { const canManageMember = canManage && (role === 'OWNER' || member.role !== 'OWNER'); return <article className="member-row" key={member.id}><div><strong>{member.display_name}</strong><small>{member.email} · {member.status}</small></div>{canManageMember ? <><select aria-label={'Role for ' + member.email} value={member.role} onChange={e => void update(member,e.target.value)}>{assignableRoles.map(item => <option key={item}>{item}</option>)}</select><button className="button secondary compact" onClick={() => void remove(member)}>Remove</button></> : <span>{member.role}</span>}</article>; }) : <p>No members found for this organisation.</p>}</section>
  </main>;
}
