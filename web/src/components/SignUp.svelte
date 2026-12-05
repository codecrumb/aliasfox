<script lang="ts">
  import { onMount } from 'svelte';
  import { appConfig } from '../lib/config';
  import { neonAuth } from '../lib/neonAuth';
  import { enterApp, enterWithSession, needsVerification, signInErrorText } from '../lib/signin';
  import { toasts } from '../lib/toasts';
  import { clearVerify, loadVerify, saveVerify } from '../lib/pendingVerify';
  import EmailCode from './EmailCode.svelte';

  interface Props {
    onNavigate: (path: string) => void;
  }
  let { onNavigate }: Props = $props();

  let email = $state('');
  let password = $state('');
  let submitting = $state(false);
  let error = $state('');
  // A reload (mobile Safari discards background tabs) resumes at the code step; the password is
  // not kept, so after verifying we send the user to log in instead.
  const resumed = loadVerify();
  let view = $state<'form' | 'code'>(resumed ? 'code' : 'form');
  let codeFor = $state(resumed ?? '');
  let codePassword = '';
  let emailInput: HTMLInputElement | undefined = $state();

  onMount(() => emailInput?.focus());

  async function verified(): Promise<void> {
    if (codePassword === '') {
      clearVerify();
      toasts.push({ kind: 'ok', text: 'Email verified. Log in to continue.' });
      onNavigate('/login');
      return;
    }
    await enterApp(codeFor, codePassword);
    clearVerify();
  }

  async function submit(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    const addr = email.trim();
    if (submitting || addr === '' || password === '') return;
    submitting = true;
    error = '';
    const pw = password;
    try {
      const r = await neonAuth.signUp(addr, pw);
      if (r.needsVerification) {
        codeFor = addr;
        codePassword = pw;
        saveVerify(addr);
        view = 'code';
        return;
      }
      await enterWithSession();
    } catch (err) {
      if (needsVerification(err)) {
        // Neon opened a session without verifying the email: ask for the code now.
        await neonAuth.sendVerificationCode(addr).catch(() => {});
        codeFor = addr;
        codePassword = pw;
        saveVerify(addr);
        view = 'code';
        return;
      }
      error = signInErrorText(err);
    } finally {
      submitting = false;
    }
  }

  function back(): void {
    view = 'form';
    clearVerify();
    codePassword = '';
    password = '';
  }

  function go(e: MouseEvent, path: string): void {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    onNavigate(path);
  }
</script>

<section class="screen login" data-screen="signup" tabindex="-1" aria-label="Create an account">
  <div class="brand"><span class="mark" aria-hidden="true"></span><span>AliasFox</span></div>
  {#if view === 'code'}
    <EmailCode email={codeFor} onVerified={verified} onBack={back} />
  {:else}
    <h2 class="auth-title">Create an account</h2>
    {#if !$appConfig.signupsOpen}
      <p class="auth-alt">Sign-ups are invite-only for now. Use the email address you were invited with.</p>
    {/if}
    <form class="auth-form" onsubmit={submit} novalidate>
      <div>
        <label for="signup-email">Email</label>
        <input
          id="signup-email"
          bind:this={emailInput}
          bind:value={email}
          type="email"
          name="email"
          autocomplete="email"
          spellcheck="false"
          aria-describedby="signup-error"
          readonly={submitting}
        />
      </div>
      <div>
        <label for="signup-password">Password</label>
        <input
          id="signup-password"
          bind:value={password}
          type="password"
          name="password"
          autocomplete="new-password"
          aria-describedby="signup-hint signup-error"
          readonly={submitting}
        />
        <p id="signup-hint" class="field-hint">At least 12 characters, with a digit and a symbol.</p>
      </div>
      <p id="signup-error" class="field-error" role="alert">{error}</p>
      <button type="submit" class="primary" disabled={submitting}>
        {submitting ? 'Creating account…' : 'Create account'}
      </button>
    </form>
    <p class="auth-alt">Already have an account? <a href="/login" onclick={(e) => go(e, '/login')}>Log in</a></p>
  {/if}
</section>
