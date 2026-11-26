// JR Content: přidáno 2026-11-26 (blok P2-B25), AGPL-3.0.
// One way to move content between stages, shared by the board (drag, card menu, bulk actions, Trash)
// and the Stage field of the content detail. The server decides through one endpoint (board actions →
// ``board_move``), so both places have the same rules, permissions and refusal reasons. Moves to
// Approved and Ready to publish open the same window (approval comment, publication date).
//
// Items are plain descriptions: {id, stage, canApprove, moves (stage values or null), title}.
"use strict";

(() => {
  if (window.jrcStageMove) return;
  // The stages whose move needs the window: an approval comment or a publication date.
  const NEEDS_WINDOW = new Set(["approved", "ready"]);

  // ``beforeSend`` may stop a move before anything is sent (the detail first saves open edits and asks
  // before stopping an upload, as a tab switch does); a stopped move counts as cancelled.
  function create({ url, onResult, onBusy = () => {}, onCancel = () => {}, beforeSend = null }) {
    let busy = false;
    const csrf = () => document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";

    async function send(items, action, fields = {}) {
      if (busy || !items.length) return;
      busy = true;
      onBusy(true);
      const rows = [];
      try {
        if (beforeSend && !(await beforeSend(items, action))) {
          busy = false;
          onCancel(items);
          return;
        }
        for (let offset = 0; offset < items.length; offset += 100) {
          const chunk = items.slice(offset, offset + 100);
          const response = await fetch(url, {
            method: "POST", credentials: "same-origin", signal: AbortSignal.timeout(90000),
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
            body: JSON.stringify({ action, items: chunk.map(item => ({ id: item.id, expected_stage: item.stage })), ...fields }),
          });
          if (!response.ok) throw new Error("The action could not be completed. Refresh the page and check the items before trying again.");
          const data = await response.json();
          for (const row of data.results) {
            row.title = chunk.find(item => item.id === row.id)?.title || "Content";
            rows.push(row);
          }
        }
        busy = false;
        onResult(rows, false);
      } catch (error) {
        busy = false;
        onResult([...rows, { ok: false, message: error.message || "Connection lost. Refresh the page to check the result." }], true);
      } finally {
        busy = false;
        onBusy(false);
      }
    }

    // The window (``_stage_move_dialog.html``); pages without it (Trash) only send.
    const dialog = document.getElementById("board-action-dialog");
    let openAction = () => {};
    if (dialog) {
      const stage = document.getElementById("action-stage");
      const date = document.getElementById("action-date");
      const comment = document.getElementById("action-comment");
      let actionItems = [], actionKind = "move", submitted = false;
      const approving = () => actionKind === "approve" || actionItems.every(item => item.canApprove);
      const fields = () => {
        document.getElementById("action-comment-wrap").hidden = stage.value !== "approved"
          || (actionKind !== "approve" && actionItems.every(item => !item.canApprove));
        document.getElementById("action-date-wrap").hidden = stage.value !== "ready";
        date.required = stage.value === "ready";
        document.getElementById("board-action-hint").textContent = stage.value === "approved"
          ? (approving() ? "Confirm approval. Each item follows this client’s review steps. Items you cannot approve will stay in place with an explanation." : "Eligible items will be sent for approval; no review step is skipped.")
          : "Each item is checked separately. Items that cannot move will stay in their current stage.";
      };
      openAction = (items, target = "", kind = "move") => {
        if (!items.length || busy) return;
        actionItems = items;
        actionKind = kind;
        submitted = false;
        const choices = items.length === 1 ? items[0].moves : null;
        for (const option of stage.options) option.disabled = Array.isArray(choices) && !choices.includes(option.value);
        // A drag may deliberately target an unavailable stage: the server explains the refusal.
        if (target) stage.value = target;
        else stage.value = [...stage.options].find(option => !option.disabled)?.value || "idea";
        stage.disabled = Boolean(target);
        date.value = "";
        comment.value = "";
        document.getElementById("board-action-title").textContent = `${stage.value === "approved" ? "Approve / request approval" : "Move content"} · ${items.length} item${items.length === 1 ? "" : "s"}`;
        fields();
        dialog.showModal();
      };
      stage.addEventListener("change", fields);
      document.getElementById("cancel-board-action").addEventListener("click", () => dialog.close());
      dialog.addEventListener("close", () => { if (!submitted) onCancel(actionItems); });
      document.getElementById("board-action-form").addEventListener("submit", event => {
        event.preventDefault();
        submitted = true;
        dialog.close();
        send(actionItems, actionKind, { stage: stage.value, scheduled_at: date.value, comment: comment.value });
      });
    }

    return {
      send,
      openAction,
      // Drag to a column or choose a Stage: the window where the move needs one, otherwise straight away.
      move: (items, target) => (NEEDS_WINDOW.has(target) ? openAction(items, target) : send(items, "move", { stage: target })),
      get busy() { return busy; },
    };
  }

  window.jrcStageMove = { create, NEEDS_WINDOW };
})();
