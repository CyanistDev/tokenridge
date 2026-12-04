// Admin only: who can sign in and what they may do.
// Two tabs:
//   Users  - local accounts (default) and SSO users (created at their first SSO sign-in)
//   Groups - each group gives its members one permission level; it can mirror an SSO group
// SSO sign-in itself is set up on the Settings page.
import { FormEvent, useState } from "react";
import { useAiPage } from "../ai";
import { Link } from "react-router";
import { api } from "../api";
import { NAME_MAX, TEXT_MAX } from "../constants";
import { fmtDate } from "../format";
import { Role, User } from "../types";
import {
  CharCount,
  Column,
  DataTable,
  ErrorBox,
  Field,
  Info,
  Modal,
  SearchSelect,
  Tabs,
  useDialog,
  useHashTab,
  useAction,
  useLoad,
} from "../components";
import { Button } from "@/components/ui/button";

// Tabs of the Access page, kept in the address (#groups).
const TABS = [
  { id: "users", label: "Users" },
  { id: "groups", label: "Groups" },
] as const;
type TabId = (typeof TABS)[number]["id"];

type Account = {
  id: number;
  username: string;
  source: "local" | "sso";
  role: Role;
  effective_role: Role;
  display_name: string;
  email: string;
  groups: { id: number; name: string }[];
  sso_groups: string[];
  last_login_at: string | null;
};
type Group = {
  id: number;
  name: string;
  role: Role;
  sso_group: string;
  description: string;
  members: { id: number; username: string; source: string }[];
};
type SsoSettings = { sync_groups: boolean };

const ROLE_TEXT: Record<Role, string> = {
  none: "No access",
  reader: "Reader: view results and download reports",
  tester: "Tester: reader + manage endpoints and suites, start and plan runs",
  admin: "Admin: tester + delete things, manage access and settings",
};
const ROLES: Role[] = ["reader", "tester", "admin"];
const ROLE_SHORT: Record<Role, string> = { none: "No access", reader: "reader", tester: "tester", admin: "admin" };

function RoleBadge({ role }: { role: Role }) {
  return (
    <span className={"badge role" + (role === "none" ? " warn" : "")}>{role === "none" ? "No access" : role}</span>
  );
}

// ------------------------------------------------------------------ users

function NewUserForm({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("reader");
  const action = useAction();
  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() => api("/users", "POST", { username, password, role }));
    if (ok) onSaved();
  }
  return (
    <Modal title="New local user" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={action.error} />
        <div className="form-grid">
          <Field label="Username" hint="Letters, numbers and . _ @ -">
            <input value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus />
          </Field>
          <Field label="Password" hint="At least 8 characters">
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={8}
              required
              autoComplete="new-password"
            />
          </Field>
          <Field
            label="Direct role"
            full
            info="The user also gets the permission of every group they are in. The highest one counts. Choose 'No access' to give access only through groups."
          >
            <SearchSelect
              ariaLabel="Role"
              value={role}
              onChange={(v: Role) => setRole(v)}
              options={(["none", ...ROLES] as Role[]).map((r) => ({ value: r, label: ROLE_TEXT[r] }))}
            />
          </Field>
        </div>
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>Create user</Button>
        </div>
      </form>
    </Modal>
  );
}

/** The groups the SSO provider sent at the user's last sign-in; a scroll box, as there can be many. */
function SsoGroupList({ names }: { names: string[] }) {
  return (
    <div className="stack-tight">
      <span className="field-label">
        <b>SSO groups</b> <span className="muted small ml-6">({names.length}, from the last sign-in)</span>{" "}
        <Info text="The groups the SSO provider sent when this user last signed in. With group sync on, the user is in exactly the app groups linked to these." />
      </span>
      {names.length ? (
        <ul className="sso-group-list">
          {names.map((name) => (
            <li key={name}>{name}</li>
          ))}
        </ul>
      ) : (
        <span className="muted">none</span>
      )}
    </div>
  );
}

function UserGroupsForm({
  account,
  groups,
  synced,
  onClose,
  onSaved,
}: {
  account: Account;
  groups: Group[];
  synced: boolean; // SSO group sync decides this user's groups: shown, not changed
  onClose: () => void;
  onSaved: () => void;
}) {
  const [chosen, setChosen] = useState(new Set(account.groups.map((g) => g.id)));
  const action = useAction();
  const toggle = (id: number, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(id);
    else next.delete(id);
    setChosen(next);
  };
  async function submit(event: FormEvent) {
    event.preventDefault();
    const ok = await action.run(() => api(`/users/${account.id}`, "PATCH", { group_ids: [...chosen] }));
    if (ok) onSaved();
  }
  return (
    <Modal title={`Groups of ${account.username}`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={action.error} />
        {synced && (
          <div className="alert info">SSO group sync decides this user's groups, so they can't be changed here.</div>
        )}
        {groups.length === 0 && <div className="muted">There are no groups yet. Create one under Groups.</div>}
        {groups.map((g) => (
          <label key={g.id} className="check">
            <input
              type="checkbox"
              checked={chosen.has(g.id)}
              disabled={synced}
              onChange={(e) => toggle(g.id, e.target.checked)}
            />
            <b>{g.name}</b>{" "}
            <span className="muted small">
              · {g.role}
              {g.sso_group && ` · linked to SSO group "${g.sso_group}"`}
            </span>
          </label>
        ))}
        {account.source === "sso" && <SsoGroupList names={account.sso_groups} />}
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            {synced ? "Close" : "Cancel"}
          </Button>
          {!synced && <Button>Save</Button>}
        </div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ groups

function GroupForm({
  group,
  users,
  syncOn,
  onClose,
  onSaved,
}: {
  group: Group | null;
  users: Account[];
  syncOn: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(group?.name ?? "");
  const [role, setRole] = useState<Role>(group?.role ?? "reader");
  const [ssoGroup, setSsoGroup] = useState(group?.sso_group ?? "");
  const [description, setDescription] = useState(group?.description ?? "");
  // Members as saved, people added in this window (not saved yet), and people taken out.
  const saved = group?.members.map((m) => m.id) ?? [];
  const [added, setAdded] = useState<number[]>([]);
  const [removed, setRemoved] = useState<number[]>([]);
  const [search, setSearch] = useState("");
  const action = useAction();
  const byId = new Map(users.map((u) => [u.id, u]));
  // SSO users' groups follow the provider while sync is on, so they cannot be added or removed here.
  const locked = (u: Account) => u.source === "sso" && syncOn;

  const current = saved
    .filter((id) => !removed.includes(id))
    .map((id) => byId.get(id))
    .filter((u): u is Account => !!u)
    .sort((a, b) => a.username.localeCompare(b.username));
  const newOnes = added.map((id) => byId.get(id)).filter((u): u is Account => !!u);
  const inList = new Set([...saved.filter((id) => !removed.includes(id)), ...added]);
  const words = search.trim().toLowerCase();
  const matches = words
    ? users
        .filter((u) => !inList.has(u.id) && `${u.username} ${u.display_name} ${u.email}`.toLowerCase().includes(words))
        .slice(0, 8)
    : [];

  const add = (u: Account) => {
    if (removed.includes(u.id))
      setRemoved(removed.filter((id) => id !== u.id)); // taken out by mistake: put back
    else setAdded([u.id, ...added]);
    setSearch("");
  };
  const remove = (u: Account) => {
    if (added.includes(u.id)) setAdded(added.filter((id) => id !== u.id));
    else setRemoved([...removed, u.id]);
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    const body = { name, role, sso_group: ssoGroup, description, member_ids: [...inList] };
    const ok = await action.run(() => api(group ? `/groups/${group.id}` : "/groups", group ? "PUT" : "POST", body));
    if (ok) onSaved();
  }

  const person = (u: Account, isNew: boolean) => (
    <li key={u.id} className={"member" + (isNew ? " member-new" : "")}>
      <span>
        <b>{u.username}</b>
        {u.display_name && <span className="muted"> · {u.display_name}</span>}
        {u.source === "sso" && <span className="muted small"> · SSO{locked(u) && ", synced"}</span>}
        {isNew && <span className="small member-tag">new, not saved yet</span>}
      </span>
      {locked(u) ? (
        <span className="muted small" title="Set by SSO group sync">
          synced
        </span>
      ) : (
        <Button
          type="button"
          variant="link"
          className="text-destructive"
          onClick={() => remove(u)}
          aria-label={`Remove ${u.username}`}
        >
          Remove
        </Button>
      )}
    </li>
  );

  return (
    <Modal title={group ? "Edit group" : "New group"} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <ErrorBox error={action.error} />
        <div className="form-grid">
          <Field label="Name" hint={<CharCount value={name} max={NAME_MAX} />}>
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={NAME_MAX} required autoFocus />
          </Field>
          <Field
            label="Permission"
            info="What members of this group may do. A user in several groups gets the highest permission."
          >
            <SearchSelect
              ariaLabel="Role"
              value={role}
              onChange={(v: Role) => setRole(v)}
              options={ROLES.map((r) => ({ value: r, label: ROLE_TEXT[r] }))}
            />
          </Field>
          <Field
            label="Linked SSO group"
            hint="Optional. Exact group name your SSO provider sends, e.g. ml-team."
            full
            info={
              "Used when SSO group sync is on:\nIn this SSO group: users join this app group automatically at sign-in.\nNo longer in it: they leave this app group at their next sign-in.\nEmpty: a group you fill by hand."
            }
          >
            <input value={ssoGroup} onChange={(e) => setSsoGroup(e.target.value)} placeholder="Not linked" />
          </Field>
          <Field label="Description" full hint={<CharCount value={description} max={TEXT_MAX} />}>
            <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={TEXT_MAX} />
          </Field>
        </div>

        <div className="stack gap-6">
          <div className="row justify-between">
            <b>Members ({inList.size})</b>
            {(added.length > 0 || removed.length > 0) && (
              <span className="muted small">
                {added.length} added, {removed.length} removed · press Save to keep
              </span>
            )}
          </div>
          <div className="member-search">
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Add people: type a name or email…"
              aria-label="Search people to add"
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  const first = matches.find((u) => !locked(u));
                  if (first) add(first);
                }
              }}
            />
            {words && (
              <ul className="member-results">
                {matches.length === 0 && <li className="muted small">Nobody else matches “{search}”.</li>}
                {matches.map((u) => (
                  <li key={u.id}>
                    <span>
                      <b>{u.username}</b>
                      {u.display_name && <span className="muted"> · {u.display_name}</span>}
                      {u.source === "sso" && <span className="muted small"> · SSO</span>}
                    </span>
                    {locked(u) ? (
                      <span className="muted small" title="SSO group sync decides this user's groups">
                        synced by SSO
                      </span>
                    ) : (
                      <Button variant="outline" type="button" onClick={() => add(u)}>
                        Add
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <ul className="member-list">
            {newOnes.map((u) => person(u, true))}
            {current.map((u) => person(u, false))}
            {inList.size === 0 && (
              <li className="muted small">Nobody in this group yet. Search above to add people.</li>
            )}
          </ul>
          {syncOn && users.some((u) => u.source === "sso") && (
            <div className="hint muted small">
              SSO users join and leave through group sync, using the linked SSO group.
            </div>
          )}
        </div>
        <div className="modal-foot">
          <Button variant="outline" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button>Save</Button>
        </div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ page

export function AccessPage({ me }: { me: User }) {
  useAiPage("Access (users and groups)");
  const users = useLoad(() => api<Account[]>("/users"), []);
  const groups = useLoad(() => api<Group[]>("/groups"), []);
  const ssoSettings = useLoad(() => api<SsoSettings>("/settings/sso"), []);
  const dialog = useDialog();
  const [newUser, setNewUser] = useState(false);
  const [editingGroups, setEditingGroups] = useState<Account | null>(null);
  const [editingGroup, setEditingGroup] = useState<Group | null | "new">(null);
  const [message, setMessage] = useState("");
  const syncOn = !!ssoSettings.data?.sync_groups;
  // The tab is kept in the address (#groups) so links and reloads open the right one.
  const [tab, chooseTab] = useHashTab<TabId>(
    TABS.map((t) => t.id),
    "users",
  );
  const count = (list: unknown[] | null | undefined) => (list ? <span className="muted"> ({list.length})</span> : null);
  const reloadAll = () => {
    users.reload();
    groups.reload();
  };

  async function setRole(account: Account, role: Role) {
    await api(`/users/${account.id}`, "PATCH", { role }).catch((e) => users.setError(e.message));
    users.reload();
  }
  async function changePassword(account: Account) {
    const password = await dialog.ask({
      title: `New password for "${account.username}"`,
      input: { label: "New password (at least 8 characters)", type: "password", minLength: 8 },
    });
    if (!password) return;
    try {
      await api(`/users/${account.id}/password`, "PUT", { password });
      setMessage(`Password changed for ${account.username}.`);
    } catch (e) {
      users.setError((e as Error).message);
    }
  }
  async function removeUser(account: Account) {
    const yes = await dialog.confirm({
      title: `Delete user "${account.username}"?`,
      danger: true,
      confirmLabel: "Delete",
      message:
        account.source === "sso"
          ? "The account is removed here. It is created again if the person signs in with SSO later."
          : "The account is removed and can no longer sign in. Their runs are kept.",
    });
    if (!yes) return;
    await api(`/users/${account.id}`, "DELETE").catch((e) => users.setError(e.message));
    reloadAll();
  }
  async function removeGroup(group: Group) {
    const yes = await dialog.confirm({
      title: `Delete group "${group.name}"?`,
      danger: true,
      confirmLabel: "Delete",
      message: `Its ${group.members.length} member(s) lose the permission this group gave them.`,
    });
    if (!yes) return;
    await api(`/groups/${group.id}`, "DELETE").catch((e) => groups.setError(e.message));
    reloadAll();
  }

  // Roles sort by power (No access < reader < tester < admin), not alphabetically.
  const rank = (role: Role) => ["none", ...ROLES].indexOf(role);
  const roleText = (role: Role) => ROLE_SHORT[role];

  const userColumns: Column<Account>[] = [
    {
      key: "username",
      label: "User",
      value: (u) => u.username,
      filterText: (u) => `${u.username} ${u.display_name} ${u.email}`,
      wrap: true,
      render: (u) => (
        <>
          <b>{u.username}</b>
          {(u.display_name || u.email) && (
            <div className="muted small">{[u.display_name, u.email].filter(Boolean).join(" · ")}</div>
          )}
        </>
      ),
    },
    {
      key: "source",
      label: "Sign-in",
      value: (u) => (u.source === "sso" ? "SSO" : "Local"),
      render: (u) => <span className="badge">{u.source === "sso" ? "SSO" : "Local"}</span>,
    },
    {
      key: "role",
      label: (
        <>
          Direct role
          <Info text="Role given to this user directly. Choose 'No access' to give access only through groups." />
        </>
      ),
      value: (u) => rank(u.role),
      filterText: (u) => roleText(u.role),
      render: (u) => (
        <SearchSelect
          compact
          ariaLabel={`Direct role of ${u.username}`}
          value={u.role}
          onChange={(v: Role) => setRole(u, v)}
          options={(["none", ...ROLES] as Role[]).map((r) => ({ value: r, label: ROLE_SHORT[r] }))}
        />
      ),
    },
    {
      key: "groups",
      label: "Groups",
      value: (u) => u.groups.map((g) => g.name).join(", ") || null,
      wrap: true,
      filterText: (u) => `${u.groups.map((g) => g.name).join(" ")} ${u.sso_groups.join(" ")}`,
      render: (u) => u.groups.map((g) => g.name).join(", ") || <span className="muted">none</span>,
    },
    {
      key: "effective_role",
      label: (
        <>
          Effective role
          <Info text="What the user can actually do: the highest of their direct role and their groups' roles." />
        </>
      ),
      value: (u) => rank(u.effective_role),
      filterText: (u) => roleText(u.effective_role),
      render: (u) => <RoleBadge role={u.effective_role} />,
    },
    {
      key: "last_login_at",
      label: "Last sign-in",
      value: (u) => u.last_login_at,
      filterText: (u) => fmtDate(u.last_login_at),
      render: (u) => fmtDate(u.last_login_at),
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (u) => (
        <div className="row justify-end">
          <Button variant="outline" onClick={() => setEditingGroups(u)}>
            {u.source === "sso" && syncOn ? "Groups (synced)" : "Groups"}
          </Button>
          {u.source === "local" && (
            <Button variant="outline" onClick={() => changePassword(u)}>
              Password
            </Button>
          )}
          {u.username !== me.username && (
            <Button variant="danger" onClick={() => removeUser(u)}>
              Delete
            </Button>
          )}
        </div>
      ),
    },
  ];

  const groupColumns: Column<Group>[] = [
    {
      key: "name",
      label: "Group",
      value: (g) => g.name,
      filterText: (g) => `${g.name} ${g.description}`,
      wrap: true,
      render: (g) => (
        <>
          <b>{g.name}</b>
          {g.description && (
            <div className="muted small clip-text" title={g.description}>
              {g.description}
            </div>
          )}
        </>
      ),
    },
    {
      key: "role",
      label: "Permission",
      value: (g) => rank(g.role),
      filterText: (g) => roleText(g.role),
      render: (g) => <RoleBadge role={g.role} />,
    },
    {
      key: "sso_group",
      label: "Linked SSO group",
      value: (g) => g.sso_group || null,
      filterText: (g) => g.sso_group || "not linked",
      render: (g) =>
        g.sso_group ? <span className="mono">{g.sso_group}</span> : <span className="muted">not linked</span>,
    },
    {
      key: "members",
      label: "Members",
      value: (g) => g.members.length,
      filterText: (g) => g.members.map((m) => m.username).join(" "),
      wrap: true,
      render: (g) => g.members.map((m) => m.username).join(", ") || <span className="muted">nobody</span>,
    },
    {
      key: "actions",
      label: "",
      value: () => null,
      noFilter: true,
      noSort: true,
      render: (g) => (
        <div className="row justify-end">
          <Button variant="outline" onClick={() => setEditingGroup(g)}>
            Edit
          </Button>
          <Button variant="danger" onClick={() => removeGroup(g)}>
            Delete
          </Button>
        </div>
      ),
    },
  ];

  return (
    <>
      {dialog.node}
      <div className="page-head">
        <div>
          <h1>Access</h1>
          <div className="muted">
            Who can sign in and what they may do. A user's effective role is the highest of their direct role and the
            roles of their groups. SSO sign-in is set up under{" "}
            <Link to="/settings#sso">Settings → SSO (OpenID Connect)</Link>.
          </div>
        </div>
      </div>
      <Tabs
        tabs={TABS.map((t) => ({
          id: t.id,
          label: (
            <>
              {t.label}
              {t.id === "users" ? count(users.data) : count(groups.data)}
            </>
          ),
        }))}
        active={tab}
        onChange={chooseTab}
      />

      {tab === "users" ? (
        <section>
          <div className="row justify-between mb-10">
            <div className="muted small">
              Local accounts sign in with a password. SSO users appear here after their first SSO sign-in.
            </div>
            <Button onClick={() => setNewUser(true)}>New local user</Button>
          </div>
          <ErrorBox error={users.error} />
          {message && <div className="alert info mb-10">{message}</div>}
          <div className="card flush">
            {users.data && (
              <DataTable
                rows={users.data}
                columns={userColumns}
                rowKey={(u) => u.id}
                defaultSort={{ key: "username", desc: false }}
                storageKey="access-users"
              />
            )}
          </div>
        </section>
      ) : (
        <section>
          <div className="row justify-between mb-10">
            <div className="muted small">
              Each group gives its members one permission. Link a group to an SSO group to fill it automatically.
            </div>
            <Button onClick={() => setEditingGroup("new")}>New group</Button>
          </div>
          <ErrorBox error={groups.error} />
          <div className="card flush">
            {groups.data && (
              <DataTable
                rows={groups.data}
                columns={groupColumns}
                rowKey={(g) => g.id}
                defaultSort={{ key: "name", desc: false }}
                storageKey="access-groups"
                empty="No groups yet."
              />
            )}
          </div>
        </section>
      )}

      {newUser && (
        <NewUserForm
          onClose={() => setNewUser(false)}
          onSaved={() => {
            setNewUser(false);
            users.reload();
          }}
        />
      )}
      {editingGroups && groups.data && (
        <UserGroupsForm
          account={editingGroups}
          groups={groups.data}
          synced={editingGroups.source === "sso" && syncOn}
          onClose={() => setEditingGroups(null)}
          onSaved={() => {
            setEditingGroups(null);
            reloadAll();
          }}
        />
      )}
      {editingGroup && users.data && (
        <GroupForm
          group={editingGroup === "new" ? null : editingGroup}
          users={users.data}
          syncOn={syncOn}
          onClose={() => setEditingGroup(null)}
          onSaved={() => {
            setEditingGroup(null);
            reloadAll();
          }}
        />
      )}
    </>
  );
}
