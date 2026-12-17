"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { AdminHeading, AdminOnly } from "@/components/admin/AdminOnly";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { TextField } from "@/components/ui/TextField";
import { api, type User, type UserRole } from "@/lib/api/client";
import { NETWORK_ERROR_MESSAGE, apiErrorMessage } from "@/lib/api/errors";
import { ROLE_LABELS } from "@/lib/auth/roles";
import { formatDateTime, parseApiDate } from "@/lib/documents";

const ROLES: readonly UserRole[] = ["REGISTRAR", "APPROVER", "ADMIN"];
const PASSWORD_MIN_LENGTH = 12;

type Feedback = { tone: "error" | "info"; text: string } | null;

async function fetchUsers(): Promise<User[] | string> {
  try {
    const { data, error } = await api.GET("/api/v1/users");
    return data ?? apiErrorMessage(error, "利用者一覧を読み込めませんでした。");
  } catch {
    return NETWORK_ERROR_MESSAGE;
  }
}

function CreateUserForm({ onCreated }: { onCreated: (user: User) => void }) {
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState<UserRole>("REGISTRAR");
  const [password, setPassword] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password.length < PASSWORD_MIN_LENGTH) {
      setFeedback({ tone: "error", text: `初期パスワードは ${PASSWORD_MIN_LENGTH} 文字以上にしてください。` });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const { data, error } = await api.POST("/api/v1/users", {
        body: { username, display_name: displayName, role, initial_password: password },
      });
      if (data) {
        onCreated(data);
        setUsername("");
        setDisplayName("");
        setPassword("");
        setFeedback({ tone: "info", text: `${data.display_name}（${data.username}）を作成しました。初回ログイン時にパスワード変更を求めます。` });
      } else {
        setFeedback({ tone: "error", text: apiErrorMessage(error, "利用者を作成できませんでした。") });
      }
    } catch {
      setFeedback({ tone: "error", text: NETWORK_ERROR_MESSAGE });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-4 rounded-lg border border-primary/20 bg-on-primary p-5" noValidate>
      <h2 className="font-bold text-primary">利用者を作成</h2>
      {feedback ? <Alert tone={feedback.tone}>{feedback.text}</Alert> : null}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <TextField label="ユーザー名" hint="半角英数字と _ . - の3〜64文字" value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="off" required />
        <TextField label="表示名" value={displayName} onChange={(event) => setDisplayName(event.target.value)} required />
        <div className="flex flex-col gap-1">
          <label htmlFor="new-user-role" className="text-sm font-semibold">権限</label>
          <select id="new-user-role" value={role} onChange={(event) => setRole(event.target.value as UserRole)} className="rounded-md border border-primary/40 bg-on-primary px-3 py-2">
            {ROLES.map((item) => (
              <option key={item} value={item}>{ROLE_LABELS[item]}</option>
            ))}
          </select>
        </div>
        <TextField label="初期パスワード" type="password" hint={`${PASSWORD_MIN_LENGTH} 文字以上`} value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="new-password" required />
      </div>
      <Button type="submit" disabled={busy || !username || !displayName || !password} className="self-start">
        {busy ? "作成しています…" : "作成する"}
      </Button>
    </form>
  );
}

function UserRow({ user, self, now, onChanged }: { user: User; self: boolean; now: number; onChanged: (user: User) => void }) {
  const [editing, setEditing] = useState(false);
  const [displayName, setDisplayName] = useState(user.display_name);
  const [role, setRole] = useState<UserRole>(user.role);
  const [active, setActive] = useState(user.is_active);
  const [newPassword, setNewPassword] = useState("");
  const [feedback, setFeedback] = useState<Feedback>(null);
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    setFeedback(null);
    try {
      const { data, error } = await api.PATCH("/api/v1/users/{user_id}", {
        params: { path: { user_id: user.id } },
        body: { display_name: displayName, role, is_active: active },
      });
      if (data) {
        onChanged(data);
        setEditing(false);
      } else {
        setFeedback({ tone: "error", text: apiErrorMessage(error, "変更できませんでした。") });
      }
    } catch {
      setFeedback({ tone: "error", text: NETWORK_ERROR_MESSAGE });
    } finally {
      setBusy(false);
    }
  }

  async function resetPassword() {
    if (newPassword.length < PASSWORD_MIN_LENGTH) {
      setFeedback({ tone: "error", text: `新しいパスワードは ${PASSWORD_MIN_LENGTH} 文字以上にしてください。` });
      return;
    }
    if (!window.confirm(`${user.display_name} のパスワードを初期化します。よろしいですか？`)) {
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const { data, error } = await api.POST("/api/v1/users/{user_id}/reset-password", {
        params: { path: { user_id: user.id } },
        body: { new_password: newPassword },
      });
      if (data) {
        onChanged(data);
        setNewPassword("");
        setFeedback({ tone: "info", text: "パスワードを初期化し、ロックを解除しました。次回ログイン時に変更を求めます。" });
      } else {
        setFeedback({ tone: "error", text: apiErrorMessage(error, "パスワードを初期化できませんでした。") });
      }
    } catch {
      setFeedback({ tone: "error", text: NETWORK_ERROR_MESSAGE });
    } finally {
      setBusy(false);
    }
  }

  const lockedUntil = parseApiDate(user.locked_until);
  const locked = lockedUntil !== null && lockedUntil.getTime() > now;

  return (
    <>
      <tr className="border-b border-primary/10">
        <td className="px-3 py-2 font-mono">{user.username}</td>
        <td className="px-3 py-2">{user.display_name}{self ? <span className="ml-1 text-xs text-text/75">（自分）</span> : null}</td>
        <td className="px-3 py-2">{ROLE_LABELS[user.role]}</td>
        <td className="px-3 py-2">
          {user.is_active ? "有効" : <span className="font-semibold text-failed">× 無効</span>}
          {locked ? <span className="ml-2 text-review-text">! ロック中</span> : null}
          {user.must_change_password ? <span className="ml-2 text-xs text-text/75">初回変更待ち</span> : null}
        </td>
        <td className="px-3 py-2 whitespace-nowrap tabular-nums">{formatDateTime(user.created_at)}</td>
        <td className="px-3 py-2 text-right">
          <Button variant="outline" className="px-2 py-1 text-xs" onClick={() => setEditing(!editing)} aria-expanded={editing}>
            {editing ? "閉じる" : "編集"}
          </Button>
        </td>
      </tr>
      {editing ? (
        <tr className="border-b border-primary/10 bg-primary/5">
          <td colSpan={6} className="px-3 py-4">
            <div className="flex flex-col gap-4">
              {feedback ? <Alert tone={feedback.tone}>{feedback.text}</Alert> : null}
              <div className="grid items-end gap-4 sm:grid-cols-4">
                <TextField label="表示名" value={displayName} onChange={(event) => setDisplayName(event.target.value)} />
                <div className="flex flex-col gap-1">
                  <label htmlFor={`role-${user.id}`} className="text-sm font-semibold">権限</label>
                  <select id={`role-${user.id}`} value={role} disabled={self} onChange={(event) => setRole(event.target.value as UserRole)} className="rounded-md border border-primary/40 bg-on-primary px-3 py-2">
                    {ROLES.map((item) => (
                      <option key={item} value={item}>{ROLE_LABELS[item]}</option>
                    ))}
                  </select>
                </div>
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={active} disabled={self} onChange={(event) => setActive(event.target.checked)} />
                  有効（ログインできる）
                </label>
                <Button variant="outline" onClick={() => void save()} disabled={busy}>変更を保存</Button>
              </div>
              {self ? <p className="text-xs text-text/75">自分自身の権限の変更と無効化はできません。</p> : null}
              <div className="grid items-end gap-4 sm:grid-cols-4">
                <div className="sm:col-span-2">
                  <TextField label="新しいパスワード（初期化）" type="password" autoComplete="new-password" hint={`${PASSWORD_MIN_LENGTH} 文字以上。本人に安全な方法で伝えてください。`} value={newPassword} onChange={(event) => setNewPassword(event.target.value)} />
                </div>
                <Button variant="outline" onClick={() => void resetPassword()} disabled={busy || !newPassword}>パスワードを初期化</Button>
              </div>
            </div>
          </td>
        </tr>
      ) : null}
    </>
  );
}

function UsersView({ me }: { me: User }) {
  const [users, setUsers] = useState<User[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // ロック中かどうかの判定に使う、画面を開いた時刻。
  const [now] = useState(() => Date.now());

  useEffect(() => {
    let active = true;
    void fetchUsers().then((result) => {
      if (!active) {
        return;
      }
      if (typeof result === "string") {
        setError(result);
      } else {
        setUsers(result);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  const upsert = useCallback((user: User) => {
    setUsers((current) => {
      const list = current ?? [];
      const exists = list.some((item) => item.id === user.id);
      const next = exists ? list.map((item) => (item.id === user.id ? user : item)) : [...list, user];
      return next.sort((a, b) => a.username.localeCompare(b.username));
    });
  }, []);

  return (
    <div className="flex flex-col gap-6">
      <AdminHeading title="利用者管理" description="利用者の作成・権限の変更・無効化・パスワードの初期化を行います。操作はすべて監査ログに記録されます。セルフサインアップはありません。" />
      <CreateUserForm onCreated={upsert} />
      {error ? <Alert tone="error">{error}</Alert> : null}
      <div className="overflow-x-auto rounded-lg border border-primary/20 bg-on-primary">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">利用者一覧</caption>
          <thead className="border-b border-primary/20 bg-primary/5 text-xs text-text/80">
            <tr>
              <th scope="col" className="px-3 py-2">ユーザー名</th>
              <th scope="col" className="px-3 py-2">表示名</th>
              <th scope="col" className="px-3 py-2">権限</th>
              <th scope="col" className="px-3 py-2">状態</th>
              <th scope="col" className="px-3 py-2">作成日時</th>
              <th scope="col" className="px-3 py-2"><span className="sr-only">操作</span></th>
            </tr>
          </thead>
          <tbody>
            {(users ?? []).map((user) => (
              <UserRow key={user.id} user={user} self={user.id === me.id} now={now} onChanged={upsert} />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** 管理画面：利用者管理。 */
export default function UsersPage() {
  return <AdminOnly>{(me) => <UsersView me={me} />}</AdminOnly>;
}
