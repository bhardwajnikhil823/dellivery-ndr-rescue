from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.conversation_store import save_conversation


IST = ZoneInfo("Asia/Kolkata")


class OpsReplyRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)

DASHBOARD_HTML = """
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Dellivery Ops</title>
  <style>
    body { font: 15px system-ui, sans-serif; margin: 32px; color: #172033; background: #f5f7fb; }
    h1 { margin-bottom: 4px; }
    .subtle { color: #647084; }
    .stats { display: flex; gap: 12px; margin: 24px 0; flex-wrap: wrap; }
    .card { background: white; border: 1px solid #e1e6ef; border-radius: 12px; padding: 16px 20px; min-width: 150px; }
    .value { font-size: 26px; font-weight: 700; }
    .label { color: #647084; }
    .table-wrap { overflow-x: auto; background: white; border: 1px solid #e1e6ef; border-radius: 12px; }
    table { border-collapse: collapse; width: 100%; min-width: 850px; }
    th, td { padding: 13px 15px; border-bottom: 1px solid #edf0f5; text-align: left; }
    th { color: #526078; font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
    tr:last-child td { border-bottom: 0; }
    button { border: 0; border-radius: 7px; padding: 8px 12px; color: white; background: #2459e8; cursor: pointer; margin-right: 6px; }
    button.secondary { color: #172033; background: #e8edf6; }
    button:disabled { background: #8893a8; cursor: default; }
    .empty { padding: 28px; text-align: center; color: #647084; }
    #updated { margin-top: 12px; font-size: 13px; }
    dialog { width: min(680px, calc(100% - 32px)); border: 1px solid #d9e0eb; border-radius: 14px; padding: 22px; color: #172033; }
    dialog::backdrop { background: #11182788; }
    .dialog-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
    .message { white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; margin: 10px 0; border-radius: 10px; background: #f0f3f8; }
    .message.customer { background: #e8efff; }
    .message.assistant { background: #edf7f0; }
    .message-meta { font-size: 12px; color: #647084; margin-bottom: 5px; }
    textarea { box-sizing: border-box; width: 100%; min-height: 90px; padding: 10px; border: 1px solid #cbd4e2; border-radius: 8px; font: inherit; }
  </style>
</head>
<body>
  <h1>Dellivery Ops</h1>
  <div class="subtle">NDR conversation queue</div>

  <section class="stats">
    <div class="card"><div class="value" id="total">—</div><div class="label">Conversations</div></div>
    <div class="card"><div class="value" id="open">—</div><div class="label">Open</div></div>
    <div class="card"><div class="value" id="assigned">—</div><div class="label">Assigned to Ops</div></div>
    <div class="card"><div class="value" id="recovery-actions">—</div><div class="label">Recovery actions</div></div>
  </section>

  <div class="table-wrap">
    <table>
      <thead><tr>
        <th>AWB</th><th>Reason</th><th>State</th><th>Started</th>
        <th>Last customer activity</th><th>Ops</th>
      </tr></thead>
      <tbody id="rows"></tbody>
    </table>
    <div class="empty" id="empty" hidden>No conversations yet.</div>
  </div>
  <div class="subtle" id="updated">Loading…</div>

  <dialog id="conversation-dialog">
    <div class="dialog-head">
      <div>
        <h2 id="dialog-title">Conversation</h2>
        <div class="subtle" id="dialog-subtitle"></div>
      </div>
      <button class="secondary" id="close-dialog">Close</button>
    </div>
    <div id="message-list"></div>
    <section id="reply-section" hidden>
      <h3>Record Ops reply</h3>
      <p class="subtle">Saved to this demo transcript; no customer messaging channel is connected.</p>
      <textarea id="ops-reply" maxlength="2000" placeholder="Type the reply Ops would send"></textarea>
      <p><button id="record-reply">Record reply</button> <span id="reply-status" class="subtle"></span></p>
    </section>
  </dialog>

  <script>
    let currentConversationId = null;

    function formatTime(value) {
      return value ? new Date(value).toLocaleString() : "—";
    }

    async function viewConversation(id) {
      const response = await fetch(
        "/api/ops/conversations/" + encodeURIComponent(id)
      );
      if (!response.ok) {
        alert("Could not load this conversation.");
        return;
      }

      const item = await response.json();
      currentConversationId = id;
      document.getElementById("reply-section").hidden = !item.assigned_to_ops;
      document.getElementById("reply-status").textContent = "";
      document.getElementById("ops-reply").value = "";
      document.getElementById("dialog-title").textContent = item.awb || "Conversation";
      document.getElementById("dialog-subtitle").textContent =
        item.reason_code + " · " + item.state;

      const list = document.getElementById("message-list");
      list.replaceChildren();

      if (!item.messages.length) {
        const empty = document.createElement("p");
        empty.className = "subtle";
        empty.textContent = "No messages recorded for this conversation.";
        list.appendChild(empty);
      }

      for (const message of item.messages) {
        const box = document.createElement("div");
        box.className = "message " + message.role;

        const meta = document.createElement("div");
        meta.className = "message-meta";
        meta.textContent = message.role + " · " + formatTime(message.at);

        const text = document.createElement("div");
        text.textContent = message.text || "";

        box.append(meta, text);
        list.appendChild(box);
      }

      document.getElementById("conversation-dialog").showModal();
    }

    async function recordOpsReply() {
      const text = document.getElementById("ops-reply").value.trim();
      if (!text || !currentConversationId) return;

      const response = await fetch(
        "/api/ops/conversations/" + encodeURIComponent(currentConversationId) + "/messages",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text })
        }
      );
      if (!response.ok) {
        document.getElementById("reply-status").textContent = "Could not record reply.";
        return;
      }

      document.getElementById("reply-status").textContent = "Reply recorded.";
      await viewConversation(currentConversationId);
    }

    async function takeOver(id) {
      const response = await fetch(
        "/api/ops/conversations/" + encodeURIComponent(id) + "/takeover",
        { method: "POST" }
      );
      if (!response.ok) {
        alert("Could not assign this conversation to Ops.");
        return;
      }
      await refresh();
    }

    async function refresh() {
      const response = await fetch("/api/ops/conversations");
      const data = await response.json();
      const rows = document.getElementById("rows");
      rows.replaceChildren();

      document.getElementById("total").textContent = data.count;
      document.getElementById("open").textContent =
        data.conversations.filter(item => item.state !== "closed").length;
      document.getElementById("assigned").textContent =
        data.conversations.filter(item => item.assigned_to_ops).length;
      document.getElementById("recovery-actions").textContent =
        data.recovery_action_count;
      document.getElementById("empty").hidden = data.count !== 0;

      for (const item of data.conversations) {
        const row = document.createElement("tr");
        for (const value of [
          item.awb,
          item.reason_code,
          item.state,
          formatTime(item.started_at),
          formatTime(item.last_customer_activity_at)
        ]) {
          const cell = document.createElement("td");
          cell.textContent = value || "—";
          row.appendChild(cell);
        }

        const actionCell = document.createElement("td");
        const viewButton = document.createElement("button");
        viewButton.textContent = "View";
        viewButton.className = "secondary";
        viewButton.addEventListener(
          "click",
          () => viewConversation(item.conversation_id)
        );
        actionCell.appendChild(viewButton);

        const assignButton = document.createElement("button");
        assignButton.textContent = item.assigned_to_ops ? "Assigned" : "Take over";
        assignButton.disabled = Boolean(item.assigned_to_ops);
        assignButton.addEventListener(
          "click",
          () => takeOver(item.conversation_id)
        );
        actionCell.appendChild(assignButton);
        row.appendChild(actionCell);
        rows.appendChild(row);
      }

      document.getElementById("updated").textContent =
        "Last refreshed: " + new Date().toLocaleTimeString();
    }

    document.getElementById("record-reply").addEventListener(
      "click",
      recordOpsReply
    );
    document.getElementById("close-dialog").addEventListener(
      "click",
      () => document.getElementById("conversation-dialog").close()
    );

    refresh();
    setInterval(refresh, 10000);
  </script>
</body>
</html>
"""


def build_ops_router(conversations):
    router = APIRouter()

    @router.get("/ops", response_class=HTMLResponse)
    def ops_dashboard():
        return DASHBOARD_HTML

    @router.get("/api/ops/conversations")
    def list_conversations():
        rows = []

        for conversation_id, conversation in conversations.items():
            rows.append({
                "conversation_id": conversation_id,
                "awb": conversation.get("awb"),
                "reason_code": conversation.get("reason_code"),
                "state": conversation.get("state"),
                "started_at": _iso(conversation.get("started_at")),
                "last_customer_activity_at": _iso(
                    conversation.get("last_customer_activity_at")
                ),
                "ops_handoff_at": _iso(conversation.get("ops_handoff_at")),
                "assigned_to_ops": bool(conversation.get("assigned_to_ops")),
                "resolved_action": conversation.get("resolved_action"),
            })

        rows.sort(key=lambda row: row["started_at"] or "", reverse=True)
        recovery_action_count = sum(
            row.get("resolved_action")
            in {"reattempt", "address_update", "prepaid"}
            for row in rows
        )
        return {
            "conversations": rows,
            "count": len(rows),
            "recovery_action_count": recovery_action_count,
        }

    @router.get("/api/ops/conversations/{conversation_id}")
    def get_conversation(conversation_id: str):
        conversation = conversations.get(conversation_id)
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found")

        return {
            "conversation_id": conversation_id,
            "awb": conversation.get("awb"),
            "reason_code": conversation.get("reason_code"),
            "state": conversation.get("state"),
            "assigned_to_ops": bool(conversation.get("assigned_to_ops")),
            "messages": conversation.get("messages", []),
        }

    @router.post("/api/ops/conversations/{conversation_id}/messages")
    def record_ops_reply(conversation_id: str, request: OpsReplyRequest):
        conversation = conversations.get(conversation_id)
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if not conversation.get("assigned_to_ops"):
            raise HTTPException(status_code=409, detail="Take over before recording an Ops reply")

        text = request.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Reply cannot be empty")

        message = {
            "role": "ops",
            "text": text,
            "at": datetime.now(IST).isoformat(),
        }
        conversation.setdefault("messages", []).append(message)
        save_conversation(conversation_id, conversation)
        return {"message": message}

    @router.post("/api/ops/conversations/{conversation_id}/takeover")
    def take_over(conversation_id: str):
        conversation = conversations.get(conversation_id)
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found")

        conversation["assigned_to_ops"] = True
        conversation["ops_assigned_at"] = datetime.now(IST)
        save_conversation(conversation_id, conversation)
        return {"conversation_id": conversation_id, "assigned_to_ops": True}

    return router


def _iso(value):
    return value.isoformat() if value else None
