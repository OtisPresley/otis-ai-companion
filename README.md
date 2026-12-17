# Otis AI Companion: Home Assistant Custom Integration

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-41BDF5?logo=home-assistant&logoColor=white&style=flat)](https://www.home-assistant.io/)
[![HACS Badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![HA installs](https://img.shields.io/badge/dynamic/json?url=https://analytics.home-assistant.io/custom_integrations.json&query=$.otis-ai-companion.total&label=Installs&color=41BDF5)](https://analytics.home-assistant.io/custom_integrations.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-e0b416.svg)](https://github.com/OtisPresley/otis-ai-companion/blob/main/LICENSE)
[![hassfest](https://img.shields.io/github/actions/workflow/status/OtisPresley/otis-ai-companion/hassfest.yaml?branch=main&label=hassfest)](https://github.com/OtisPresley/otis-ai-companion/actions/workflows/hassfest.yaml)
[![HACS](https://img.shields.io/github/actions/workflow/status/OtisPresley/otis-ai-companion/hacs.yaml?branch=main&label=HACS)](https://github.com/OtisPresley/otis-ai-companion/actions/workflows/hacs.yaml)
[![CI](https://img.shields.io/github/actions/workflow/status/OtisPresley/otis-ai-companion/ci.yaml?branch=main&event=push)](https://github.com/OtisPresley/otis-ai-companion/actions/workflows/ci.yaml)

**Otis AI Companion** is an autonomous smart home co-pilot, spatial intelligence engine, and self-healing system administrator for **Home Assistant**.

It replaces fragile Jinja2 templates, hardcoded entity mappings, and rigid automations with a high-performance, asynchronous, local-first intelligence architecture:

---

## 📖 Table of Contents

- [✨ Core Highlights](#-core-highlights)
- [🏛️ Architectural Overview](#️-architectural-overview)
- [🗺️ Spatial Graph & Interactive Floor Plan](#️-spatial-graph--interactive-floor-plan)
- [📦 Installation](#-installation)
  - [HACS (Recommended)](#hacs-recommended)
  - [Manual Installation](#manual-installation)
- [📘 Documentation & Wiki](#-documentation--wiki)
- [⚡ Proactive Suggestions & 1-Click Operations](#-proactive-suggestions--1-click-operations)
- [🔊 Media Architecture & Dynamic Speaker Routing](#-media-architecture--dynamic-speaker-routing)
- [🏷️ Services Reference](#️-services-reference)
- [🎛️ Otis Companion Lovelace Card](#️-otis-companion-lovelace-card)
- [🧪 Testing & Validation](#-testing--validation)
- [🔧 Troubleshooting & Support](#-troubleshooting--support)
- [🛣️ Changelog & Project Links](#️-changelog--project-links)

---

## ✨ Core Highlights

- 🗺️ **Zero-Hardcoding Spatial Intelligence (Phase 1 & 4)**: Dynamically discovers Area, Device, and Entity registries. Maintains an in-memory physical topological adjacency graph with Breadth-First Search (BFS) pathfinding between rooms. Full visual canvas editor (`mode: "floorplan_studio"`) with dynamic SVG matrix transforms (`getScreenCTM()`), dual `ResizeObserver`, drag-and-drop pin repositioning, interactive boundary resizing, and **architectural door swing orientation arcs and exterior window symbol synthesis**.
- 🎥 **100% Local 5-Stage Video-to-Floorplan Pipeline**: Ingest single or multi-clip smartphone walkthrough videos completely locally. Extracts audio with FFmpeg, transcribes via embedded offline `faster-whisper` (`small.en` `int8`), tracks 8-FPS optical-flow camera odometry, inspects keyframes with local `Otis Edge AI` (`qwen2.5vl:3b`), and compiles contiguous multi-floor SVG blueprints.
- 💻 **Local LLM & Native Otis Edge AI Supervisor Add-on (`v0.3.4`)**: Dedicated `LocalLLMManager` plus bundled Home Assistant Supervisor Add-on (`local_otis_ollama` at `http://local-otis-ollama:11434`, storing models in `/share/ollama/models`) and OpenAI-compatible endpoints (vLLM, LocalAI, LM Studio). Includes hardware suitability verification (`async_assess_host_ollama_suitability`), 1-click Proactive Feed installation (`install_ollama_addon`) linking to the Home Assistant Add-on Store, `otis_ai.manage_local_llm_addon` service, and the **🧠 Local Edge AI (Ollama) & Add-on Control** GUI panel on the Capabilities tab with 1-click Add-on Store management, model switching (`qwen2.5:1.5b` / `qwen2.5:3b` / `qwen2.5:7b` / `llama3.2:3b`), active VRAM/RAM footprint badges, and live token throughput benchmarking.
- 🏛️ **HACS Default Catalog Architecture & Canonical Entity Platforms (`v0.3.4`)**: Full compliance with Home Assistant Core integration standards and HACS Default Catalog submission criteria (PR 13059). All 12 coordinator states and switches are backed by canonical `sensor`, `binary_sensor`, and `switch` platform entities with official `DeviceInfo` and device registry association, zero unbacked phantom states, zero raw user YAML file mutations, strict storage isolation (`.storage/otis_ai*`), SVG XSS sanitization, non-blocking executor I/O, dynamic state audits, complete elimination of hardcoded entity IDs/fallbacks, and event bus secret scrubbing.
- 🛡️ **Autonomous Multi-Provider AI Discovery & Failover Cascade**: Automatically discovers, deduplicates, and ranks all installed conversation agents alongside **Local Edge Ollama → Primary Cloud (Google Gemini 2.5/1.5 Flash) → Secondary Cloud (Groq) → Tertiary Cloud (OpenRouter Free Router)** with intent-aware tool filtering (`select_relevant_tools`) and zero duplicate timeout retries.
- 📹 **100% Vendor-Agnostic Camera Stream Architecture**: Completely integration-independent camera management with user-selectable strategies (`managed_proxy` with adaptive sub-stream fallback, `high_efficiency`, and `high_definition`). Generic robot vacuum map camera filtering via entity-registry device domain association (`domain == "vacuum"`).
- 🎨 **Dynamic AI Themes Studio (Phase 2 & v0.3.0)**: Natural language theme generator synthesizing modern CSS variables with instant zero-profile-switching live activation, live STT voice microphone input with animated waveform equalizer, and robust dark/light contrast. Intelligently scoped to active user profiles on subviews with full multi-user sync on the primary Command Center card.
- 🛡️ **Otis Sentinel Watchdog & Proactive Self-Healing (Phase 3 & Roadmap Item 3)**: Continuous background telemetry watchdog monitoring battery depletion, short-cycling climate compressors, unattended garage doors, unresponsive BLE proxies, runaway/stuck switches, and Zigbee/Z-Wave mesh routing health with 1-click self-healing and automated remediation (`auto_remediate: true`).
- ⚡ **Dynamic Macro Orchestrator & Assist Pipelines (Phase 5)**: Multi-step atomic lifestyle macros (Movie Night, Goodnight, Party Mode, Lockdown) with prior state snapshotting, pre-flight safety gates, and 1-click state rollback.
- 🔊 **Voice Assist & Spatial Audio Ducking (Phase 6 & Roadmap Item 9)**: Continuous wake-word readiness and Assist pipeline coordination, spatial audio ducking across active media players during announcements, whisper / quiet voice mode adhering to user quiet hours volume constraints, and seamless multi-room audio follow-me routing across modular multi-zone matrix amplifiers (Russound, Monoprice 6-Zone / Dayton, Snap One / Episode / Triad, Control4, HTD, AudioControl / Anthem, and Universal).
- ⚡ **Energy & Predictive Load Orchestrator (Phase 7)**: TOU tariff awareness, solar surplus utilization, battery/UPS storage monitoring, and tiered dynamic load shedding during grid peak hours.
- 👁️ **Multi-Modal Vision & Presence Intelligence (Phase 8)**: Multi-sensor room occupancy fusion combining mmWave radar, PIR, media playback, and micro-BLE beacons; RTSP camera stream deduplication and Gemini Vision anomaly detection.
- 🤖 **Multi-Agent Conversational Orchestration & Voice Satellites (Phase 9)**: Dynamic specialist persona orchestration (Executive Butler, Sentinel Security, Energy Architect, Spatial Media, and Automation Engineer) with collaborative multi-agent synthesis, localized wake-word voice satellites, and presence-fused spatial acoustic arbitration.
- 🌐 **Autonomous Home Commissioning & Multi-Node Federation (Phase 10)**: Zero-config heuristic spatial assignment for unassigned entities and multi-instance Home Assistant edge node synchronization with remote service orchestration.
- ⚙️ **User Behavioral Rules & Interactive Onboarding (Roadmap Item 7 & v0.3.0)**: Persistent persona engine (`rules_manager.py`) governing assistant personality (Concierge, Butler, Minimalist, Custom), conversational tone, response verbosity, autonomy safeguards (explicit deadbolt/alarm confirmations), quiet hours volume limiting, and custom household rules. Prominent `⚙️ Rules` button in the AI Command Center header gives administrators immediate configuration access.
- 📱 **Modern Sections & Adaptive Dashboard Layout Pipeline (v0.3.0+)**: Full pipeline support for user layout preferences across the Home Command Center (`/command-center`), all 5 Studios (Media, Security, Climate & Pool—with dynamic water chemistry, chlorinator, pool equipment & spa sections, Energy, Floor Plan), and all Room subviews. Decluttered room subviews eliminate redundant legacy cards while preserving native navigation and frosted glassmorphism cards.
- ⚡ **1-Click Clean Dashboard Regeneration & Conversational Intent**: Cleanly regenerate Command Center, Studios, and Rooms on demand via dedicated service (`otis_ai.regenerate_dashboards`), 1-click `⚡ Regenerate` UI buttons in the Companion Card launchpad and Rules tab, or spoken Assist commands (*"regenerate dashboards"*, *"rebuild command center"*), preserving user-added custom cards and custom subviews without stale view inheritance.
- 🛡️ **HACS-Compliant YAML Synthesis & Private Media Security**: Synthesizes clean, alias-free ready-to-import YAML snippets (for pasting in **Settings → Automations & Scenes → Edit in YAML**) without modifying raw user YAML files (`configuration.yaml`, `automations.yaml`, `scripts.yaml`, or `/config/blueprints/`) or writing dead stores. Walkthrough videos and floor plan SVGs are stored privately under `.storage/otis_ai/media` and served exclusively via authenticated `HomeAssistantView` routes (`/api/otis_ai/media/{filename}`).
- 🧑 **Standalone People, Pets & Guests Identity Intelligence (`v0.2.0`)**: Interactive room identity verification cards with live camera streams and Frigate/NVR detection snapshots (`👤 Resident`, `🕵️ Unknown Person`, `🦊 Unknown Animal`, `🚫 Not Person/Pet`), powering standalone multi-domain recommendations for pet-immune presence/security guards, personalized resident room comfort, guest hospitality lighting, and vision false-positive filtering.
- 🧊 **3D Isometric Floor Plan with Raised Glass Walls & Dashboard Sync (`v0.2.0`)**: Interactive 360° azimuth orbit, 30°–75° pitch incline, 0px–60px raised glass walls with full click-through room inspection, and 1-click `💾 Save 3D to Dashboard` rule synchronization across Command Center and dedicated Floor Plan subviews.
- ⛅ **Command Center Home View Resilience**: Weather forecast (`weather.home`) and calendar agenda glance strip seamlessly integrated between Studios and Rooms. Automatic direct registry fallback and storage overwrite guards for all room and area subviews.
- 💬 **Grounded & Self-Optimizing Assist AI Co-Pilot (`v0.3.7`)**: Interactive multi-turn chat co-pilot (`otis_ai.chat`) backed by `copilot_engine.py` (`.storage/otis_ai.copilot_config` & `.storage/otis_ai.copilot_memory`) with persistent `sessionStorage` conversation continuity, strict confirmation gates, live entity registry anti-hallucination verification, automatic user-correction learning (`📚 Applied X learned rule(s)` reasoning pill), runtime self-optimization services (`copilot_tune_rule`, `copilot_set_alias`, `copilot_set_condition_template`, `copilot_manage_fact`), deterministic device control fast-paths (~80ms), exact live room telemetry reports (<50ms), alias-free YAML synthesis, and conversation agent attribution badges (`🧠 Thought for X.Xs • ☁️/⚡ <Agent>`).
- 🐙 **HA Core Log Monitor & GitHub Device-Flow Issue Reporter (`v0.3.0`)**: Continuous in-memory log watchdog distinguishing self-healing transient drops from actionable integration bugs, automated multi-layered privacy sanitization (redacting private IPs, tokens, secrets, emails, paths), zero-token GitHub OAuth Device Flow modal verification (`github.com/login/device`), and live issue status tracking cards (`🟢 OPEN` / `🟣 CLOSED`) in the Proactive Feed.
- 🎵 **Agnostic Player-to-Service Platform Mapping & Media Studio (`v0.3.0`)**: Flexible physical input-to-upstream-player mapping with universal candidate player discovery (supporting Music Assistant, Alexa Media Player, VLC Telnet, Yamaha MusicCast Zone 2/3, Plex, Jellyfin, and all Home Assistant media players), in-card Music Assistant library browsing (Playlists, Radio, Artists, Albums), interactive station picker in Add Favorite, and unified frosted glassmorphism across all Command Center views.
- 📐 **Interactive Floor Plan Editor, Live Walkthrough Progress & ES Module Card (`v0.4.0`)**: Dynamic area-driven floor plans (zero hardcoded layouts), editable room labels & sub-labels, top-layer draggable architectural features (`Stairs`, `Pool`, `Porch`, plus custom **🪜 + Stairs** and **⬜ + Box** additions), live auto-resuming walkthrough regeneration progress bar, automatic Spatial Adjacency Graph synchronization on layout edits, and a modularized ES module frontend (`card-styles.js`, `floorplan-3d.js`, `card-modals.js`, `card-tabs.js`, `otis-companion-card.js`).
- 🔎 **Live HA System Log Audit, Per-User Theme Isolation & Opt-In Pre-Conditioning (`v0.4.1`)**: Admin-gated Home Assistant `system_log` inspection directly inside Assist Co-Pilot chat, isolated per-user Theme Studio assignments (`.storage/otis_ai_user_themes`) with automatic restart re-registration, `compact` / `show_header` / `navigation_style` (`sleek_buttons`, `standard_grid`, `compact_pills`) card & dashboard options, and opt-in `predictive_preconditioning_enabled` in Rules.
- 🔒 **End-to-End RBAC, SSRF Protection, Lovelace Isolation, Sub-15ms Local Fast-Path & Lifecycle Hardening (`v0.4.5`)**: Administrator gating across all mutating Assist fast-paths, services, and HTTP views (including camera `read` permission checks and symmetric shared-favorite controls); outbound URL/host SSRF validation; pure `DashboardsCollection`-native Lovelace dashboard management; verified `schlage` & `zwave_js` guest lock code programming on explicitly selected lock entities/slots with automatic secret scrubbing; macro service domain allowlists with caller `context` propagation; deterministic `Otis Local Telemetry` fast-path (`local_fast_path.py`); `async_create_background_task` + `EVENT_HOMEASSISTANT_STOP` teardown across all managers; and comprehensive frontend HTML/CSS/SVG sanitization.
- 🧠 **Local System Broker, Device-Centric Appliance Cards, Dashboard Restyler & `<50ms` Assist Fast Paths (`v0.5.0`)**: Shared permission-scoped `LocalSystemBroker` grounding & `<broker_call>` tools for local/cloud/orchestrator agents; discovery-driven composite `appliance_cards.py` across Room Views and Studios; `automation_architect.py`, `home_blueprint_auditor.py`, and `automation_categorizer.py`; unified `otis_ai.notify` (`notification_broker.py`) with `async_sign_path`; `dashboard_restyler.py` and unified `type: panel` canvases (`room_canvas.py`); live `Dashboard & Layout` syncing; and `<50ms` Assist Co-Pilot fast paths (Blueprint Audit, Media Now-Playing, Idle Media Cleanup, Appliance Status, Direct Area Control).
- 🔔 **Smart Notification Broker Overhaul, Zero-Todo Actionable Alerts & 1-Click HA API Apply (`v0.6.0`)**: Automatic icon/severity/category/camera/deep-link inference; `audience: auto` excluding non-admin Guest users & `mobile_app_*guest*` devices from household broadcasts; Zero-Todo actionable notifications (`REMINDER:` detection, `[Done, Snooze 30m, Open]` buttons, in-place completion broadcast); Built-In Announcement Engine with multi-zone amp orchestration and quiet/no-humans-home guards; `NotificationIntakeWatcher`; **Update / Install via HA API** (`POST /api/config/automation/config/<id>`) in the YAML Install Modal; multi-scope `automation`/`script`/`scene` categorizer; and hardened recommendation safety (per-branch HA Area inference, blueprint mode/guard protection, and `cooldown_seconds`/`respect_quiet_hours` preservation).
- ✏️ **100% Local Video-to-Floorplan, Full Interactive Editor & Zero-Config Matrix Amp Discovery (`v0.6.1`)**: 100% local 5-stage walkthrough engine (`faster-whisper` + 8-FPS optical-flow odometry + local VLM + constraint solver, zero cloud media uploads); complete Floor Plan Editor (**🏠 + Room**, **⬜ + Box** with custom colors/outlines & Box-to-Room/Box-to-Box orthogonal polygon merge, **🪜 + Stairs**, **🚪 + Door**, **🪟 + Window** with 90° rotation, independent room-feature editing, **📐 Canvas Size (`W × H`)**, and full **🔄 Recalculate** preservation); plus zero-config Control4/Matrix Amp `linked_inputs` & zone discovery.

<p align="center">
  <img width="900" alt="image" src="https://github.com/user-attachments/assets/b8d372f5-430d-4884-9315-97d78a895a82" />
</p>

---

## 🏛️ Architectural Overview

Otis AI Companion is structured into modular, asynchronous subsystems:

<p align="center">
  <img alt="Otis AI Architecture" src="https://raw.githubusercontent.com/wiki/OtisPresley/otis-ai-companion/images/system-architecture.png" width="850" />
</p>

---

## 🗺️ Spatial Graph & Interactive Floor Plan

Otis AI models your home as an undirected adjacency graph where rooms connect via doors, open transitions, hallways, and stairs:

<p align="center">
  <img alt="Spatial Adjacency Graph" src="https://raw.githubusercontent.com/wiki/OtisPresley/otis-ai-companion/images/spatial-adjacency-graph.png" width="850" />
</p>

### Multimodal Video Walkthrough
1. **Record**: Walk through your home with your smartphone, speaking room names as you cross thresholds.
2. **Upload**: Drag and drop `.mp4`, `.mov`, or `.webm` files directly into the Floor Plan upload modal.
3. **Synthesis**: Otis AI extracts container audio with FFmpeg, transcribes spoken room sequences with Gemini, calculates architectural footprints, and renders an interactive SVG floor plan with clickable light and switch badges.

---

## 📦 Installation

### HACS (Recommended)

1. In the Home Assistant UI, navigate to **HACS → Integrations**.
2. Search for **Otis AI Companion** in the HACS default catalog and click **Download**.
   *(Interim fallback if not yet visible in your local catalog cache: click the three dots `⋮` in the top right → **Custom Repositories** → enter `https://github.com/OtisPresley/otis-ai-companion` with Category **Integration** → click **Add**).*
3. **Restart Home Assistant**.
4. Navigate to **Settings → Devices & Services → Add Integration** and select **Otis AI Companion**.

---

### Manual Installation

1. Copy the contents of `custom_components/otis_ai` into your Home Assistant installation folder under `/config/custom_components/otis_ai`.
2. **Restart Home Assistant**:
   ```bash
   ha core restart
   ```
3. Go to **Settings → Devices & Services → Add Integration** and select **Otis AI Companion**.

---

## 📘 Documentation & Wiki

Exhaustive, step-by-step guides and architectural references are available in the **[GitHub Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki)**:

- 🏠 **[Overview & Architecture](https://github.com/OtisPresley/otis-ai-companion/wiki/Home)** – Vision, subsystem breakdown, and capabilities summary.
- 📦 **[Installation & Prerequisites](https://github.com/OtisPresley/otis-ai-companion/wiki/Installation)** – Host setup, FFmpeg requirements, HACS onboarding, and verification.
- ⚙️ **[Integration Configuration](https://github.com/OtisPresley/otis-ai-companion/wiki/Integration-Configuration)** – Options flow, LLM provider failover cascade, backup detection, and sensitivity thresholds.
- 🗺️ **[Spatial Topology & Floor Plan](https://github.com/OtisPresley/otis-ai-companion/wiki/Spatial-and-Floorplan)** – Adjacency graphs, BFS pathfinding, video walkthrough recording guide, and SVG layout engine.
- 🔄 **[Automation & Habit Mining](https://github.com/OtisPresley/otis-ai-companion/wiki/Automation-and-Habit-Mining)** – Non-blocking SQLite mining, temporal sequence clustering, actuator safety gates, and scoped YAML repairs.
- 🔊 **[Media & Speaker Routing](https://github.com/OtisPresley/otis-ai-companion/wiki/Media-and-Speaker-Routing)** – Presence-based `notify_router`, VLC Telnet synchronization, and Control4 multi-zone matrix idle power guards.
- 🛡️ **[Diagnostics & System Health](https://github.com/OtisPresley/otis-ai-companion/wiki/Diagnostics-and-System-Health)** – Smart Home Maturity Score, pre-flight safety gates, orphan entity cleanup, and supervisor rollback.
- 🎛️ **[Lovelace Card Guide](https://github.com/OtisPresley/otis-ai-companion/wiki/Lovelace-Card)** – 6 theme presets (`ha_native` default), Web Speech microphone input, live markdown preview, and card-mod CSS custom properties.
- 🏷️ **[Services Reference](https://github.com/OtisPresley/otis-ai-companion/wiki/Services)** – Complete parameter specifications and YAML examples for all registered integration services.
- ❓ **[Troubleshooting & Diagnostic Workflows](https://github.com/OtisPresley/otis-ai-companion/wiki/Troubleshooting)** – Resolving walkthrough upload failures, audio playback delays, and database query optimizations.
- 📖 **[Frequently Asked Questions](https://github.com/OtisPresley/otis-ai-companion/wiki/FAQ)** – Privacy, local-first architecture, LLM token usage, and dashboard deletion.

---

## ⚡ Proactive Suggestions & 1-Click Operations

The background discovery engine continuously evaluates system state and delivers actionable suggestions:

* **Habit Routines**: Discovered recurring patterns ready to activate as native automations.
* **Orphan Entity Cleanup**: 1-click batch removal of obsolete entities from uninstalled integrations while protecting offline battery sensors.
* **Automation Upgrades**: Surgical repair of broken entity IDs, line-wrapped strings, and upgrades from `mode: single` to `mode: queued`.
* **Area Auto-Assignment**: Automatic inference and assignment of unassigned entities to physical rooms.

---

## 🔊 Media Architecture & Multi-Zone Matrix Audio

Otis AI routes audio intelligently based on live room occupancy and multi-room matrix amplifier profiles (`matrix_presets.py`):

```yaml
# Example: Presence-Aware Text-to-Speech via notify_router
action: script.notify_router
data:
  message: "Front gate motion detected."
  title: "Perimeter Alert"
  notify_router: true
  wait_for_idle: true
```

* **Targeted Audio & Follow-Me Routing**: Broadcasts announcements only to rooms where motion or radar presence is currently active. Supports seamless audio transfer (`otis_ai.audio_handoff`) as residents walk between rooms.
* **Modular Multi-Zone Matrix Profiles**: Native hardware profiles for **Russound** (MCA/RIO/RNET), **Monoprice 6-Zone / Dayton Audio**, **Snap One / Episode / Triad**, **Control4**, **HTD** (Lync/MC-66), **AudioControl / Anthem**, and **Universal Multi-Zone Amplifiers**.
* **Idle Power Guard**: Monitors multi-zone matrix amplifier output zones and automatically powers down idle amplifier channels when playback ceases to eliminate standby heat and power draw.

---

## 🏷️ Services Reference

Otis AI Companion provides **85 registered services** structured by architectural subsystem:

### 1. AI Co-Pilot & Suggestion Engine
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.chat` | Multi-turn conversational query with spatial context and LLM failover. | `text: "Turn off lights in vacant rooms"` |
| `otis_ai.get_capability_map` | Retrieve system maturity score, active entities, and suggestions (supports `include_suggestions: false` for fast Studio/Room loads). | `response_variable: capabilities` |
| `otis_ai.get_suggestions` | Retrieve active proactive recommendations feed. | `response_variable: suggestions` |
| `otis_ai.apply_suggestion` | Execute recommendation (YAML automation, script, or cleanup). | `data: { suggestion_id: "..." }` |

### 2. Spatial Topology & Floor Plan Studio
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.get_spatial_map` | Retrieve room adjacency topology and connection types. | `response_variable: spatial_graph` |
| `otis_ai.update_spatial_map` | Connect or disconnect physical rooms. | `data: { area_1: "foyer", area_2: "study" }` |
| `otis_ai.generate_floorplan` | Synthesize an interactive vector SVG floor plan. | `data: { theme: "cyberpunk" }` |
| `otis_ai.update_floorplan_layout`| Update floor plan room bounds, dimensions, and device pin coordinates. | `data: { updates: [...] }` |
| `otis_ai.pin_floorplan_entity` | Pin or reposition entity badge on floor plan by room area or explicit coordinates. | `data: { entity_id: "light.patio_lights", area_id: "backyard" }` |
| `otis_ai.unpin_floorplan_entity` | Remove entity badge pin from interactive floor plan. | `data: { entity_id: "light.patio_lights" }` |

### 3. Dynamic Themes & Dashboard Studio
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.generate_theme` | Synthesize custom CSS theme from natural language prompt. | `data: { prompt: "Deep space obsidian with neon cyan" }` |
| `otis_ai.apply_theme` | Apply theme globally or to a specific user profile. | `data: { theme_name: "cyberpunk" }` |
| `otis_ai.list_themes` | List all available built-in presets and user-created themes. | `response_variable: themes` |
| `otis_ai.delete_theme` | Remove a previously saved custom theme. | `data: { theme_name: "custom_theme" }` |
| `otis_ai.create_command_center`| Provision user Command Center and admin Otis AI dashboards. | `data: { mode: "command_center" }` |
| `otis_ai.sync_dashboards` | Resynchronize dashboard views and subviews with Home Assistant. | `data: { force: true }` |
| `otis_ai.regenerate_dashboards` | Cleanly rebuild Command Center, all Studios, and Room subviews. | `action: otis_ai.regenerate_dashboards` |

### 4. Otis Sentinel Watchdog & Self-Healing
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.run_sentinel_watchdog`| Run full system diagnostic audit across climate, battery, security, BLE proxies, stuck switches, and mesh routing. | `data: { auto_remediate: true }` |
| `otis_ai.remediate_anomaly` | Execute 1-click self-healing remediation for a detected anomaly. | `data: { anomaly_id: "..." }` |
| `otis_ai.get_sentinel_telemetry`| Retrieve health score, active anomalies, and remediation history. | `response_variable: telemetry` |
| `otis_ai.ignore_sentinel_alert`| Mute a specific alert or category (e.g., low battery, offline node). | `data: { anomaly_id: "...", category: "battery" }` |

### 5. Dynamic Macro Orchestrator
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.execute_macro` | Execute multi-step atomic macro with prior state snapshotting. | `data: { macro_name: "movie_night" }` |
| `otis_ai.rollback_macro` | Roll back most recent macro and restore entities to prior states. | `data: { macro_id: "..." }` |
| `otis_ai.list_macros` | List built-in macro templates and recent execution history. | `response_variable: macros` |

### 6. Voice Feedback, Audio Routing & Assist Pipeline
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.audio_handoff` | Transfer or follow media stream between source and target rooms. | `data: { source_area: "living_room", target_area: "patio" }` |
| `otis_ai.media_follow_me` | Follow user media playback as they move across rooms. | `data: { target_area: "kitchen" }` |
| `otis_ai.release_idle_sources` | Power down idle multi-zone amplifier channels and matrix streamers. | `data: { idle_threshold_minutes: 15 }` |
| `otis_ai.notify_voice` | Broadcast targeted presence-aware TTS announcement via `notify_router` with audio ducking and whisper mode. | `data: { message: "Front gate open", area_id: "office", duck_media: true }` |
| `otis_ai.duck_media` | Temporarily attenuate or pause active media players in targeted/adjacent rooms. | `data: { areas: ["living_room"], duck_ratio: 0.25 }` |
| `otis_ai.restore_media` | Restore previously ducked or paused media players back to original volume. | `data: { session_id: "all" }` |
| `otis_ai.get_voice_assist_status` | Inspect Home Assistant Assist pipelines, voice satellites, wake words, and quiet hours. | `response_variable: voice_status` |

### 7. Energy & Predictive Load Orchestrator
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.get_energy_summary` | Discover power meters, solar surplus, battery state, and TOU tariff period. | `response_variable: energy_summary` |
| `otis_ai.load_shed` | Dynamically shed Tier 1 (EV, pool) or Tier 2 (climate, AV) electrical loads. | `data: { tier: 1 }` |
| `otis_ai.restore_shed_loads` | Restore previously shed appliances and HVAC setpoints. | `data: { tier: 1 }` |

### 8. Multi-Modal Vision & Presence Intelligence
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.get_presence_states` | Return fused occupancy probabilities (mmWave + PIR + media + BLE) per room. | `response_variable: presence` |
| `otis_ai.analyze_camera` | Capture camera snapshot and analyze visual scene via Gemini Vision. | `data: { camera_entity_id: "camera.frontdoor" }` |
| `otis_ai.evaluate_contextual_alerts`| Evaluate perimeter security context and suspicious occupancy anomalies. | `response_variable: alerts` |

### 9. Self-Supervised Habit Learning & Behavioral Modeling
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.mine_habits` | Mine SQLite recorder transitions for recurring routine proposals. | `data: { days: 14, min_occurrences: 3 }` |
| `otis_ai.get_circadian_curves` | Compute dynamic solar circadian lighting and seasonal climate curves. | `response_variable: curves` |
| `otis_ai.audit_habit_deviations`| Audit home state against behavioral baselines (e.g. Missed bedtime). | `response_variable: deviations` |

### 9. Multi-Agent Orchestration & Voice Satellites
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.orchestrate_multi_agent` | Route or collaboratively synthesize natural language queries across specialized agent personas. | `data: { prompt: "Lock up and maximize solar", collaboration_mode: "auto" }` |
| `otis_ai.configure_voice_satellite` | Configure localized wake-word, area, persona, and output speaker for an Assist satellite. | `data: { satellite_id: "assist_satellite.kitchen", wake_word: "Computer", assigned_agent: "automator" }` |
| `otis_ai.arbitrate_satellite_audio` | Acoustically arbitrate multiple concurrent satellite triggers using RSSI, SNR, and presence fusion. | `data: { candidate_satellites: [{ satellite_id: "assist_satellite.kitchen", rssi: -55.0, snr: 18.0 }] }` |

### 10. Autonomous Home Commissioning & Multi-Node Federation
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.audit_unassigned_entities`| Audit unassigned entities and infer room mappings with confidence scores. | `response_variable: audit` |
| `otis_ai.auto_commission_entities`| 1-click batch assign eligible unassigned entities into their rooms. | `data: { min_confidence: 0.85 }` |
| `otis_ai.register_federated_node`| Register remote Home Assistant edge node with host, port, and token. | `data: { node_id: "guest_house", host: "10.0.12.247" }` |
| `otis_ai.remove_federated_node` | Unregister a remote federated node. | `data: { node_id: "guest_house" }` |
| `otis_ai.sync_federated_nodes` | Synchronize state machines from all registered satellite nodes. | `data: { node_id: "all" }` |
| `otis_ai.call_remote_service` | Execute a Home Assistant service call on a satellite edge node. | `data: { node_id: "guest_house", domain: "light", service: "turn_off" }` |
| `otis_ai.forward_remote_command` | Transparently route a service execution to a remote federated entity or namespaced entity ID. | `data: { entity_id: "federated.guest_house.light.bed", service: "turn_on" }` |
| `otis_ai.broadcast_cluster_message` | Broadcast an alert or persistent notification across all active online federated edge nodes. | `data: { message: "Severe weather alert", title: "Otis Warning" }` |
| `otis_ai.get_federation_status` | Retrieve connectivity, latency, entity counts, health score, and version across nodes. | `response_variable: status` |

### 11. User Behavioral Rules & Persona Management
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.get_user_rules` | Retrieve persisted user behavioral rules, persona guidelines, and onboarding preferences. | `response_variable: user_rules` |
| `otis_ai.set_user_rules` | Save or update persona profile, autonomy policies, quiet hours, and household instructions. | `data: { rules: { persona: "concierge", tone: "friendly" } }` |
| `otis_ai.dismiss_recommendation` | Mute a proactive recommendation so it stays hidden across sessions and reboots. | `data: { recommendation_id: "rec_reach_level_2_media" }` |
| `otis_ai.restore_recommendation` | Unhide and restore a previously dismissed recommendation to the active feed. | `data: { recommendation_id: "rec_reach_level_2_media" }` |
| `otis_ai.reset_dismissed_recommendations` | Reset all dismissed recommendations, restoring them to the Proactive Feed. | `action: otis_ai.reset_dismissed_recommendations` |

### 12. Local Edge LLM & Diagnostic Benchmarking
| Service Name | Description | Example Target |
| :--- | :--- | :--- |
| `otis_ai.manage_local_llm_addon` | Query local Ollama endpoint status, host hardware suitability, and model management (`status`, `suitability`, `pull_model`, `set_model`, `delete_model`), returning Add-on Store deep links for container lifecycle. | `data: { action: "status" }` |
| `otis_ai.test_local_llm` | Test local Ollama or OpenAI-compatible server connectivity, model readiness, and round-trip ping. | `data: { url: "http://10.0.12.228:11434" }` |
| `otis_ai.benchmark_local_llm` | Benchmark local LLM inference throughput (tokens/sec), generation latency, and output tokens. | `data: { model: "qwen2.5:1.5b" }` |
| `otis_ai.pull_local_llm_model` | Pull and download an LLM model onto the local Ollama instance and set as active model. | `data: { model: "qwen2.5:3b" }` |

---

## 🎛️ Otis Companion Lovelace Card

<p align="center">
  <img width="900" alt="image" src="https://github.com/user-attachments/assets/8437969f-4dcf-4f5e-9b44-86287a19d4c7" />
</p>

The custom Lovelace card (`custom:otis-companion-card`) provides an interactive interface for dashboards:

```yaml
type: custom:otis-companion-card
theme_preset: ha_native
max_suggestions: 10
show_stats: true
show_suggestions: true
show_chat: true
```

<p align="center">
  <img width="900" alt="image" src="https://github.com/user-attachments/assets/7d34fa7a-6203-49ab-9d56-20397c31d278" />
</p>

### Features:
* **Interactive Rules Launchpad & Onboarding Wizard**: `⚙️ Rules` chip launches a 5-tab modal for dashboard & layout preferences, persona selection (Concierge, Butler, Minimalist, Custom), response verbosity, autonomy safeguards (deadbolt & alarm confirmation), quiet hours volume limiting, and custom household rules with first-run onboarding banner.
* **1-Click Dashboard Regeneration**: Dedicated `⚡ Regenerate` launchpad button and `⚡ Regenerate Now` under the Rules Dashboard tab to cleanly rebuild Command Center, Studios, and Rooms to match active layouts without stomping manual customizations.
* **Storage-Backed Automation & Blueprint Management**: 1-click `🚀 Deploy & Enable Automation` and `🚀 Deploy & Update Blueprint` action cards generated in Assist chat, persisting integration-managed configurations safely in `.storage/otis_ai.managed_configs` and presenting copyable YAML snippets for user-applied system optimizations.
* **3D Floor Plan Orbit, Glass Walls & Dashboard Sync**: Interactive 3D isometric canvas with 360° orbit, pitch incline, raised glass walls with click-through room drawers, and 1-click `💾 Save 3D to Dashboard` persistence.
* **Interactive Room Identity Training Cards**: Live camera feeds and Frigate/NVR detection snapshots embedded directly inside room identity training cards with 1-click resident, guest, pet, unknown person/animal, and false-positive feedback buttons.
* **Clipboard Image Pasting, Native Text Copy & Turn Retry**: Direct clipboard image pasting (`Ctrl+V`) into Assist chat for multimodal visual diagnostics, native text selection and clipboard copy across all chat bubbles and code blocks, conversation agent attribution badges, and instant 1-click turn retry (`🔄 Retry`).

<p align="center">
  <img width="900" alt="image" src="https://github.com/user-attachments/assets/a31d7e16-3334-4e16-9962-bfff68aec141" />
</p>

* **Proactive Feed Dismissal & Storage Persistence**: Sleek "Ignore this" and quick-dismiss buttons on all recommendation cards, backed by persistent HA storage (`.storage/otis_ai_rules`), with interactive "Show Ignored / Reset Ignored" toggles in card header, card editor, and rules modal.
* **Resilient Command Center Home View**: Glance strip seamlessly displaying live weather forecast (`weather.home`) and calendar agenda events, with automatic registry fallback and persistence protection across all 16 room subviews.
* **6 Theme Presets & Voice STT**: `ha_native` (Default, follows HA theme), `cyberpunk`, `midnight`, `emerald`, `sunset`, and `light_frost`, with integrated microphone streaming and 5-bar animated audio equalizer in both Chat and Theme Studio.

<p align="center">
  <img width="500" alt="image" src="https://github.com/user-attachments/assets/190092e2-a0bc-411f-98ec-639b8b812d95" />
</p>

* **Vector Floor Plan Studio & Dynamic Pins**: High-performance SVG canvas editor with dynamic matrix transforms (`getScreenCTM()`), dual `ResizeObserver` for zero-drift responsive pin tracking across all aspect ratios, native `ha-state-icon` rendering, and drag-and-drop pin editing.
* **Live Markdown Preview**: Auto-expanding live markdown preview above the chat input box.
* **Visual Card Editor**: Complete visual configuration via Home Assistant's dashboard editor.

---

## 🔧 Troubleshooting & Support

- **Walkthrough Upload**: Verify that `/usr/bin/ffmpeg` is installed and that the recorded video includes an audible audio track speaking room names clearly.
- **Microphone Permissions**: Browser voice speech recognition requires an HTTPS connection or `localhost`.
- **Lovelace Cache**: After updating, perform a hard reload (`Ctrl + F5` or `Cmd + Shift + R`) to bypass cached card resources.

---

## 💬 Community & Project Links

- 💬 **[GitHub Discussions](https://github.com/OtisPresley/otis-ai-companion/discussions)**: Ask questions, share ideas, and join community discussions.
- 🐞 **[GitHub Issues](https://github.com/OtisPresley/otis-ai-companion/issues)**: Report bugs or request features.
- 📦 **[Changelog](https://github.com/OtisPresley/otis-ai-companion/blob/main/CHANGELOG.md)**: Full release notes and version history.
- 📘 **[GitHub Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki)**: Complete documentation.

---

If you find this integration useful and want to support its ongoing development:

[![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors)](https://github.com/sponsors/OtisPresley)
[![Buy Me a Coffee](https://img.shields.io/badge/Support-Buy%20Me%20a%20Coffee-orange)](https://www.buymeacoffee.com/OtisPresley)
[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg)](https://paypal.me/OtisPresley)
