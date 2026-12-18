/** Floorplan 2D/3D and room inspector mixin for OtisCompanionCard. */
export const floorplanMixin = {
  _renderFloorplanTab() {
    const isControlOnly = this._config.mode === "floorplan_control";
    const isAdmin = Boolean(this._hass?.user?.is_admin || this._hass?.user?.is_owner);

    if (!this._floorplanSvg && !this._loadingFloorplan) {
      setTimeout(() => this._loadFloorplanSvg(this._capabilityMap?.floorplan?.url), 0);
    }

    return `
      <div class="floorplan-panel">
        ${this._renderPreconditioningChip()}
        <div class="floorplan-toolbar">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
            <div class="view-mode-pills">
              <button type="button" class="view-mode-pill ${this._floorplanViewMode === "2d" ? "active" : ""}" data-view-mode="2d" title="2D Orthogonal Blueprint">📐 2D</button>
              <button type="button" class="view-mode-pill ${this._floorplanViewMode === "3d" ? "active" : ""}" data-view-mode="3d" title="Multi-Floor 3D Isometric View">🧊 3D</button>
            </div>
            <div class="zone-pills">
              <button type="button" class="zone-pill ${this._selectedFloorZone === "all" ? "active" : ""}" data-zone="all">All Floors</button>
              <button type="button" class="zone-pill ${this._selectedFloorZone === "main" ? "active" : ""}" data-zone="main">Ground &amp; Outdoor</button>
              <button type="button" class="zone-pill ${this._selectedFloorZone === "upper" ? "active" : ""}" data-zone="upper">Upper Level</button>
              <button type="button" class="zone-pill ${this._selectedFloorZone === "outdoor" ? "active" : ""}" data-zone="outdoor">Outdoor Only</button>
            </div>
            <div class="fp-layer-pills" role="group" aria-label="Floor Plan Overlays">
              <button type="button" class="fp-layer-pill btn-fp-layer ${this._fpLayerLights !== false ? "active" : ""}" data-layer="lights" title="Toggle Lighting Glow Overlay">💡 Lights</button>
              <button type="button" class="fp-layer-pill btn-fp-layer ${this._fpLayerTemp === true ? "active" : ""}" data-layer="temp" title="Toggle Temperature Heatmap Overlay">🌡️ Temp</button>
              <button type="button" class="fp-layer-pill btn-fp-layer ${this._fpLayerPresence !== false ? "active" : ""}" data-layer="presence" title="Toggle People &amp; Pet Presence Badges">👤 Presence</button>
              <button type="button" class="fp-layer-pill btn-fp-layer ${this._fpLayerCameras !== false ? "active" : ""}" data-layer="cameras" title="Toggle Camera Live-Preview Popover">📷 Cameras</button>
            </div>
          </div>
          <div class="floorplan-actions">
            ${!isControlOnly
        ? `
              <button type="button" class="btn-toolbar" id="btn-open-walkthrough" title="Record video walkthrough to generate or update floor plan">
                📹 Walkthrough
              </button>
              <button type="button" 
                class="btn-toolbar ${!this._hasWalkthrough ? 'disabled' : ''}" 
                id="btn-copy-lovelace" 
                ${!this._hasWalkthrough ? "disabled" : ""}
                title="${this._hasWalkthrough ? 'Copy Lovelace Dashboard YAML for picture-elements card' : 'Complete a video walkthrough first to unlock Lovelace YAML export'}"
              >
                📋 Lovelace YAML
              </button>
            `
        : ""
      }
            ${isAdmin && !isControlOnly
        ? `
              <button type="button"
                class="btn-toolbar"
                id="btn-recalculate-floorplan"
                ${this._recalculatingFloorplan ? "disabled" : ""}
                title="Recalculate all room entities, center-outward pin placements, and SVG floor plan layout"
              >
                ${this._recalculatingFloorplan ? "⏳ Recalculating..." : "🔄 Recalculate"}
              </button>
              <button type="button"
                class="btn-toolbar"
                id="btn-regenerate-floorplan"
                ${this._regeneratingFloorplan ? "disabled" : ""}
                title="Regenerate the vector SVG floor plan from areas, walkthrough data, and spatial graph"
              >
                ${this._regeneratingFloorplan ? "⏳ Regenerating..." : "✨ Regenerate"}
              </button>
              <button type="button" 
                class="btn-toolbar ${this._editorActive ? 'active' : ''}" 
                id="btn-toggle-editor"
                style="${this._editorActive ? 'background: var(--otis-primary); color: var(--otis-btn-text, #ffffff); border-color: var(--otis-primary);' : ''}"
                title="Toggle Interactive Floor Plan Edit Mode to drag pins, add/remove devices, and adjust boundaries"
              >
                ${this._editorActive ? "🛠️ Exit Edit Mode" : "✏️ Edit Floor Plan"}
              </button>
            `
        : ""
      }
          </div>
        </div>

        ${this._editorActive && isAdmin && !isControlOnly
        ? `
          <div class="editor-toolbar-strip">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
              <span style="font-weight: 700; color: var(--otis-primary);">🛠️ Floor Plan Edit Mode:</span>
              <span style="color: var(--otis-text-muted); font-size: 0.73rem;">Drag pins to position • Click any pin to inspect/remove • Drag walls to resize</span>
            </div>
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <button type="button" class="btn-toolbar" id="btn-toggle-wall-snap" style="padding: 4px 9px; ${this._editorSnapEnabled !== false ? "background: rgba(56,189,248,0.18); border-color: rgba(56,189,248,0.5); color: var(--otis-primary);" : ""}" title="Toggle Magnetic Wall-Snapping while dragging or resizing rooms">
                🧲 Snap: ${this._editorSnapEnabled !== false ? "ON" : "OFF"}
              </button>
              <button type="button" class="btn-toolbar" id="btn-upload-trace-underlay" style="padding: 4px 9px;" title="Load a blueprint or floorplan image underneath to trace walls">
                🖼️ ${this._fpTraceUnderlayUrl ? "Change Underlay" : "Trace Underlay"}
              </button>
              <input type="file" id="fp-trace-file-input" accept="image/*" style="display: none;" />
              ${this._fpTraceUnderlayUrl
                ? `
                  <label style="display: inline-flex; align-items: center; gap: 4px; font-size: 0.7rem; color: var(--otis-text-muted);">
                    <span>Opacity</span>
                    <input type="range" id="fp-trace-opacity" min="5" max="85" step="5" value="${Math.round((this._fpTraceUnderlayOpacity ?? 0.35) * 100)}" style="width: 66px; accent-color: var(--otis-primary);" />
                  </label>
                  <button type="button" class="btn-toolbar" id="btn-clear-trace-underlay" style="padding: 3px 7px; font-size: 0.7rem;" title="Remove trace underlay">✕</button>
                `
                : ""}
              <button type="button" class="btn-toolbar" id="btn-open-add-marker" style="padding: 4px 9px;" title="Add a device entity pin to the floor plan">
                ➕ Add Entity
              </button>
              <button type="button" class="btn-toolbar" id="btn-open-add-room" style="padding: 4px 9px;" title="Add a new room bound to an existing Home Assistant Area">
                🏠 + Room
              </button>
              <button type="button" class="btn-toolbar" id="btn-add-custom-stairs" style="padding: 4px 9px;" title="Add an independent draggable, resizable & rotatable staircase">
                🪜 + Stairs
              </button>
              <button type="button" class="btn-toolbar" id="btn-add-custom-box" style="padding: 4px 9px;" title="Add an independent draggable & resizable box (can also be merged into a room)">
                ⬜ + Box
              </button>
              <button type="button" class="btn-toolbar" id="btn-add-custom-door" style="padding: 4px 9px;" title="Add a draggable, resizable & rotatable door">
                🚪 + Door
              </button>
              <button type="button" class="btn-toolbar" id="btn-add-custom-window" style="padding: 4px 9px;" title="Add a draggable, resizable & rotatable window">
                🪟 + Window
              </button>
              ${this._selectedCustomFeatureId && this._mergeableRoomTarget
                ? `
                  <button type="button" class="btn-toolbar" id="btn-merge-custom-box" style="padding: 4px 10px; background: rgba(16, 185, 129, 0.22); border-color: rgba(16, 185, 129, 0.6); color: #34d399; font-weight: 700;" title="Merge this box into the overlapping room to form an L-shape or custom polygon">
                    🔗 Merge into ${this._escapeHtml(this._mergeableRoomTarget.name)}
                  </button>
                `
                : ""}
              ${(() => {
                const sid = this._selectedCustomFeatureId;
                if (!sid) return "";
                const cf = this._dirtyCustomFeatures?.[sid];
                const isBox = cf ? (cf.type || "box") === "box" : sid.startsWith("cf_box_");
                if (!isBox) return "";
                const curLabel = cf?.label ?? this._selectedCustomBoxMeta?.label ?? "BOX";
                const curColor = /^#[0-9a-fA-F]{3,8}$/.test(String(cf?.color || this._selectedCustomBoxMeta?.color || ""))
                  ? String(cf?.color || this._selectedCustomBoxMeta?.color)
                  : "#22d3ee";
                const curBorder = String(cf?.border_style || this._selectedCustomBoxMeta?.border_style || "dashed");
                return `
                  <span style="display: inline-flex; align-items: center; gap: 4px; font-size: 0.72rem; color: var(--otis-text-muted); padding: 2px 6px; border: 1px solid rgba(245,158,11,0.45); border-radius: 6px; background: rgba(15,23,42,0.65);" title="Customize selected Box label, color, and outline">
                    🎨
                    <input type="text" id="fp-box-label" value="${this._escapeHtml(curLabel)}" placeholder="Label" style="width: 82px; padding: 2px 5px; font-size: 0.72rem; background: rgba(15,23,42,0.9); color: var(--otis-text); border: 1px solid rgba(56,189,248,0.3); border-radius: 4px;" aria-label="Box Label" />
                    <input type="color" id="fp-box-color" value="${this._escapeHtml(curColor)}" style="width: 22px; height: 22px; padding: 0; border: none; background: transparent; cursor: pointer;" aria-label="Box Color" />
                    <select id="fp-box-border-style" style="padding: 2px 4px; font-size: 0.72rem; background: rgba(15,23,42,0.9); color: var(--otis-text); border: 1px solid rgba(56,189,248,0.3); border-radius: 4px;" aria-label="Box Outline Style">
                      <option value="dashed" ${curBorder === "dashed" ? "selected" : ""}>Dashed</option>
                      <option value="solid" ${curBorder === "solid" ? "selected" : ""}>Solid</option>
                      <option value="dotted" ${curBorder === "dotted" ? "selected" : ""}>Dotted</option>
                    </select>
                  </span>
                `;
              })()}
              <span style="display: inline-flex; align-items: center; gap: 4px; font-size: 0.72rem; color: var(--otis-text-muted); padding: 2px 6px; border: 1px solid rgba(148,163,184,0.22); border-radius: 6px; background: rgba(15,23,42,0.45);" title="Resize the Floor Plan canvas dimensions (px)">
                📐
                <input type="number" id="fp-canvas-width" min="900" max="3200" step="50" value="${Number(this._dirtyCanvasSize?.width || this._fpCanvasSize?.width || 1300)}" style="width: 56px; padding: 2px 4px; font-size: 0.72rem; background: rgba(15,23,42,0.85); color: var(--otis-text); border: 1px solid rgba(56,189,248,0.3); border-radius: 4px;" aria-label="Canvas Width" />
                ×
                <input type="number" id="fp-canvas-height" min="600" max="3200" step="50" value="${Number(this._dirtyCanvasSize?.height || this._fpCanvasSize?.height || 1080)}" style="width: 56px; padding: 2px 4px; font-size: 0.72rem; background: rgba(15,23,42,0.85); color: var(--otis-text); border: 1px solid rgba(56,189,248,0.3); border-radius: 4px;" aria-label="Canvas Height" />
              </span>
              <button type="button" class="btn-modal-primary" id="btn-save-layout" style="padding: 4px 10px; font-size: 0.74rem;" ${this._savingLayout ? "disabled" : ""}>
                ${this._savingLayout ? `<div class="spinner" style="width: 12px; height: 12px;"></div> Saving...` : (this._hasUnsavedLayout ? "💾 Save Changes *" : "💾 Save Layout")}
              </button>
              <button type="button" class="btn-toolbar" id="btn-exit-editor" style="padding: 4px 8px; color: var(--otis-text-muted);">
                ✕ Exit
              </button>
            </div>
          </div>
        `
        : ""
      }

        ${this._regeneratingFloorplan
        ? `
          <div id="regen-progress-banner" style="margin-bottom: 10px; padding: 12px 14px; border-radius: 10px; background: rgba(14, 165, 233, 0.12); border: 1px solid rgba(56, 189, 248, 0.35);">
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px;">
              <div style="display: flex; align-items: center; gap: 8px;">
                <div class="spinner" style="width: 14px; height: 14px;"></div>
                <span id="regen-progress-text" style="font-size: 0.82rem; font-weight: 600; color: var(--otis-text);">${this._escapeHtml(this._regenProgressText || "Rebuilding floor plan from scratch...")}</span>
              </div>
              <span id="regen-progress-pct" style="font-size: 0.8rem; font-weight: 700; color: var(--otis-primary);">${Number(this._regenProgressPercent || 5)}%</span>
            </div>
            <div style="width: 100%; height: 7px; border-radius: 999px; background: rgba(148, 163, 184, 0.22); overflow: hidden;">
              <div id="regen-progress-bar" style="width: ${Number(this._regenProgressPercent || 5)}%; height: 100%; border-radius: 999px; background: linear-gradient(90deg, #0ea5e9, #38bdf8, #818cf8); transition: width 0.35s ease;"></div>
            </div>
            <div id="regen-discovered-chips" style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: ${this._regenDiscoveredAreas?.length ? "8px" : "0px"};">
              ${(this._regenDiscoveredAreas || []).map((name) => `<span style="font-size: 0.7rem; padding: 2px 8px; border-radius: 999px; background: rgba(56, 189, 248, 0.18); color: #7dd3fc;">✓ ${this._escapeHtml(name)}</span>`).join("")}
            </div>
          </div>
        `
        : ""
      }

        ${!isControlOnly && !this._hasWalkthrough && this._floorplanSvg && !this._editorActive
        ? `
          <div class="walkthrough-pending-banner">
            <div class="walkthrough-pending-text">
              <span style="font-size: 1rem;">📹</span>
              <span><strong>Walkthrough Pending:</strong> Current layout is an initial area estimate. Record or upload a video walkthrough calling out rooms to calibrate dimensions and unlock Lovelace YAML.</span>
            </div>
            <button type="button" class="btn-banner-walkthrough" id="btn-banner-walkthrough">Start Walkthrough</button>
          </div>
        `
        : ""
      }

        ${this._loadingFloorplan
        ? `<div class="empty-state"><div class="spinner" style="margin: 0 auto 8px auto; width: 24px; height: 24px;"></div>Rendering vector floor plan...</div>`
        : this._floorplanSvg
          ? `
            <div class="floorplan-svg-viewport ${this._editorActive && isAdmin && !isControlOnly ? 'editor-mode' : ''} ${this._floorplanViewMode === '3d' ? 'view-3d-active' : ''}" id="floorplan-viewport">
              ${this._editorActive && isAdmin && !isControlOnly ? `<div class="editor-hud" id="editor-hud">📐 Pointer: --, --</div>` : ''}
              ${this._floorplanViewMode === '3d' && (!this._editorActive || isControlOnly) ? this._renderFloorplan3dControls(isControlOnly) : ''}
              <div class="floorplan-3d-stage" id="floorplan-3d-stage">
                <div class="floorplan-3d-canvas" id="floorplan-canvas" style="--floorplan-azimuth: ${Number(this._floorplanAzimuth) || 0}deg; --floorplan-pitch: ${Number(this._floorplanPitch) || 0}deg; --wall-height: ${Number(this._floorplanWallHeight) || 28}px; aspect-ratio: ${(() => { const b = this._getSvgZoneBounds(); const z = this._selectedFloorZone || 'all'; const vb = z === 'main' || z === 'outdoor' ? b.ground : (z === 'upper' ? b.upper : b.full); return `${Number(vb[2]) || 1300} / ${Number(vb[3]) || 900}`; })()};">
                  ${this._editorActive && this._fpTraceUnderlayUrl
                    ? `<img class="floorplan-trace-underlay" src="${this._escapeHtml(this._fpTraceUnderlayUrl)}" alt="Blueprint Trace Underlay" style="opacity: ${Number(this._fpTraceUnderlayOpacity ?? 0.35)};" />`
                    : ""}
                  ${this._floorplanSvg}
                  <div class="floorplan-live-overlays" id="floorplan-live-overlays">
                    ${this._renderFloorplanLiveOverlays()}
                  </div>
                  <div class="floorplan-walls-overlay" id="floorplan-walls-overlay" style="${this._floorplanViewMode === '3d' && this._floorplanWallsEnabled !== false ? '' : 'display: none;'}">
                    ${this._renderFloorplan3dWalls()}
                  </div>
                  ${this._renderFloorplanPins()}
                </div>
              </div>
              ${this._fpCameraPreviewEid ? this._renderCameraPreviewPopover() : ""}
              ${this._editorActive && isAdmin && !isControlOnly && this._selectedEditorRoomId ? this._renderRoomInspector() : ""}
              ${this._editorActive && isAdmin && !isControlOnly && this._addRoomModalOpen ? this._renderAddRoomModal() : ""}
            </div>
            ${!this._editorActive && this._selectedRoomInfo
            ? `
              <div class="room-info-card" style="padding: 12px 16px; border-radius: 12px; background: var(--otis-surface); border: 1px solid var(--otis-surface-border); margin-top: 12px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                  <div>
                    <div style="font-weight: 700; color: var(--otis-primary); font-size: 0.95rem;">📍 ${this._escapeHtml(this._selectedRoomInfo.name)}</div>
                    <div style="font-size: 0.74rem; color: var(--otis-text-muted);">
                      ${(() => {
              const presEid = `binary_sensor.otis_presence_${this._selectedRoomInfo.slug}`;
              const presState = this._hass?.states?.[presEid];
              const isOccupied = presState?.state === "on";
              const prob = presState?.attributes?.probability ? Math.round(presState.attributes.probability * 100) : null;
              const presBadge = isOccupied
                ? `<span style="color: #10b981; font-weight: 700;">🟢 Active (${Number(prob) || 85}%)</span>`
                : `<span style="color: #94a3b8;">⚪ Vacant</span>`;
              return `Zone: ${String(this._selectedRoomInfo.zone).toUpperCase()} • ${this._selectedRoomInfo.entities.length} Devices • ${presBadge}`;
            })()}
                    </div>
                  </div>
                  <div style="display: flex; gap: 8px;">
                    ${this._selectedRoomInfo.slug ? (() => {
              const curPath = typeof window !== "undefined" ? window.location.pathname : "";
              const seg = curPath.split("/").filter(Boolean)[0] || "command-center";
              const navPath = `/${seg}/area_${this._selectedRoomInfo.slug}`;
              return `
                      <button type="button" class="btn-toolbar btn-nav-room" data-room-path="${this._escapeHtml(navPath)}" style="padding: 4px 10px; font-size: 0.75rem;">
                        Open Room Controls →
                      </button>
                      `;
            })() : ""}
                    <button type="button" class="btn-toolbar" id="btn-close-room-info" style="padding: 4px 8px;">✕</button>
                  </div>
                </div>
                <div style="display: flex; gap: 8px; flex-wrap: wrap;">
                  ${this._selectedRoomInfo.entities.slice(0, 10).map((eid) => {
              const st = this._hass?.states?.[eid];
              if (!st) return "";
              const isOn = st.state === "on";
              const icon = st.attributes?.icon || (eid.startsWith("light.") ? "💡" : eid.startsWith("switch.") ? "🔌" : eid.startsWith("climate.") ? "🌡️" : "⚡");
              const iconHtml = typeof icon === "string" && icon.includes(":")
                ? `<ha-icon icon="${this._escapeHtml(icon)}" style="--mdc-icon-size: 15px; vertical-align: middle;"></ha-icon>`
                : this._escapeHtml(icon);
              return `
                      <button type="button" class="subview-chip btn-quick-toggle" data-entity-id="${this._escapeHtml(eid)}" style="${isOn ? 'background: var(--otis-primary); color: #fff; border-color: var(--otis-primary);' : ''}">
                        ${iconHtml} ${this._escapeHtml(st.attributes?.friendly_name || eid.split(".")[1])} (${this._escapeHtml(st.state)})
                      </button>
                    `;
            }).join("")}
                </div>
              </div>
            `
            : ""
          }
          `
          : `
            <div class="empty-state" style="padding: 30px 16px;">
              <div class="empty-icon" style="font-size: 2.2rem; margin-bottom: 8px;">📐</div>
              <div style="font-weight: 700; font-size: 0.95rem; margin-bottom: 6px; color: var(--otis-text);">
                Interactive Multimodal Floor Plan
              </div>
              <div style="font-size: 0.78rem; line-height: 1.45; color: var(--otis-text-muted); max-width: 360px; margin: 0 auto 16px auto;">
                Record a mobile video walkthrough calling out each room as you enter. Otis AI will extract the audio callouts, map wall boundaries, and build a multi-floor interactive vector dashboard.
              </div>
              <div style="display: flex; gap: 8px; justify-content: center; flex-wrap: wrap;">
                <button type="button" class="btn-modal-primary" id="btn-start-walkthrough">
                  📹 Record / Upload Walkthrough
                </button>
                <button type="button" class="btn-modal-secondary" id="btn-quick-generate">
                  ⚡ Instant Generate from Registered Areas
                </button>
              </div>
            </div>
          `
      }
      </div>
    `;
  },

  _renderAddRoomModal() {
    const areasObj = this._capabilityMap?.areas || {};
    const existingIds = new Set();
    const svg = String(this._floorplanSvg || "");
    const re = /data-area-id="([^"]+)"/g;
    let m;
    while ((m = re.exec(svg)) !== null) {
      existingIds.add(m[1]);
    }
    Object.keys(this._dirtyRooms || {}).forEach((rid) => existingIds.add(rid));

    const filter = String(this._addRoomFilter || "").trim().toLowerCase();
    const entries = Object.entries(areasObj)
      .map(([aid, info]) => ({
        id: aid,
        name: String(info?.name || aid),
        entityCount: Array.isArray(info?.entities) ? info.entities.length : 0,
        mapped: existingIds.has(aid),
      }))
      .filter((a) => !filter || a.name.toLowerCase().includes(filter) || a.id.toLowerCase().includes(filter))
      .sort((a, b) => {
        if (a.mapped !== b.mapped) return a.mapped ? 1 : -1;
        return a.name.localeCompare(b.name);
      });

    const curZone = this._addRoomZone || (this._selectedFloorZone === "upper" ? "upper" : this._selectedFloorZone === "outdoor" ? "outdoor" : "main");

    return `
      <div class="modal-backdrop" id="add-room-modal-backdrop" style="position: fixed; inset: 0; background: rgba(2, 6, 23, 0.72); z-index: 9999; display: flex; align-items: center; justify-content: center; padding: 16px;">
        <div class="modal-card" style="width: 100%; max-width: 440px; max-height: 80vh; display: flex; flex-direction: column; background: var(--otis-surface, #0f172a); border: 1px solid rgba(56, 189, 248, 0.4); border-radius: 14px; overflow: hidden; box-shadow: 0 20px 50px rgba(0,0,0,0.6);">
          <div style="display: flex; align-items: center; justify-content: space-between; padding: 12px 16px; border-bottom: 1px solid rgba(148,163,184,0.18);">
            <div style="font-weight: 700; font-size: 0.92rem; color: var(--otis-primary);">🏠 Add Room from Home Assistant Area</div>
            <button type="button" class="btn-toolbar" id="add-room-close-btn" style="padding: 3px 8px;">✕</button>
          </div>
          <div style="padding: 12px 16px; display: flex; flex-direction: column; gap: 10px; border-bottom: 1px solid rgba(148,163,184,0.14);">
            <div style="display: flex; align-items: center; gap: 8px; font-size: 0.76rem; color: var(--otis-text-muted);">
              <span>Floor / Zone:</span>
              <select id="add-room-zone-select" style="flex: 1; padding: 5px 8px; border-radius: 6px; background: rgba(15,23,42,0.9); color: var(--otis-text); border: 1px solid rgba(56,189,248,0.35); font-size: 0.78rem;">
                <option value="main" ${curZone === "main" ? "selected" : ""}>Ground / Main Floor</option>
                <option value="upper" ${curZone === "upper" ? "selected" : ""}>Upper Level</option>
                <option value="outdoor" ${curZone === "outdoor" ? "selected" : ""}>Outdoor / Perimeter</option>
              </select>
            </div>
            <input type="text" id="add-room-search" value="${this._escapeHtml(this._addRoomFilter || "")}" placeholder="Search Home Assistant areas..." style="width: 100%; box-sizing: border-box; padding: 7px 10px; border-radius: 8px; background: rgba(15,23,42,0.9); color: var(--otis-text); border: 1px solid rgba(148,163,184,0.28); font-size: 0.8rem;" />
          </div>
          <div style="overflow-y: auto; padding: 10px 14px; display: flex; flex-direction: column; gap: 6px; max-height: 46vh;">
            ${entries.length === 0
              ? `<div style="text-align: center; padding: 20px; font-size: 0.8rem; color: var(--otis-text-muted);">No matching Home Assistant areas found.</div>`
              : entries.map((a) => `
                  <button
                    type="button"
                    class="btn-pick-add-room"
                    data-area-id="${this._escapeHtml(a.id)}"
                    data-area-name="${this._escapeHtml(a.name)}"
                    ${a.mapped ? "disabled" : ""}
                    style="display: flex; align-items: center; justify-content: space-between; width: 100%; text-align: left; padding: 9px 12px; border-radius: 8px; border: 1px solid ${a.mapped ? "rgba(148,163,184,0.16)" : "rgba(56,189,248,0.32)"}; background: ${a.mapped ? "rgba(15,23,42,0.35)" : "rgba(14,165,233,0.1)"}; color: ${a.mapped ? "var(--otis-text-muted)" : "var(--otis-text)"}; cursor: ${a.mapped ? "not-allowed" : "pointer"}; opacity: ${a.mapped ? "0.6" : "1"};"
                  >
                    <div>
                      <div style="font-weight: 700; font-size: 0.82rem;">${this._escapeHtml(a.name)}</div>
                      <div style="font-size: 0.7rem; color: var(--otis-text-muted);">${this._escapeHtml(a.id)} • ${a.entityCount} entities</div>
                    </div>
                    <span style="font-size: 0.68rem; font-weight: 700; padding: 2px 7px; border-radius: 999px; background: ${a.mapped ? "rgba(148,163,184,0.16)" : "rgba(16,185,129,0.2)"}; color: ${a.mapped ? "#94a3b8" : "#34d399"};">
                      ${a.mapped ? "On Plan" : "+ Add"}
                    </span>
                  </button>
                `).join("")}
          </div>
        </div>
      </div>
    `;
  },

  _renderFloorplan3dControls(isControlOnly = false) {
    if (this._editorActive) return "";
    const isCollapsed = Boolean(this._floorplanHudCollapsed);
    const isLocked = this._floorplanOrbitLocked !== false;
    const disabledAttr = isLocked ? "disabled" : "";
    const disabledStyle = isLocked ? "opacity: 0.45; pointer-events: none;" : "";

    return `
      <div class="floorplan-3d-hud ${isCollapsed ? 'collapsed' : ''}" id="floorplan-3d-hud">
        <div class="hud-header">
          <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
            <span class="hud-icon">🧭</span>
            <span class="hud-title">3D Orbit &amp; Pitch Controls</span>
            <span class="hud-badge" id="hud-orbit-readout">${Math.round(this._floorplanAzimuth)}° Az / ${Math.round(this._floorplanPitch)}° Pitch</span>
          </div>
          <div style="display: flex; align-items: center; gap: 6px;">
            <button type="button" class="btn-lock-pill ${isLocked ? 'active' : ''}" id="btn-toggle-3d-lock" title="${isLocked ? 'Unlock to adjust 3D Orbit & Pitch' : 'Lock 3D Orbit & Pitch to prevent accidental movement'}" style="padding: 3px 10px; font-size: 0.72rem; border-radius: 6px; border: 1px solid; cursor: pointer; ${isLocked ? 'background: rgba(245, 158, 11, 0.22); border-color: rgba(245, 158, 11, 0.65); color: #fbbf24; font-weight: 700;' : 'background: rgba(16, 185, 129, 0.22); border-color: rgba(16, 185, 129, 0.65); color: #34d399; font-weight: 700;'}">
              ${isLocked ? '🔒 Locked' : '🔓 Unlocked'}
            </button>
            <button type="button" class="btn-hud-toggle" id="btn-toggle-3d-hud" title="${isCollapsed ? 'Expand 3D Controls' : 'Collapse 3D Controls'}">
              ${isCollapsed ? '▾' : '▴'}
            </button>
          </div>
        </div>
        ${!isCollapsed ? `
        <div class="hud-body">
          <div class="hud-row" style="${disabledStyle}">
            <span class="hud-label">Orbit Azimuth:</span>
            <div class="hud-slider-wrap">
              <button type="button" class="btn-hud-step" id="btn-azimuth-step-minus" title="Rotate -15°" ${disabledAttr}>⟲</button>
              <input type="range" min="0" max="360" step="1" value="${Math.round(this._floorplanAzimuth)}" id="slider-orbit-azimuth" class="hud-slider" ${disabledAttr} />
              <button type="button" class="btn-hud-step" id="btn-azimuth-step-plus" title="Rotate +15°" ${disabledAttr}>⟳</button>
              <span class="hud-val" id="val-orbit-azimuth">${Math.round(this._floorplanAzimuth)}°</span>
            </div>
          </div>
          <div class="hud-row" style="${disabledStyle}">
            <span class="hud-label">Pitch Incline:</span>
            <div class="hud-slider-wrap">
              <button type="button" class="btn-hud-step" id="btn-pitch-step-minus" title="Lower Incline -5°" ${disabledAttr}>▼</button>
              <input type="range" min="30" max="75" step="1" value="${Math.round(this._floorplanPitch)}" id="slider-pitch-incline" class="hud-slider" ${disabledAttr} />
              <button type="button" class="btn-hud-step" id="btn-pitch-step-plus" title="Steepen Incline +5°" ${disabledAttr}>▲</button>
              <span class="hud-val" id="val-pitch-incline">${Math.round(this._floorplanPitch)}°</span>
            </div>
          </div>
          <div class="hud-row" style="${disabledStyle}">
            <span class="hud-label">3D Glass Walls:</span>
            <div style="display: flex; align-items: center; gap: 6px; flex: 1;">
              <button type="button" class="btn-preset-pill ${this._floorplanWallsEnabled !== false ? 'active' : ''}" id="btn-toggle-3d-walls" title="Toggle Raised 3D Glass Walls" ${disabledAttr}>
                ${this._floorplanWallsEnabled !== false ? '🏢 Walls ON' : '🏢 Walls OFF'}
              </button>
              <button type="button" class="btn-hud-step" id="btn-wall-height-minus" title="Lower Wall Height -4px" ${disabledAttr}>▼</button>
              <span class="hud-val" id="val-wall-height" style="min-width: 44px; text-align: center;">${Math.round(this._floorplanWallHeight || 28)}px</span>
              <button type="button" class="btn-hud-step" id="btn-wall-height-plus" title="Raise Wall Height +4px" ${disabledAttr}>▲</button>
            </div>
          </div>
          <div class="hud-row presets-row">
            <span class="hud-label">Presets:</span>
            <div class="hud-presets-wrap">
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 0 ? 'active' : ''}" data-azimuth="0" data-pitch="55" title="North (Front)" style="${disabledStyle}" ${disabledAttr}>0° N</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 45 ? 'active' : ''}" data-azimuth="45" data-pitch="58" title="Isometric NE" style="${disabledStyle}" ${disabledAttr}>45° NE</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 90 ? 'active' : ''}" data-azimuth="90" data-pitch="55" title="East" style="${disabledStyle}" ${disabledAttr}>90° E</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 135 ? 'active' : ''}" data-azimuth="135" data-pitch="58" title="Isometric SE" style="${disabledStyle}" ${disabledAttr}>135° SE</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 180 ? 'active' : ''}" data-azimuth="180" data-pitch="55" title="South (Rear)" style="${disabledStyle}" ${disabledAttr}>180° S</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 225 ? 'active' : ''}" data-azimuth="225" data-pitch="58" title="Isometric SW" style="${disabledStyle}" ${disabledAttr}>225° SW</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 270 ? 'active' : ''}" data-azimuth="270" data-pitch="55" title="West" style="${disabledStyle}" ${disabledAttr}>270° W</button>
              <button type="button" class="btn-preset-pill ${Math.round(this._floorplanAzimuth) === 315 ? 'active' : ''}" data-azimuth="315" data-pitch="58" title="Isometric NW" style="${disabledStyle}" ${disabledAttr}>315° NW</button>
              <button type="button" class="btn-preset-reset" id="btn-reset-3d-view" title="Reset to Default Isometric Projection" style="${disabledStyle}" ${disabledAttr}>↺ Reset</button>
              ${!isControlOnly ? `<button type="button" class="btn-preset-reset" id="btn-save-3d-dashboard" title="Save current 3D camera angles, walls &amp; zone to the Interactive Floor Plan dashboard view" style="background: rgba(14, 165, 233, 0.22); border-color: rgba(56, 189, 248, 0.55); color: #38bdf8; font-weight: 700;">💾 Save 3D to Dashboard</button>` : ""}
            </div>
          </div>
          <div class="hud-hint">
            <span>${isLocked ? '🔒 3D Orbit & Pitch locked for clean clicking • Click 🔒 Locked above to unlock' : '🖱️ Drag canvas to orbit freely • Scroll/pinch to zoom'}</span>
          </div>
        </div>
        ` : ''}
      </div>
    `;
  },

  _getFloorplanRooms(includeOutdoor = false) {
    const rooms = [];
    if (!this._floorplanSvg) return rooms;
    const gRegex = /<g\b[^>]*\bclass="[^"]*room-group[^"]*"[^>]*\bdata-area-id="([^"]+)"[^>]*\bdata-zone="([^"]+)"[^>]*>([\s\S]*?)<\/g>/gi;
    let gMatch;
    while ((gMatch = gRegex.exec(this._floorplanSvg)) !== null) {
      const rid = gMatch[1];
      const zone = gMatch[2];
      // Only indoor rooms have raised 3D glass walls unless outdoor requested
      if (!includeOutdoor && zone === "outdoor") continue;
      const inner = gMatch[3];
      const rectMatch = /<rect\b[^>]*>/i.exec(inner);
      if (rectMatch) {
        const tag = rectMatch[0];
        const xMatch = tag.match(/\sx="([^"]+)"/);
        const yMatch = tag.match(/\sy="([^"]+)"/);
        const wMatch = tag.match(/\swidth="([^"]+)"/);
        const hMatch = tag.match(/\sheight="([^"]+)"/);
        if (xMatch && yMatch && wMatch && hMatch) {
          rooms.push({
            id: rid,
            zone,
            x: parseFloat(xMatch[1]),
            y: parseFloat(yMatch[1]),
            width: parseFloat(wMatch[1]),
            height: parseFloat(hMatch[1]),
          });
        }
      }
    }
    return rooms;
  },

  _getSvgZoneBounds() {
    const svg = this._floorplanSvg || "";
    const parseVb = (raw, fallback) => {
      if (!raw) return fallback;
      const parts = String(raw).trim().split(/[\s,]+/).map(Number);
      if (parts.length === 4 && parts.every((n) => Number.isFinite(n)) && parts[2] > 0 && parts[3] > 0) {
        return parts;
      }
      return fallback;
    };

    const fullAttr =
      (/data-full-viewbox="([^"]+)"/i.exec(svg)?.[1]) ||
      (/viewBox="([^"]+)"/i.exec(svg)?.[1]);
    const full = parseVb(fullAttr, [0, 0, 1300, 1250]);

    const groundAttr = /<g\b[^>]*id="plan-ground"[^>]*data-viewbox="([^"]+)"/i.exec(svg)?.[1]
      || /<g\b[^>]*data-viewbox="([^"]+)"[^>]*id="plan-ground"/i.exec(svg)?.[1];
    const upperAttr = /<g\b[^>]*id="plan-upper"[^>]*data-viewbox="([^"]+)"/i.exec(svg)?.[1]
      || /<g\b[^>]*data-viewbox="([^"]+)"[^>]*id="plan-upper"/i.exec(svg)?.[1];

    const allRooms = this._getFloorplanRooms(true);
    const bandFromRooms = (zoneList, fallback) => {
      const subset = allRooms.filter((r) => zoneList.includes(r.zone));
      if (!subset.length) return fallback;
      const minY = Math.min(...subset.map((r) => r.y));
      const maxY = Math.max(...subset.map((r) => r.y + r.height));
      const padTop = Math.min(20, minY);
      const padBot = 24;
      return [full[0], Math.max(0, minY - padTop), full[2], Math.max(120, maxY - minY + padTop + padBot)];
    };

    const ground = parseVb(groundAttr, bandFromRooms(["main", "outdoor"], [full[0], 0, full[2], Math.round(full[3] * 0.58)]));
    const upper = parseVb(upperAttr, bandFromRooms(["upper"], [full[0], ground[1] + ground[3], full[2], Math.max(120, full[3] - (ground[1] + ground[3]))]));

    const upperRooms = allRooms.filter((r) => r.zone === "upper");
    const outdoorRooms = allRooms.filter((r) => r.zone === "outdoor");
    const upperThresholdY = upperAttr
      ? upper[1]
      : upperRooms.length
        ? Math.min(...upperRooms.map((r) => r.y)) - 10
        : ground[1] + ground[3];
    const outdoorThresholdY = outdoorRooms.length
      ? Math.min(...outdoorRooms.map((r) => r.y))
      : ground[1] + ground[3] * 0.8;

    return { full, ground, upper, upperThresholdY, outdoorThresholdY };
  },

  _renderFloorplan3dWalls() {
    const rooms = this._getFloorplanRooms();
    if (!rooms.length) return "";

    const curZone = this._selectedFloorZone || "all";
    const bounds = this._getSvgZoneBounds();
    const activeVb =
      curZone === "main" || curZone === "outdoor"
        ? bounds.ground
        : curZone === "upper"
          ? bounds.upper
          : bounds.full;
    const [vbX, vbY, vbW, vbH] = activeVb;
    let upperShiftY = 0;
    const upperTrM = (this._floorplanSvg || "").match(/<g\b[^>]*id="plan-upper"[^>]*transform="translate\(\s*[-+\d.]+\s*,\s*([-+\d.]+)\s*\)"/);
    if (upperTrM) upperShiftY = parseFloat(upperTrM[1]) || 0;

    return rooms
      .map((r) => {
        const isHidden = (curZone === "main" && r.zone === "upper") ||
          (curZone === "upper" && r.zone !== "upper") ||
          (curZone === "outdoor" && r.zone !== "outdoor");
        const effY = r.zone === "upper" ? r.y + upperShiftY : r.y;
        const pctX = ((r.x - vbX) / vbW) * 100;
        const pctY = ((effY - vbY) / vbH) * 100;
        const pctW = (r.width / vbW) * 100;
        const pctH = (r.height / vbH) * 100;

        const presEid = `binary_sensor.otis_presence_${r.id.toLowerCase().replace(/[^a-z0-9_]/g, "_")}`;
        const presState = this._hass?.states?.[presEid];
        const isOccupied = presState?.state === "on";

        return `
          <div
            class="floorplan-3d-room-shell ${isOccupied ? "is-occupied" : ""}"
            data-room-id="${this._escapeHtml(r.id)}"
            data-zone="${this._escapeHtml(r.zone)}"
            data-x="${Number(r.x) || 0}"
            data-y="${Number(r.y) || 0}"
            data-w="${Number(r.width) || 0}"
            data-h="${Number(r.height) || 0}"
            style="${isHidden ? "display: none; " : ""}left: ${pctX.toFixed(3)}%; top: ${pctY.toFixed(3)}%; width: ${pctW.toFixed(3)}%; height: ${pctH.toFixed(3)}%;"
          >
            <div class="floorplan-3d-wall floorplan-3d-wall-north"></div>
            <div class="floorplan-3d-wall floorplan-3d-wall-south"></div>
            <div class="floorplan-3d-wall floorplan-3d-wall-west"></div>
            <div class="floorplan-3d-wall floorplan-3d-wall-east"></div>
          </div>
        `;
      })
      .join("");
  },

  _renderFloorplanLiveOverlays() {
    const showLights = this._fpLayerLights !== false;
    const showTemp = this._fpLayerTemp === true;
    const showPresence = this._fpLayerPresence !== false;
    const showCameras = this._fpLayerCameras !== false;
    if (!showLights && !showTemp && !showPresence && !showCameras) return "";

    const rooms = this._getFloorplanRooms(true);
    if (!rooms.length) return "";

    const curZone = this._selectedFloorZone || "all";
    const bounds = this._getSvgZoneBounds();
    const activeVb =
      curZone === "main" || curZone === "outdoor"
        ? bounds.ground
        : curZone === "upper"
          ? bounds.upper
          : bounds.full;
    const [vbX, vbY, vbW, vbH] = activeVb;
    let upperShiftY = 0;
    const upperTrM = (this._floorplanSvg || "").match(/<g\b[^>]*id="plan-upper"[^>]*transform="translate\(\s*[-+\d.]+\s*,\s*([-+\d.]+)\s*\)"/);
    if (upperTrM) upperShiftY = parseFloat(upperTrM[1]) || 0;
    const areasMap = this._capabilityMap?.areas || {};
    const states = this._hass?.states || {};

    return rooms
      .map((r) => {
        const isHidden =
          (curZone === "main" && r.zone === "upper") ||
          (curZone === "upper" && r.zone !== "upper") ||
          (curZone === "outdoor" && r.zone !== "outdoor");
        if (isHidden) return "";

        const effY = r.zone === "upper" ? r.y + upperShiftY : r.y;
        const pctX = ((r.x - vbX) / vbW) * 100;
        const pctY = ((effY - vbY) / vbH) * 100;
        const pctW = (r.width / vbW) * 100;
        const pctH = (r.height / vbH) * 100;

        const slug = r.id.toLowerCase().replace(/[^a-z0-9_]/g, "_");
        const areaInfo = areasMap[r.id] || areasMap[slug] || {};
        const areaEntities = Array.isArray(areaInfo.entities) ? areaInfo.entities : [];

        // 1. Lighting Glow
        let lightGlowHtml = "";
        if (showLights) {
          let onCount = 0;
          let maxBri = 0;
          for (const eid of areaEntities) {
            if (!String(eid).startsWith("light.")) continue;
            const st = states[eid];
            if (st && st.state === "on") {
              onCount += 1;
              const bri = Number(st.attributes?.brightness);
              maxBri = Math.max(maxBri, Number.isFinite(bri) ? bri / 255 : 0.75);
            }
          }
          if (onCount > 0) {
            const alpha = Math.min(0.42, 0.16 + maxBri * 0.22).toFixed(2);
            lightGlowHtml = `<div class="fp-overlay-light-glow" style="background: radial-gradient(circle at 50% 50%, rgba(251, 191, 36, ${alpha}) 0%, rgba(251, 191, 36, 0.04) 72%, transparent 100%);"></div>`;
          }
        }

        // 2. Temperature Heatmap
        let tempOverlayHtml = "";
        let tempBadgeHtml = "";
        if (showTemp) {
          let tempVal = null;
          let tempUnit = "°F";
          for (const eid of areaEntities) {
            const st = states[eid];
            if (!st) continue;
            if (String(eid).startsWith("climate.") && st.attributes?.current_temperature != null) {
              const v = Number(st.attributes.current_temperature);
              if (Number.isFinite(v)) {
                tempVal = v;
                tempUnit = this._hass?.config?.unit_system?.temperature || "°F";
                break;
              }
            }
            if (String(eid).startsWith("sensor.") && st.attributes?.device_class === "temperature") {
              const v = Number(st.state);
              if (Number.isFinite(v)) {
                tempVal = v;
                tempUnit = st.attributes?.unit_of_measurement || "°F";
                break;
              }
            }
          }
          if (tempVal !== null) {
            const tempF = String(tempUnit).includes("C") ? (tempVal * 9) / 5 + 32 : tempVal;
            const heatColor =
              tempF < 67
                ? "rgba(56, 189, 248, 0.22)"
                : tempF <= 72
                  ? "rgba(16, 185, 129, 0.2)"
                  : tempF <= 76
                    ? "rgba(245, 158, 11, 0.24)"
                    : "rgba(239, 68, 68, 0.28)";
            tempOverlayHtml = `<div class="fp-overlay-temp-wash" style="background: ${heatColor};"></div>`;
            tempBadgeHtml = `<span class="fp-overlay-pill fp-temp-pill">🌡️ ${Math.round(tempVal)}${this._escapeHtml(tempUnit)}</span>`;
          }
        }

        // 3. People / Pet Presence Badges
        let presenceBadgeHtml = "";
        if (showPresence) {
          const presSt = states[`binary_sensor.otis_presence_${slug}`];
          const personOn = presSt?.state === "on";
          const petOn = Boolean(presSt?.attributes?.pet_present);
          if (personOn || petOn) {
            const badgeText = personOn && petOn ? "👤🐾" : personOn ? "👤" : "🐾";
            const badgeTitle = personOn && petOn ? "Person & Pet Present" : personOn ? "Person Present" : "Pet Present";
            presenceBadgeHtml = `<span class="fp-overlay-pill fp-presence-pill" title="${badgeTitle}">${badgeText}</span>`;
          }
        }

        // 4. Camera Quick-Preview Badge
        let camBadgeHtml = "";
        if (showCameras && !this._editorActive) {
          const camEid = areaEntities.find((eid) => String(eid).startsWith("camera.") && states[eid]);
          if (camEid) {
            const camName = states[camEid]?.attributes?.friendly_name || camEid;
            camBadgeHtml = `<button type="button" class="fp-overlay-pill fp-cam-pill btn-fp-cam-preview" data-camera-id="${this._escapeHtml(camEid)}" title="Preview ${this._escapeHtml(camName)}">📷</button>`;
          }
        }

        if (!lightGlowHtml && !tempOverlayHtml && !tempBadgeHtml && !presenceBadgeHtml && !camBadgeHtml) {
          return "";
        }

        return `
          <div class="fp-room-overlay-cell" style="left: ${pctX.toFixed(3)}%; top: ${pctY.toFixed(3)}%; width: ${pctW.toFixed(3)}%; height: ${pctH.toFixed(3)}%;">
            ${lightGlowHtml}
            ${tempOverlayHtml}
            ${tempBadgeHtml || presenceBadgeHtml || camBadgeHtml
              ? `<div class="fp-overlay-badges">${presenceBadgeHtml}${tempBadgeHtml}${camBadgeHtml}</div>`
              : ""}
          </div>
        `;
      })
      .join("");
  },

  _renderCameraPreviewPopover() {
    const camEid = this._fpCameraPreviewEid;
    if (!camEid) return "";
    const st = this._hass?.states?.[camEid];
    const name = st?.attributes?.friendly_name || camEid;
    const state = st?.state || "unknown";
    const pic = st?.attributes?.entity_picture || "";
    const ts = this._fpCameraPreviewTs || Date.now();
    const imgSrc = pic ? `${pic}${pic.includes("?") ? "&" : "?"}_t=${ts}` : "";

    return `
      <div class="fp-camera-popover" id="fp-camera-popover">
        <div class="fp-camera-popover-header">
          <div style="display: flex; align-items: center; gap: 6px; min-width: 0;">
            <span>📷</span>
            <strong style="font-size: 0.82rem; color: var(--otis-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${this._escapeHtml(name)}</strong>
            <span style="font-size: 0.66rem; padding: 1px 6px; border-radius: 999px; background: rgba(56,189,248,0.18); color: var(--otis-primary); text-transform: uppercase;">${this._escapeHtml(state)}</span>
          </div>
          <div style="display: flex; align-items: center; gap: 4px;">
            <button type="button" class="btn-toolbar" id="btn-fp-cam-refresh" style="padding: 2px 7px; font-size: 0.7rem;" title="Refresh snapshot">🔄</button>
            <button type="button" class="btn-toolbar" id="btn-fp-cam-more-info" data-camera-id="${this._escapeHtml(camEid)}" style="padding: 2px 8px; font-size: 0.7rem;" title="Open Full Live Stream">🔍 Stream</button>
            <button type="button" class="btn-toolbar" id="btn-fp-cam-close" style="padding: 2px 7px; font-size: 0.7rem;" title="Close preview">✕</button>
          </div>
        </div>
        <div class="fp-camera-popover-body">
          ${imgSrc
            ? `<img src="${this._escapeHtml(imgSrc)}" alt="${this._escapeHtml(name)}" style="width: 100%; height: auto; max-height: 220px; object-fit: cover; border-radius: 8px; display: block;" />`
            : `<div style="padding: 24px; text-align: center; font-size: 0.76rem; color: var(--otis-text-muted);">No live snapshot available for ${this._escapeHtml(name)}</div>`}
        </div>
      </div>
    `;
  },

  _renderRoomInspector() {
    const rid = this._selectedEditorRoomId;
    if (!rid) return "";
    const area = this._capabilityMap?.areas?.[rid] || { name: rid };
    const allAreas = Object.entries(this._capabilityMap?.areas || {}).map(([id, a]) => ({
      id,
      name: a.name || id,
    }));
    const posStyle = (this._inspectorX !== undefined && this._inspectorY !== undefined)
      ? `left: ${this._inspectorX}px; top: ${this._inspectorY}px; right: auto; bottom: auto;`
      : "";
    return `
      <div class="room-inspector-card" id="room-inspector" style="${posStyle}">
        <div class="inspector-drag-handle" id="inspector-header">
          <strong style="color: var(--otis-primary); font-size: 0.82rem; display: flex; align-items: center; gap: 4px;">
            <span>📐</span><span>Area Boundary Editor</span>
            <span style="font-size: 0.65rem; color: var(--otis-text-muted); font-weight: normal; margin-left: 4px;">(drag to move)</span>
          </strong>
          <button type="button" class="btn-toolbar" id="btn-close-inspector" style="padding: 2px 6px; font-size: 0.72rem;">✕</button>
        </div>
        <div style="display: flex; flex-direction: column; gap: 4px;">
          <label style="font-size: 0.7rem; color: var(--otis-text-muted);">Bind to HA Area Registry:</label>
          <select id="editor-area-select" style="background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 6px; padding: 4px 6px; font-size: 0.76rem;">
            ${allAreas.map(a => `<option value="${this._escapeHtml(a.id)}" ${a.id === rid ? "selected" : ""}>${this._escapeHtml(a.name)} (${this._escapeHtml(a.id)})</option>`).join("")}
          </select>
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 6px;">
          <div>
            <label style="font-size: 0.68rem; color: var(--otis-text-muted);">X Coord:</label>
            <input type="number" id="inspector-room-x" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 3px 6px; font-size: 0.74rem;" />
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--otis-text-muted);">Y Coord:</label>
            <input type="number" id="inspector-room-y" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 3px 6px; font-size: 0.74rem;" />
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--otis-text-muted);">Width:</label>
            <input type="number" id="inspector-room-w" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 3px 6px; font-size: 0.74rem;" />
          </div>
          <div>
            <label style="font-size: 0.68rem; color: var(--otis-text-muted);">Height:</label>
            <input type="number" id="inspector-room-h" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 3px 6px; font-size: 0.74rem;" />
          </div>
        </div>
        <div style="display: flex; flex-direction: column; gap: 4px; margin-top: 4px;">
          <label style="font-size: 0.68rem; color: var(--otis-text-muted);">Room Label:</label>
          <input type="text" id="inspector-room-name" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 4px 6px; font-size: 0.74rem;" />
        </div>
        <div style="display: flex; flex-direction: column; gap: 4px;">
          <label style="font-size: 0.68rem; color: var(--otis-text-muted);">Sub-Labels (one per line, clear to remove):</label>
          <textarea id="inspector-room-subzones" rows="3" placeholder="e.g. Fitness Zone&#10;Leave empty to remove all sub-labels" style="width: 100%; box-sizing: border-box; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); border-radius: 4px; padding: 4px 6px; font-size: 0.72rem; resize: vertical; font-family: inherit;"></textarea>
        </div>
        <div style="display: flex; gap: 6px; margin-top: 6px;">
          <button type="button" class="btn-modal-primary" id="btn-apply-inspector-dim" style="flex: 1; padding: 5px 8px; font-size: 0.74rem;">
            ✓ Update Room
          </button>
          <button type="button" class="btn-toolbar" id="btn-delete-inspector-room" style="background: rgba(239, 68, 68, 0.15); color: #ef4444; border: 1px solid rgba(239, 68, 68, 0.35); padding: 5px 10px; font-size: 0.74rem; border-radius: 6px; cursor: pointer; display: flex; align-items: center; gap: 4px;">
            <span>🗑️</span><span>Delete Room</span>
          </button>
        </div>
      </div>
    `;
  },

  _projectToIso(x, y) {
    const bounds = this._getSvgZoneBounds();
    const originX = 650.0;
    const originY = 640.0;
    const scale = 0.58;
    const cx = bounds.full[2] / 2.0;
    const cy = bounds.ground[1] + bounds.ground[3] / 2.0;
    const cos30 = 0.866025;
    const sin30 = 0.500000;
    const upperY = bounds.upperThresholdY;
    const isUpper = Number.isFinite(upperY) && y >= upperY;
    const yLoc = isUpper ? y - upperY : y;
    const z = isUpper ? 320.0 : (y >= bounds.outdoorThresholdY ? -6.0 : 0.0);
    const dx = (x - cx) * scale;
    const dy = (yLoc - cy) * scale;
    const ix = originX + (dx - dy) * cos30;
    const iy = originY + (dx + dy) * sin30 - z;
    return { x: Math.round(ix * 10) / 10, y: Math.round(iy * 10) / 10, isUpper };
  },

  _renderFloorplanPins() {
    const rawBadges = this._capabilityMap?.floorplan?.custom_layout?.badges || [];
    const badgesMap = {};
    rawBadges.forEach((b) => {
      if (!b || !b.entity_id) return;
      if (b.delete || b.deleted) {
        delete badgesMap[b.entity_id];
      } else {
        badgesMap[b.entity_id] = { ...b };
      }
    });
    Object.entries(this._dirtyBadges || {}).forEach(([eid, b]) => {
      if (b.delete) delete badgesMap[eid];
      else badgesMap[eid] = { ...badgesMap[eid], ...b };
    });

    const badges = Object.values(badgesMap);
    if (!badges.length) return "";

    return `
      <div class="floorplan-pins-overlay" id="floorplan-pins-overlay">
        ${badges
        .map((b) => {
          const eid = b.entity_id;
          const stateObj = this._hass?.states?.[eid];
          const name = stateObj?.attributes?.friendly_name || eid;
          const state = stateObj?.state || "unknown";
          const isActive = this._isPinEntityActive(stateObj);
          const activeColor = this._getPinActiveColor(eid);
          const pinColor = isActive ? activeColor : "#94a3b8";
          const bx = parseFloat(b.x || 300);
          const by = parseFloat(b.y || 300);
          const isoPt = this._projectToIso(bx, by);

          return `
              <div
                class="floorplan-device-pin ${isActive ? "is-active" : ""} ${this._editorActive ? "is-draggable" : ""}"
                data-entity-id="${this._escapeHtml(eid)}"
                data-x="${Number(bx) || 0}"
                data-y="${Number(by) || 0}"
                data-iso-x="${Number(isoPt.x) || 0}"
                data-iso-y="${Number(isoPt.y) || 0}"
                data-is-upper="${isoPt.isUpper ? "1" : "0"}"
                title="${this._escapeHtml(name)}: ${this._escapeHtml(state)}"
                style="display: none; top: 0px; left: 0px; --paper-item-icon-color: ${this._safeCssColor(pinColor)}; --paper-item-icon-active-color: ${this._safeCssColor(activeColor)}; --state-icon-color: ${this._safeCssColor(pinColor)}; --state-icon-active-color: ${this._safeCssColor(activeColor)}; color: ${this._safeCssColor(pinColor)};"
              >
                <ha-state-icon style="color: ${this._safeCssColor(pinColor)}; --paper-item-icon-color: ${this._safeCssColor(pinColor)}; --state-icon-color: ${this._safeCssColor(pinColor)};"></ha-state-icon>
              </div>
            `;
        })
        .join("")}
      </div>
    `;
  },

};
