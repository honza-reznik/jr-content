// JR Content: přidáno 2026-11-26 (blok P2-B25), AGPL-3.0. Sloučeno s nástěnkou P2-B23 (P2-INT5).
// One way to move content between stages, shared by the board (drag, card menu, action bar) and the
// Stage field of the content detail. The server decides through one endpoint (board actions →
// ``board_move``; refusals carry the concrete reason, ``services.move_refusal``), so both places have
// the same rules, permissions and reasons. Moves to Approved and Ready to publish open the same window
// (approval comment, publication date).
//
// Items are plain descriptions: {id, stage, title, canApprove, moves (stage values)}; more fields
// (the board's card) are passed through untouched.
"use strict";

(() => {
  if (window.jrcStageMove) return;
  // The stages whose move needs the window: an approval comment or a publication date.
  const NEEDS_WINDOW = new Set(["approved", "ready"]);
  const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

  // ``beforeSend`` may stop a request before anything is sent (the detail first saves open edits and
  // asks before stopping an upload, as a tab switch does); a stopped request counts as cancelled.
  // ``onSubmit`` handles the requested move and presents its results on the caller’s page.
  function create({ url, onBusy = () => {}, onCancel = () => {}, beforeSend = null, onSubmit = null }) {
    let busy = false;
    const csrf = () => document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";

    // Returns the per-item results (also for a lost connection), or null when nothing was sent.
    async function send(items, action, fields = {}) {
      if (busy || !items.length) return null;
      busy = true;
      onBusy(true);
      const rows = [];
      try {
        if (beforeSend && !(await beforeSend(items, action))) {
          onCancel(items);
          return null;
        }
        for (let offset = 0; offset < items.length; offset += 100) {
          const chunk = items.slice(offset, offset + 100);
          const response = await fetch(url, {
            method: "POST", credentials: "same-origin", signal: AbortSignal.timeout(90000),
            headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
            body: JSON.stringify({ action, items: chunk.map(item => ({ id: item.id, expected_stage: item.stage, token: item.token })), ...fields }),
          });
          const data = await response.json().catch(() => null);
          if (!Array.isArray(data?.results)) throw new Error("The action could not be completed. Refresh the page and check the items before trying again.");
          for (const row of data.results) rows.push({ ...row, title: chunk.find(item => item.id === row.id)?.title || "Content" });
        }
      } catch (error) {
        rows.push({ ok: false, title: "Connection", message: error.message || "Connection lost. Refresh the page to check the result." });
      } finally {
        busy = false;
        onBusy(false);
      }
      return rows;
    }
    const submit = (items, action, fields) => onSubmit(items, action, fields);

    // The window (``_stage_move_dialog.html``).
    const dialog = document.getElementById("board-action-dialog");
    let openAction = () => {};
    if (dialog) {
      const stage = document.getElementById("action-stage");
      const date = document.getElementById("action-date");
      const comment = document.getElementById("action-comment");
      let actionItems = [], actionKind = "move", complete, submitted;
      const approving = () => actionKind === "approve" || actionItems.every(item => item.canApprove);
      const title = () => {
        document.getElementById("board-action-title").textContent = `${stage.value === "approved" ? "Approve / request approval" : "Move content"} · ${plural(actionItems.length, "item")}`;
      };
      const fields = () => {
        document.getElementById("action-comment-wrap").hidden = stage.value !== "approved"
          || (actionKind !== "approve" && actionItems.every(item => !item.canApprove));
        document.getElementById("action-date-wrap").hidden = stage.value !== "ready";
        date.required = stage.value === "ready";
        document.getElementById("board-action-hint").textContent = stage.value === "approved"
          ? (approving() ? "Confirm approval. Each item follows this client’s review steps. Items you cannot approve stay in place with the reason." : "Eligible items will be sent for approval; no review step is skipped.")
          : "Each item is checked separately. Items that cannot move stay in their stage with the reason.";
      };
      openAction = (items, target = "", kind = "move", callback = null) => {
        if (!items.length || busy) return;
        actionItems = items;
        actionKind = kind;
        complete = callback;
        submitted = null;
        const choices = items.length === 1 ? items[0].moves : null;
        for (const option of stage.options) option.disabled = Array.isArray(choices) && !choices.includes(option.value);
        // A drag may deliberately target an unavailable stage: the server explains the refusal.
        if (target) stage.value = target;
        else stage.value = [...stage.options].find(option => !option.disabled)?.value || "idea";
        stage.disabled = Boolean(target);
        date.value = "";
        comment.value = "";
        title();
        fields();
        window.jrcUI?.refresh(dialog);
        dialog.showModal();
      };
      stage.addEventListener("change", () => { title(); fields(); });
      document.getElementById("cancel-board-action").addEventListener("click", () => dialog.close());
      dialog.addEventListener("close", () => {
        if (!submitted) onCancel(actionItems);
        if (complete) complete(submitted);
        else if (submitted) submit(actionItems, actionKind, submitted);
      });
      document.getElementById("board-action-form").addEventListener("submit", event => {
        event.preventDefault();
        submitted = { stage: stage.value, scheduled_at: date.value, comment: comment.value };
        dialog.close();
      });
    }

    // A drop on a column, a card menu entry or a new Stage. Approved needs the comment field and Ready
    // the date; elsewhere the move is made at once. When no item may make the move, it is sent anyway
    // so the server explains why (JRC-6).
    function move(items, target) {
      items = items.filter(item => item.stage !== target);
      if (!items.length) return;
      if (NEEDS_WINDOW.has(target) && items.some(item => (item.moves || []).includes(target))) openAction(items, target);
      else submit(items, "move", { stage: target });
    }

    async function withAlternatives(items, action, fields) {
      const rows = await send(items, action, fields);
      if (!rows || action === "undo_move") return rows;
      for (const [index, row] of rows.entries()) {
        const choice = row.alternative;
        if (!choice) continue;
        const ui = window.jrcUI;
        const explanation = `${choice.explanation} Do you want to move it to ${choice.label} instead?`;
        const accepted = await ui.confirm(explanation, {
          title: `Not changed: ${row.title}`,
          confirmLabel: `Yes, move to ${choice.label}`,
          cancelLabel: "Keep current stage",
          danger: false,
        });
        if (!accepted) {
          row.dismissed = true;
          continue;
        }
        const item = { ...items.find(item => item.id === row.id), moves: [choice.stage] };
        const params = NEEDS_WINDOW.has(choice.stage)
          ? await new Promise(resolve => {
            if (busy || !dialog) resolve(null);
            else openAction([item], choice.stage, "move", resolve);
          })
          : { stage: choice.stage };
        if (!params) {
          row.dismissed = true;
          continue;
        }
        const retried = await send([item], "move", params);
        if (retried?.length) rows[index] = retried[0];
      }
      return rows;
    }

    return { send, withAlternatives, openAction, move, get busy() { return busy; } };
  }

  window.jrcStageMove = { create, NEEDS_WINDOW };
})();
