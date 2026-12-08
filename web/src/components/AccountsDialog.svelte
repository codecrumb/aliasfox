<script lang="ts">
  import { MAX_ACCOUNTS, accounts, renameAccount } from '../lib/accounts';
  import { describeError } from '../lib/errors';
  import { selectedAccount } from '../lib/selected';
  import Modal from './Modal.svelte';

  interface Props {
    onClose: () => void;
    onSwitch: (id: number) => void;
    onAdd: () => void;
  }
  let { onClose, onSwitch, onAdd }: Props = $props();

  const uid = $props.id();
  const current = selectedAccount();
  let renaming = $state(false);
  let name = $state($accounts.find((a) => a.id === current)?.name ?? '');
  let busy = $state(false);
  let error = $state('');

  async function save(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (busy || current === null || name.trim() === '') return;
    busy = true;
    error = '';
    try {
      await renameAccount(current, name.trim());
      renaming = false;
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
      </li>
    {/each}
  </ul>
  {#if renaming}
    <form class="dialog-form" onsubmit={save}>
      <label for="{uid}-name">Name for the current account</label>
      <input id="{uid}-name" bind:value={name} maxlength="40" autocomplete="off" />
      {#if error}<p class="field-error" role="alert">{error}</p>{/if}
      <div class="dialog-actions">
        <button type="button" class="ghost" onclick={() => (renaming = false)}>Cancel</button>
        <button type="submit" class="primary" disabled={busy || name.trim() === ''}>Save name</button>
      </div>
    </form>
  {:else}
    <div class="dialog-actions">
      <button type="button" class="ghost" onclick={() => (renaming = true)}>Rename current</button>
      <button type="button" class="primary" disabled={$accounts.length >= MAX_ACCOUNTS} onclick={onAdd}>Add account</button>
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
  .account {
    width: 100%;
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
