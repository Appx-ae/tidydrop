# TidyDrop + PC Bridge: AI on your PC

[PC Bridge](https://github.com/Appx-ae/pc-gpu-bridge) (free, same author) lets a Mac use a Windows PC's
NVIDIA graphics card. When it is installed and paired, TidyDrop on the Mac sends its AI renaming to
the PC instead of running a model on the Mac. When the PC is off, downloads are sorted straight away
with normal names and get their AI names later, as soon as the PC is on again.

## The contract between the two apps

PC Bridge's Mac app serves a **local AI address**: `http://127.0.0.1:11435`, on the loopback interface
only. It looks like Ollama to any app and forwards each request to Ollama on the PC over PC Bridge's
private connection, adding the pairing key itself. **TidyDrop never sees the pairing key.**

| Request | Answer |
|---|---|
| `GET /pcbridge/status` | `200 {"service": "pc-bridge-ai", "version": "...", "pc_online": true, "pc_name": "Office PC"}` within 1 second. `pc_online` comes from PC Bridge's own recent reachability check; this request never wakes the PC. |
| `GET /api/tags` | Ollama's model list from the PC. |
| `POST /api/show` | Ollama's model details from the PC (TidyDrop reads `capabilities` to see if a model can see images). |
| `POST /api/generate` | Ollama's generate on the PC, non-streaming (`"stream": false`), passing through `model`, `prompt`, `images` (base64), `format` (a JSON schema), `options` and `keep_alive`. |
| `POST /api/chat` | Optional, same idea. |

When the PC can't be reached, every `/api/*` request answers **`503`** with `{"error": "pc offline"}`
within about 2 seconds. The address never wakes the PC: TidyDrop waits for it instead.

On the PC, PC Bridge's agent needs authenticated pass-through endpoints for generate (with `images`
and `format`), show and tags, using its existing warm-model handling and without taking the GPU job
slot.

## What TidyDrop does

- **Detects PC Bridge** by asking `GET /pcbridge/status` (at most every 20 seconds).
- **PC on:** AI renaming uses the PC (Settings > AI renaming > *Model on the PC*).
- **PC off:** the file is sorted at once with its normal name and put on a "waiting for an AI name"
  list. Every few minutes TidyDrop checks whether the PC is back; when it is, it names the waiting
  files in one go, renames them where they are, and shows one notification. Each rename is in the
  activity log with Undo.
- Files you renamed or moved yourself meanwhile are left alone; files waiting more than 7 days are
  dropped from the list; a file that can't be renamed right now (open in another app) is tried again
  later.
- Optional: *When the PC is off, use this Mac's AI right away* (off by default).
