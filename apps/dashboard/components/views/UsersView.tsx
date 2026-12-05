"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

type AdminUser = { id: string; name: string; email: string | null; role: "admin" | "member";
                   sso: boolean; password: boolean; groups: string[] };

/** Administrators: who can sign in, how, their groups, and who is an administrator. */
export default function UsersView() {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [error, setError] = useState("");
  const load = () => api<AdminUser[]>("/admin/users").then(setUsers).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  useEffect(() => { load(); }, []);

  async function setRole(u: AdminUser, role: AdminUser["role"]) {
    try {
      await api(`/admin/users/${u.id}`, { method: "PATCH", body: JSON.stringify({ role }) });
      load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Users</h1>
          <p className="secondary" style={{ margin: 0 }}>
            Single sign-on users appear after their first sign-in; local users are added with <code>simkivo-api user add</code>.
            Groups come from the identity provider (or <code>simkivo-api user groups</code>) and are used to share studies.
          </p>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {users && (
        <div className="card table-wrap">
          <table className="data">
            <thead><tr><th>User</th><th>Name</th><th>Email</th><th>Sign-in</th><th>Groups</th><th>Role</th></tr></thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}>
                  <td>{u.id}</td>
                  <td>{u.name}</td>
                  <td className="secondary">{u.email ?? "–"}</td>
                  <td className="secondary">{[u.sso && "single sign-on", u.password && "password"].filter(Boolean).join(", ") || "–"}</td>
                  <td className="secondary">{u.groups.join(", ") || "–"}</td>
                  <td><select aria-label={`Role of ${u.id}`} value={u.role} onChange={(e) => setRole(u, e.target.value as AdminUser["role"])}>
                    <option value="member">member</option><option value="admin">admin</option></select></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
