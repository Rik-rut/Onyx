<!-- Login screen: username + password with a generic 401 error. Shown full
     viewport while unauthenticated (no sidebar/top bar). -->
<script lang="ts">
  import { navigate } from '../lib/router.svelte';
  import { forgotAccount, login } from '../lib/stores/auth.svelte';

  let username = '';
  let password = '';
  let error = '';
  let busy = false;
  let forgotBusy = false;
  let forgotNotice = '';
  let forgotFailed = false;

  async function submit(): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    const ok = await login(username, password);
    busy = false;
    if (!ok) {
      error = 'Invalid username or password.';
      return;
    }
    // Authenticated: the gate (must-change) or the shell takes over via
    // AppShell's reactive state; land on the home view.
    navigate('/');
  }

  async function requestRecovery(): Promise<void> {
    if (forgotBusy) return;
    forgotBusy = true;
    forgotNotice = '';
    forgotFailed = false;
    const result = await forgotAccount();
    forgotBusy = false;
    forgotNotice = result.message;
    forgotFailed = !result.ok;
  }
</script>

<div class="min-h-screen w-full bg-onyx-obsidian text-onyx-text flex items-center justify-center px-4">
  <form
    class="w-full max-w-sm rounded-2xl border border-onyx-border/80 bg-onyx-obsidian/70 p-6 space-y-4"
    onsubmit={(e) => {
      e.preventDefault();
      void submit();
    }}
    data-testid="login-form"
  >
    <div class="space-y-1">
      <div class="font-black text-2xl leading-none tracking-[0.3em] bg-gradient-to-r from-white via-slate-200 to-indigo-400 bg-clip-text text-transparent">
        ONYX
      </div>
      <p class="text-xs text-onyx-muted">Sign in to your media dashboard.</p>
    </div>

    <label class="block space-y-1.5">
      <span class="text-xs font-semibold text-slate-300">Username</span>
      <input
        type="text"
        bind:value={username}
        autocomplete="username"
        data-testid="login-username"
        class="w-full rounded-xl px-3.5 py-2.5 bg-onyx-obsidian border border-onyx-border text-sm text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
      />
    </label>

    <label class="block space-y-1.5">
      <span class="text-xs font-semibold text-slate-300">Password</span>
      <input
        type="password"
        bind:value={password}
        autocomplete="current-password"
        data-testid="login-password"
        class="w-full rounded-xl px-3.5 py-2.5 bg-onyx-obsidian border border-onyx-border text-sm text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
      />
    </label>

    {#if error}
      <p class="text-xs text-red-400" data-testid="login-error" role="alert">{error}</p>
    {/if}

    <button
      type="submit"
      disabled={busy}
      data-testid="login-submit"
      class="w-full rounded-xl px-3.5 py-2.5 bg-onyx-indigo hover:opacity-90 text-sm font-semibold text-white transition-opacity cursor-pointer disabled:opacity-50"
    >
      {busy ? 'Signing in…' : 'Sign in'}
    </button>

    <div class="pt-1 flex justify-center">
      <button
        type="button"
        disabled={forgotBusy}
        data-testid="forgot-account-btn"
        class="text-xs font-medium text-slate-400 hover:text-indigo-300 transition-colors cursor-pointer disabled:opacity-50"
        onclick={() => void requestRecovery()}
      >
        {forgotBusy ? 'Sending credentials to logs…' : 'Forgot account?'}
      </button>
    </div>

    {#if forgotNotice}
      <div
        class="rounded-xl px-3.5 py-2.5 text-xs leading-relaxed border {forgotFailed
          ? 'bg-red-950/30 border-red-800/60 text-red-300'
          : 'bg-indigo-950/40 border-indigo-700/50 text-indigo-200'}"
        data-testid="forgot-account-notice"
        role="status"
      >
        {forgotNotice}
      </div>
    {/if}
  </form>
</div>
