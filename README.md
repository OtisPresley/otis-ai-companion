# Otis AI Companion: Home Assistant Custom Integration

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-41BDF5?logo=home-assistant&logoColor=white&style=flat)](https://www.home-assistant.io/)
[![HACS Badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![HA installs](https://img.shields.io/badge/dynamic/json?url=https://analytics.home-assistant.io/custom_integrations.json&query=$.otis_ai.total&label=Installs&color=41BDF5)](https://analytics.home-assistant.io/custom_integrations.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-e0b416.svg)](https://github.com/OtisPresley/otis-ai-companion/blob/main/LICENSE)
[![CI / HACS / hassfest](https://img.shields.io/github/actions/workflow/status/OtisPresley/otis-ai-companion/ci.yaml?branch=main&label=CI%20%2F%20HACS%20%2F%20hassfest)](https://github.com/OtisPresley/otis-ai-companion/actions/workflows/ci.yaml)

**Otis AI Companion** is an autonomous, local-first smart home co-pilot, spatial floor plan engine, and proactive system administrator for **Home Assistant**. It discovers your Area, Device, and Entity registries dynamically to unify natural-language control, interactive dashboards, multi-zone audio, notifications, and self-healing diagnostics.

---

## 📖 Table of Contents

- [✨ Core Highlights](#-core-highlights)
- [🛠️ Requirements](#️-requirements)
- [📦 Installation](#-installation)
  - [HACS (Recommended)](#hacs-recommended)
  - [Manual Install](#manual-install)
- [📘 Documentation](#-documentation)
- [🎛️ Companion Lovelace Card](#️-companion-lovelace-card)
- [🏷️ Services](#️-services)
- [🔧 Troubleshooting & Support](#-troubleshooting--support)
- [💬 Community & Project Links](#-community--project-links)

---

## ✨ Core Highlights

- 🗺️ **Spatial Graph & Interactive Floor Plan**: Dynamically builds a room adjacency graph and SVG floor plan editor (2D/3D isometric, drag/resize pins, rooms, boxes, stairs, doors, windows) directly from your Home Assistant Areas.
- 🎥 **100% Local Video-to-Floorplan**: Processes walkthrough videos completely locally with FFmpeg, embedded offline `faster-whisper`, optical-flow odometry, and local Vision AI — zero cloud media uploads.
- 💬 **Grounded Assist Co-Pilot & Local System Broker**: Multi-turn chat backed by `LocalSystemBroker` with `<50ms` deterministic fast paths, Assist exposure gating (`async_should_expose`), caller `context` propagation, and secret scrubbing.
- 🧠 **Autonomous AI Discovery & Local Edge AI**: Auto-discovers installed Home Assistant Conversation Agents alongside local Ollama / OpenAI-compatible endpoints (`Otis Edge AI`) with hardware acceleration detection and failover.
- 🛡️ **Sentinel Watchdog & Self-Healing**: Monitors batteries, climate short-cycling, garage doors, BLE proxies, stuck switches, and mesh health with actionable remediation and an admin-gated GitHub Device-Flow issue reporter.
- 🔔 **Smart Notification Broker & Announcement Engine**: Unified `otis_ai.notify` routing with dynamic audience targeting, actionable reminders (`[Done, Snooze 30m, Open]`), and multi-zone amplifier TTS/chime orchestration.
- 🎨 **Dynamic Themes, Dashboard Restyler & Appliance Cards**: Natural-language theme generator, `DashboardsCollection`-native dashboard generation/restyling, Guest Mode sanitized dashboards, and device-centric composite appliance cards across Rooms and Studios.
- 🌤️ **Ambient Broker & AI Lighting Effects Studio**: Adaptive lighting/glare-aware cover orchestration (solar, time-of-day, hybrid, and lux hysteresis), heterogeneous multi-light wave/chase sequencer, and seasonal/holiday effect presets.
- 🔐 **Lock Code Manager, Alarmo Sync & Architecture Advisor**: Secret-scrubbed lock PIN management with keypad-only fast-disarm, hardware-aware HA architecture auditing, and `.storage/` pre-apply configuration snapshots for safe 1-click revert.
- 🔊 **Multi-Zone Matrix Audio & Macros**: Presence-aware audio handoff, idle channel power guards, multi-step atomic macros with state snapshots and lock/alarm rollback confirmation, and multi-node federation.
- 🔒 **HACS-Compliant Privacy & Security**: Canonical `sensor`, `binary_sensor`, and `switch` platform entities, zero raw user YAML writes, private `.storage/otis_ai/media` storage via authenticated views, and read-only YAML previews with HA Config API apply fallback.

<p align="center">
  <img width="900" alt="Otis AI Companion Command Center" src="https://raw.githubusercontent.com/wiki/OtisPresley/otis-ai-companion/images/ui-command-center.png" />
</p>

---

## 🛠️ Requirements

- **Home Assistant**: version `2024.6.0` or newer.
- **AI Conversation Agent**: At least one configured Home Assistant Conversation Agent, or a local Ollama / OpenAI-compatible server (`Otis Edge AI`) for offline operation.
- **FFmpeg** *(optional)*: Required on the host for local video-to-floorplan walkthrough processing.

---

## 📦 Installation

### HACS (Recommended)

1. In Home Assistant, open **HACS → Integrations**.
2. Search for **Otis AI Companion** in the default catalog and click **Download**.
   *(Fallback if not yet visible in your local catalog cache: click the three dots `⋮` → **Custom Repositories**, add `https://github.com/OtisPresley/otis-ai-companion` as **Integration**, and download.)*
3. **Restart Home Assistant**.
4. Navigate to **Settings → Devices & Services → Add Integration → Otis AI Companion**.

---

### Manual Install

1. Copy `custom_components/otis_ai` into your Home Assistant config directory under `/config/custom_components/otis_ai`.
2. **Restart Home Assistant**.
3. Navigate to **Settings → Devices & Services → Add Integration → Otis AI Companion**.

---

## 📘 Documentation

Detailed setup guides, architecture diagrams, and full references are maintained in the **[GitHub Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki)**:

- 🏠 **[Overview & Architecture](https://github.com/OtisPresley/otis-ai-companion/wiki/Home)** – Vision, subsystem breakdown, and capabilities summary.
- 📦 **[Installation & Prerequisites](https://github.com/OtisPresley/otis-ai-companion/wiki/Installation)** – Host setup, FFmpeg requirements, HACS onboarding, and verification.
- ⚙️ **[Integration Configuration](https://github.com/OtisPresley/otis-ai-companion/wiki/Integration-Configuration)** – Options flow, LLM provider failover, backup detection, and thresholds.
- 🗺️ **[Spatial Topology & Floor Plan](https://github.com/OtisPresley/otis-ai-companion/wiki/Spatial-and-Floorplan)** – Adjacency graphs, video walkthrough guide, and SVG editor.
- 🔄 **[Automation & Habit Mining](https://github.com/OtisPresley/otis-ai-companion/wiki/Automation-and-Habit-Mining)** – Non-blocking SQLite mining, safety gates, and YAML upgrades.
- 🔊 **[Media & Speaker Routing](https://github.com/OtisPresley/otis-ai-companion/wiki/Media-and-Speaker-Routing)** – Multi-zone matrix profiles, TTS routing, and idle power guards.
- 🛡️ **[Diagnostics & System Health](https://github.com/OtisPresley/otis-ai-companion/wiki/Diagnostics-and-System-Health)** – Maturity Score, Sentinel watchdog, orphan cleanup, and logs.
- 🎛️ **[Lovelace Card Guide](https://github.com/OtisPresley/otis-ai-companion/wiki/Lovelace-Card)** – Theme presets, Rules modal, Floor Plan Studio, and card options.
- 🏷️ **[Services Reference](https://github.com/OtisPresley/otis-ai-companion/wiki/Services)** – Complete parameter specs and YAML examples for all 110 services.
- ❓ **[Troubleshooting](https://github.com/OtisPresley/otis-ai-companion/wiki/Troubleshooting)** – Walkthrough uploads, audio delays, and diagnostics.
- 📖 **[FAQ](https://github.com/OtisPresley/otis-ai-companion/wiki/FAQ)** – Privacy, local-first processing, token usage, and dashboards.

---

## 🎛️ Companion Lovelace Card

The integration automatically registers the bundled **`custom:otis-companion-card`** ES module frontend — no manual resource setup is required. It provides the Command Center, Assist Co-Pilot chat, Proactive Feed, Rules modal, Theme Studio, and 2D/3D Floor Plan Editor.

```yaml
type: custom:otis-companion-card
theme_preset: ha_native
max_suggestions: 10
show_stats: true
show_suggestions: true
show_chat: true
```

<p align="center">
  <img width="900" alt="Otis Companion Lovelace Card" src="https://raw.githubusercontent.com/wiki/OtisPresley/otis-ai-companion/images/ui-companion-card.png" />
</p>

See the **[Lovelace Card Wiki Guide](https://github.com/OtisPresley/otis-ai-companion/wiki/Lovelace-Card)** for all options, editors, and themes.

---

## 🏷️ Services

Otis AI Companion registers **110 services** across 12 subsystems (AI Co-Pilot, Spatial/Floor Plan, Themes & Dashboards, Sentinel, Macros, Voice & Audio, Energy, Vision & Presence, Habits, Multi-Agent/Satellites, Commissioning & Federation, Rules & Local Edge AI). Two common examples:

```yaml
# Multi-turn Assist Co-Pilot query
action: otis_ai.chat
data:
  text: "Turn off lights in vacant rooms"

# Smart notification with dynamic audience and optional TTS
action: otis_ai.notify
data:
  title: "Perimeter Alert"
  message: "Front gate motion detected."
  audience: auto
  tts: auto
```

See the **[Services Reference Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki/Services)** for every service, parameter, and admin requirement.

---

## 🔧 Troubleshooting & Support

### Common Issues Quick Guide

- **Walkthrough upload fails**: Confirm `ffmpeg` is available on the host and the video contains an audible narration track naming rooms clearly.
- **Voice microphone unavailable**: Browser speech recognition requires `HTTPS` or `localhost`.
- **Card not updating after upgrade**: Restart Home Assistant and hard-refresh your browser (`Ctrl+Shift+R` / `Cmd+Shift+R`).

For full diagnostics and logs, see the **[Troubleshooting Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki/Troubleshooting)**.

---

## 💬 Community & Project Links

- 💬 **[GitHub Discussions](https://github.com/OtisPresley/otis-ai-companion/discussions)**: Ask questions, share ideas, and join community discussions.
- 🐞 **[GitHub Issues](https://github.com/OtisPresley/otis-ai-companion/issues)**: Report bugs or request features.
- 📦 **[Changelog](https://github.com/OtisPresley/otis-ai-companion/blob/main/CHANGELOG.md)**: Full release notes and version history.
- 📘 **[GitHub Wiki](https://github.com/OtisPresley/otis-ai-companion/wiki)**: Complete documentation and service reference.

---

If you find this integration useful and want to support its ongoing development:

[![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors)](https://github.com/sponsors/OtisPresley)
[![Buy Me a Coffee](https://img.shields.io/badge/Support-Buy%20Me%20a%20Coffee-orange)](https://www.buymeacoffee.com/OtisPresley)
[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg)](https://paypal.me/OtisPresley)
