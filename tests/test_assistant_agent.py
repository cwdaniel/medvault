"""assistant.agent / api: the tool-calling loop with a fake Ollama, the NDJSON endpoint, storage."""
import json

import pytest

from medvault import app as medapp, config, db, ollama_client
from medvault.assistant import agent
from test_assistant_catalog import _scan
from people import api_client


class FakeOllama:
    """Scripted replies: each entry is a message dict Ollama would return."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, messages, tools, model, **kw):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools, "model": model})
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "done"}


def _call(name, **args):
    return {"function": {"name": name, "arguments": args}}


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(ollama_client, "tool_model", lambda names=None: "fake-tools:1b")
    return lambda *replies: (lambda f: (monkeypatch.setattr(ollama_client, "chat_tools", f), f)[1])(FakeOllama(replies))


def test_loop_calls_tool_then_replies(mv, fake):
    _scan(mv)
    f = fake({"role": "assistant", "content": "", "tool_calls": [_call("list_scans")]},
             {"role": "assistant", "content": "You have 1 scan: SAG T1 3D from 2026-01-30."})
    seen = []
    out = agent.run_turn(1, None, "what scans do I have?", {}, on_step=seen.append)
    assert out["reply"] == "You have 1 scan: SAG T1 3D from 2026-01-30."
    assert [s["tool"] for s in out["steps"]] == ["list_scans"] and out["steps"][0]["ok"]
    assert "series_uid=S1" in out["steps"][0]["text"]
    assert seen[0]["title"] == "Looking through the scans" and seen[-1]["done"]
    # the second request carried the tool result back, as a tool message
    m2 = f.requests[1]["messages"]
    assert m2[-1]["role"] == "tool" and "S1" in m2[-1]["content"] and m2[-1]["tool_name"] == "list_scans"
    assert m2[0]["role"] == "system" and "Never state a size" in m2[0]["content"]
    assert f.requests[0]["tools"][0]["type"] == "function" and f.requests[0]["model"] == "fake-tools:1b"
    # stored: user + assistant rows, meta on the assistant's
    rows = db.rows("SELECT role, content, meta FROM chat_messages WHERE conv_id=? ORDER BY id", (out["conv_id"],))
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert json.loads(rows[1]["meta"])["steps"][0]["tool"] == "list_scans"
    # the next turn in the same conversation sees the history
    f2 = fake({"role": "assistant", "content": "Still one."})
    agent.run_turn(1, out["conv_id"], "and now?", {}, model="fake-tools:1b")
    roles = [m["role"] for m in f2.requests[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_loop_unknown_tool_and_skip_after_failure(mv, fake):
    f = fake({"role": "assistant", "content": "", "tool_calls": [_call("fly_to_mars"), _call("list_scans")]},
             {"role": "assistant", "content": "Sorry, I can't do that."})
    out = agent.run_turn(1, None, "go", {})
    assert out["reply"] == "Sorry, I can't do that."
    assert [s["ok"] for s in out["steps"]] == [False, False]
    assert "Unknown tool" in out["steps"][0]["text"] and "skipped" in out["steps"][1]["text"]
    tool_msgs = [m for m in f.requests[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 2 and "error" in json.loads(tool_msgs[0]["content"])


def test_loop_string_arguments_and_empty_reply(mv, fake):
    _scan(mv)
    fake({"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "open_scan", "arguments": '{"series_uid": "S1"}'}}]},
         {"role": "assistant", "content": ""})
    out = agent.run_turn(1, None, "open it", {})
    assert out["ops"] == [{"op": "open_series", "series_uid": "S1", "study_uid": "ST1", "image_index": None}]
    assert out["reply"].startswith("Opened SAG T1 3D")  # the last step's text stands in for an empty reply
    assert [c["kind"] for c in out["cards"]] == ["scan"]  # the scan it opened, so the result can be reopened later


def test_loop_collects_cards_once(mv, fake, monkeypatch):
    from medvault.assistant import tools as T
    card = {"kind": "measurement", "id": 7, "label": "Spot", "text": "1 mL", "series_uid": "S1", "study_uid": "ST1", "color": None}
    monkeypatch.setitem(T._RUN, "list_scans", lambda a, c: T.ok("x", cards=[card]))
    fake({"role": "assistant", "content": "", "tool_calls": [_call("list_scans"), _call("list_scans")]},
         {"role": "assistant", "content": "Here."})
    out = agent.run_turn(1, None, "go", {})
    assert out["cards"] == [card]
    rows = db.rows("SELECT meta FROM chat_messages WHERE conv_id=? AND role='assistant'", (out["conv_id"],))
    assert json.loads(rows[0]["meta"])["cards"] == [card]


def test_loop_nudges_a_toolless_action_reply(mv, fake):
    _scan(mv)
    f = fake({"role": "assistant", "content": "I found no tumors."},  # from thin air
             {"role": "assistant", "content": "", "tool_calls": [_call("find_abnormalities")]},
             {"role": "assistant", "content": "There is no finder for this scan type."})
    out = agent.run_turn(1, None, "Find any tumors on this scan.", {"series_uid": "S1"})
    assert [s["tool"] for s in out["steps"]] == ["find_abnormalities"]
    assert out["reply"] == "There is no finder for this scan type."
    # the reminder went in as a system message, and the thin-air reply was not kept
    m2 = f.requests[1]["messages"]
    assert m2[-1]["role"] == "system" and "find_abnormalities" in m2[-1]["content"]
    assert not any(m.get("content") == "I found no tumors." for m in m2)
    assert len(f.requests) == 3
    # a plain question is answered without a nudge
    f2 = fake({"role": "assistant", "content": "Hippocampus means seahorse."})
    out = agent.run_turn(1, None, "What does hippocampus mean?", {})
    assert out["reply"] == "Hippocampus means seahorse." and len(f2.requests) == 1
    # one nudge only: a model that still won't call a tool gets its answer through
    f3 = fake({"role": "assistant", "content": "No."}, {"role": "assistant", "content": "Still no."})
    out = agent.run_turn(1, None, "Find any tumors on this scan.", {"series_uid": "S1"})
    assert out["reply"] == "Still no." and len(f3.requests) == 2


def test_loop_round_limit(mv, fake):
    fake(*[{"role": "assistant", "content": "", "tool_calls": [_call("list_scans")]}] * 20)
    out = agent.run_turn(1, None, "loop", {})
    assert len(out["steps"]) == agent.MAX_ROUNDS and "as many steps" in out["reply"]


def test_screen_context_in_prompt(mv):
    from medvault.measure import store as ms
    uid = _scan(mv)
    mid = ms.create(study_uid="ST1", series_uid=uid, kind="ruler")
    p = agent.system_prompt(1, {"series_uid": uid, "image_index": 4, "in_3d": True, "point_lps": [0, 0, 0], "measurement_id": mid})
    assert "Open scan: SAG T1 3D (2026-01-30" in p and "Image shown: 5" in p and "3D view is on" in p
    assert "clicked a spot" in p and f"id {mid}" in p
    assert "No scan is open" in agent.system_prompt(1, {})


def test_chat_no_tool_model(mv, monkeypatch):
    monkeypatch.setattr(ollama_client, "tool_model", lambda names=None: None)
    c = api_client()
    r = c.post("/api/assistant/chat", json={"message": "hi"})
    assert r.status_code == 503 and f"ollama pull {config.TOOL_MODEL}" in r.json()["detail"]
    assert c.get("/api/assistant/status").json()["ok"] is False
    with pytest.raises(ollama_client.OllamaError):
        agent.run_turn(1, None, "hi", {})


def test_chat_stream_ndjson_and_history_meta(mv, fake):
    _scan(mv)
    fake({"role": "assistant", "content": "", "tool_calls": [_call("open_scan", series_uid="S1")]},
         {"role": "assistant", "content": "Opened it."})
    c = api_client()
    r = c.post("/api/assistant/chat", json={"message": "open my brain scan", "context": {}})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(l) for l in r.text.strip().splitlines()]
    assert "step" in lines[0] and lines[0]["step"]["tool"] == "open_scan"
    done = lines[-1]["done"]
    assert done["reply"] == "Opened it." and done["ops"][0]["op"] == "open_series"
    hist = c.get(f"/api/chats/{done['conv_id']}").json()
    assert hist[1]["meta"]["steps"][0]["tool"] == "open_scan" and hist[0]["meta"] is None
    assert c.get("/api/chats").json()[0]["first"] == "open my brain scan"
    assert c.post("/api/assistant/chat", json={"message": "  "}).status_code == 400


def test_chat_stream_reports_errors(mv, fake):
    def boom(*a, **k):
        raise ollama_client.OllamaError("Ollama is down")
    fake()
    import medvault.ollama_client as oc
    oc.chat_tools = boom
    c = api_client()
    r = c.post("/api/assistant/chat", json={"message": "hi"})
    lines = [json.loads(l) for l in r.text.strip().splitlines()]
    assert lines[-1] == {"error": "Ollama is down"}


def test_tool_model_pick(monkeypatch):
    names = ["medgemma:27b", "qwen3.6:35b", "llama3.1:latest"]
    caps = {"medgemma:27b": ["completion", "vision"], "qwen3.6:35b": ["completion", "tools"], "llama3.1:latest": ["tools"]}
    monkeypatch.setattr(ollama_client, "capabilities", lambda m: caps.get(m))
    monkeypatch.setattr(config, "TOOL_MODEL", "qwen3.6:35b")
    assert ollama_client.tool_model(names) == "qwen3.6:35b"
    monkeypatch.setattr(config, "TOOL_MODEL", "missing:1b")
    assert ollama_client.tool_model(names) == "qwen3.6:35b"  # first with tools
    monkeypatch.setattr(config, "TOOL_MODEL", "llama3.1")
    assert ollama_client.tool_model(names) == "llama3.1:latest"
    assert ollama_client.tool_model(["medgemma:27b"]) is None


def test_chat_tools_request_shape(monkeypatch):
    sent = {}

    class R:
        status_code = 200

        def json(self):
            return {"message": {"role": "assistant", "content": "hi"}}

    def post(url, json=None, timeout=None):
        sent.update(json)
        return R()
    monkeypatch.setattr(ollama_client.requests, "post", post)
    monkeypatch.setattr(config, "TOOL_THINK", True)
    m = ollama_client.chat_tools([{"role": "user", "content": "x"}], [], "m")
    assert m["content"] == "hi"
    assert sent["think"] is True and sent["stream"] is False and sent["options"]["temperature"] == 0.2
    monkeypatch.setattr(config, "TOOL_THINK", False)
    ollama_client.chat_tools([{"role": "user", "content": "x"}], [], "m")
    assert sent["think"] is False
    ollama_client.chat_tools([{"role": "user", "content": "x"}], [], "m", think=True)
    assert sent["think"] is True


def test_reply_that_opened_a_scan_gets_a_scan_card_first(mv, fake, monkeypatch):
    from medvault.assistant import tools as T
    _scan(mv)
    mcard = {"kind": "measurement", "id": 7, "label": "Spot", "text": "1 mL", "series_uid": "S1", "study_uid": "ST1", "color": None}
    monkeypatch.setitem(T._RUN, "list_measurements", lambda a, c: T.ok("x", cards=[mcard]))
    fake({"role": "assistant", "content": "", "tool_calls": [_call("open_scan", series_uid="S1"), _call("list_measurements")]},
         {"role": "assistant", "content": "Opened it."})
    out = agent.run_turn(1, None, "open my brain scan", {})
    assert out["cards"][0] == {"kind": "scan", "series_uid": "S1", "study_uid": "ST1", "image_index": None,
                               "label": "SAG T1 3D", "text": "2026-01-30"}
    assert out["cards"][1] == mcard


def test_history_backfills_cards_for_old_replies(mv):
    """Replies saved before cards existed: the scan they opened + measurements made in that turn."""
    from medvault.measure import store as ms
    _scan(mv)
    assert db.new_chat(1) == 1
    conv = db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at) VALUES (?,?,?,?)", (1, "user", "find", 100.0))
    before = ms.create(study_uid="ST1", series_uid="S1", kind="volume_grow", label="Old", values_json={"volume_ml": 2.0}, created_at=50.0)
    during = ms.create(study_uid="ST1", series_uid="S1", kind="volume_grow", label="Kidney cyst 1", values_json={"volume_ml": 2.3}, created_at=100.5)
    ops = [{"op": "open_series", "series_uid": "S1", "study_uid": "ST1", "image_index": 8}, {"op": "measurement_focus", "id": during}]
    db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at, meta) VALUES (?,?,?,?,?)",
               (1, "assistant", "Found one.", 101.0, json.dumps({"steps": [], "ops": ops})))
    c = api_client()
    hist = c.get("/api/chats/1").json()
    cards = hist[1]["meta"]["cards"]
    assert cards[0]["kind"] == "scan" and cards[0]["image_index"] == 8 and cards[0]["label"] == "SAG T1 3D"
    assert [x["id"] for x in cards[1:]] == [during]          # not the one from before the turn
    assert cards[1]["label"] == "Kidney cyst 1" and "2.3" in cards[1]["text"]
    # stored, so a second load doesn't recompute (and a measurement deleted later keeps its card)
    saved = json.loads(db.one("SELECT meta FROM chat_messages WHERE role='assistant'")["meta"])
    assert saved["cards"] == cards
    assert before  # silence the unused warning: it exists and was rightly skipped


def test_history_adds_scan_card_to_replies_saved_with_measurement_cards_only(mv):
    _scan(mv)
    mcard = {"kind": "measurement", "id": 3, "label": "Spot", "text": "1 mL", "series_uid": "S1", "study_uid": "ST1", "color": None}
    ops = [{"op": "open_series", "series_uid": "S1", "study_uid": "ST1", "image_index": 5}]
    assert [db.new_chat(1), db.new_chat(1)] == [1, 2]
    db.execute("INSERT INTO chat_messages(conv_id, role, content, created_at, meta) VALUES (?,?,?,?,?)",
               (2, "assistant", "Measured.", 10.0, json.dumps({"steps": [], "ops": ops, "cards": [mcard]})))
    hist = api_client().get("/api/chats/2").json()
    assert [c["kind"] for c in hist[0]["meta"]["cards"]] == ["scan", "measurement"]
    assert hist[0]["meta"]["cards"][1] == mcard
