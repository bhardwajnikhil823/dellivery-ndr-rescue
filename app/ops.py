from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse


IST = ZoneInfo("Asia/Kolkata")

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
    button { border: 0; border-radius: 7px; padding: 8px 12px; color: white; background: #2459e8; cursor: pointer; }
    button:disabled { background: #8893a8; cursor: default; }
    .empty { padding: 28px; text-align: center; color: #647084; }
    #updated { margin-top: 12px; font-size: 13px; }
  </style>
</head>
<body>
  <h1>Dellivery Ops</h1>
  <div class="subtle">NDR conversation queue</div>

  <section class="stats">
    <div class="card"><div class="value" id="total">—</div><div class="label">Conversations</div></div>
    <div class="card"><div class="value" id="open">—</div><div class="label">Open</div></div>
    <div class="card"><div class="value" id="assigned">—</div><div class="label">Assigned to Ops</div></div>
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

  <script>
    function formatTime(value) {
      return value ? new Date(value).toLocaleString() : "—";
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
        const button = document.createElement("button");
        button.textContent = item.assigned_to_ops ? "Assigned" : "Take over";
        button.disabled = Boolean(item.assigned_to_ops);
        button.addEventListener("click", () => takeOver(item.conversation_id));
        actionCell.appendChild(button);
        row.appendChild(actionCell);
        rows.appendChild(row);
      }

      document.getElementById("updated").textContent =
        "Last refreshed: " + new Date().toLocaleTimeString();
    }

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
            })

        rows.sort(key=lambda row: row["started_at"] or "", reverse=True)
        return {"conversations": rows, "count": len(rows)}

    @router.post("/api/ops/conversations/{conversation_id}/takeover")
    def take_over(conversation_id: str):
        conversation = conversations.get(conversation_id)
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found")

        conversation["assigned_to_ops"] = True
        conversation["ops_assigned_at"] = datetime.now(IST)
        return {"conversation_id": conversation_id, "assigned_to_ops": True}

    return router


def _iso(value):
    return value.isoformat() if value else None
