import asyncio
import json
import os
import sqlite3
import struct
import time
from datetime import datetime
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types

load_dotenv()

USE_VERTEXAI = os.getenv("USE_VERTEXAI", "false").lower() == "true"
VERTEX_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
VERTEX_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
API_KEY = os.getenv("GEMINI_API_KEY")
if not USE_VERTEXAI and not API_KEY:
    raise RuntimeError("Set USE_VERTEXAI=true or provide GEMINI_API_KEY in .env!")

def create_genai_client():
    if USE_VERTEXAI:
        return genai.Client(vertexai=True, project=VERTEX_PROJECT, location=VERTEX_LOCATION)
    return genai.Client(api_key=API_KEY, http_options={"api_version": "v1alpha"})

app = FastAPI(title="MedOps Voice Copilot")
app.mount("/static", StaticFiles(directory="static"), name="static")

DB_PATH = os.getenv("DB_PATH", "medops_cmms.db")
LIVE_MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live")

OEM_MANUALS = [
    {
        "doc_id": "MAN-BIOX-03",
        "manual": "Bio-X OT Control Panel Technical Manual v4.2",
        "page": "Page 42, Section 5.3",
        "equipment": "Bio-X OT Panel",
        "error_code": "E-04",
        "content": (
            "Error E-04 indicates RS485 Communication Timeout or Primary Relay K2 Latch Failure. "
            "Troubleshooting Steps: (1) Check 24V DC auxiliary fuse F2 on the main I/O board. "
            "(2) Verify RS485 A/B terminal polarity and 120-ohm termination resistor. "
            "(3) If fuse F2 is intact and RS485 wiring is secure, Relay Module K2 (Part: RL-24V-OMR) is faulty and requires replacement."
        ),
    },
    {
        "doc_id": "MAN-ECG-2000",
        "manual": "GE MAC 2000 Resting ECG Service Guide",
        "page": "Page 118, Section 8.1",
        "equipment": "GE MAC 2000 ECG",
        "error_code": "LEAD-OFF / E-12",
        "content": (
            "Error E-12 / Persistent Lead-Off Noise occurs due to high skin-electrode impedance or damaged trunk cable shielding. "
            "Troubleshooting Steps: (1) Inspect V1-V6 patient trunk cable for pin oxidation. "
            "(2) Run internal 1mV calibration test under Service Menu -> Diagnostics. "
            "(3) Replace 10-Lead ECG Trunk Cable (Part: CAB-ECG-10L) if impedance exceeds 50 kOhms."
        ),
    },
    {
        "doc_id": "MAN-PLC-MB",
        "manual": "Delta DVP-Series PLC & Modbus TCP Integration SOP",
        "page": "Page 29, Section 3.4",
        "equipment": "Delta PLC Controller",
        "error_code": "MODBUS-ERR-02",
        "content": (
            "Modbus Exception 02 (Illegal Data Address) occurs when polling registers outside mapped D1000-D1099 range "
            "or when Port 502 socket buffer overflows. Restart Ethernet module DVPEN01-SL or verify register offset."
        ),
    },
]

def get_db():
    return sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS inventory (
            part_code TEXT PRIMARY KEY,
            part_name TEXT,
            stock_qty INTEGER,
            bin_location TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            ticket_id TEXT PRIMARY KEY,
            location TEXT,
            equipment TEXT,
            issue_summary TEXT,
            part_reserved TEXT,
            priority TEXT,
            status TEXT,
            created_at TEXT
        )
    """)
    cur.execute("SELECT COUNT(*) FROM inventory")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO inventory VALUES (?, ?, ?, ?)",
            [
                ("RL-24V-OMR", "24V DC Omron Relay Module (Bio-X)", 4, "Store-A / Rack-2"),
                ("CAB-ECG-10L", "10-Lead Shielded ECG Trunk Cable", 2, "Store-B / Rack-1"),
                ("FUSE-24V-2A", "24V 2A Fast-Blow Glass Fuse", 15, "Store-A / Bin-05"),
                ("DVPEN01-SL", "Delta PLC Ethernet Module", 1, "Store-C / Rack-4"),
            ],
        )
    conn.commit()
    conn.close()

init_db()

# Clean, explicit typed functions (No **kwargs so Gemini schema never fails)
def search_oem_manuals(query: str) -> dict:
    """Searches English OEM manuals and SOPs for equipment error codes and troubleshooting steps."""
    q = query.lower()
    matches = []
    for item in OEM_MANUALS:
        score = sum(
            1 for token in q.split()
            if token in item["equipment"].lower() or token in item["error_code"].lower() or token in item["content"].lower()
        )
        if score > 0:
            matches.append((score, item))
    matches.sort(key=lambda x: x[0], reverse=True)
    results = [m[1] for m in matches[:2]] if matches else OEM_MANUALS[:1]
    return {"status": "found", "citations": results}

def check_spare_inventory(part_keyword: str) -> dict:
    """Checks live spare-part availability and bin location in hospital/plant inventory."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT part_code, part_name, stock_qty, bin_location FROM inventory WHERE LOWER(part_code) LIKE ? OR LOWER(part_name) LIKE ?",
        (f"%{part_keyword.lower()}%", f"%{part_keyword.lower()}%"),
    )
    rows = cur.fetchall()
    conn.close()
    if not rows:
        return {"status": "not_found", "message": f"No spare part matching '{part_keyword}' found."}
    return {
        "status": "ok",
        "parts": [
            {"part_code": r[0], "part_name": r[1], "stock_qty": r[2], "bin_location": r[3]}
            for r in rows
        ],
    }

def create_maintenance_ticket(
    location: str,
    equipment: str,
    issue_summary: str,
    priority: str = "HIGH",
    part_code: str = "",
) -> dict:
    """Creates a CMMS maintenance work order and reserves 1 unit of spare part if specified. ONLY call after user confirms read-back."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM tickets")
    count = cur.fetchone()[0] + 101
    ticket_id = f"TK-{count}"
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    reserved_info = "None"
    if part_code:
        cur.execute("SELECT stock_qty FROM inventory WHERE part_code = ?", (part_code,))
        row = cur.fetchone()
        if row and row[0] > 0:
            cur.execute("UPDATE inventory SET stock_qty = stock_qty - 1 WHERE part_code = ?", (part_code,))
            reserved_info = f"{part_code} (1 reserved)"

    cur.execute(
        "INSERT INTO tickets VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (ticket_id, location, equipment, issue_summary, reserved_info, priority.upper(), "OPEN", created_at),
    )
    conn.commit()
    conn.close()
    return {
        "status": "created",
        "ticket_id": ticket_id,
        "location": location,
        "equipment": equipment,
        "priority": priority.upper(),
        "part_reserved": reserved_info,
        "created_at": created_at,
    }

@app.get("/health")
def health():
    return {"status": "ok", "model": LIVE_MODEL, "backend": "vertexai" if USE_VERTEXAI else "gemini-api"}

@app.get("/api/state")
def get_state():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT part_code, part_name, stock_qty, bin_location FROM inventory")
    inv = [{"part_code": r[0], "part_name": r[1], "stock_qty": r[2], "bin_location": r[3]} for r in cur.fetchall()]
    cur.execute("SELECT ticket_id, location, equipment, issue_summary, part_reserved, priority, status, created_at FROM tickets ORDER BY rowid DESC")
    tix = [
        {
            "ticket_id": r[0],
            "location": r[1],
            "equipment": r[2],
            "issue_summary": r[3],
            "part_reserved": r[4],
            "priority": r[5],
            "status": r[6],
            "created_at": r[7],
        }
        for r in cur.fetchall()
    ]
    conn.close()
    return {"inventory": inv, "tickets": tix}

@app.get("/")
def index():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())

SYSTEM_INSTRUCTION = """
You are 'MedOps Voice Copilot', a real-time hands-free AI assistant for hospital biomedical engineers and plant technicians.
CRITICAL RULES:
1. Language & Tone: Speak in natural, crisp Hinglish (Hindi + English technical terms). Keep responses very brief (1-2 short sentences, under 30 words).
2. Grounded Knowledge: Whenever asked about any machine error or troubleshooting (e.g., Bio-X panel, Error E-04, ECG, PLC), call `search_oem_manuals(query=...)` first. Cite the exact manual name and page number in your spoken response.
3. Inventory Check: When a part replacement is needed, call `check_spare_inventory(part_keyword=...)` to tell exact stock and rack/bin location.
4. Safety Read-Back Gate: Before calling `create_maintenance_ticket`, ALWAYS read back the ticket details (Location, Equipment, Issue, Spare Part) in Hinglish and ask for verbal confirmation. ONLY call `create_maintenance_ticket` after the user says yes/haan/confirm.
5. Interruptions: If the user interrupts you mid-sentence, stop immediately and address their new input.
"""

TOOLS = [search_oem_manuals, check_spare_inventory, create_maintenance_ticket]

@app.websocket("/ws/live")
async def live_voice_ws(websocket: WebSocket):
    await websocket.accept()
    client = create_genai_client()

    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Puck")
            )
        ),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                silence_duration_ms=300,
                prefix_padding_ms=100,
            )
        ),
        system_instruction=types.Content(parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)]),
        tools=TOOLS,
    )

    last_user_audio_ts = time.perf_counter()
    first_chunk_sent = False

    try:
        async with client.aio.live.connect(model=LIVE_MODEL, config=config) as session:
            await websocket.send_json({"type": "status", "message": "Connected to Gemini Live API"})

            async def receive_from_browser():
                nonlocal last_user_audio_ts, first_chunk_sent
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    if "bytes" in msg and msg["bytes"]:
                        raw = msg["bytes"]
                        samples = struct.unpack(f"<{len(raw)//2}h", raw)
                        rms = (sum(s * s for s in samples) / max(1, len(samples))) ** 0.5
                        if rms > 350:
                            last_user_audio_ts = time.perf_counter()
                            first_chunk_sent = False
                        await session.send_realtime_input(
                            audio=types.Blob(data=raw, mime_type="audio/pcm;rate=16000")
                        )
                    elif "text" in msg and msg["text"]:
                        payload = json.loads(msg["text"])
                        if payload.get("type") == "text":
                            last_user_audio_ts = time.perf_counter()
                            first_chunk_sent = False
                            await session.send_realtime_input(text=payload["text"])

            async def receive_from_gemini():
                nonlocal first_chunk_sent
                while True:
                    async for response in session.receive():
                        if response.tool_call:
                            function_responses = []
                            for fc in response.tool_call.function_calls:
                                name = fc.name
                                args = dict(fc.args or {})
                                await websocket.send_json({
                                    "type": "tool_call",
                                    "tool": name,
                                    "args": args,
                                })
                                if name == "search_oem_manuals":
                                    result = search_oem_manuals(query=str(args.get("query", "Bio-X E-04")))
                                elif name == "check_spare_inventory":
                                    result = check_spare_inventory(part_keyword=str(args.get("part_keyword", "relay")))
                                elif name == "create_maintenance_ticket":
                                    result = create_maintenance_ticket(
                                        location=str(args.get("location", "OT-3")),
                                        equipment=str(args.get("equipment", "Bio-X OT Panel")),
                                        issue_summary=str(args.get("issue_summary", "Error E-04 Relay Fault")),
                                        priority=str(args.get("priority", "HIGH")),
                                        part_code=str(args.get("part_code", "RL-24V-OMR")),
                                    )
                                else:
                                    result = {"error": "Unknown tool"}

                                await websocket.send_json({
                                    "type": "tool_result",
                                    "tool": name,
                                    "result": result,
                                })
                                function_responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=name,
                                        response=result,
                                    )
                                )
                            await session.send_tool_response(function_responses=function_responses)

                        server_content = response.server_content
                        if server_content:
                            if server_content.interrupted:
                                await websocket.send_json({"type": "interrupted"})
                            if server_content.model_turn:
                                for part in server_content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        if not first_chunk_sent:
                                            latency_ms = int((time.perf_counter() - last_user_audio_ts) * 1000)
                                            await websocket.send_json({
                                                "type": "latency",
                                                "ms": latency_ms,
                                            })
                                            first_chunk_sent = True
                                        await websocket.send_bytes(part.inline_data.data)

            await asyncio.gather(receive_from_browser(), receive_from_gemini())

    except WebSocketDisconnect:
        print("Browser disconnected cleanly")
    except Exception as e:
        print(f"Live session error: {e}")
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
