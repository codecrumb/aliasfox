<script lang="ts">
  import { onMount } from 'svelte';
  import ConnectApple from './components/ConnectApple.svelte';
  import Login from './components/Login.svelte';
  import SignIn from './components/SignIn.svelte';
  import SignUp from './components/SignUp.svelte';
  import StepTransition from './components/StepTransition.svelte';
  import Toasts from './components/Toasts.svelte';
  import { aliasStore } from './lib/aliases';
  import { appConfig, loadConfig } from './lib/config';
  import { sessionStore } from './lib/session';
  import { isDemo } from './lib/demoMode';
  import ConsentDialog from './components/ConsentDialog.svelte';
  import { loadPending, parseGrantRequest, savePending, type GrantRequest } from './lib/oauth';

  const STEPS: Record<string, number> = {
    loading: 0,
    error: 0,
    login: 1,
    signin: 1,
    signup: 1.5,
    connect: 2,
    reconnect: 2,
    ready: 3
  };
  const TITLES: Record<string, string> = {
    loading: 'Loading AliasFox',
    login: 'Log in to AliasFox',
    signin: 'Log in to AliasFox',
    signup: 'Create an AliasFox account',
    connect: 'Connect your Apple account',
    reconnect: 'Reconnect your Apple account',
    ready: 'AliasFox',
    error: 'Something went wrong'
  };

  // A grant request from /oauth/authorize survives the sign-in steps (they rewrite the URL).
  // On /oauth/authorize only the URL counts: a malformed new request must not revive an old one.
  const initialGrant = isDemo
    ? null
    : location.pathname === '/oauth/authorize'
      ? parseGrantRequest(location)
      : loadPending();
  // Only the URL stamps the grant: re-saving one restored from storage would reset its TTL on every reload.
  if (!isDemo && location.pathname === '/oauth/authorize') savePending(initialGrant);
  let pending = $state<GrantRequest | null>(initialGrant);
  function consentDone(): void {
    pending = null;
    savePending(null);
    history.replaceState(null, '', '/');
  }

  const sessionState = $derived($sessionStore.state);
  // Logging out or an expired session ends any grant that was waiting on this tab.
  let wasReady = false;
  $effect.pre(() => {
    if (sessionState === 'ready') wasReady = true;
    else if (sessionState === 'login' && wasReady) {
      wasReady = false;
      pending = null;
      savePending(null);
    }
  });

  // Once the palette has been shown, an Apple session expiry keeps it mounted (stale data,
  // read-only, with a reconnect banner) so open dialogs keep what was typed. A cold start into
  // reconnect with nothing to show gets the full-screen connect flow.
  let paletteSeen = $state(false);
  $effect.pre(() => {
    if (sessionState === 'ready') paletteSeen = true;
    else if (sessionState !== 'reconnect') paletteSeen = false;
  });
  const showPalette = $derived(
    sessionState === 'ready' || (sessionState === 'reconnect' && (paletteSeen || $aliasStore.list.length > 0))
  );
  // Multi mode signed-out views are chosen by path (/login, /signup) without a router library.
  // Single mode keeps the password Login and never reads or rewrites the URL.
  let path = $state(location.pathname);
  function navigate(to: string): void {
    if (to === location.pathname) return;
    history.pushState(history.state, '', to);
    path = to;
  }
  $effect(() => {
    const onPop = (): void => {
      path = location.pathname;
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  });
  const signedOutScreen = $derived(
    !$appConfig.loaded ? 'loading' : $appConfig.mode !== 'multi' ? 'login' : path === '/signup' ? 'signup' : 'signin'
  );
  // The sign-in screen lives at /login, not at / (which is the landing page when signed out).
  $effect(() => {
    if (sessionState === 'login' && signedOutScreen === 'signin' && location.pathname !== '/login') {
      history.replaceState(history.state, '', '/login');
      path = '/login';
    }
  });
  const screen = $derived(
    showPalette ? 'ready' : sessionState === 'login' ? signedOutScreen : sessionState
  );
  // Back at the signed-out state (logout, expiry, deletion): follow the address bar again.
  $effect.pre(() => {
    if (sessionState === 'login') path = location.pathname;
  });
  const step = $derived(STEPS[screen] ?? 0);
  const title = $derived(TITLES[screen] ?? 'AliasFox');

  let direction = $state<'forward' | 'back'>('forward');
  let prevStep = 0;
  $effect.pre(() => {
    if (step !== prevStep) {
      direction = step > prevStep ? 'forward' : 'back';
      prevStep = step;
    }
  });

  let host: HTMLElement | undefined;
  let firstScreen = true;
  // After a screen swap, hand keyboard focus to the new screen unless the user is already
  // focused somewhere real (inside the new screen, or e.g. an open dialog).
  $effect(() => {
    void screen;
    if (firstScreen) {
      firstScreen = false;
      return;
    }
    const a = document.activeElement;
    if (a && a !== document.body && a !== document.documentElement) return;
    host?.querySelector<HTMLElement>('[data-screen]')?.focus({ preventScroll: true });
  });

  onMount(() => {
    void loadConfig();
    void sessionStore.boot();
  });
</script>

{#if isDemo}
  <aside class="demo-banner" aria-label="Demo notice">
    <span><strong>Demo</strong> · sample data, nothing is saved</span>
    <span class="demo-links"><a href="/signup">Sign up</a><a href="/">Home</a></span>
  </aside>
{/if}

<h1 class="visually-hidden" aria-live="polite">{title}</h1>

<main class="shell" bind:this={host}>
  <StepTransition {step} {direction}>
    {#if screen === 'loading'}
      <section class="screen splash" data-screen="loading" tabindex="-1" aria-label="Loading">
        <div class="brand"><span class="mark" aria-hidden="true"></span><span>AliasFox</span></div>
      </section>
    {:else if screen === 'login'}
      <Login />
    {:else if screen === 'signin'}
      <SignIn onNavigate={navigate} />
    {:else if screen === 'signup'}
      <SignUp onNavigate={navigate} />
    {:else if screen === 'connect' || screen === 'reconnect'}
      <ConnectApple />
    {:else if screen === 'ready'}
      {#await import('./components/Palette.svelte') then { default: Palette }}
        <Palette />
      {/await}
    {:else}
      <section class="screen" data-screen="error" tabindex="-1" aria-label="Error">
        <p>Something went wrong.</p>
        <p class="muted">{$sessionStore.errorText ?? ''}</p>
        <button type="button" class="primary" onclick={() => void sessionStore.boot()}>Retry</button>
      </section>
    {/if}
  </StepTransition>
</main>

{#if pending && sessionState === 'ready'}
  <ConsentDialog request={pending} onDone={consentDone} />
{/if}

<Toasts />

<style>
  .demo-banner {
    position: fixed;
    inset: 0 0 auto 0;
    z-index: 50;
    display: flex;
    justify-content: space-between;
    gap: var(--space-3, 12px);
    padding: 6px 14px;
    font-size: 0.8125rem;
    background: #f77019;
    color: #0b0c0f;
  }
  .demo-banner a {
    color: inherit;
    font-weight: 600;
    margin-left: 14px;
  }
  :global(body:has(.demo-banner)) {
    padding-top: 32px;
  }
</style>
