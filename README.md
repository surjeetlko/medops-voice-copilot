# 🎙️ MedOps Voice Copilot

A real-time, hands-free **Hinglish Voice AI Copilot** built for hospital biomedical engineers and plant technicians. Powered by **Google Gemini Live API** (`gemini-3.8-live`), FastAPI WebSockets, grounded OEM manual citations, and a live SQLite CMMS (inventory + maintenance work orders).

- **Live Deployed Prototype (Google Cloud Run):** https://medops-voice-copilot-1046802429808.us-central1.run.app
- **Health Check:** https://medops-voice-copilot-1046802429808.us-central1.run.app/health

---

## ✨ Key Features

- **Real-Time Hinglish Voice & Barge-In:** Full-duplex 16 kHz PCM microphone streaming and 24 kHz PCM playback over WebSockets (`/ws/live`), with instant mid-sentence interruption handling (`server_content.interrupted`).
- **Low-Latency Tuning:** Uses `gemini-3.8-live` with `EndSensitivity.END_SENSITIVITY_HIGH` (`silence_duration_ms=300`) and 1024-sample Web Audio capture buffers.
- **Grounded OEM Manual RAG:** Automatically calls `search_oem_manuals` before answering equipment error queries and cites exact manual names, sections, and page numbers in both voice and UI.
- **Live CMMS Execution (SQLite):** Checks real-time spare-part stock and rack/bin locations (`check_spare_inventory`) and creates maintenance tickets while reserving parts (`create_maintenance_ticket`).
- **Safety Read-Back Gate:** Verbally reads back ticket details (Location, Equipment, Issue, Spare Part) in Hinglish and waits for explicit user confirmation (`yes` / `haan` / `confirm`) before creating a ticket or deducting inventory.
- **Live Operations Dashboard:** Single-screen UI displaying voice controls, quick demo cues, grounded manual citations, tool execution logs, active maintenance tickets, and spare-part inventory.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    Browser["Browser UI (static/index.html)<br/>16kHz Mic PCM + 24kHz Audio Playback"] <-->|"WebSocket /ws/live<br/>& REST /api/state"| FastAPI["FastAPI Backend (main.py)"]
    FastAPI <-->|"Bidi Streaming<br/>gemini-3.8-live"| Gemini["Gemini Live API<br/>(Native Audio + VAD)"]
    FastAPI -->|"Tool Calls"| Manuals["OEM_MANUALS<br/>(Grounded Knowledge)"]
    FastAPI -->|"SQLite Queries"| DB[("medops_cmms.db<br/>tickets & inventory")]
```

---

## 📁 Project Structure

```text
medops-voice-copilot/
├── main.py              # FastAPI server, Gemini Live WebSocket bridge, tools & SQLite CMMS
├── static/
│   └── index.html       # Web Audio console, live citation panel, logs & CMMS tables
├── requirements.txt     # Python dependencies
├── .env.example         # Environment variable template (GEMINI_API_KEY)
├── .gitignore           # Excludes .env, venv/, __pycache__/, and *.db
└── README.md
```

---

## 🚀 Quickstart

### 1. Clone the repository
```bash
git clone https://github.com/surjeetlko/medops-voice-copilot.git
cd medops-voice-copilot
```

### 2. Create a virtual environment & install dependencies
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure environment variables
```bash
cp .env.example .env
```
Edit `.env` and add your Gemini API key:
```env
GEMINI_API_KEY=your_gemini_api_key_here
```

### 4. Run the server
```bash
uvicorn main:app --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** in Chrome/Edge (recommended for Web Audio & microphone permissions), click **Start Live Mic**, and start speaking in Hinglish—or use the built-in **Demo Flow** buttons.

---

## 🧪 Demo Flow & Built-in Data

### 4-Step Hinglish Demo Flow
1. **Troubleshoot Error:** *"OT-3 ke Bio-X panel mein Error E-04 aa raha hai, manual check karke batao kya issue hai?"*
   - Triggers `search_oem_manuals` and displays the cited manual & page in the UI.
2. **Interrupt / Check Spares:** *"Fuse F2 aur wiring check kar liya sab theek hai. Relay module stock mein hai kya?"*
   - Triggers `check_spare_inventory` and reports stock + rack/bin location.
3. **Request Ticket (Safety Gate):** *"Theek hai OT-3 Bio-X panel ke liye high priority ticket bana do aur relay reserve kar lo"*
   - Assistant reads back all details and asks for confirmation before executing.
4. **Confirm Action:** *"Haan, confirm karo"*
   - Triggers `create_maintenance_ticket`, creates a `TK-XXX` work order, decrements spare stock in SQLite, and refreshes the live dashboard tables.

### Preloaded OEM Manuals
| Doc ID | Equipment | Error Code | Manual Reference |
| :--- | :--- | :--- | :--- |
| `MAN-BIOX-03` | Bio-X OT Panel | `E-04` | Bio-X OT Control Panel Technical Manual v4.2 (Page 42, Sec 5.3) |
| `MAN-ECG-2000` | GE MAC 2000 ECG | `LEAD-OFF / E-12` | GE MAC 2000 Resting ECG Service Guide (Page 118, Sec 8.1) |
| `MAN-PLC-MB` | Delta PLC Controller | `MODBUS-ERR-02` | Delta DVP-Series PLC & Modbus TCP Integration SOP (Page 29, Sec 3.4) |

### Seeded Spare-Part Inventory (`medops_cmms.db`)
| Part Code | Part Name | Initial Qty | Bin Location |
| :--- | :--- | :---: | :--- |
| `RL-24V-OMR` | 24V DC Omron Relay Module (Bio-X) | 4 | Store-A / Rack-2 |
| `CAB-ECG-10L` | 10-Lead Shielded ECG Trunk Cable | 2 | Store-B / Rack-1 |
| `FUSE-24V-2A` | 24V 2A Fast-Blow Glass Fuse | 15 | Store-A / Bin-05 |
| `DVPEN01-SL` | Delta PLC Ethernet Module | 1 | Store-C / Rack-4 |

---

## 🔌 API & Tool Reference

- **`GET /`** — Serves the MedOps Voice Copilot web interface (`static/index.html`).
- **`GET /health`** — Returns service status, active `LIVE_MODEL`, and backend (`vertexai` or `gemini-api`).
- **`GET /api/state`** — Returns current `inventory` and `tickets` JSON from `medops_cmms.db`.
- **`WS /ws/live`** — Bidirectional WebSocket bridging browser audio/text with Gemini Live API and executing:
  - `search_oem_manuals(query)`
  - `check_spare_inventory(part_keyword)`
  - `create_maintenance_ticket(location, equipment, issue_summary, priority, part_code)`

---

## ☁️ Google Cloud Run Deployment (Vertex AI)

```bash
gcloud run deploy medops-voice-copilot \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --session-affinity \
  --timeout 3600 \
  --set-env-vars USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID,GOOGLE_CLOUD_LOCATION=us-central1,LIVE_MODEL=gemini-3.8-live
```

---

## 🔊 Noise-Testing Plan & Unit Economics

- **Acoustic Conditioning:** WebRTC `echoCancellation`, `noiseSuppression`, `autoGainControl`, `64 ms` (`1024`-sample) PCM framing, live mic RMS meter (`0.012` speech threshold), and Gemini server VAD (`END_SENSITIVITY_HIGH`, `silence_duration_ms=300`).
- **Unit Economics:** ~₹1.20–₹1.80 (`$0.015–$0.02`) per 3-minute troubleshooting session; ~₹4,300/month (`~$50/mo`) for a 1-hospital pilot (~1,500 queries/mo).
