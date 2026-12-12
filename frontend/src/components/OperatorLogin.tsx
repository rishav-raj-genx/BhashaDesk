import { useState } from 'react';
import type { SyntheticEvent, ReactElement } from 'react';
import type { Copy } from '../i18n';

interface OperatorLoginProps {
  copy: Copy;
  busy: boolean;
  configured: boolean;
  onLogin: (username: string, password: string) => Promise<void>;
}
export default function OperatorLogin({
  copy,
  busy,
  configured,
  onLogin,
}: OperatorLoginProps): ReactElement {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  async function submit(event: SyntheticEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (busy || !configured || !username.trim() || !password) return;
    const submittedPassword = password;
    setPassword('');
    await onLogin(username.trim(), submittedPassword);
  }
  return (
    <section className="session-notice" aria-labelledby="login-heading">
      <form
        onSubmit={(event): void => {
          void submit(event);
        }}
        aria-busy={busy}
      >
        <h2 id="login-heading">{copy.login}</h2>
        <p>{copy.signedOutHelp}</p>
        {!configured && <p role="alert">{copy.configuration}</p>}
        <label htmlFor="operator-username">{copy.username}</label>
        <input
          id="operator-username"
          autoComplete="username"
          maxLength={128}
          required
          value={username}
          onChange={(event): void => {
            setUsername(event.target.value);
          }}
          disabled={busy}
        />
        <label htmlFor="operator-password">{copy.password}</label>
        <input
          id="operator-password"
          type="password"
          autoComplete="current-password"
          maxLength={1024}
          required
          value={password}
          onChange={(event): void => {
            setPassword(event.target.value);
          }}
          disabled={busy}
        />
        <button type="submit" disabled={!configured || busy}>
          {busy ? copy.busy : copy.login}
        </button>
      </form>
    </section>
  );
}
