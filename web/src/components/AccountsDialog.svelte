<script lang="ts">
  import { tick } from 'svelte';
  import { MAX_ACCOUNTS, accounts, renameAccount } from '../lib/accounts';
  import { describeError } from '../lib/errors';
  import { selectedAccount } from '../lib/selected';
  import Modal from './Modal.svelte';

  interface Props {
    onClose: () => void;
    onSwitch: (id: number) => void;
    onAdd: () => void;
    /** Opens the confirm for the current account. */
    onDisconnect: () => void;
  }
  let { onClose, onSwitch, onAdd, onDisconnect }: Props = $props();

  const uid = $props.id();
  const current = selectedAccount();
  let renaming = $state(false);
  let name = $state($accounts.find((a) => a.id === current)?.name ?? '');
  let busy = $state(false);
  let error = $state('');

  let pencil: HTMLButtonElement | undefined = $state();

  // The form's buttons disappear with it; without this, focus falls out of the dialog and Esc dies.
  async function closeRename(): Promise<void> {
    renaming = false;
    await tick();
    pencil?.focus();
  }

  async function save(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (busy || current === null || name.trim() === '') return;
    busy = true;
    error = '';
    try {
      await renameAccount(current, name.trim());
      await closeRename();
    } catch (err) {
      error = describeError(err, "Couldn't rename. Try again.");
    }
    busy = false;
  }
</script>

<Modal labelledby="{uid}-title" {onClose} size="md">
  <h2 class="dialog-title" id="{uid}-title">Apple accounts</h2>
  <ul class="accounts">
    {#each $accounts as a (a.id)}
      <li>
        <button type="button" class="account" aria-current={a.id === current ? 'true' : undefined} onclick={() => (a.id === current ? onClose() : onSwitch(a.id))}>
          <span class="name">{a.name}</span>
          {#if a.id === current}<span class="muted">Current</span>{/if}
        </button>
        {#if a.id === current}
          <button bind:this={pencil} type="button" class="ghost rename" aria-label="Rename {a.name}" title="Rename" aria-expanded={renaming} onclick={() => (renaming = !renaming)}>
            <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M11 2.5l2.5 2.5L6 12.5l-3.2.7.7-3.2z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" fill="none" /></svg>
          </button>
        {/if}
      </li>
    {/each}
  </ul>
  {#if renaming}
    <form class="dialog-form" onsubmit={save}>
      <label for="{uid}-name">Name for the current account</label>
      <input id="{uid}-name" bind:value={name} maxlength="40" autocomplete="off" />
      {#if error}<p class="field-error" role="alert">{error}</p>{/if}
      <div class="dialog-actions">
        <button type="button" class="ghost" onclick={() => void closeRename()}>Cancel</button>
        <button type="submit" class="primary" disabled={busy || name.trim() === ''}>Save name</button>
      </div>
    </form>
  {:else}
    <div class="dialog-actions">
      <button type="button" class="primary add" disabled={$accounts.length >= MAX_ACCOUNTS} onclick={onAdd}>Add account</button>
      {#if current !== null}
        <button type="button" class="ghost disconnect" onclick={onDisconnect}>Disconnect {$accounts.find((x) => x.id === current)?.name ?? 'this account'}</button>
      {/if}
    </div>
  {/if}
</Modal>

<style>
  .accounts {
    margin: 0 0 var(--space-4);
    padding: 0;
    list-style: none;
    display: grid;
    gap: var(--space-2);
  }
  li {
    display: flex;
    gap: var(--space-2);
  }
  .rename {
    flex: none;
    display: grid;
    place-items: center;
    width: 44px;
    min-height: 44px;
    padding: 0;
  }
  .add,
  .disconnect {
    width: 100%;
  }
  .dialog-actions button.disconnect {
    color: var(--danger);
    overflow-wrap: anywhere;
  }
  .account {
    flex: 1;
    min-width: 0;
    display: flex;
    justify-content: space-between;
    gap: var(--space-3);
    min-height: 44px;
    align-items: center;
  }
  .account[aria-current] {
    border-color: var(--accent);
  }
  .name {
    overflow-wrap: anywhere;
    text-align: left;
  }
</style>
