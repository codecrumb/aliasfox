<script lang="ts">
  import { onMount } from 'svelte';
  import { accounts, loadAccounts } from '../lib/accounts';
  import { selectedAccount } from '../lib/selected';
  import { api } from '../lib/api';
  import { describeError } from '../lib/errors';
  import type { GrantRequest } from '../lib/oauth';
  import Modal from './Modal.svelte';

  interface Props {
    request: GrantRequest;
    onDone: () => void;
  }
  let { request, onDone }: Props = $props();

  const uid = $props.id();
  // Same wording as the API keys screen.
  const PRESETS = [
    { id: 'readonly', label: 'Read only' },
    { id: 'assistant', label: 'Assistant (MCP)' },
    { id: 'full', label: 'Full access' }
  ] as const;

  let client = $state<{ name: string; redirect_host: string } | null>(null);
  let loadError = $state('');
  let preset = $state<string>('assistant');
  let busy = $state(false);
  let error = $state('');

  const target = $derived($accounts.length > 1 ? ($accounts.find((a) => a.id === selectedAccount())?.name ?? null) : null);

  onMount(() => {
    void loadAccounts();
    api.oauthClient(request.clientId, request.redirectUri).then(
      (c) => (client = c),
      (e: unknown) => (loadError = describeError(e, "This app's request isn't valid, so nothing was shared."))
    );
  });

  async function decide(decision: 'allow' | 'deny', fallback?: () => void): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    try {
      const r = await api.oauthApprove({
        client_id: request.clientId,
        redirect_uri: request.redirectUri,
        state: request.state,
        code_challenge: request.challenge,
        code_challenge_method: request.method,
        preset,
        decision,
        resource: request.resource
      });
      location.assign(r.redirect); // stay busy: the page is leaving
    } catch (e) {
      if (fallback) return fallback();
      error = describeError(e, "Couldn't finish. Try again.");
      busy = false;
    }
  }

  // Escape/Close on a valid request is a Deny so the client hears back; an invalid one just closes.
  function dismiss(): void {
    if (client) void decide('deny', onDone);
    else onDone();
  }
</script>

<Modal labelledby="{uid}-title" onClose={dismiss} persistent size="md">
  {#if loadError}
    <h2 class="dialog-title" id="{uid}-title">Can't connect</h2>
    <p class="field-error" role="alert">{loadError}</p>
    <div class="dialog-actions"><button type="button" class="primary" onclick={onDone}>Close</button></div>
  {:else if !client}
    <h2 class="dialog-title" id="{uid}-title">Connect to AliasFox</h2>
    <p class="dialog-text" role="status">Loading…</p>
  {:else}
    <h2 class="dialog-title" id="{uid}-title">{client.name} wants to connect to your AliasFox</h2>
    <div class="dialog-form">
      <p class="dialog-text">After you decide, it will send you back to <strong class="mono">{client.redirect_host}</strong>.</p>
      {#if target}<p class="dialog-text">It will use your Apple account <strong>{target}</strong> only.</p>{/if}
      <fieldset>
        <legend>Access</legend>
        {#each PRESETS as p (p.id)}
          <label class="choice"><input type="radio" name="{uid}-preset" checked={preset === p.id} onchange={() => (preset = p.id)} />{p.label}</label>
        {/each}
      </fieldset>
      {#if preset === 'full'}
        <div class="warn"><p>This key can permanently delete aliases.</p></div>
      {/if}
      <p class="dialog-text">
        This creates an API key named '{client.name} (OAuth)' that you can revoke any time under API keys. It also works with the
        REST API within the scopes you pick.
      </p>
      {#if error}<p class="field-error" role="alert">{error}</p>{/if}
      <div class="dialog-actions">
        <button type="button" class="ghost" disabled={busy} onclick={() => void decide('deny')}>Deny</button>
        <button type="button" class="primary" disabled={busy} onclick={() => void decide('allow')}>{busy ? 'Working…' : 'Allow'}</button>
      </div>
    </div>
  {/if}
</Modal>

<style>
  fieldset {
    margin: 0;
    padding: 0;
    border: 0;
    display: grid;
    gap: var(--space-1);
  }
  legend {
    padding: 0;
    margin-bottom: var(--space-2);
    color: var(--muted);
    font-size: 0.9375rem;
  }
  .choice {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    min-height: 44px;
    margin: 0;
    color: inherit;
  }
  .choice input {
    width: 1.25rem;
    min-height: 0;
    height: 1.25rem;
    flex: none;
  }
  .warn {
    padding: var(--space-3);
    border: 1px solid var(--danger);
    border-radius: var(--radius);
    color: var(--danger);
  }
</style>
