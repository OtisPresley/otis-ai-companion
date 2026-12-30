/** Tab renderers (Suggestions, Chat, Capabilities, Media Studio, Vision) for OtisCompanionCard. */
export const tabsMixin = {
  _formatSuggestionDescription(rawText) {
    const text = String(rawText || "").trim();
    if (!text) return "";
    const applyInline = (escaped) =>
      escaped
        .replace(/`([^`\n]+)`/g, '<code class="otis-inline-code">$1</code>')
        .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");

    const lines = text.split(/\r?\n/);
    const blocks = [];
    let bulletItems = [];
    const flushBullets = () => {
      if (bulletItems.length > 0) {
        blocks.push(
          `<ul class="suggestion-bullets">${bulletItems.map((li) => `<li>${li}</li>`).join("")}</ul>`
        );
        bulletItems = [];
      }
    };
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) {
        flushBullets();
        continue;
      }
      const bulletMatch = line.match(/^(?:[-•*]|\d+\.)\s+(.+)$/);
      if (bulletMatch) {
        bulletItems.push(applyInline(this._escapeHtml(bulletMatch[1])));
      } else {
        flushBullets();
        blocks.push(`<p class="suggestion-para">${applyInline(this._escapeHtml(line))}</p>`);
      }
    }
    flushBullets();

    if (blocks.length > 1 && text.length > 320) {
      return `${blocks[0]}<details class="suggestion-more"><summary>Show full details</summary>${blocks.slice(1).join("")}</details>`;
    }
    return blocks.join("");
  },

  _formatLlmModelMeta(model) {
    if (!model || typeof model !== "object") return "";
    const parts = [];
    if (model.is_free) {
      parts.push("Free");
    } else if (Number.isFinite(Number(model.prompt_price_per_m)) && Number(model.prompt_price_per_m) > 0) {
      const p = Number(model.prompt_price_per_m);
      parts.push(`$${p < 1 ? p.toFixed(2) : p.toFixed(1)}/M`);
    }
    if (Number.isFinite(Number(model.context_length)) && Number(model.context_length) > 0) {
      const ctx = Number(model.context_length);
      parts.push(ctx >= 1000000 ? `${(ctx / 1000000).toFixed(1)}M ctx` : `${Math.round(ctx / 1000)}k ctx`);
    }
    if (model.tier === "fast") parts.push("Fast");
    else if (model.tier === "reasoning") parts.push("Reasoning");
    return parts.join(" · ");
  },

  _renderLlmRecommendationBody(s) {
    const p = s?.action_payload || {};
    const curModel = String(p.current_model || "").trim();
    const recModel = String(p.recommended_model || p.model || "").trim();
    const alts = Array.isArray(p.alternatives) ? p.alternatives.filter((a) => a && (a.id || typeof a === "string")) : [];
    const totalCalls = Number(p.total_calls || 0);
    const errCount = Number(p.error_count || 0);
    const failPct = Number(p.fail_rate_pct || (totalCalls > 0 ? Math.round((errCount / totalCalls) * 100) : 0));
    const avgLat = Number(p.avg_latency_s || 0);
    const srcLabel = String(p.discovery_source_label || "").trim();
    const totalAvail = Number(p.total_available_models || 0);
    const adviceText = String(p.advice || p.reason || s?.description || "").trim();
    const lastError = String(p.last_error || "").trim();
    const hwMetrics = p.metrics && typeof p.metrics === "object" ? p.metrics : null;

    const metricPills = [];
    if (errCount > 0) {
      metricPills.push(`<span class="llm-metric-pill is-warn">⚠️ ${failPct}% errors (${errCount}/${totalCalls})</span>`);
    }
    if (avgLat > 0) {
      metricPills.push(`<span class="llm-metric-pill">⏱️ ${avgLat.toFixed(1)}s avg</span>`);
    }
    if (hwMetrics && Number(hwMetrics.avg_tokens_per_sec) > 0) {
      metricPills.push(`<span class="llm-metric-pill">⚡ ${Number(hwMetrics.avg_tokens_per_sec).toFixed(1)} tok/s</span>`);
    }
    if (srcLabel) {
      const countNote = totalAvail > 0 ? ` · ${totalAvail} live` : "";
      metricPills.push(`<span class="llm-metric-pill is-source">🔎 ${this._escapeHtml(srcLabel)}${countNote}</span>`);
    }
    if (p.recommended_verified) {
      const latNote = Number.isFinite(Number(p.recommended_latency_ms)) && Number(p.recommended_latency_ms) > 0
        ? ` · ${Math.round(Number(p.recommended_latency_ms))}ms`
        : "";
      metricPills.push(`<span class="llm-metric-pill" style="background: rgba(74, 222, 128, 0.14); color: #4ade80; border-color: rgba(74, 222, 128, 0.35); font-weight: 600;">✓ Verified Live${latNote}</span>`);
    }

    const compareHtml =
      curModel || recModel
        ? `<div class="llm-rec-compare">
            <div class="llm-model-pill is-current">
              <span class="llm-pill-label">Current</span>
              <code class="llm-pill-value">${this._escapeHtml(curModel || "Not set")}</code>
            </div>
            ${recModel
              ? `<span class="llm-rec-arrow">→</span>
                 <div class="llm-model-pill is-recommended">
                   <span class="llm-pill-label">Recommended</span>
                   <code class="llm-pill-value">${this._escapeHtml(recModel)}</code>
                   <button type="button" class="btn-copy-model-id" data-model-id="${this._escapeHtml(recModel)}" title="Copy model ID">📋 Copy</button>
                 </div>`
              : ""}
          </div>`
        : "";

    const altsHtml =
      alts.length > 0
        ? `<div class="llm-alt-row">
            <span class="llm-alt-label">Live alternatives:</span>
            <div class="llm-alt-chips">
              ${alts
                .map((alt) => {
                  const id = typeof alt === "string" ? alt : String(alt.id || "");
                  const meta = typeof alt === "object" ? this._formatLlmModelMeta(alt) : "";
                  return `<button type="button" class="llm-alt-chip" data-model-id="${this._escapeHtml(id)}" title="Click to copy ${this._escapeHtml(id)}">
                    <span>${this._escapeHtml(id)}</span>
                    ${meta ? `<span class="llm-alt-meta">${this._escapeHtml(meta)}</span>` : ""}
                  </button>`;
                })
                .join("")}
            </div>
          </div>`
        : "";

    return `
      <div class="llm-rec-body">
        ${compareHtml}
        ${metricPills.length > 0 ? `<div class="llm-rec-metrics">${metricPills.join("")}</div>` : ""}
        ${adviceText ? `<div class="llm-rec-advice">${this._formatSuggestionDescription(adviceText)}</div>` : ""}
        ${altsHtml}
        ${lastError ? `<details class="suggestion-more"><summary>Last error detail</summary><code class="llm-error-code">${this._escapeHtml(lastError)}</code></details>` : ""}
      </div>
    `;
  },

  _renderSuggestionsTab(visibleSuggestions) {
    const showIgnored = Boolean(
      this._localShowIgnored ||
      this._config.show_ignored ||
      this._userRules?.show_ignored_recommendations
    );
    const activeIgnored = (this._suggestions || []).filter((s) => this._dismissedIds.has(s.id));
    const ignoredCount = activeIgnored.length;
    const poolForCounts = (this._suggestions || []).filter((s) => showIgnored || !this._dismissedIds.has(s.id));
    const categories = [
      { key: "all", label: "All" },
      { key: "ai", label: "🤖 AI & Perf" },
      { key: "presence", label: "👥 People & Pets" },
      { key: "migration", label: "🚀 Migrations" },
      { key: "news", label: "📰 Official News" },
      { key: "habits", label: "Habits & Routines" },
      { key: "lighting", label: "Lighting & Auto" },
      { key: "media", label: "Media" },
      { key: "security", label: "Security" },
      { key: "energy", label: "Energy" },
      { key: "mesh", label: "Mesh & Zigbee" },
      { key: "dashboard", label: "Dashboards" },
      { key: "cleanup", label: "Cleanup" },
      { key: "system", label: "System" },
    ];
    return `
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; flex-wrap: wrap;">
        <div class="category-pills" style="margin-bottom: 0;">
          ${categories
        .map(
          (c) => {
            const cnt = poolForCounts.filter((item) => this._matchesCategoryFilter(item, c.key)).length;
            const isEmpty = c.key !== "all" && cnt === 0;
            return `
            <button type="button" class="category-pill ${this._selectedCategory === c.key ? "active" : ""} ${isEmpty ? "is-empty" : ""}" data-category-pill="${c.key}">
              ${c.label}${cnt > 0 ? ` <span class="pill-count">${cnt}</span>` : ""}
            </button>
          `;
          }
        )
        .join("")}
        </div>
        ${this._dismissedIds && this._dismissedIds.size > 0
        ? `
          <div style="display: flex; align-items: center; gap: 6px; margin-left: auto;">
            <button type="button" class="btn-subtle-toggle ${showIgnored ? "active" : ""}" id="btn-toggle-show-ignored" title="${showIgnored ? "Hide dismissed suggestions" : "Show dismissed suggestions"}">
              ${showIgnored ? "👁️ Hide Ignored" : `👁️ Show Ignored (${ignoredCount})`}
            </button>
            <button type="button" class="btn-subtle-toggle" id="btn-reset-ignored" title="Restore all ignored suggestions">
              ↺ Reset
            </button>
          </div>
        `
        : ""
      }
      </div>
      ${this._selectedCategory === "presence" ? this._renderPeopleTrainingSummaryBanner() : ""}
      <div class="suggestions-list">
        ${this._loadingSuggestions
        ? `<div class="empty-state"><div class="spinner" style="margin: 0 auto 8px auto; width: 20px; height: 20px;"></div>Analyzing home capabilities...</div>`
        : visibleSuggestions.length === 0
          ? `<div class="empty-state"><div class="empty-icon">✨</div>${this._selectedCategory === "all"
            ? "Your smart home is running optimally! No proactive recommendations right now."
            : `No active recommendations in the "${this._selectedCategory}" category.`
          }</div>`
          : visibleSuggestions
            .map((s) => {
              const isApplying = this._applyingIds.has(s.id);
              const btnLabel = this._getActionLabel(s.action_type);
              const isDismissed = this._dismissedIds.has(s.id);
              const isLlmRec =
                (s.action_type === "configure_agent" &&
                  (s.action_payload?.domain || s.action_payload?.current_model || s.action_payload?.recommended_model)) ||
                s.action_type === "switch_local_llm_model";
              const prioKey = String(s.priority || "medium").toLowerCase();
              return `
                    <div class="suggestion-card priority-${this._escapeHtml(prioKey)} ${isDismissed ? "is-ignored" : ""}" data-id="${this._escapeHtml(s.id)}">
                      <div class="suggestion-top">
                        <div class="suggestion-badge-group">
                          <span class="badge-category">${this._escapeHtml(s.category || "automation")}</span>
                          <span class="badge-priority ${this._escapeHtml(prioKey)}">${this._escapeHtml(s.priority || "medium")}</span>
                          ${isDismissed ? `<span class="badge-priority ignored">Ignored</span>` : ""}
                        </div>
                        ${isDismissed
                  ? `<button type="button" class="dismiss-btn" data-restore="${this._escapeHtml(s.id)}" title="Restore recommendation">↺</button>`
                  : `<button type="button" class="dismiss-btn" data-session-dismiss="${this._escapeHtml(s.id)}" title="Dismiss card from feed">✕</button>`
                }
                      </div>
                      <div class="suggestion-title">${this._escapeHtml(s.title || "")}</div>
                      ${isLlmRec
                        ? this._renderLlmRecommendationBody(s)
                        : `<div class="suggestion-desc">${this._formatSuggestionDescription(s.description || "")}</div>`
                      }
                      ${s.action_type === "confirm_person_identity" || s.action_type === "confirm_room_transition" ? this._renderTrainingVerificationMedia(s) : ""}
                      <div class="suggestion-actions">
                        ${s.action_type === "commission_device_picker" && Array.isArray(s.action_payload?.unassigned_devices)
                  ? `
                          <div style="display: flex; flex-direction: column; gap: 8px; width: 100%;">
                            ${s.action_payload.unassigned_devices
                              .map(
                                (dev) => `
                              <div style="display: flex; flex-direction: column; gap: 5px; padding: 8px 10px; border-radius: 8px; background: rgba(0,0,0,0.22); border: 1px solid rgba(255,255,255,0.06);">
                                <span style="font-size: 0.76rem; font-weight: 700; color: var(--otis-text);">📦 ${this._escapeHtml(dev.name || dev.device_id)}</span>
                                <div style="display: flex; flex-wrap: wrap; gap: 5px;">
                                  ${(s.action_payload.available_areas || [])
                                    .map(
                                      (area) => `
                                    <button type="button" class="subview-chip btn-inline-assign-device" data-device-id="${this._escapeHtml(dev.device_id)}" data-area-id="${this._escapeHtml(area.id)}" data-area-name="${this._escapeHtml(area.name)}" data-device-name="${this._escapeHtml(dev.name || dev.device_id)}" style="padding: 3px 8px; font-size: 0.7rem;">
                                      + ${this._escapeHtml(area.name)}
                                    </button>
                                  `
                                    )
                                    .join("")}
                                </div>
                              </div>
                            `
                              )
                              .join("")}
                          </div>
                        `
                  : s.action_type === "sentinel_alert_actions"
                  ? `
                          <div style="display: flex; gap: 8px; flex-wrap: wrap; width: 100%;">
                            ${isDismissed
                    ? `<button type="button" class="btn-toolbar btn-restore" data-restore="${this._escapeHtml(s.id)}">↺ Restore Alert</button>`
                    : `
                                <button type="button" class="btn-toolbar btn-ignore-alert" data-ignore-id="${this._escapeHtml(s.id)}" style="padding: 6px 12px; font-size: 0.76rem;">
                                  ${this._escapeHtml(s.action_payload?.dismiss_single_label || "Ignore this alert")}
                                </button>
                                <button type="button" class="btn-toolbar btn-ignore-category" data-ignore-cat="${this._escapeHtml(s.action_payload?.category || s.anomaly_type || 'battery')}" style="padding: 6px 12px; font-size: 0.76rem; color: var(--otis-primary); border-color: var(--otis-primary);">
                                  ${this._escapeHtml(s.action_payload?.dismiss_category_label || "Ignore all alerts in this category")}
                                </button>
                              `
                  }
                          </div>
                        `
                  : s.action_type === "confirm_person_identity" && Array.isArray(s.action_payload?.candidates) && s.action_payload.candidates.length > 0
                    ? `
                          <div style="display: flex; flex-direction: column; gap: 8px; width: 100%;">
                            <div style="font-size: 0.73rem; font-weight: 600; color: var(--otis-primary);">Tap who entered ${this._escapeHtml(s.action_payload.area_name || s.action_payload.area || "this room")}:</div>
                            <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center;">
                              ${s.action_payload.candidates.map((cand) => {
                      const cIcon = cand.entity_type === "pet" ? "🐾" : (cand.entity_type === "guest" ? "👥" : "👤");
                      return `
                                  <button type="button" class="apply-btn btn-verify-room-candidate" data-suggestion-id="${this._escapeHtml(s.id)}" data-person-id="${this._escapeHtml(cand.person_id)}" data-person-label="${this._escapeHtml(cand.label)}" data-area="${this._escapeHtml(s.action_payload.area || "")}" data-area-name="${this._escapeHtml(s.action_payload.area_name || "")}" style="padding: 5px 11px; font-size: 0.75rem;">
                                    ${cIcon} ${this._escapeHtml(cand.label)} (${Math.round((cand.confidence || 0.5) * 100)}%)
                                  </button>
                                `;
                    }).join("")}
                              <button type="button" class="btn-toolbar btn-verify-room-candidate" data-suggestion-id="${this._escapeHtml(s.id)}" data-person-id="unknown_person" data-person-label="Unknown Person" data-area="${this._escapeHtml(s.action_payload.area || "")}" data-area-name="${this._escapeHtml(s.action_payload.area_name || "")}" title="Log as an unknown visitor, delivery person, or passerby" style="padding: 5px 10px; font-size: 0.74rem; background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.45); color: #fbbf24; border-radius: 6px; cursor: pointer;">
                                🕵️ Unknown Person
                              </button>
                              <button type="button" class="btn-toolbar btn-verify-room-candidate" data-suggestion-id="${this._escapeHtml(s.id)}" data-person-id="unknown_animal" data-person-label="Unknown Animal" data-area="${this._escapeHtml(s.action_payload.area || "")}" data-area-name="${this._escapeHtml(s.action_payload.area_name || "")}" title="Log as wildlife or a non-household animal" style="padding: 5px 10px; font-size: 0.74rem; background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.45); color: #34d399; border-radius: 6px; cursor: pointer;">
                                🦊 Unknown Animal
                              </button>
                              <button type="button" class="btn-toolbar btn-verify-room-candidate" data-suggestion-id="${this._escapeHtml(s.id)}" data-person-id="not_person_pet" data-person-label="Not Person/Pet" data-area="${this._escapeHtml(s.action_payload.area || "")}" data-area-name="${this._escapeHtml(s.action_payload.area_name || "")}" title="Mark as false positive (wind, shadows, foliage, or object)" style="padding: 5px 10px; font-size: 0.74rem; background: rgba(239, 68, 68, 0.14); border: 1px solid rgba(239, 68, 68, 0.45); color: #f87171; border-radius: 6px; cursor: pointer;">
                                🚫 Not Person/Pet
                              </button>
                              ${isDismissed
                      ? `<button type="button" class="btn-restore" data-restore="${this._escapeHtml(s.id)}">↺ Restore</button>`
                      : `<button type="button" class="btn-dismiss-card" data-dismiss="${this._escapeHtml(s.id)}" title="Dismiss this room prompt">Ignore</button>`
                    }
                            </div>
                          </div>
                        `
                    : s.action_type === "confirm_room_transition" && Array.isArray(s.action_payload?.candidate_rooms) && s.action_payload.candidate_rooms.length > 0
                      ? `
                          <div style="display: flex; flex-direction: column; gap: 8px; width: 100%;">
                            <div style="font-size: 0.73rem; font-weight: 600; color: var(--otis-primary);">${s.action_payload.direction === "leaving" ? `Select which room the ${this._escapeHtml(s.action_payload.subject || "person")} went to from ${this._escapeHtml(s.action_payload.from_area_name || s.action_payload.from_area || "this area")}:` : `Select which room the ${this._escapeHtml(s.action_payload.subject || "person")} came from into ${this._escapeHtml(s.action_payload.from_area_name || s.action_payload.from_area || "this area")}:`}</div>
                            <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center;">
                              ${s.action_payload.candidate_rooms.map((rm) => `
                                <button type="button" class="apply-btn btn-confirm-room-transition" data-suggestion-id="${this._escapeHtml(s.id)}" data-to-area="${this._escapeHtml(rm.area_id)}" data-to-area-name="${this._escapeHtml(rm.area_name || rm.area_id)}" style="padding: 5px 11px; font-size: 0.75rem;">
                                  🚪 ${this._escapeHtml(rm.area_name || rm.area_id)}
                                </button>
                              `).join("")}
                              <button type="button" class="btn-toolbar btn-confirm-room-transition" data-suggestion-id="${this._escapeHtml(s.id)}" data-to-area="__other__" data-to-area-name="Other / Exterior" style="padding: 5px 10px; font-size: 0.73rem;" title="Came from or went to another room or outdoors">
                                🤷 Other / Exterior
                              </button>
                              <button type="button" class="btn-toolbar btn-confirm-room-transition" data-suggestion-id="${this._escapeHtml(s.id)}" data-to-area="__not_a_person__" data-to-area-name="Not a Person" style="padding: 5px 10px; font-size: 0.73rem; border-color: rgba(239, 68, 68, 0.45); color: #fca5a5;" title="False detection or no person visible">
                                🚫 Not a Person
                              </button>
                              ${isDismissed
                        ? `<button type="button" class="btn-restore" data-restore="${this._escapeHtml(s.id)}">↺ Restore</button>`
                        : `<button type="button" class="btn-dismiss-card" data-dismiss="${this._escapeHtml(s.id)}" title="Dismiss this room transition prompt">Ignore</button>`
                      }
                            </div>
                          </div>
                        `
                      : s.action_type === "github_report_issue"
                        ? `
                          <div style="display: flex; gap: 8px; flex-wrap: wrap; width: 100%;">
                            <button type="button" class="apply-btn btn-report-github" data-suggestion-id="${this._escapeHtml(s.id)}" style="padding: 5px 12px; font-size: 0.76rem; background: linear-gradient(135deg, #1f2937 0%, #0284c7 100%); color: #fff; border: 1px solid rgba(255,255,255,0.2);">
                              🚀 Report to GitHub
                            </button>
                            ${isDismissed
                          ? `<button type="button" class="btn-restore" data-restore="${this._escapeHtml(s.id)}">↺ Restore</button>`
                          : `<button type="button" class="btn-dismiss-card" data-dismiss="${this._escapeHtml(s.id)}" title="Ignore this error">Ignore</button>`
                        }
                          </div>
                        `
                        : s.action_type === "tracked_github_issue"
                          ? `
                          <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center; width: 100%;">
                            <a href="${this._escapeHtml(s.action_payload?.issue_url || '#')}" target="_blank" rel="noopener noreferrer" class="apply-btn" style="text-decoration: none; display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; font-size: 0.76rem; background: rgba(14, 165, 233, 0.15); border: 1px solid var(--otis-primary); color: #38bdf8;">
                              🔗 View on GitHub ↗
                            </a>
                            <button type="button" class="btn-toolbar btn-dismiss-tracked-issue" data-track-id="${this._escapeHtml(s.action_payload?.track_id || '')}" style="padding: 5px 10px; font-size: 0.74rem;">
                              ✕ Dismiss Tracking
                            </button>
                          </div>
                        `
                          : s.action_type === "dismiss_self_healing_alert"
                            ? `
                          <div style="display: flex; gap: 8px; width: 100%;">
                            <button type="button" class="btn-dismiss-card" data-dismiss="${this._escapeHtml(s.id)}">Acknowledge</button>
                          </div>
                        `
                            : `
                          ${s.action_type === "configure_agent" && s.action_payload?.domain
                              ? `<a href="/config/integrations/integration/${this._escapeHtml(encodeURIComponent(s.action_payload.domain))}" target="_blank" rel="noopener noreferrer" class="apply-btn" style="text-decoration: none;" title="Open integration settings directly in Home Assistant">🔗 Open Integration Settings ↗</a>
                                 <button type="button" class="btn-toolbar btn-run-agent-test" style="padding: 6px 12px; font-size: 0.76rem;" title="Run live conversation agent diagnostics">🧪 Test Agents</button>
                                 <button type="button" class="btn-toolbar" data-apply="${this._escapeHtml(s.id)}" style="padding: 6px 12px; font-size: 0.76rem;" title="Open AI Failover Redundancy Guide">📚 Failover Guide</button>`
                              : `<button type="button" class="apply-btn" data-apply="${this._escapeHtml(s.id)}" ${isApplying ? "disabled" : ""}>
                                   ${isApplying ? `<div class="spinner"></div> Applying...` : this._escapeHtml(btnLabel)}
                                 </button>`
                            }
                          ${this._hasReviewableCode(s)
                              ? `<button type="button" class="btn-toolbar btn-review-suggestion" data-review="${this._escapeHtml(s.id)}" style="padding: 6px 12px; font-size: 0.76rem;" title="Review the automation, script, or blueprint YAML before applying">👁️ Review</button>`
                              : ""
                            }
                          ${isDismissed
                              ? `<button type="button" class="btn-restore" data-restore="${this._escapeHtml(s.id)}" title="Restore to active recommendations">↺ Restore</button>`
                              : `<button type="button" class="btn-dismiss-card" data-dismiss="${this._escapeHtml(s.id)}" title="Ignore this recommendation">Ignore this</button>`
                            }
                          ${s.action_type === "load_shed" && Array.isArray(s.action_payload?.candidates) && s.action_payload.candidates.length > 0
                              ? `<div style="display: flex; gap: 6px; flex-wrap: wrap; width: 100%; margin-top: 6px; padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.14);">
                                  <span style="font-size: 0.70rem; color: var(--otis-text-muted); align-self: center;">Exclude from shedding:</span>
                                  ${s.action_payload.candidates.map((c) => `
                                    <button type="button" class="btn-toolbar btn-exclude-shed-load" data-entity-id="${this._escapeHtml(c.entity_id)}" data-entity-name="${this._escapeHtml(c.name || c.entity_id)}" style="padding: 3px 8px; font-size: 0.70rem; color: #cbd5e1;" title="Never recommend shedding ${this._escapeHtml(c.name || c.entity_id)}">
                                      🚫 ${this._escapeHtml(c.name || c.entity_id)}
                                    </button>
                                  `).join("")}
                                </div>`
                              : ""
                            }
                        `
                }
                      </div>
                    </div>
                  `;
            })
            .join("")
      }
      </div>
    `;
  },

  _renderChatActionButtons(m) {
    if (m.sender !== "otis" || m.isError) return "";
    const txt = m.text || "";
    const hasRemovedYaml = txt.includes("Removed draft YAML block");
    const hasYamlBlock = /```yaml[\s\S]*?```/i.test(txt);
    const hasConfirmPrompt =
      /Say\s+(?:['"`*]+)?yes(?:['"`*]+)?\s+or\s+(?:['"`*]+)?(?:apply|confirm)(?:['"`*]+)?/i.test(txt) ||
      txt.includes("Would you like me to deploy and enable") ||
      txt.includes("Would you like me to create and enable");
    if (hasRemovedYaml) return "";
    if (
      hasYamlBlock && (
        txt.includes("Would you like me to update and deploy this blueprint") ||
        txt.includes("Would you like me to update this blueprint") ||
        txt.includes("Would you like me to create this blueprint") ||
        (txt.toLowerCase().includes("blueprint") && hasConfirmPrompt)
      )
    ) {
      return `
        <div class="chat-macro-actions">
          <button type="button" class="macro-action-btn confirm" data-chip="apply">🚀 Deploy & Update Blueprint</button>
          <button type="button" class="macro-action-btn cancel" data-chip="cancel">✕ Cancel</button>
        </div>
      `;
    }
    if (
      hasYamlBlock && (
        txt.includes("Would you like me to create and enable this automation") ||
        txt.includes("Would you like me to deploy and enable") ||
        ((txt.toLowerCase().includes("automation") || /```yaml[\s\S]*?(?:trigger|triggers):[\s\S]*?(?:action|actions):/i.test(txt)) && hasConfirmPrompt)
      )
    ) {
      return `
        <div class="chat-macro-actions">
          <button type="button" class="macro-action-btn confirm" data-chip="apply">🚀 Deploy & Enable Automation</button>
          <button type="button" class="macro-action-btn cancel" data-chip="cancel">✕ Cancel</button>
        </div>
      `;
    }
    if (
      hasYamlBlock && (
        txt.includes("Would you like me to create this script") ||
        (txt.toLowerCase().includes("script") && hasConfirmPrompt)
      )
    ) {
      return `
        <div class="chat-macro-actions">
          <button type="button" class="macro-action-btn confirm" data-chip="apply">🚀 Deploy & Enable Script</button>
          <button type="button" class="macro-action-btn cancel" data-chip="cancel">✕ Cancel</button>
        </div>
      `;
    }
    if (hasConfirmPrompt) {
      return `
        <div class="chat-macro-actions">
          <button type="button" class="macro-action-btn confirm" data-chip="apply">✅ Confirm & Deploy</button>
          <button type="button" class="macro-action-btn cancel" data-chip="cancel">✕ Cancel</button>
        </div>
      `;
    }
    if (txt.includes("Say 'undo' or 'rollback'")) {
      return `
        <div class="chat-macro-actions">
          <button type="button" class="macro-action-btn rollback" data-chip="undo macro">↺ Rollback / Undo Macro</button>
        </div>
      `;
    }
    return "";
  },

  _renderReasoningTrace(m) {
    const traceId = m.id || m.timestamp || m.text;
    const isExpanded = this._expandedReasoningIds.has(traceId);
    const steps = (m.reasoning && m.reasoning.steps) || [];

    // Check if an agent_resolution step exists
    const resStep = steps.find((s) => s.id === "agent_resolution" || (s.title && s.title.startsWith("Resolved by")));
    const failStep = steps.find((s) => s.id === "agent_exhaustion" || (s.title && s.title.includes("Unavailable")));
    const learnedStep = steps.find((s) => s.id === "learned_rules" || (s.title && s.title.startsWith("Applied ")));
    let agentBadge = "";
    if (resStep) {
      const isLocal = resStep.title.toLowerCase().includes("local") || resStep.title.toLowerCase().includes("edge");
      const icon = isLocal ? "⚡" : "☁️";
      const cleanTitle = resStep.title.replace("Resolved by ", "").trim();
      agentBadge = ` • <span class="reasoning-agent-pill ${isLocal ? 'edge' : 'cloud'}" title="${this._escapeHtml(resStep.detail || cleanTitle)}">${icon} ${this._escapeHtml(cleanTitle)}</span>`;
    } else if (failStep) {
      agentBadge = ` • <span class="reasoning-agent-pill failed" title="${this._escapeHtml(failStep.detail || 'All AI Providers Unavailable')}">⚠️ Unavailable</span>`;
    }
    let learnedBadge = "";
    if (learnedStep) {
      learnedBadge = ` • <span class="reasoning-agent-pill learned" title="${this._escapeHtml(learnedStep.detail || learnedStep.title)}">📚 ${this._escapeHtml(learnedStep.title)}</span>`;
    }

    return `
      <div class="reasoning-trace-container">
        <button type="button" class="reasoning-trace-toggle ${isExpanded ? "expanded" : ""}" data-trace-id="${this._escapeHtml(traceId)}">
          <span class="reasoning-brain-icon">🧠</span>
          <span class="reasoning-summary-text">Thought for ${this._escapeHtml(m.reasoning.duration || "a moment")} (${steps.length} steps)${agentBadge}${learnedBadge}</span>
          <svg class="reasoning-chevron" viewBox="0 0 24 24"><path d="M7.41 8.59L12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41z"/></svg>
        </button>
        <div class="reasoning-steps-list" style="${isExpanded && steps.length > 0 ? "" : "display: none;"}">
          ${steps
        .map(
          (s) => {
            const isResolution = s.id === "agent_resolution" || (s.title && s.title.startsWith("Resolved by"));
            const isExhaustion = s.id === "agent_exhaustion" || (s.title && s.title.includes("Unavailable"));
            const isLearned = s.id === "learned_rules" || (s.title && s.title.startsWith("Applied "));
            const isLocal = isResolution && (s.title.toLowerCase().includes("local") || s.title.toLowerCase().includes("edge"));
            const checkIcon = isExhaustion ? "⚠️" : isResolution ? (isLocal ? "⚡" : "☁️") : isLearned ? "📚" : "✓";
            const itemClass = isExhaustion ? "reasoning-step-item failed exhaustion" : isResolution ? "reasoning-step-item done resolution" : "reasoning-step-item done";
            return `
            <div class="${itemClass}">
              <span class="step-check">${checkIcon}</span>
              <div class="step-content">
                <div class="step-title">${this._escapeHtml(s.title || "Step")}</div>
                <div class="step-detail">${this._escapeHtml(s.detail || "")}</div>
              </div>
              <span class="step-time">${this._escapeHtml(s.time || "")}</span>
            </div>
          `;
          }
        )
        .join("")}
        </div>
      </div>
    `;
  },

  _renderChatTab() {
    return `
      <div class="chat-container">
        <div class="chat-chips">
          <button type="button" class="chip-btn" data-chip="Prep home for movie night">🎬 Movie Night</button>
          <button type="button" class="chip-btn" data-chip="Goodnight routine">🌙 Goodnight</button>
          <button type="button" class="chip-btn" data-chip="Party mode">🥂 Party Mode</button>
          <button type="button" class="chip-btn" data-chip="Lockdown home">🛡️ Lockdown</button>
          <button type="button" class="chip-btn" data-chip="Energy summary">⚡ Energy Summary</button>
          <button type="button" class="chip-btn" data-chip="Shed non-essential loads">📉 Shed Loads</button>
          <button type="button" class="chip-btn" data-chip="Handoff audio to study">🎵 Audio Handoff</button>
          <button type="button" class="chip-btn" data-chip="Release idle sources">🔇 Idle Guard</button>
          <button type="button" class="chip-btn" data-chip="Suggest automations for my active areas">💡 Automations</button>
          <button type="button" class="chip-btn" data-chip="Clean up orphaned entities">🧹 Clean orphans</button>
          <button type="button" class="chip-btn" data-chip="Undo last macro">↺ Undo</button>
          <button type="button" class="chip-btn" id="btn-clear-chat" title="Clear conversation history">🗑️ Clear</button>
        </div>
        <div class="chat-history" id="chat-history">
          ${this._chatMessages.length === 0
        ? `<div class="empty-state" style="padding: 16px;">Ask Otis anything about your automations, devices, or areas.</div>`
        : this._chatMessages
          .map(
            (m) => `
                <div class="chat-bubble ${m.sender === "user" ? "user" : "otis"} ${m.isError ? "error" : ""}">
                  ${m.sender === "user"
                ? `
                    <button type="button" class="prompt-copy-btn" title="Copy prompt to input" data-prompt="${this._escapeHtml(m.text)}">
                      <svg viewBox="0 0 24 24" class="copy-icon">
                        <path d="M16 1H4C2.9 1 2 1.9 2 3v14h2V3h12V1zm3 4H8C6.9 5 6 5.9 6 7v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z"/>
                      </svg>
                    </button>
                  `
                : `
                    <div class="bubble-actions-group">
                      <button type="button" class="response-retry-btn" title="Retry this turn" data-msg-id="${this._escapeHtml(m.id || "")}">
                        <svg viewBox="0 0 24 24" class="copy-icon">
                          <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>
                        </svg>
                        <span class="retry-label">Retry</span>
                      </button>
                      <button type="button" class="response-copy-btn" title="Copy response to clipboard" data-response="${this._escapeHtml(m.text)}">
                        <svg viewBox="0 0 24 24" class="copy-icon">
                          <path d="M16 1H4C2.9 1 2 1.9 2 3v14h2V3h12V1zm3 4H8C6.9 5 6 5.9 6 7v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z"/>
                        </svg>
                        <span class="copy-label">Copy</span>
                      </button>
                    </div>
                  `
              }
                  ${m.attachments && m.attachments.length > 0
                ? `
                    <div class="bubble-attachments">
                      ${m.attachments
                  .map((att) =>
                    att.isImage
                      ? `<img src="${this._escapeHtml(att.data)}" class="bubble-attachment-img" alt="${this._escapeHtml(att.name)}" title="${this._escapeHtml(att.name)}" />`
                      : `<div class="bubble-attachment-file"><span>📄</span> ${this._escapeHtml(att.name)}</div>`
                  )
                  .join("")}
                    </div>
                  `
                : ""
              }
                  ${m.sender === "otis" && m.reasoning && m.reasoning.steps && m.reasoning.steps.length
                ? this._renderReasoningTrace(m)
                : ""
              }
                  ${this._renderMarkdown(m.text)}
                  ${this._renderChatActionButtons(m)}
                </div>
              `
          )
          .join("")
      }
          ${this._isSendingChat
        ? `
            <div class="chat-bubble otis thinking-bubble" id="active-thinking-bubble">
              <div class="thinking-bubble-header">
                <span class="otis-badge">🤖 Otis</span>
                <span class="thinking-status-pill">
                  <span class="pill-pulse-dot"></span>
                  <span id="thinking-pill-text">Reasoning</span>
                </span>
                <span class="thinking-timer" id="thinking-elapsed-timer">⏱️ 0.0s</span>
                <button type="button" class="chat-stop-btn" id="btn-stop-thinking-bubble" title="Stop reasoning">⏹️ Stop</button>
              </div>
              <div class="thinking-steps-stream" id="thinking-steps-stream">
                ${this._renderThinkingStepsStream()}
              </div>
              <div class="thinking-wave-container">
                <div class="typing-wave">
                  <span></span>
                  <span></span>
                  <span></span>
                </div>
                <span class="thinking-stage-text" id="thinking-stage-text">${this._escapeHtml(this._getCurrentThinkingStatus())}</span>
              </div>
            </div>
          `
        : ""
      }
        </div>
        <div class="chat-live-preview" id="chat-live-preview" style="display: none;">
          <div class="chat-live-preview-header">
            <div class="chat-live-preview-title">
              <svg viewBox="0 0 24 24" class="preview-icon">
                <path d="M12 4.5C7 4.5 2.73 7.61 1 12c1.73 4.39 6 7.5 11 7.5s9.27-3.11 11-7.5c-1.73-4.39-6-7.5-11-7.5zM12 17c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5zm0-8c-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3-1.34-3-3-3z"/>
              </svg>
              <span>Markdown Live Preview</span>
            </div>
            <button type="button" class="preview-close-btn" id="chat-preview-close" title="Dismiss preview">✕</button>
          </div>
          <div class="chat-live-preview-body" id="chat-live-preview-body"></div>
        </div>
        ${this._isSendingChat
        ? `
          <div class="chat-thinking-banner">
            <div class="thinking-avatar-pulse">
              <span class="thinking-brain">🧠</span>
              <span class="thinking-pulse-ring"></span>
            </div>
            <div class="thinking-text-group">
              <div class="thinking-title" id="thinking-banner-title">Otis is reasoning: ${this._escapeHtml(this._getCurrentThinkingTitle())}</div>
              <div class="thinking-subtitle" id="thinking-banner-sub">${this._escapeHtml(this._getCurrentThinkingStatus())}</div>
            </div>
            <button type="button" class="chat-stop-btn" id="btn-stop-thinking-banner" title="Stop reasoning">⏹️ Stop</button>
          </div>
        `
        : ""
      }
        ${this._pendingAttachments && this._pendingAttachments.length > 0
        ? `
          <div class="chat-attachments-tray">
            ${this._pendingAttachments
          .map(
            (att, i) => `
              <div class="chat-attachment-item">
                ${att.isImage
                ? `<img src="${this._escapeHtml(att.data)}" class="chat-attachment-thumb" alt="${this._escapeHtml(att.name)}" />`
                : `<span>📄</span>`
              }
                <span class="chat-attachment-name" title="${this._escapeHtml(att.name)}">${this._escapeHtml(att.name)}</span>
                <button type="button" class="chat-attachment-remove" data-remove-att="${i}" title="Remove file">✕</button>
              </div>
            `
          )
          .join("")}
          </div>
        `
        : ""
      }
        <div class="chat-input-bar">
          <input type="file" id="chat-file-input" accept="image/*,.txt,.yaml,.yml,.json,.csv,.log,.svg" multiple style="display:none;" />
          <button type="button" class="attach-btn" id="chat-attach-btn" title="Attach file or image" ${this._isSendingChat ? "disabled" : ""}>
            <svg viewBox="0 0 24 24" style="width: 18px; height: 18px; fill: currentColor;">
              <path d="M16.5 6v11.5c0 2.21-1.79 4-4 4s-4-1.79-4-4V5a2.5 2.5 0 0 1 5 0v10.5c0 .83-.67 1.5-1.5 1.5s-1.5-.67-1.5-1.5V6H9v9.5a3 3 0 0 0 6 0V5a4 4 0 0 0-8 0v12.5c0 3.04 2.46 5.5 5.5 5.5s5.5-2.46 5.5-5.5V6h-1.5z"/>
            </svg>
          </button>
          <div class="chat-input-wrapper ${this._isListening ? "listening" : ""} ${this._isSendingChat ? "sending" : ""}">
            ${this._isListening
        ? `
              <div class="voice-equalizer" title="Listening to speech...">
                <span class="equalizer-bar"></span>
                <span class="equalizer-bar"></span>
                <span class="equalizer-bar"></span>
                <span class="equalizer-bar"></span>
                <span class="equalizer-bar"></span>
              </div>
            `
        : ""
      }
            <textarea
              class="chat-input"
              id="chat-input"
              rows="1"
              ${this._isSendingChat ? "disabled" : ""}
              placeholder="${this._isSendingChat ? "Otis is reasoning & formulating response... please wait" : (this._isListening ? "Listening... speak now" : "Ask Otis or give a voice/text command... (Shift+Enter for newline)")}"
            >${this._draftChatText || ""}</textarea>
          </div>
          <button type="button" class="mic-btn ${this._isListening ? "listening" : ""}" id="chat-mic" title="${this._isListening ? "Listening... click to stop" : "Voice command"}" ${this._isSendingChat ? "disabled" : ""}>
            <svg viewBox="0 0 24 24" class="mic-icon">
              <path d="M12 14c1.66 0 3-1.34 3-3V5c0-1.66-1.34-3-3-3S9 3.34 9 5v6c0 1.66 1.34 3 3 3z"/>
              <path d="M17 11c0 2.76-2.24 5-5 5s-5-2.24-5-5H5c0 3.53 2.61 6.43 6 6.92V21h2v-3.08c3.39-.49 6-3.39 6-6.92h-2z"/>
            </svg>
          </button>
          <button type="button" class="send-btn ${this._isSendingChat ? "sending" : ""}" id="chat-send" title="${this._isSendingChat ? "Stop in-flight reasoning" : "Send message"}">
            ${this._isSendingChat
        ? "⏹️ Stop"
        : "Send"
      }
          </button>
        </div>
      </div>
    `;
  },

  _renderCapabilitiesTab(stats) {
    const namedAdj = Object.entries(this._capabilityMap?.spatial_graph?.named_adjacencies || {}).filter(
      ([_, nbrs]) => nbrs && nbrs.length > 0
    );
    const integrations = this._capabilityMap?.integrations || [];
    const maturity = this._capabilityMap?.maturity || {};
    const mScore = maturity.score ?? 50;
    const mStage = maturity.stage || "Configured Foundation";
    const bd = maturity.breakdown || {};
    const inferredCount =
      Object.keys(maturity.inferred_device_assignments || {}).length +
      Object.keys(maturity.inferred_entity_assignments || {}).length;

    const mediaTopo = this._capabilityMap?.media_topology || {};
    const matrixZones = mediaTopo.matrix_zones || [];
    const sharedSources = mediaTopo.shared_sources || [];
    const inputStreamers = mediaTopo.input_streamers || [];
    const tvZones = mediaTopo.tv_cinema_zones || [];

    const secTopo = this._capabilityMap?.security_topology || {};
    const alarmPanels = secTopo.alarm_panels || [];
    const locks = secTopo.locks || [];
    const garageCovers = secTopo.garage_covers || [];
    const sirens = secTopo.sirens || [];
    const cameras = secTopo.cameras || [];
    const bedSensors = secTopo.bed_occupancy_sensors || [];

    const comm = this._capabilityMap?.commissioning || {};
    const fed = this._capabilityMap?.federation || {};

    const categories = [
      { key: "spatial", label: "Spatial", max: 20 },
      { key: "hygiene", label: "Hygiene", max: 20 },
      { key: "automation", label: "Automations", max: 20 },
      { key: "security", label: "Security", max: 20 },
      { key: "media", label: "Media", max: 20 },
    ];
    const tips = maturity.tips || {};

    const getMaturityTip = (key, val) => {
      if (tips[key]) return tips[key];
      if (val >= 20) return "20/20 (Perfect) • Fully mature smart home standard achieved.";
      switch (key) {
        case "spatial":
          return `${val}/20 • To reach 20/20: Add at least 3 areas, assign entities to rooms, and create an interactive Floor Plan or walkthrough video.`;
        case "hygiene":
          return `${val}/20 • To reach 20/20: Clean up orphaned entities and auto-commission unassigned devices to their rooms.`;
        case "automation":
          return `${val}/20 • To reach 20/20: Create essential room occupancy lighting, climate guards, and daily routines to reach 5+ automations/scripts.`;
        case "security":
          return `${val}/20 • To reach 20/20: Install an alarm panel (e.g. Alarmo), configure smart locks, and set up presence/occupancy detection.`;
        case "media":
          return `${val}/20 • To reach 20/20: Deploy a multi-zone audio router, configure speaker grouping, or pair Music Assistant for whole-home audio.`;
        default:
          return `${val}/20 • Complete recommendations in the Proactive Feed to reach 20/20 maturity.`;
      }
    };

    return `
      <div class="capabilities-panel">
        <div class="cap-block">
          <div class="cap-title">
            <span>Smart Home Maturity Score</span>
            <span style="color: var(--otis-primary); font-weight: 700;">${Number(mScore) || 0} / 100 • ${this._escapeHtml(mStage)}</span>
          </div>
          <div class="maturity-bar-track">
            <div class="maturity-bar-fill" style="width: ${Math.min(100, Math.max(0, mScore))}%;"></div>
          </div>
          <div class="maturity-grid">
            ${categories
        .map((c) => {
          const val = bd[c.key] ?? 0;
          const tip = getMaturityTip(c.key, val);
          const isMax = val >= 20;
          return `
                  <div class="maturity-pill ${isMax ? "maturity-pill-max" : "maturity-pill-improve"}"
                       data-cat="${this._escapeHtml(c.key)}"
                       data-score="${Number(val) || 0}">
                    <span class="maturity-pill-val">
                      ${Number(val) || 0}/20 ${isMax ? '<span style="color:#10b981; font-size:0.65rem;">✓</span>' : '<span style="color:#f59e0b; font-size:0.65rem;">↑</span>'}
                    </span>
                    <span class="maturity-pill-lbl">${this._escapeHtml(c.label)}</span>
                    <div class="maturity-tooltip">
                      <div class="maturity-tooltip-header">
                        <span>${this._escapeHtml(c.label)} (${Number(val) || 0}/20)</span>
                        <span class="maturity-tooltip-badge ${isMax ? "badge-max" : "badge-improve"}">
                          ${isMax ? "✓ Mature" : "Improve +"}
                        </span>
                      </div>
                      <div class="maturity-tooltip-body">
                        ${this._escapeHtml(tip)}
                      </div>
                      ${!isMax
              ? `<div class="maturity-tooltip-action">💡 Click to view recommendations in Feed ➔</div>`
              : ""
            }
                    </div>
                  </div>
                `;
        })
        .join("")}
          </div>
          ${inferredCount > 0
        ? `<div style="margin-top: 8px; font-size: 0.72rem; color: #fbbf24;">📍 ${inferredCount} unassigned device(s)/entities can be auto-assigned to rooms via the Proactive Feed.</div>`
        : ""
      }
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>Media &amp; Matrix Audio Architecture</span>
            <span>${mediaTopo.matrix_amp_detected
        ? `${this._escapeHtml(mediaTopo.matrix_preset_name || "Matrix Amp")} (${matrixZones.length} Zones)`
        : `${mediaTopo.total_media_players || 0} Media Players`
      }</span>
          </div>
          <div style="font-size: 0.75rem; line-height: 1.4;">
            ${mediaTopo.matrix_amp_detected
        ? `
                  <div><strong>Hardware Profile:</strong> ${this._escapeHtml(mediaTopo.matrix_preset_name || "Universal Multi-Zone Matrix")}</div>
                  <div style="margin-top: 3px;"><strong>Output Zones:</strong> ${matrixZones.map((z) => this._escapeHtml(z.name)).join(", ")}</div>
                  ${sharedSources.length > 0
          ? `<div style="margin-top: 3px;"><strong>Shared Inputs:</strong> ${sharedSources.map((s) => this._escapeHtml(s)).join(", ")}</div>`
          : ""
        }
                  ${inputStreamers.length > 0
          ? `<div style="margin-top: 3px;"><strong>Upstream Streamers:</strong> ${inputStreamers.map((s) => this._escapeHtml(s.name)).join(", ")}</div>`
          : ""
        }
                `
        : `<div>No multi-zone matrix audio amplifier detected.</div>`
      }
            ${tvZones.length > 0
        ? `<div style="margin-top: 3px;"><strong>Cinema / TV Displays:</strong> ${tvZones.map((t) => this._escapeHtml(t.name)).join(", ")}</div>`
        : ""
      }
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>Security &amp; Presence Architecture</span>
            <span>${secTopo.ready_for_unified_coordinator ? "Coordinator Ready" : "Basic"}</span>
          </div>
          <div class="topo-tags">
            <span class="topo-tag">🛡️ Alarm Panels: ${alarmPanels.length}</span>
            <span class="topo-tag">🔒 Smart Locks: ${locks.length}</span>
            <span class="topo-tag">🚗 Garage Doors: ${garageCovers.length}</span>
            <span class="topo-tag">🚨 Sirens: ${sirens.length}</span>
            <span class="topo-tag">📷 Cameras: ${cameras.length}</span>
            <span class="topo-tag">🛏️ Bed Sensors: ${bedSensors.length}</span>
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>Mapped Areas</span>
            <span>${stats.areas}</span>
          </div>
          <div>${Object.values(this._capabilityMap?.areas || {})
        .map((a) => this._escapeHtml(a.name))
        .join(", ") || "No areas configured"}</div>
        </div>
        <div class="cap-block">
          <div class="cap-title">
            <span>Spatial Adjacency Graph</span>
            <span>${this._capabilityMap?.spatial_graph?.connection_count || 0} Connections</span>
          </div>
          <div class="spatial-graph-list" style="font-size: 0.76rem; line-height: 1.4; display: flex; flex-direction: column; gap: 4px; max-height: 160px; overflow-y: auto; padding-right: 4px;">
            ${namedAdj.length === 0
        ? `<div>No spatial connections mapped yet.</div>`
        : namedAdj
          .map(
            ([area, nbrs]) => `
                      <div style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06); padding: 4px 8px; border-radius: 6px;">
                        <strong style="color: var(--otis-primary);">${this._escapeHtml(area)}</strong>
                        <span style="color: var(--otis-text-muted); margin: 0 4px;">↔</span>
                        <span style="color: var(--otis-text);">${nbrs.map((n) => this._escapeHtml(n)).join(", ")}</span>
                      </div>
                    `
          )
          .join("")
      }
          </div>
        </div>
        <div class="cap-block">
          <div class="cap-title">
            <span>Active Integrations</span>
            <span>${integrations.length}</span>
          </div>
          <div style="font-size: 0.72rem; line-height: 1.3;">
            ${integrations.slice(0, 16).join(", ")}
            ${integrations.length > 16 ? "... and more" : ""}
          </div>
        </div>
        <div class="cap-block">
          <div class="cap-title">
            <span>Orphaned Entities</span>
            <span>${stats.orphans}</span>
          </div>
          <div>${stats.orphans === 0
        ? "Registry is clean! Zero orphaned entities detected."
        : `${stats.orphans} stale or disconnected entities found. Use the Proactive Feed to clean them up.`
      }</div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>🏛️ HA Architecture Best Practices &amp; Pre-Apply Snapshots</span>
            <span style="color: var(--otis-primary); font-weight: 700;">
              ${(() => {
        const arch = this._capabilityMap?.ha_architecture || {};
        const hp = arch.host_profile || {};
        const snaps = this._capabilityMap?.apply_snapshots || {};
        const tierLabel = hp.label || "Standard";
        const activeSnaps = Number(snaps.active_count || 0);
        return `${this._escapeHtml(tierLabel)} Host • ${activeSnaps} Revertable Snapshot${activeSnaps === 1 ? "" : "s"}`;
      })()}
            </span>
          </div>
          <div style="font-size: 0.74rem; line-height: 1.4; display: flex; flex-direction: column; gap: 8px;">
            ${(() => {
        const arch = this._capabilityMap?.ha_architecture || {};
        const hp = arch.host_profile || {};
        const cnt = arch.counts || {};
        const findings = Array.isArray(arch.findings) ? arch.findings : [];
        const bpCands = Array.isArray(arch.blueprint_conversion_candidates) ? arch.blueprint_conversion_candidates : [];
        const snapList = Array.isArray(this._capabilityMap?.apply_snapshots?.snapshots)
          ? this._capabilityMap.apply_snapshots.snapshots
          : [];
        const tierColor = hp.tier === "high_performance" ? "#4ade80" : (hp.tier === "constrained" ? "#fbbf24" : "#38bdf8");
        return `
          <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px;">
            <div style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">
              <span class="topo-tag" style="color: ${tierColor}; font-weight: 700;">${this._escapeHtml(hp.label || "Standard")}${hp.cpu_cores ? ` · ${hp.cpu_cores}t` : ""}${hp.ram_total_gb ? ` / ${hp.ram_total_gb} GB` : ""}</span>
              <span class="topo-tag">${Number(cnt.automations || 0)} autos · ${Number(cnt.scripts || 0)} scripts · ${Number(cnt.scenes || 0)} scenes · ${Number(cnt.helpers || 0)} helpers · ${Number(cnt.blueprints_used || 0)} blueprint instances</span>
            </div>
            <button type="button" class="btn-toolbar" id="btn-run-arch-audit" style="padding: 4px 10px; font-size: 0.71rem; color: var(--otis-primary); border-color: var(--otis-primary);">
              🔍 Run Architecture Audit
            </button>
          </div>
          ${hp.summary ? `<div style="color: var(--otis-text-secondary); font-size: 0.72rem;">${this._escapeHtml(hp.summary)}</div>` : ""}
          ${findings.length > 0
            ? `<div style="display: flex; flex-direction: column; gap: 4px;">
                ${findings.slice(0, 4).map((f) => `
                  <div style="background: rgba(15,23,42,0.4); border-left: 3px solid ${f.severity === "warning" ? "#fbbf24" : "#38bdf8"}; border-radius: 5px; padding: 5px 8px;">
                    <div style="font-weight: 600; color: var(--otis-text); font-size: 0.72rem;">${this._escapeHtml(f.title || "")}</div>
                    <div style="color: var(--otis-text-muted); font-size: 0.69rem;">${this._escapeHtml(f.detail || "")}</div>
                  </div>
                `).join("")}
              </div>`
            : `<div style="color: var(--otis-text-muted); font-size: 0.71rem;">No major architecture anti-patterns detected.</div>`}
          ${bpCands.length > 0
            ? `<div style="font-size: 0.7rem; color: var(--otis-text-muted);">
                <strong>Blueprint conversion candidates:</strong> ${bpCands.slice(0, 4).map((c) => `<code>${this._escapeHtml(c.blueprint_path)}</code> (${Number(c.instance_count || 0)})`).join(", ")}
              </div>`
            : ""}
          <div style="border-top: 1px solid rgba(148,163,184,0.16); padding-top: 6px;">
            <div style="font-size: 0.72rem; font-weight: 700; color: var(--otis-text-secondary); margin-bottom: 5px;">📸 Pre-Apply Snapshots (1-Click Revert)</div>
            ${snapList.length > 0
              ? `<div style="display: flex; flex-direction: column; gap: 4px;">
                  ${snapList.slice(0, 6).map((sn) => `
                    <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; background: rgba(15,23,42,0.38); border: 1px solid rgba(148,163,184,0.14); border-radius: 6px; padding: 5px 8px;">
                      <div style="min-width: 0;">
                        <span style="font-weight: 600; color: var(--otis-text); font-size: 0.72rem;">${this._escapeHtml(sn.alias || sn.target_id)}</span>
                        <span style="font-size: 0.66rem; color: var(--otis-text-muted); margin-left: 6px;">${this._escapeHtml(sn.target_type || "automation")} · ${sn.existed_before ? "Modified" : "Created"}</span>
                      </div>
                      ${sn.reverted
                        ? `<span style="font-size: 0.66rem; padding: 2px 7px; border-radius: 999px; background: rgba(148,163,184,0.16); color: var(--otis-text-muted);">Reverted</span>`
                        : `<button type="button" class="btn-toolbar btn-revert-snapshot" data-snapshot-id="${this._escapeHtml(sn.snapshot_id)}" style="padding: 3px 8px; font-size: 0.68rem; color: #fbbf24; border-color: rgba(251,191,36,0.4);">↩️ Revert</button>`}
                    </div>
                  `).join("")}
                </div>`
              : `<div style="font-size: 0.7rem; color: var(--otis-text-muted);">No snapshots yet. Applying any automation via HA API automatically records a revertable snapshot here.</div>`}
          </div>
        `;
      })()}
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>✨ Dynamic AI Lighting Effects Studio</span>
            <span style="color: ${Number(this._capabilityMap?.lighting_effects?.capabilities?.summary?.active_runs_count || 0) > 0 ? "#34d399" : "var(--otis-primary)"}; font-weight: 700;">
              ${(() => {
                const s = this._capabilityMap?.lighting_effects?.capabilities?.summary || {};
                const act = Number(s.active_runs_count || 0);
                return act > 0 ? `${act} ACTIVE` : `${Number(s.total_lights || 0)} Lights`;
              })()}
            </span>
          </div>
          <div style="font-size: 0.74rem; line-height: 1.4; display: flex; flex-direction: column; gap: 6px;">
            ${(() => {
              const s = this._capabilityMap?.lighting_effects?.capabilities?.summary || {};
              const customCnt = (this._capabilityMap?.lighting_effects?.custom_effects || []).length;
              const actCnt = Number(s.active_runs_count || 0);
              return `
                <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                  <span class="topo-tag">✨ Effect-Capable: ${Number(s.effect_capable_lights ?? s.rgb_lights ?? 0)}</span>
                  <span class="topo-tag">🌈 Native Strips: ${Number(s.native_effect_lights || 0)}</span>
                  <span class="topo-tag">💾 Custom Effects: ${customCnt}</span>
                  <span class="topo-tag">▶ Active: ${actCnt}</span>
                </div>
                <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                  <button type="button" class="btn-toolbar" id="btn-cap-open-lighting-effects" style="padding: 4px 10px; font-size: 0.71rem; color: var(--otis-primary); border-color: var(--otis-primary);">✨ Open Effects Studio</button>
                  ${actCnt > 0 ? `<button type="button" class="btn-toolbar btn-stop-lighting-run" data-run-id="" style="padding: 4px 10px; font-size: 0.71rem;">⏹ Stop All</button>` : ""}
                </div>
              `;
            })()}
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>👥 Guest Mode</span>
            <span style="color: ${this._capabilityMap?.guest_mode?.active ? "#34d399" : "var(--otis-text-muted)"}; font-weight: 700;">
              ${this._capabilityMap?.guest_mode?.active ? "ACTIVE" : "INACTIVE"}
            </span>
          </div>
          <div style="font-size: 0.74rem; line-height: 1.4; display: flex; flex-direction: column; gap: 6px;">
            ${(() => {
        const gm = this._capabilityMap?.guest_mode || {};
        const ov = gm.overnight_detection || {};
        const ac = gm.accounts || {};
        const gf = (gm.geofence || {}).snapshot || {};
        const ds = gm.dashboard_sync || {};
        const sensorCount = Array.isArray(ov.sensors) ? ov.sensors.length : 0;
        const userCount = Array.isArray(ac.eligible_users) ? ac.eligible_users.length : 0;
        const appCount = Array.isArray(ac.mobile_apps) ? ac.mobile_apps.length : 0;
        return `
          <div style="display: flex; flex-wrap: wrap; gap: 6px;">
            <span class="topo-tag">🌙 Sensors: ${sensorCount}${ov.detected ? " · DETECTED" : ""}</span>
            <span class="topo-tag">🔑 Users: ${userCount} · Mobile Apps: ${appCount}</span>
            <span class="topo-tag">📍 Home: ${(gf.residents_home || []).length} res / ${(gf.guests_home || []).length} guest</span>
            <span class="topo-tag">🖥️ /${this._escapeHtml(ds.url_path || "otis-guest")} (${ds.exists ? "Synced" : "Pending"})</span>
          </div>
          <div style="display: flex; gap: 6px; flex-wrap: wrap;">
            <button type="button" class="btn-toolbar" id="btn-open-guest-mode-rules" style="padding: 4px 10px; font-size: 0.71rem; color: var(--otis-primary); border-color: var(--otis-primary);">⚙️ Configure Guest Mode</button>
            <button type="button" class="btn-toolbar" id="btn-cap-sync-guest-dashboard" style="padding: 4px 10px; font-size: 0.71rem;">↻ Sync Guest Dashboard</button>
          </div>
        `;
      })()}
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>🔐 Discovered Smart Locks &amp; Alarmo Code Sync</span>
            <span style="color: var(--otis-primary); font-weight: 700;">
              ${(() => {
        const lt = this._capabilityMap?.lock_topology || {};
        const total = Array.isArray(lt.locks) ? lt.locks.length : 0;
        const sup = Number(lt.supported_locks_count || 0);
        return `${sup}/${total} Supported • Alarmo: ${lt.alarmo_available ? "Ready" : "None"}`;
      })()}
            </span>
          </div>
          <div style="font-size: 0.74rem; line-height: 1.4;">
            ${(() => {
        const lt = this._capabilityMap?.lock_topology || {};
        const locks = Array.isArray(lt.locks) ? lt.locks : [];
        if (!locks.length) {
          return `<div style="color: var(--otis-text-muted);">No smart locks discovered yet.</div>`;
        }
        return `
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px;">
            ${locks.map((lk) => `
              <span class="topo-tag" style="display: inline-flex; align-items: center; gap: 4px;">
                ${this._escapeHtml(lk.name || lk.entity_id)}
                <span style="color: var(--otis-text-muted);">(${this._escapeHtml(lk.backend || "unsupported")} · ${this._escapeHtml(lk.state || "unknown")})</span>
              </span>
            `).join("")}
          </div>
          <button type="button" class="btn-toolbar" id="btn-open-lock-code-manager" style="padding: 4px 10px; font-size: 0.72rem; color: var(--otis-primary); border-color: var(--otis-primary);">
            🔐 Manage Lock Codes &amp; Alarmo Sync
          </button>
        `;
      })()}
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>Autonomous Home Commissioning</span>
            <span style="color: var(--otis-primary); font-weight: 700;">
              ${comm.high_confidence_count ?? 0} Eligible / ${comm.total_unassigned_entities ?? 0} Unassigned
            </span>
          </div>
          <div style="font-size: 0.75rem; line-height: 1.4;">
            ${(comm.total_unassigned_entities ?? 0) === 0
        ? `<div style="color: #4ade80;">✨ All entities and devices are mapped to physical rooms!</div>`
        : `
                  <div>Found <strong>${Number(comm.total_unassigned_entities) || 0}</strong> unassigned entities (${Number(comm.high_confidence_count) || 0} high-confidence matches).</div>
                  <div style="margin-top: 6px;">
                    <button type="button" class="btn-toolbar" id="btn-auto-commission-tab" style="padding: 4px 10px; font-size: 0.72rem; color: var(--otis-primary); border-color: var(--otis-primary);">
                      ⚡ 1-Click Auto Commission
                    </button>
                  </div>
                `
      }
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>🌐 Multi-Node Federation &amp; Cluster Sync</span>
            <span style="color: var(--otis-secondary); font-weight: 700;">
              ${fed.health_score !== undefined ? `${fed.health_score}% Health • ` : ""}${fed.online_nodes ?? 0} / ${fed.total_nodes ?? 0} Online (${fed.avg_latency_ms ?? 0}ms avg)
            </span>
          </div>
          <div style="font-size: 0.75rem; line-height: 1.4;">
            ${(fed.total_nodes ?? 0) === 0
        ? `<div>No remote edge nodes registered yet. Register satellite Home Assistant instances to federate states.</div>`
        : `
                  <div style="display: flex; flex-direction: column; gap: 4px; margin-bottom: 6px;">
                    ${(fed.nodes || [])
          .map(
            (n) => `
                        <div style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06); padding: 4px 8px; border-radius: 6px; display: flex; justify-content: space-between; align-items: center;">
                          <div>
                            <span style="color: ${n.status === "online" ? "#4ade80" : "#f87171"}; font-weight: bold; margin-right: 4px;">●</span>
                            <strong>${this._escapeHtml(n.name)}</strong> <span style="font-size: 0.70rem; color: var(--otis-text-muted);">(${this._escapeHtml(n.host)}:${this._escapeHtml(n.port)})</span>
                            <span class="topo-tag" style="font-size: 0.65rem; margin-left: 4px; background: rgba(56, 189, 248, 0.1); color: var(--otis-primary);">${this._escapeHtml((n.role || "satellite").toUpperCase())}</span>
                          </div>
                          <div style="display: flex; align-items: center; gap: 6px;">
                            <span style="font-size: 0.70rem; color: var(--otis-text-muted);">${Number(n.entities_count) || 0} ents</span>
                            <span style="font-size: 0.70rem; color: var(--otis-text-muted); font-weight: 600;">${n.latency_ms > 0 ? Number(n.latency_ms) + "ms" : this._escapeHtml(n.status)}</span>
                          </div>
                        </div>
                      `
          )
          .join("")}
                  </div>
                  <div style="display: flex; gap: 8px;">
                    <button type="button" class="btn-toolbar" id="btn-sync-federation-tab" style="padding: 4px 10px; font-size: 0.72rem; color: var(--otis-secondary); border-color: var(--otis-secondary);">
                      🔄 Sync All Edge Nodes
                    </button>
                  </div>
                `
      }
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>🧠 Local Edge AI (Ollama) &amp; Add-on Control</span>
            <span style="font-weight: 700; color: ${this._capabilityMap?.local_llm?.online ? '#4ade80' : (this._capabilityMap?.local_llm?.suitability?.addon_installed ? '#fbbf24' : 'var(--otis-text-muted)')};">
              ${(() => {
        const llm = this._capabilityMap?.local_llm || {};
        const suit = llm.suitability || {};
        if (llm.online) {
          return `🟢 Online (${llm.latency_ms ?? 0}ms) • ${this._escapeHtml(llm.active_model || "qwen2.5:3b")}`;
        }
        if (suit.addon_installed) {
          return `🟡 Add-on ${this._escapeHtml((suit.addon_state || "stopped").toUpperCase())}`;
        }
        return "⚪ Offline / Add-on Not Installed";
      })()}
            </span>
          </div>
          <div style="font-size: 0.75rem; line-height: 1.45;">
            ${(() => {
        const llm = this._capabilityMap?.local_llm || {};
        const suit = llm.suitability || {};
        const statsObj = llm.addon_stats || {};
        const runningModels = Array.isArray(llm.running_models) ? llm.running_models : [];
        const availModels = Array.isArray(llm.available_models) ? llm.available_models : [];
        const defaultChoices = ["qwen2.5:3b", "qwen2.5:1.5b", "llama3.2-vision:latest"];
        const modelOptions = Array.from(new Set([...availModels, ...defaultChoices, llm.active_model || "qwen2.5:3b"])).filter(Boolean);
        const activeModel = llm.active_model || suit.recommended_model || "qwen2.5:3b";
        const gpuBadge = suit.gpu_detected
          ? `🎮 GPU/iGPU (${(suit.gpu_devices || []).map((d) => this._escapeHtml(d)).join(", ") || "DRI"})`
          : "💻 CPU Inference";
        const suitBadgeColor = suit.can_run && suit.recommended ? "#4ade80" : (suit.can_run ? "#fbbf24" : "#f87171");
        const suitLabel = suit.can_run && suit.recommended
          ? "✅ Host Hardware Verified & Recommended"
          : (suit.can_run ? "⚠️ Host Capable (Lightweight Model Recommended)" : "❌ Host Below Minimum Ollama Specs");

        return `
                <div style="background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07); border-radius: 6px; padding: 6px 8px; margin-bottom: 8px;">
                  <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 4px;">
                    <strong style="color: ${suitBadgeColor};">${suitLabel}</strong>
                    <span class="topo-tag" style="font-size: 0.66rem;">${gpuBadge}</span>
                  </div>
                  <div style="color: var(--otis-text-muted); font-size: 0.71rem; margin-top: 3px;">
                    <strong>CPU:</strong> ${this._escapeHtml(suit.cpu_model || "Detected Host CPU")} (${Number(suit.cpu_cores) || 0} threads) •
                    <strong>RAM:</strong> ${Number(suit.ram_avail_gb ?? 0)} GB free / ${Number(suit.ram_total_gb ?? 0)} GB total •
                    <strong>Disk:</strong> ${Number(suit.disk_free_gb ?? 0)} GB free
                  </div>
                </div>

                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 6px; margin-bottom: 8px;">
                  <div style="background: rgba(14, 165, 233, 0.06); border: 1px solid rgba(56, 189, 248, 0.16); border-radius: 6px; padding: 5px 8px;">
                    <div style="font-size: 0.68rem; color: var(--otis-text-muted);">Endpoint &amp; Add-on State</div>
                    <div style="font-weight: 600; color: var(--otis-text); word-break: break-all;">
                      ${this._escapeHtml(llm.endpoint_url || "http://127.0.0.1:11434")}
                    </div>
                    <div style="font-size: 0.69rem; color: var(--otis-text-muted); margin-top: 2px;">
                      Add-on: <strong>${suit.addon_installed ? `${this._escapeHtml(suit.addon_slug || "local_otis_ollama")} (${this._escapeHtml(suit.addon_state || "stopped")})` : "Not Installed"}</strong>
                      ${statsObj.memory_mb !== undefined ? ` • CPU ${Number(statsObj.cpu_percent ?? 0)}% • RAM ${Number(statsObj.memory_mb) || 0} MB` : ""}
                    </div>
                  </div>
                  <div style="background: rgba(168, 85, 247, 0.06); border: 1px solid rgba(168, 85, 247, 0.16); border-radius: 6px; padding: 5px 8px;">
                    <div style="font-size: 0.68rem; color: var(--otis-text-muted);">Active Memory (/api/ps) &amp; Installed Models</div>
                    <div style="font-weight: 600; color: var(--otis-text);">
                      ${runningModels.length > 0
            ? runningModels.map((rm) => `${this._escapeHtml(rm.name)} (${rm.size_mb} MB • ${this._escapeHtml(rm.processor || "CPU")})`).join(", ")
            : "Idle (0 MB in RAM — loads on demand)"}
                    </div>
                    <div style="font-size: 0.69rem; color: var(--otis-text-muted); margin-top: 2px;">
                      Pulled (${availModels.length}): ${availModels.length > 0 ? availModels.map((m) => this._escapeHtml(m)).join(", ") : "None"}
                      ${llm.last_benchmark?.tokens_per_second ? ` • ⚡ ${llm.last_benchmark.tokens_per_second} tok/s` : ""}
                    </div>
                  </div>
                </div>

                <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-bottom: 8px;">
                  ${!suit.addon_installed && suit.supervisor_available && suit.can_run ? `
                    <button type="button" class="btn-toolbar btn-ollama-addon-action" data-ollama-action="install" style="padding: 4px 10px; font-size: 0.72rem; color: #38bdf8; border-color: #38bdf8; font-weight: 700;">
                      📦 Install &amp; Start Add-on
                    </button>
                  ` : ""}
                  <button type="button" class="btn-toolbar btn-ollama-addon-action" data-ollama-action="start" style="padding: 4px 9px; font-size: 0.71rem; color: #4ade80; border-color: rgba(74, 222, 128, 0.45);">
                    ▶️ Start
                  </button>
                  <button type="button" class="btn-toolbar btn-ollama-addon-action" data-ollama-action="stop" style="padding: 4px 9px; font-size: 0.71rem; color: #f87171; border-color: rgba(248, 113, 113, 0.45);">
                    ⏹️ Stop
                  </button>
                  <button type="button" class="btn-toolbar btn-ollama-addon-action" data-ollama-action="restart" style="padding: 4px 9px; font-size: 0.71rem; color: #fbbf24; border-color: rgba(251, 191, 36, 0.45);">
                    🔄 Restart
                  </button>
                  <button type="button" class="btn-toolbar btn-ollama-addon-action" data-ollama-action="status" style="padding: 4px 9px; font-size: 0.71rem;">
                    🩺 Refresh Status
                  </button>
                  <button type="button" class="btn-toolbar" id="btn-ollama-benchmark" style="padding: 4px 9px; font-size: 0.71rem; color: var(--otis-primary); border-color: var(--otis-primary);">
                    ⚡ Benchmark
                  </button>
                  <button type="button" class="btn-toolbar" id="btn-test-all-agents" style="padding: 4px 9px; font-size: 0.71rem; color: #a78bfa; border-color: rgba(167, 139, 250, 0.5);" ${this._testingAgents ? "disabled" : ""}>
                    ${this._testingAgents ? "⏳ Testing…" : "🩺 Test All AI Agents"}
                  </button>
                </div>

                <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center;">
                  <select id="ollama-model-select" style="background: rgba(15, 23, 42, 0.75); color: var(--otis-text); border: 1px solid rgba(148, 163, 184, 0.3); border-radius: 6px; padding: 4px 8px; font-size: 0.72rem; flex: 1; min-width: 150px;">
                    ${modelOptions.map((m) => `
                      <option value="${this._escapeHtml(m)}" ${m === activeModel ? "selected" : ""}>
                        ${this._escapeHtml(m)}${availModels.includes(m) ? " (Installed)" : " (Available to Pull)"}
                      </option>
                    `).join("")}
                  </select>
                  <button type="button" class="btn-toolbar" id="btn-ollama-set-model" style="padding: 4px 9px; font-size: 0.71rem;">
                    ✓ Set Active
                  </button>
                  <button type="button" class="btn-toolbar" id="btn-ollama-pull-model" style="padding: 4px 9px; font-size: 0.71rem; color: #38bdf8; border-color: rgba(56, 189, 248, 0.45);">
                    ⬇️ Pull Model
                  </button>
                  <button type="button" class="btn-toolbar" id="btn-ollama-delete-model" style="padding: 4px 9px; font-size: 0.71rem; color: #f87171; border-color: rgba(248, 113, 113, 0.35);">
                    🗑️ Delete
                  </button>
                </div>
                ${(() => {
                  const diag = this._agentDiagnostics || this._capabilityMap?.agent_diagnostics;
                  const rows = Array.isArray(diag?.results) ? diag.results : [];
                  if (!rows.length) return "";
                  const badge = (st) => {
                    if (st === "healthy") return `<span style="color:#4ade80;font-weight:600;">🟢 Healthy</span>`;
                    if (st === "slow") return `<span style="color:#fbbf24;font-weight:600;">🟡 Slow</span>`;
                    if (st === "quota_exceeded") return `<span style="color:#f87171;font-weight:600;">🔴 Quota/Auth</span>`;
                    if (st === "timeout") return `<span style="color:#fb923c;font-weight:600;">🟠 Timeout</span>`;
                    if (st === "offline") return `<span style="color:#94a3b8;font-weight:600;">⚫ Offline</span>`;
                    return `<span style="color:#f87171;font-weight:600;">🔴 Error</span>`;
                  };
                  return `
                    <div style="margin-top: 10px; background: rgba(15, 23, 42, 0.45); border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 6px; padding: 8px; overflow-x: auto;">
                      <div style="font-size: 0.7rem; font-weight: 600; color: var(--otis-text); margin-bottom: 4px;">
                        🩺 Live Agent Diagnostics (${Number(diag.healthy_count) || 0}/${Number(diag.total_count) || rows.length} healthy)
                      </div>
                      <table class="agent-diag-table">
                        <thead>
                          <tr><th>Agent</th><th>Model</th><th>Tier</th><th>Status</th><th>Latency</th><th>Detail</th></tr>
                        </thead>
                        <tbody>
                          ${rows.map((r) => `
                            <tr>
                              <td><strong>${this._escapeHtml(r.name || r.agent_id || "Agent")}</strong></td>
                              <td><code>${this._escapeHtml(r.model || "—")}</code></td>
                              <td>${this._escapeHtml(String(r.tier || "—").replace(/_/g, " "))}</td>
                              <td>${badge(r.status)}</td>
                              <td>${typeof r.latency_ms === "number" ? `${Math.round(r.latency_ms)} ms` : "—"}${typeof r.tokens_per_sec === "number" && r.tokens_per_sec > 0 ? ` (${r.tokens_per_sec} tok/s)` : ""}</td>
                              <td style="color: var(--otis-text-muted); max-width: 240px; word-break: break-word;">${this._escapeHtml(String(r.error || r.response_preview || "OK").slice(0, 140))}</td>
                            </tr>
                          `).join("")}
                        </tbody>
                      </table>
                    </div>
                  `;
                })()}
              `;
      })()}
          </div>
        </div>

        <div class="cap-block">
          <div class="cap-title">
            <span>⚡ Context-Aware Energy Arbitrage &amp; Battery Scheduling</span>
            <span style="color: var(--otis-primary); font-weight: 700;">
              ${this._capabilityMap?.energy_topology?.arbitrage_plan?.current_soc_pct !== undefined ? `${this._capabilityMap.energy_topology.arbitrage_plan.current_soc_pct}% SoC` : "Ready"} • Mode: ${(this._capabilityMap?.energy_topology?.arbitrage_plan?.mode || "auto").toUpperCase()}
            </span>
          </div>
          <div class="energy-arbitrage-container" style="font-size: 0.75rem; line-height: 1.4;">
            ${(() => {
        const energyTopo = this._capabilityMap?.energy_topology || {};
        const arbitrage = energyTopo.arbitrage_plan || {};
        const solarInfo = energyTopo.solar || {};
        return `
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; flex-wrap: wrap; gap: 6px;">
                  <div>
                    <strong>Current Action:</strong>
                    <span class="topo-tag" style="background: rgba(14, 165, 233, 0.15); color: var(--otis-primary); font-weight: bold; margin-left: 4px;">
                      ${arbitrage.current_action ? this._escapeHtml(String(arbitrage.current_action).replace(/_/g, " ").toUpperCase()) : "OPTIMIZED"}
                    </span>
                    <span style="color: var(--otis-text-muted); font-size: 0.70rem; margin-left: 6px;">
                      (${Number(arbitrage.current_battery_flow_kw) > 0 ? `📥 Charging +${Number(arbitrage.current_battery_flow_kw)}kW` : (Number(arbitrage.current_battery_flow_kw) < 0 ? `📤 Discharging ${Math.abs(Number(arbitrage.current_battery_flow_kw))}kW` : "⏸️ Idle / Holding")})
                    </span>
                  </div>
                  <div style="font-size: 0.72rem; color: #10b981; font-weight: 600;">
                    💰 Est. Savings: $${Number(arbitrage.projected_savings_usd || 0).toFixed(2)}/day
                  </div>
                </div>

                <!-- Mode Switcher Pills -->
                <div style="display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap;">
                  <button type="button" class="btn-toolbar btn-arbitrage-mode ${arbitrage.mode === 'auto' ? 'active' : ''}" data-mode="auto" style="padding: 3px 8px; font-size: 0.70rem;">⚡ Auto</button>
                  <button type="button" class="btn-toolbar btn-arbitrage-mode ${arbitrage.mode === 'peak_arbitrage' ? 'active' : ''}" data-mode="peak_arbitrage" style="padding: 3px 8px; font-size: 0.70rem;">🔥 Peak Shave</button>
                  <button type="button" class="btn-toolbar btn-arbitrage-mode ${arbitrage.mode === 'self_consumption' ? 'active' : ''}" data-mode="self_consumption" style="padding: 3px 8px; font-size: 0.70rem;">☀️ Solar Soak</button>
                  <button type="button" class="btn-toolbar btn-arbitrage-mode ${arbitrage.mode === 'backup_reserve' ? 'active' : ''}" data-mode="backup_reserve" style="padding: 3px 8px; font-size: 0.70rem;">🛡️ Backup (100%)</button>
                </div>

                <!-- 24-Hour Hourly Timeline Strip -->
                ${arbitrage.schedule && arbitrage.schedule.length > 0 ? `
                  <div style="margin-bottom: 6px;">
                    <div style="font-size: 0.68rem; color: var(--otis-text-muted); margin-bottom: 3px; display: flex; justify-content: space-between;">
                      <span>24-Hour Horizon Schedule &amp; Tariff Periods</span>
                      <span>Peak Shaved: ${(arbitrage.projected_peak_shave_kwh || 0).toFixed(1)} kWh</span>
                    </div>
                    <div style="display: flex; gap: 2px; overflow-x: auto; padding-bottom: 4px; scrollbar-width: thin;">
                      ${arbitrage.schedule.map((step) => {
          const isPeak = step.tariff_period === 'peak';
          const isShoulder = step.tariff_period === 'shoulder';
          const bg = isPeak ? 'rgba(239, 68, 68, 0.25)' : (isShoulder ? 'rgba(245, 158, 11, 0.2)' : 'rgba(16, 185, 129, 0.15)');
          const border = isPeak ? '#ef4444' : (isShoulder ? '#f59e0b' : '#10b981');
          const flowSymbol = step.battery_flow_kw > 0 ? '📥' : (step.battery_flow_kw < 0 ? '📤' : '•');
          return `
                          <div style="flex: 1; min-width: 32px; background: ${bg}; border: 1px solid ${border}; border-radius: 4px; padding: 3px 2px; text-align: center; font-size: 0.62rem;" title="${this._escapeHtml(step.time_label)} [${this._escapeHtml(String(step.tariff_period || "").toUpperCase())} @ $${Number(step.rate_per_kwh || 0).toFixed(2)}/kWh]: ${this._escapeHtml(step.action)} (${Number(step.battery_flow_kw) || 0}kW) - Ending SoC: ${Number(step.ending_soc_pct) || 0}%">
                            <div style="font-weight: 600; color: var(--otis-text);">${Number(step.hour) || 0}:00</div>
                            <div style="font-size: 0.60rem; margin: 1px 0;">${flowSymbol}</div>
                            <div style="color: var(--otis-text-muted); font-size: 0.58rem;">${Math.round(Number(step.ending_soc_pct) || 0)}%</div>
                          </div>
                        `;
        }).join('')}
                    </div>
                  </div>
                ` : ""}

                <!-- Smart EV Charging Section (Phase 7 - shown only when EV is integrated) -->
                ${arbitrage.ev_charging_plan && Boolean(arbitrage.has_ev) ? `
                  <div style="margin-top: 8px; margin-bottom: 8px; padding: 6px 8px; background: rgba(14, 165, 233, 0.08); border-radius: 6px; border: 1px solid rgba(14, 165, 233, 0.2);">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
                      <span style="font-weight: 600; font-size: 0.70rem; color: var(--otis-primary);">
                        🚗 Smart EV Charging (${Number(arbitrage.ev_charging_plan.current_soc_pct || 0)}% ➔ ${Number(arbitrage.ev_charging_plan.target_soc_pct || 0)}% target by ${Number(arbitrage.ev_charging_plan.target_departure_hour || 0)}:00)
                      </span>
                      <span style="font-size: 0.68rem; color: #10b981; font-weight: 600;">
                        Est. EV Cost: $${Number(arbitrage.ev_charging_plan.projected_cost_usd || 0).toFixed(2)}
                      </span>
                    </div>
                    <div style="font-size: 0.68rem; color: var(--otis-text-muted); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px;">
                      <span>⚡ Status: <strong>${arbitrage.ev_charging_plan.current_action ? this._escapeHtml(String(arbitrage.ev_charging_plan.current_action).replace(/_/g, " ").toUpperCase()) : "IDLE"}</strong> (${Number(arbitrage.ev_charging_plan.current_ev_charge_kw) || 0} kW)</span>
                      <span>☀️ Solar Used: <strong>${Number(arbitrage.ev_charging_plan.solar_kwh_utilized || 0).toFixed(1)} kWh</strong> • Grid Off-Peak: <strong>${Number(arbitrage.ev_charging_plan.grid_kwh_utilized || 0).toFixed(1)} kWh</strong></span>
                    </div>
                  </div>
                ` : ""}

                <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 6px; flex-wrap: wrap; gap: 6px;">
                  <div style="font-size: 0.70rem; color: var(--otis-text-muted);">
                    Solar Forecast: <strong>${Number(arbitrage.daily_solar_forecast_kwh || (solarInfo.production_w ? (solarInfo.production_w * 6 / 1000) : 24.0)).toFixed(1)} kWh</strong> • Baseline Load: <strong>${Number(arbitrage.baseline_load_kw || 1.0)} kW</strong>
                  </div>
                  <div>
                    <button type="button" class="btn-toolbar" id="btn-optimize-arbitrage-tab" style="padding: 4px 10px; font-size: 0.72rem; color: var(--otis-primary); border-color: var(--otis-primary);">
                      ⚡ Re-Optimize
                    </button>
                    <button type="button" class="btn-toolbar" id="btn-dispatch-arbitrage-tab" style="padding: 4px 10px; font-size: 0.72rem; color: #10b981; border-color: #10b981; margin-left: 4px;">
                      ⚡ Apply Dispatch
                    </button>
                  </div>
                </div>
              `;
      })()}
          </div>
        </div>
      </div>
    `;
  },


  _renderMediaStudioTab() {
    const mediaTopo = this._capabilityMap?.media_topology || {};
    const studioData = this._mediaStudioData || {};
    const rawZones =
      (studioData.zones && studioData.zones.length > 0 ? studioData.zones : mediaTopo.matrix_zones) || [];
    const rawTvs =
      (studioData.tv_cinema_players && studioData.tv_cinema_players.length > 0
        ? studioData.tv_cinema_players
        : mediaTopo.tv_cinema_players) || [];
    const inputGains = studioData.input_gains || [];
    const candidatePlayers = this._getResolvedCandidatePlayers(studioData, mediaTopo);
    const effectiveMappings = {
      ...(mediaTopo.input_mappings || {}),
      ...(studioData.effective_mappings || {}),
      ...(this._userRules?.media_input_mappings || {}),
    };
    const unjoinInput =
      studioData.unjoin_input || this._userRules?.media_unjoin_input || "None";
    const userName = studioData.user_name || this._hass?.user?.name || "Resident";
    const isAdmin = Boolean(this._hass?.user?.is_admin || this._hass?.user?.is_owner);

    // Enrich audio zones with live Home Assistant states and optimistic overrides
    const zones = rawZones.map((z) => {
      const eid = z.entity_id;
      const st = this._hass?.states?.[eid];
      const liveSource =
        this._mediaOptimisticSources[eid] !== undefined
          ? this._mediaOptimisticSources[eid]
          : st?.attributes?.source ?? z.source ?? "";
      const liveVol =
        this._mediaOptimisticVolumes[eid] !== undefined
          ? this._mediaOptimisticVolumes[eid]
          : st?.attributes?.volume_level !== undefined
            ? Number(st.attributes.volume_level)
            : z.volume_level !== undefined && z.volume_level !== null
              ? Number(z.volume_level)
              : 0.25;
      const liveMuted =
        this._mediaOptimisticMutes[eid] !== undefined
          ? this._mediaOptimisticMutes[eid]
          : Boolean(st?.attributes?.is_volume_muted ?? z.is_volume_muted);
      const liveState = st?.state || z.state || "off";
      const sourceList = st?.attributes?.source_list || z.source_list || studioData.shared_sources || mediaTopo.shared_sources || [];
      return {
        ...z,
        entity_id: eid,
        name: (z.area_name || st?.attributes?.friendly_name || z.name || eid).replace(/^Matrix Amp \d+\s+/i, ""),
        full_name: st?.attributes?.friendly_name || z.name || eid,
        state: liveState,
        source: liveSource,
        source_list: sourceList,
        volume_level: liveVol,
        is_volume_muted: liveMuted,
      };
    });

    // Enrich TVs, projectors & AVRs with live HA states
    const tvPlayers = rawTvs.map((tv) => {
      const eid = tv.entity_id;
      const st = this._hass?.states?.[eid];
      const attrs = st?.attributes || {};
      const liveVol =
        this._mediaOptimisticVolumes[eid] !== undefined
          ? this._mediaOptimisticVolumes[eid]
          : attrs.volume_level !== undefined
            ? Number(attrs.volume_level)
            : tv.volume_level !== undefined && tv.volume_level !== null
              ? Number(tv.volume_level)
              : null;
      return {
        ...tv,
        entity_id: eid,
        name: attrs.friendly_name || tv.name || eid,
        state: st?.state || tv.state || "off",
        source: attrs.source ?? tv.source ?? "",
        source_list: attrs.source_list || tv.source_list || [],
        app_name: attrs.app_name || tv.app_name || "",
        media_title: attrs.media_title || "",
        volume_level: liveVol,
        is_volume_muted: Boolean(attrs.is_volume_muted ?? tv.is_volume_muted),
      };
    });

    if (zones.length === 0 && tvPlayers.length === 0) {
      return `
        <div style="padding: 28px; text-align: center; background: var(--otis-surface); border: 1px solid var(--otis-surface-border); border-radius: 14px; color: var(--otis-text-muted);">
          <div style="font-size: 2rem; margin-bottom: 8px;">🎵</div>
          <div style="font-weight: 700; color: var(--otis-text); font-size: 0.95rem;">No Speakers or TVs Discovered Yet</div>
          <div style="font-size: 0.8rem; margin-top: 4px;">Connect a multi-room speaker system, Music Assistant, Sonos, Control4, Yamaha, or TV to start controlling media.</div>
        </div>
      `;
    }

    const activeMode =
      zones.length === 0
        ? "watch"
        : this._mediaStudioMode === "watch" && tvPlayers.length > 0
          ? "watch"
          : "listen";

    let selectedZone =
      zones.find((z) => z.entity_id === this._selectedMediaZoneId) ||
      zones.find((z) => z.entity_id === studioData.default_zone) ||
      zones[0] ||
      null;
    if (selectedZone && this._selectedMediaZoneId !== selectedZone.entity_id) {
      this._selectedMediaZoneId = selectedZone.entity_id;
    }

    const allInputs = Array.from(
      new Set([
        ...(selectedZone?.source_list || []),
        ...(studioData.shared_sources || []),
        ...(mediaTopo.shared_sources || []),
      ])
    ).filter(Boolean);

    const activeInput =
      this._selectedMediaInput ||
      (selectedZone?.source && selectedZone.source.toLowerCase() !== "none" ? selectedZone.source : "") ||
      allInputs.find((inp) => inp.toLowerCase() !== "none" && effectiveMappings[inp]) ||
      allInputs.find((inp) => inp.toLowerCase() !== "none") ||
      allInputs[0] ||
      "";

    const mappedPlayerId = activeInput ? effectiveMappings[activeInput] || "" : "";
    const mappedSt = mappedPlayerId ? this._hass?.states?.[mappedPlayerId] : null;
    const fallbackMappedInfo = (studioData.mapped_players_state || {})[activeInput] || {};
    const serviceProfile =
      fallbackMappedInfo.service_profile ||
      candidatePlayers.find((c) => c.entity_id === mappedPlayerId)?.service_profile ||
      {};
    const serviceProvider = serviceProfile.display_name || serviceProfile.provider || "Media Player";
    const supportsBrowse = Boolean(serviceProfile.supports_browse || serviceProfile.provider === "music_assistant");
    const hasMassInHome =
      supportsBrowse ||
      candidatePlayers.some(
        (c) =>
          c.service_profile?.provider === "music_assistant" ||
          (c.entity_id && (c.entity_id.includes("mass") || c.entity_id.includes("music_assistant")))
      );
    const canBrowse = supportsBrowse || hasMassInHome;
    const supportsVoice = Boolean(serviceProfile.supports_voice || serviceProfile.provider === "alexa_media");
    const playerState = mappedSt?.state || fallbackMappedInfo.state || selectedZone?.state || "idle";
    const playerName =
      mappedSt?.attributes?.friendly_name ||
      fallbackMappedInfo.friendly_name ||
      fallbackMappedInfo.name ||
      (mappedPlayerId ? mappedPlayerId : activeInput || "Speaker");
    const mediaTitle =
      mappedSt?.attributes?.media_title ||
      fallbackMappedInfo.media_title ||
      (selectedZone ? this._hass?.states?.[selectedZone.entity_id]?.attributes?.media_title : "") ||
      (playerState === "playing" ? `Playing in ${selectedZone?.name || "Room"}` : `Ready in ${selectedZone?.name || "Room"}`);
    const mediaArtist =
      mappedSt?.attributes?.media_artist ||
      mappedSt?.attributes?.media_album_name ||
      fallbackMappedInfo.media_artist ||
      (mappedPlayerId ? `${playerName} • ${playerState}` : "Tap a favorite or browse to play");
    const entityPic =
      mappedSt?.attributes?.entity_picture ||
      fallbackMappedInfo.entity_picture ||
      (selectedZone ? this._hass?.states?.[selectedZone.entity_id]?.attributes?.entity_picture : "") ||
      "";

    // Linked zones currently routed to the same activeInput
    const isZoneLinked = (z) =>
      Boolean(
        activeInput &&
        activeInput.toLowerCase() !== "none" &&
        z.state !== "off" &&
        z.state !== "unavailable" &&
        String(z.source || "").toLowerCase() === activeInput.toLowerCase()
      );

    const mixerZones = selectedZone
      ? [
          selectedZone,
          ...zones.filter((z) => z.entity_id !== selectedZone.entity_id && isZoneLinked(z)),
        ]
      : [];

    const favorites = studioData.favorites || [];
    const isDefaultZone = Boolean(selectedZone && studioData.default_zone === selectedZone.entity_id);
    const isZoneOn = Boolean(
      selectedZone &&
      selectedZone.state !== "off" &&
      selectedZone.state !== "unavailable" &&
      String(selectedZone.source || "").toLowerCase() !== "none"
    );

    // Companion DSP/EQ/Max-Vol controls for selectedZone (for Pro Audio drawer)
    const compCtrl = selectedZone?.companion_controls || {};
    const dspPresets = compCtrl.dsp_presets || [];
    const eqBands = compCtrl.eq_bands || [];
    const maxVolEnt = compCtrl.max_volume || null;
    const toneSwitches = compCtrl.tone_switches || [];
    const soundModeList = compCtrl.sound_mode_list || [];
    const hasProControls =
      dspPresets.length > 0 ||
      eqBands.length > 0 ||
      Boolean(maxVolEnt) ||
      toneSwitches.length > 0 ||
      soundModeList.length > 0 ||
      inputGains.length > 0;

    // Prioritize TVs/projectors in the currently selected room
    const selectedAreaNorm = String(selectedZone?.area_id || selectedZone?.name || "").toLowerCase().replace(/\s+/g, "_");
    const sortedTvs = [...tvPlayers].sort((a, b) => {
      const aMatch =
        selectedAreaNorm &&
        (String(a.area_id || "").toLowerCase() === selectedAreaNorm ||
          String(a.name || "").toLowerCase().replace(/\s+/g, "_").includes(selectedAreaNorm));
      const bMatch =
        selectedAreaNorm &&
        (String(b.area_id || "").toLowerCase() === selectedAreaNorm ||
          String(b.name || "").toLowerCase().replace(/\s+/g, "_").includes(selectedAreaNorm));
      if (aMatch !== bMatch) return aMatch ? -1 : 1;
      const aOn = a.state !== "off" && a.state !== "unavailable" ? 1 : 0;
      const bOn = b.state !== "off" && b.state !== "unavailable" ? 1 : 0;
      return bOn - aOn;
    });

    // --- 1. Top Bar: Pick Room Pills + Listen/Watch Toggle ---
    const roomPillsHtml = `
      <div class="media-top-bar">
        <div class="media-room-pills" role="tablist" aria-label="Pick Room">
          ${zones
            .map((z) => {
              const isSel = selectedZone && z.entity_id === selectedZone.entity_id;
              const zActive =
                z.state !== "off" &&
                z.state !== "unavailable" &&
                String(z.source || "").toLowerCase() !== "none" &&
                String(z.source || "").toLowerCase() !== unjoinInput.toLowerCase();
              return `
                <button type="button" class="media-room-pill btn-media-room-pill ${isSel ? "active" : ""} ${zActive ? "is-playing" : ""}" data-zone-id="${this._escapeHtml(z.entity_id)}" title="${this._escapeHtml(z.full_name)}">
                  <span class="media-room-pill-dot"></span>
                  <span>${this._getRoomEmoji(z.name)} ${this._escapeHtml(z.name)}</span>
                </button>
              `;
            })
            .join("")}
        </div>
        ${tvPlayers.length > 0 && zones.length > 0
          ? `
            <div class="media-mode-switch" role="group" aria-label="Media Mode">
              <button type="button" class="media-mode-btn btn-media-mode ${activeMode === "listen" ? "active" : ""}" data-media-mode="listen">
                🎵 Listen
              </button>
              <button type="button" class="media-mode-btn btn-media-mode ${activeMode === "watch" ? "active" : ""}" data-media-mode="watch">
                📺 Watch (${tvPlayers.length})
              </button>
            </div>
          `
          : ""}
      </div>
    `;

    // --- 2. Library Browser Panel (Music Assistant + Standard HA browse_media) ---
    const browseHistory = Array.isArray(this._mediaBrowseHistory) ? this._mediaBrowseHistory : [];
    const browsePanelHtml = this._mediaBrowseOpen
      ? `
        <div class="media-library-browser-panel" style="background: var(--otis-surface); border: 1px solid var(--otis-primary); border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; box-shadow: 0 8px 32px rgba(0,0,0,0.35);">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
              ${browseHistory.length > 0
                ? `<button type="button" class="btn-toolbar" id="btn-media-browse-back" style="padding: 2px 8px; font-size: 0.7rem;">← Back</button>`
                : ""}
              <span style="font-size: 0.84rem; font-weight: 700; color: var(--otis-primary);">
                🎵 ${this._escapeHtml(this._mediaBrowseTitle || `${serviceProvider} Library`)}
              </span>
              <div style="display: flex; gap: 4px; flex-wrap: wrap;">
                ${["playlist", "radio", "artist", "album"]
                  .map(
                    (t) => `
                  <button type="button" class="btn-toolbar btn-browse-type ${this._mediaBrowseType === t ? "active" : ""}" data-type="${t}" data-player-id="${this._escapeHtml(mappedPlayerId)}" style="padding: 2px 8px; font-size: 0.68rem; text-transform: capitalize; ${this._mediaBrowseType === t ? "background: var(--otis-primary); color: #fff; border-color: var(--otis-primary);" : ""}">
                    ${t === "playlist" ? "🎵 Playlists" : t === "radio" ? "📻 Radio" : t === "artist" ? "🎤 Artists" : "💿 Albums"}
                  </button>
                `
                  )
                  .join("")}
              </div>
            </div>
            <button type="button" class="btn-toolbar" id="btn-media-browse-close" style="padding: 2px 8px; font-size: 0.72rem;">✕ Close</button>
          </div>

          ${this._mediaBrowseLoading
            ? `
            <div style="padding: 20px; text-align: center; color: var(--otis-text-muted); font-size: 0.8rem;">
              <span style="display: inline-block; animation: otis-spin 0.8s linear infinite; margin-right: 8px;">🔄</span>
              Loading ${this._escapeHtml(this._mediaBrowseType)}s from ${this._escapeHtml(serviceProvider)}...
            </div>
          `
            : this._mediaBrowseError
              ? `
            <div style="padding: 12px; border-radius: 8px; background: rgba(239,68,68,0.15); border: 1px solid rgba(239,68,68,0.3); color: #fca5a5; font-size: 0.76rem;">
              ⚠️ ${this._escapeHtml(this._mediaBrowseError)}
            </div>
          `
              : this._mediaBrowseItems.length === 0
                ? `
            <div style="padding: 16px; text-align: center; color: var(--otis-text-muted); font-size: 0.76rem;">
              No items found in ${this._escapeHtml(serviceProvider)} for "${this._escapeHtml(this._mediaBrowseType)}".
            </div>
          `
                : `
            <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 8px; max-height: 280px; overflow-y: auto; padding-right: 4px;">
              ${this._mediaBrowseItems
                .map(
                  (item) => `
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 10px; border-radius: 8px; background: rgba(0,0,0,0.25); border: 1px solid rgba(255,255,255,0.06);">
                  <div style="flex: 1; min-width: 0; display: flex; flex-direction: column;">
                    <span style="font-size: 0.76rem; font-weight: 600; color: var(--otis-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${this._escapeHtml(item.name)}">
                      ${item.can_expand && !item.can_play ? "📁 " : ""}${this._escapeHtml(item.name)}
                    </span>
                    ${item.artist
                      ? `<span style="font-size: 0.66rem; color: var(--otis-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${this._escapeHtml(item.artist)}</span>`
                      : ""}
                  </div>
                  <div style="display: flex; align-items: center; gap: 4px; flex-shrink: 0;">
                    ${item.can_expand
                      ? `<button type="button" class="btn-toolbar btn-browse-expand" data-id="${this._escapeHtml(item.id)}" data-type="${this._escapeHtml(item.media_type || "")}" data-name="${this._escapeHtml(item.name)}" data-player-id="${this._escapeHtml(mappedPlayerId)}" title="Open folder" style="padding: 3px 7px; font-size: 0.68rem;">📂</button>`
                      : ""}
                    ${item.can_play !== false
                      ? `
                        <button type="button" class="btn-toolbar btn-play-library-item" data-id="${this._escapeHtml(item.id)}" data-name="${this._escapeHtml(item.name)}" data-type="${this._escapeHtml(item.media_type || this._mediaBrowseType)}" data-player-id="${this._escapeHtml(mappedPlayerId)}" data-zone-id="${this._escapeHtml(selectedZone?.entity_id || "")}" data-input="${this._escapeHtml(activeInput)}" title="Play now in ${this._escapeHtml(selectedZone?.name || "room")}" style="padding: 3px 8px; font-size: 0.68rem; background: var(--otis-primary); color: #fff; border-color: var(--otis-primary);">
                          ▶️ Play
                        </button>
                        <button type="button" class="btn-toolbar btn-fav-library-item" data-id="${this._escapeHtml(item.id)}" data-name="${this._escapeHtml(item.name)}" data-type="${this._escapeHtml(item.media_type || this._mediaBrowseType)}" data-input="${this._escapeHtml(activeInput)}" title="Save as favorite" style="padding: 3px 6px; font-size: 0.68rem;">
                          ⭐
                        </button>
                      `
                      : ""}
                  </div>
                </div>
              `
                )
                .join("")}
            </div>
          `}
        </div>
      `
      : "";

    // --- 3. Watch Mode (TVs, Projectors & Home Theater Displays) ---
    const watchModeHtml = `
      <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 12px;">
        ${sortedTvs
          .map((tv) => {
            const tvOn = tv.state !== "off" && tv.state !== "unavailable" && tv.state !== "standby";
            const tvIcon = tv.is_projector ? "📽️" : tv.device_class === "receiver" ? "🎛️" : "📺";
            const volPct = tv.volume_level !== null ? Math.round(Math.max(0, Math.min(1, Number(tv.volume_level))) * 100) : null;
            return `
              <div class="media-watch-card" style="background: var(--otis-surface); border: 1px solid ${tvOn ? "rgba(56,189,248,0.4)" : "var(--otis-surface-border)"}; border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 10px;">
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                  <div style="display: flex; align-items: center; gap: 8px; min-width: 0;">
                    <span style="font-size: 1.25rem;">${tvIcon}</span>
                    <div style="min-width: 0;">
                      <div style="font-size: 0.88rem; font-weight: 700; color: var(--otis-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                        ${this._escapeHtml(tv.name)}
                      </div>
                      <div style="font-size: 0.7rem; color: var(--otis-text-muted); display: flex; align-items: center; gap: 6px;">
                        <span>${this._escapeHtml(tv.area_name || tv.state)}</span>
                        ${tv.app_name ? `<span>• ${this._escapeHtml(tv.app_name)}</span>` : tv.source ? `<span>• ${this._escapeHtml(tv.source)}</span>` : ""}
                      </div>
                    </div>
                  </div>
                  <button type="button" class="btn-toolbar btn-tv-power" data-entity-id="${this._escapeHtml(tv.entity_id)}" data-is-on="${tvOn ? "true" : "false"}" style="padding: 4px 10px; font-size: 0.72rem; ${tvOn ? "background: rgba(16,185,129,0.22); border-color: rgba(16,185,129,0.5); color: #34d399;" : "background: rgba(239,68,68,0.15); border-color: rgba(239,68,68,0.35); color: #f87171;"}">
                    ⏻ ${tvOn ? "ON" : "OFF"}
                  </button>
                </div>

                ${tv.media_title
                  ? `<div style="font-size: 0.75rem; color: var(--otis-text); padding: 6px 10px; border-radius: 8px; background: rgba(0,0,0,0.2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">🎬 ${this._escapeHtml(tv.media_title)}</div>`
                  : ""}

                ${tv.source_list && tv.source_list.length > 0
                  ? `
                    <div style="display: flex; align-items: center; gap: 8px;">
                      <label style="font-size: 0.7rem; color: var(--otis-text-muted); font-weight: 600; white-space: nowrap;">Input / App:</label>
                      <select class="tv-source-select" data-entity-id="${this._escapeHtml(tv.entity_id)}" style="flex: 1; padding: 6px 8px; border-radius: 8px; background: rgba(0,0,0,0.28); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;">
                        ${tv.source_list
                          .map(
                            (src) => `
                          <option value="${this._escapeHtml(src)}" ${src === tv.source ? "selected" : ""}>${this._escapeHtml(src)}</option>
                        `
                          )
                          .join("")}
                      </select>
                    </div>
                  `
                  : ""}

                ${volPct !== null
                  ? `
                    <div style="display: flex; align-items: center; gap: 8px;">
                      <button type="button" class="btn-toolbar btn-media-mute-toggle" data-zone-id="${this._escapeHtml(tv.entity_id)}" data-muted="${tv.is_volume_muted ? "true" : "false"}" style="padding: 2px 7px; font-size: 0.74rem;">
                        ${tv.is_volume_muted ? "🔇" : "🔊"}
                      </button>
                      <input type="range" class="media-zone-vol-slider" data-zone-id="${this._escapeHtml(tv.entity_id)}" min="0" max="100" value="${volPct}" style="flex: 1; cursor: pointer; accent-color: var(--otis-primary);" />
                      <span class="media-vol-label" data-zone-vol-label="${this._escapeHtml(tv.entity_id)}" style="font-size: 0.74rem; font-weight: 700; color: var(--otis-primary); min-width: 32px; text-align: right;">${volPct}%</span>
                    </div>
                  `
                  : ""}

                <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; padding-top: 6px; border-top: 1px solid rgba(255,255,255,0.06);">
                  <div style="display: flex; gap: 6px;">
                    <button type="button" class="btn-toolbar btn-media-transport" data-transport="media_play_pause" data-player-id="${this._escapeHtml(tv.entity_id)}" style="padding: 4px 10px; font-size: 0.74rem;">
                      ${tv.state === "playing" ? "⏸️ Pause" : "▶️ Play"}
                    </button>
                  </div>
                  <button type="button" class="btn-toolbar btn-tv-more-info" data-entity-id="${this._escapeHtml(tv.entity_id)}" style="padding: 4px 10px; font-size: 0.72rem;">
                    📱 Remote
                  </button>
                </div>
              </div>
            `;
          })
          .join("")}
      </div>
    `;

    // --- 4. Listen Mode Cards (Consumer-First) ---
    const nowPlayingHtml = selectedZone
      ? `
        <div style="background: var(--otis-surface); border: 1px solid var(--otis-surface-border); border-radius: 14px; padding: 16px; display: flex; flex-direction: column; gap: 14px;">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span style="font-size: 0.86rem; font-weight: 700; color: var(--otis-text);">
                ${this._getRoomEmoji(selectedZone.name)} ${this._escapeHtml(selectedZone.name)}
              </span>
              <span style="font-size: 0.66rem; font-weight: 700; text-transform: uppercase; padding: 2px 7px; border-radius: 999px; background: ${playerState === "playing" ? "rgba(16,185,129,0.2)" : "rgba(255,255,255,0.07)"}; color: ${playerState === "playing" ? "#34d399" : "var(--otis-text-muted)"};">
                ${this._escapeHtml(playerState)}
              </span>
            </div>
            <div style="display: flex; align-items: center; gap: 6px;">
              <button type="button" class="btn-toolbar" id="btn-media-set-default-zone" data-zone-id="${this._escapeHtml(selectedZone.entity_id)}" title="Save this room as your default room" style="padding: 3px 8px; font-size: 0.7rem; ${isDefaultZone ? "background: rgba(16,185,129,0.2); border-color: rgba(16,185,129,0.45); color: #34d399;" : ""}">
                ${isDefaultZone ? "✓ Default" : "📌 Default"}
              </button>
              <button type="button" class="btn-toolbar" id="btn-media-zone-power" data-zone-id="${this._escapeHtml(selectedZone.entity_id)}" data-is-on="${isZoneOn ? "true" : "false"}" style="padding: 3px 9px; font-size: 0.72rem; ${isZoneOn ? "background: rgba(16,185,129,0.22); border-color: rgba(16,185,129,0.5); color: #34d399;" : "background: rgba(239,68,68,0.15); border-color: rgba(239,68,68,0.35); color: #f87171;"}">
                ⏻ ${isZoneOn ? "ON" : "OFF"}
              </button>
            </div>
          </div>

          <div style="display: flex; align-items: center; gap: 14px;">
            <div style="width: 72px; height: 72px; border-radius: 12px; background: linear-gradient(135deg, rgba(14,165,233,0.22), rgba(168,85,247,0.22)); border: 1px solid rgba(56,189,248,0.35); display: flex; align-items: center; justify-content: center; overflow: hidden; flex-shrink: 0; box-shadow: 0 4px 14px rgba(0,0,0,0.3);">
              ${entityPic
                ? `<img src="${this._escapeHtml(entityPic)}" alt="Album Art" data-img-fallback="sibling" style="width: 100%; height: 100%; object-fit: cover;" />`
                : ""}
              <span style="display: ${entityPic ? "none" : "flex"}; font-size: 1.9rem;">🎵</span>
            </div>
            <div style="flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px;">
              <div style="font-size: 1rem; font-weight: 700; color: var(--otis-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${this._escapeHtml(mediaTitle)}">
                ${this._escapeHtml(mediaTitle)}
              </div>
              <div style="font-size: 0.78rem; color: var(--otis-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${this._escapeHtml(mediaArtist)}">
                ${this._escapeHtml(mediaArtist)}
              </div>
              <div style="font-size: 0.68rem; color: var(--otis-primary); opacity: 0.9;">
                ${this._escapeHtml(serviceProvider)}${activeInput ? ` • ${this._escapeHtml(activeInput)}` : ""}
              </div>
            </div>
          </div>

          <!-- Transport Controls Row -->
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.07);">
            <div style="display: flex; align-items: center; gap: 8px;">
              <button type="button" class="btn-toolbar btn-media-transport" data-transport="media_previous_track" data-player-id="${this._escapeHtml(mappedPlayerId || selectedZone.entity_id)}" title="Previous Track" style="padding: 6px 12px; font-size: 0.85rem;">
                ⏮️
              </button>
              <button type="button" class="btn-toolbar btn-media-transport" data-transport="media_play_pause" data-player-id="${this._escapeHtml(mappedPlayerId || selectedZone.entity_id)}" title="Play / Pause" style="padding: 6px 16px; font-size: 0.9rem; background: var(--otis-primary); color: #fff; border-color: var(--otis-primary);">
                ${playerState === "playing" ? "⏸️ Pause" : "▶️ Play"}
              </button>
              <button type="button" class="btn-toolbar btn-media-transport" data-transport="media_next_track" data-player-id="${this._escapeHtml(mappedPlayerId || selectedZone.entity_id)}" title="Next Track" style="padding: 6px 12px; font-size: 0.85rem;">
                ⏭️
              </button>
            </div>
            <div style="display: flex; align-items: center; gap: 6px;">
              <button type="button" class="btn-toolbar" id="btn-media-save-current-track" data-title="${this._escapeHtml(mediaTitle)}" data-artist="${this._escapeHtml(mediaArtist)}" data-input="${this._escapeHtml(activeInput)}" title="Save currently playing track or station to favorites" style="padding: 5px 10px; font-size: 0.72rem;">
                ⭐ Save
              </button>
              ${canBrowse
                ? `<button type="button" class="btn-toolbar btn-browse-action" data-type="playlist" data-player-id="${this._escapeHtml(mappedPlayerId || selectedZone.entity_id)}" title="Browse Library" style="padding: 5px 10px; font-size: 0.72rem; background: rgba(14,165,233,0.16); border-color: rgba(56,189,248,0.4); color: var(--otis-primary);">🎵 Browse</button>`
                : ""}
              <button type="button" class="btn-toolbar" id="btn-media-browse-player" data-player-id="${this._escapeHtml(mappedPlayerId || selectedZone.entity_id)}" title="Open Native Player Controls" style="padding: 5px 10px; font-size: 0.72rem;">
                📂
              </button>
            </div>
          </div>

          ${supportsVoice
            ? `<div style="font-size: 0.7rem; color: var(--otis-text-muted);">🗣️ <em>Voice phrases supported via ${this._escapeHtml(serviceProvider)}</em></div>`
            : ""}
        </div>
      `
      : "";

    // --- 5. + Join Rooms & Volume Mixer Card ---
    const mixerAndJoinHtml = selectedZone
      ? `
        <div style="background: var(--otis-surface); border: 1px solid var(--otis-surface-border); border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 12px;">
          <div style="display: flex; align-items: center; justify-content: space-between;">
            <span style="font-size: 0.82rem; font-weight: 700; color: var(--otis-primary);">🎚️ Volume &amp; Joined Rooms</span>
            <span style="font-size: 0.7rem; color: var(--otis-text-muted);">${mixerZones.length} ${mixerZones.length === 1 ? "room" : "rooms"}</span>
          </div>
          <div style="display: flex; flex-direction: column; gap: 8px;">
            ${mixerZones
              .map((mz) => {
                const volPct = Math.round(Math.max(0, Math.min(1, Number(mz.volume_level || 0))) * 100);
                const isPrimary = mz.entity_id === selectedZone.entity_id;
                return `
                  <div style="display: flex; flex-direction: column; gap: 5px; padding: 8px 10px; border-radius: 10px; background: rgba(0,0,0,0.2); border: 1px solid ${isPrimary ? "rgba(56,189,248,0.35)" : "rgba(255,255,255,0.06)"};">
                    <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                      <div style="display: flex; align-items: center; gap: 6px;">
                        <span>${this._getRoomEmoji(mz.name)}</span>
                        <span style="font-size: 0.8rem; font-weight: 700; color: var(--otis-text);">${this._escapeHtml(mz.name)}</span>
                        ${!isPrimary ? `<span style="font-size: 0.62rem; padding: 1px 6px; border-radius: 4px; background: rgba(16,185,129,0.18); color: #34d399; font-weight: 700;">JOINED</span>` : ""}
                      </div>
                      <div style="display: flex; align-items: center; gap: 8px;">
                        <button type="button" class="btn-toolbar btn-media-mute-toggle" data-zone-id="${this._escapeHtml(mz.entity_id)}" data-muted="${mz.is_volume_muted ? "true" : "false"}" title="${mz.is_volume_muted ? "Unmute" : "Mute"}" style="padding: 2px 7px; font-size: 0.76rem; ${mz.is_volume_muted ? "background: rgba(239,68,68,0.22); border-color: rgba(239,68,68,0.5); color: #f87171;" : ""}">
                          ${mz.is_volume_muted ? "🔇" : "🔊"}
                        </button>
                        <span class="media-vol-label" data-zone-vol-label="${this._escapeHtml(mz.entity_id)}" style="font-size: 0.76rem; font-weight: 700; color: var(--otis-primary); min-width: 34px; text-align: right;">
                          ${volPct}%
                        </span>
                      </div>
                    </div>
                    <input type="range" class="media-zone-vol-slider" data-zone-id="${this._escapeHtml(mz.entity_id)}" min="0" max="100" value="${volPct}" style="width: 100%; cursor: pointer; accent-color: var(--otis-primary);" />
                  </div>
                `;
              })
              .join("")}
          </div>

          ${zones.length > 1
            ? `
              <div style="display: flex; flex-direction: column; gap: 8px; padding-top: 8px; border-top: 1px solid rgba(255,255,255,0.06);">
                <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px;">
                  <span style="font-size: 0.74rem; font-weight: 700; color: var(--otis-text-muted);">+ Join Rooms</span>
                  <div style="display: flex; gap: 6px;">
                    <button type="button" class="btn-toolbar" id="btn-media-link-all" data-input="${this._escapeHtml(activeInput)}" style="padding: 2px 8px; font-size: 0.68rem;">+ All</button>
                    <button type="button" class="btn-toolbar" id="btn-media-unlink-others" style="padding: 2px 8px; font-size: 0.68rem;">✕ Only ${this._escapeHtml(selectedZone.name)}</button>
                  </div>
                </div>
                <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                  ${zones
                    .filter((z) => z.entity_id !== selectedZone.entity_id)
                    .map((z) => {
                      const linked = isZoneLinked(z);
                      return `
                        <button type="button" class="subview-chip btn-media-link-zone ${linked ? "active" : ""}" data-zone-id="${this._escapeHtml(z.entity_id)}" data-linked="${linked ? "true" : "false"}" data-input="${this._escapeHtml(activeInput)}" style="padding: 5px 10px; font-size: 0.74rem; border-radius: 8px; ${linked ? "background: rgba(16, 185, 129, 0.22); border-color: #10b981; color: #34d399; font-weight: 700;" : ""}">
                          ${linked ? "✓ " : "+ "}${this._getRoomEmoji(z.name)} ${this._escapeHtml(z.name)}
                        </button>
                      `;
                    })
                    .join("")}
                </div>
              </div>
            `
            : ""}
        </div>
      `
      : "";

    // --- 6. 1-Tap Favorites Card ---
    const favoritesHtml = selectedZone
      ? `
        <div style="background: var(--otis-surface); border: 1px solid var(--otis-surface-border); border-radius: 14px; padding: 14px 16px; display: flex; flex-direction: column; gap: 12px;">
          <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">
            <div>
              <span style="font-size: 0.84rem; font-weight: 700; color: var(--otis-primary);">⭐ ${this._escapeHtml(userName)}'s 1-Tap Favorites</span>
              <div style="font-size: 0.7rem; color: var(--otis-text-muted);">Tap any station or playlist to play in ${this._escapeHtml(selectedZone.name)}.</div>
            </div>
            <button type="button" class="btn-toolbar" id="btn-media-toggle-add-fav" style="background: rgba(14,165,233,0.18); border-color: rgba(56,189,248,0.45); color: var(--otis-primary); font-size: 0.74rem; padding: 5px 10px;">
              ${this._showAddFavoriteForm ? "✕ Close" : "+ Add"}
            </button>
          </div>

          ${this._showAddFavoriteForm
            ? `
              <div style="background: rgba(0,0,0,0.28); border: 1px solid rgba(56,189,248,0.35); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 10px;">
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px;">
                  <div>
                    <label style="font-size: 0.7rem; color: var(--otis-text-muted); display: block; margin-bottom: 3px;">Favorite Label *</label>
                    <input type="text" id="fav-form-name" value="${this._escapeHtml(this._favFormName)}" placeholder="e.g. Smooth Jazz, NPR, 80s Rock" style="width: 100%; box-sizing: border-box; padding: 6px 8px; border-radius: 6px; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;" />
                  </div>
                  <div>
                    <label style="font-size: 0.7rem; color: var(--otis-text-muted); display: block; margin-bottom: 3px;">Source</label>
                    <select id="fav-form-input" style="width: 100%; padding: 6px 8px; border-radius: 6px; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;">
                      ${allInputs
                        .filter((inp) => inp.toLowerCase() !== "none")
                        .map(
                          (inp) => `
                        <option value="${this._escapeHtml(inp)}" ${(this._favFormInput || activeInput) === inp ? "selected" : ""}>
                          ${this._escapeHtml(inp)}
                        </option>
                      `
                        )
                        .join("")}
                    </select>
                  </div>
                </div>
                <div>
                  <label style="font-size: 0.7rem; color: var(--otis-text-muted); display: block; margin-bottom: 3px;">Station / Playlist / Voice Command</label>
                  <input type="text" id="fav-form-command" value="${this._escapeHtml(this._favFormCommand)}" placeholder="${supportsVoice ? 'e.g. play smooth jazz on Spotify' : 'e.g. Playlist or Station Name'}" style="width: 100%; box-sizing: border-box; padding: 6px 8px; border-radius: 6px; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;" />
                </div>
                <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">
                  ${isAdmin
                    ? `
                      <label style="display: flex; align-items: center; gap: 6px; font-size: 0.73rem; color: var(--otis-text-muted); cursor: pointer;">
                        <input type="checkbox" id="fav-form-shared" ${this._favFormShared ? "checked" : ""} style="cursor: pointer;" />
                        <span>🏠 Share with household</span>
                      </label>
                    `
                    : `<span></span>`}
                  <div style="display: flex; gap: 6px;">
                    <button type="button" class="btn-toolbar" id="btn-fav-form-cancel" style="padding: 5px 10px; font-size: 0.73rem;">Cancel</button>
                    <button type="button" class="btn-toolbar" id="btn-fav-form-submit" style="background: var(--otis-primary); color: #fff; border-color: var(--otis-primary); font-weight: 700; padding: 5px 14px; font-size: 0.73rem;">
                      ⭐ Save
                    </button>
                  </div>
                </div>
              </div>
            `
            : ""}

          ${favorites.length === 0
            ? `
              <div style="padding: 16px; text-align: center; border-radius: 10px; background: rgba(0,0,0,0.16); border: 1px dashed rgba(255,255,255,0.12); font-size: 0.76rem; color: var(--otis-text-muted);">
                No favorites yet. Tap <strong>+ Add</strong> or <strong>⭐ Save</strong> while music is playing!
              </div>
            `
            : `
              <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px;">
                ${favorites
                  .map((fav) => {
                    const canDelete = fav.scope === "user" || isAdmin;
                    return `
                      <div class="media-fav-card" style="position: relative; display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 8px 10px; border-radius: 10px; background: rgba(0,0,0,0.22); border: 1px solid var(--otis-surface-border);">
                        <button type="button" class="btn-media-play-fav" data-fav-id="${this._escapeHtml(fav.id)}" data-zone-id="${this._escapeHtml(selectedZone.entity_id)}" title="Play ${this._escapeHtml(fav.name)} in ${this._escapeHtml(selectedZone.name)}" style="background: transparent; border: none; color: var(--otis-text); text-align: left; cursor: pointer; flex: 1; min-width: 0; padding: 0; display: flex; flex-direction: column; gap: 2px;">
                          <div style="font-size: 0.78rem; font-weight: 700; color: var(--otis-text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                            ▶️ ${this._escapeHtml(fav.name)}
                          </div>
                          <div style="font-size: 0.66rem; color: var(--otis-text-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                            ${this._escapeHtml(fav.input || "Auto")}${fav.scope === "shared" ? " • 🏠" : ""}
                          </div>
                        </button>
                        ${canDelete
                          ? `<button type="button" class="btn-media-delete-fav" data-fav-id="${this._escapeHtml(fav.id)}" data-fav-scope="${this._escapeHtml(fav.scope || "user")}" title="Remove favorite" style="background: transparent; border: none; color: var(--otis-text-muted); cursor: pointer; font-size: 0.75rem; padding: 2px 4px; border-radius: 4px;">✕</button>`
                          : ""}
                      </div>
                    `;
                  })
                  .join("")}
              </div>
            `}
        </div>
      `
      : "";

    // --- 7. Collapsible Pro Audio & Matrix Settings Drawer (Collapsed by Default) ---
    const proDrawerOpen = Boolean(this._showProAudioDrawer);
    const proDrawerHtml = selectedZone
      ? `
        <div class="media-pro-drawer" style="background: var(--otis-surface); border: 1px solid var(--otis-surface-border); border-radius: 14px; overflow: hidden;">
          <button type="button" id="btn-toggle-pro-audio-drawer" style="width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 12px 16px; background: transparent; border: none; color: var(--otis-text); cursor: pointer; text-align: left;">
            <span style="font-size: 0.8rem; font-weight: 700; color: var(--otis-text-muted);">
              🎛️ Pro Audio &amp; Matrix Settings
            </span>
            <span style="font-size: 0.72rem; color: var(--otis-text-muted);">
              ${activeInput ? `${this._escapeHtml(activeInput)} • ` : ""}${hasProControls ? "DSP / EQ • " : ""}${proDrawerOpen ? "▲ Hide" : "▼ Expand"}
            </span>
          </button>

          ${proDrawerOpen
            ? `
              <div style="padding: 0 16px 16px 16px; display: flex; flex-direction: column; gap: 14px; border-top: 1px solid rgba(255,255,255,0.06); padding-top: 14px;">
                <!-- Matrix Input & Return Input -->
                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px;">
                  <div style="display: flex; flex-direction: column; gap: 4px;">
                    <label style="font-size: 0.72rem; color: var(--otis-text-muted); font-weight: 600;">Matrix Input Source (${this._escapeHtml(selectedZone.name)}):</label>
                    <select id="media-studio-input-select" data-zone-id="${this._escapeHtml(selectedZone.entity_id)}" style="width: 100%; padding: 7px 10px; border-radius: 8px; background: rgba(0,0,0,0.3); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.78rem; font-weight: 600;">
                      ${allInputs
                        .map((inp) => {
                          const mpId = effectiveMappings[inp];
                          const mpName = mpId
                            ? this._hass?.states?.[mpId]?.attributes?.friendly_name ||
                              candidatePlayers.find((c) => c.entity_id === mpId)?.name ||
                              mpId
                            : "";
                          return `
                            <option value="${this._escapeHtml(inp)}" ${inp === activeInput ? "selected" : ""}>
                              🔌 ${this._escapeHtml(inp)}${mpName ? ` ➔ ${this._escapeHtml(mpName)}` : ""}
                            </option>
                          `;
                        })
                        .join("")}
                    </select>
                  </div>

                  <div style="display: flex; flex-direction: column; gap: 4px;">
                    <label style="font-size: 0.72rem; color: var(--otis-text-muted); font-weight: 600;">↩️ Default / Return Input:</label>
                    ${isAdmin
                      ? `
                        <select id="media-studio-default-return-input" style="width: 100%; padding: 7px 10px; border-radius: 8px; background: rgba(0,0,0,0.3); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.78rem; font-weight: 600;">
                          <option value="None" ${unjoinInput.toLowerCase() === "none" ? "selected" : ""}>None (Off / Mute)</option>
                          ${allInputs
                            .filter((inp) => inp.toLowerCase() !== "none")
                            .map(
                              (inp) => `
                            <option value="${this._escapeHtml(inp)}" ${inp.toLowerCase() === unjoinInput.toLowerCase() ? "selected" : ""}>
                              🔌 ${this._escapeHtml(inp)}
                            </option>
                          `
                            )
                            .join("")}
                        </select>
                      `
                      : `<span style="font-size: 0.76rem; padding: 7px 10px; border-radius: 8px; background: rgba(0,0,0,0.22); color: var(--otis-text);">🔌 ${this._escapeHtml(unjoinInput)}</span>`}
                  </div>
                </div>

                <!-- Zone DSP Presets, Sound Modes, Max Volume & 5-Band EQ -->
                ${hasProControls
                  ? `
                    <div style="display: flex; flex-direction: column; gap: 10px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.06);">
                      <div style="font-size: 0.76rem; font-weight: 700; color: var(--otis-primary);">
                        🎚️ ${this._escapeHtml(selectedZone.name)} DSP, EQ &amp; Limits
                      </div>
                      <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px;">
                        ${dspPresets
                          .map((dsp) => {
                            const liveSt = this._hass?.states?.[dsp.entity_id];
                            const curVal = liveSt?.state || dsp.state || "";
                            const opts = liveSt?.attributes?.options || dsp.options || [];
                            return `
                              <div style="display: flex; flex-direction: column; gap: 4px;">
                                <label style="font-size: 0.7rem; color: var(--otis-text-muted);">${this._escapeHtml(dsp.name)}</label>
                                <select class="media-companion-select" data-entity-id="${this._escapeHtml(dsp.entity_id)}" style="width: 100%; padding: 6px 8px; border-radius: 6px; background: rgba(0,0,0,0.28); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;">
                                  ${opts.map((o) => `<option value="${this._escapeHtml(o)}" ${o === curVal ? "selected" : ""}>${this._escapeHtml(o)}</option>`).join("")}
                                </select>
                              </div>
                            `;
                          })
                          .join("")}

                        ${soundModeList.length > 0
                          ? `
                            <div style="display: flex; flex-direction: column; gap: 4px;">
                              <label style="font-size: 0.7rem; color: var(--otis-text-muted);">DSP Sound Mode</label>
                              <select class="media-sound-mode-select" data-entity-id="${this._escapeHtml(selectedZone.entity_id)}" style="width: 100%; padding: 6px 8px; border-radius: 6px; background: rgba(0,0,0,0.28); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.76rem;">
                                ${soundModeList.map((sm) => `<option value="${this._escapeHtml(sm)}" ${sm === compCtrl.sound_mode ? "selected" : ""}>${this._escapeHtml(sm)}</option>`).join("")}
                              </select>
                            </div>
                          `
                          : ""}

                        ${maxVolEnt
                          ? (() => {
                              const liveSt = this._hass?.states?.[maxVolEnt.entity_id];
                              const val = Number(liveSt?.state ?? maxVolEnt.state ?? 100);
                              const minV = Number(liveSt?.attributes?.min ?? maxVolEnt.min ?? 0);
                              const maxV = Number(liveSt?.attributes?.max ?? maxVolEnt.max ?? 100);
                              const stepV = Number(liveSt?.attributes?.step ?? maxVolEnt.step ?? 1);
                              return `
                                <div style="display: flex; flex-direction: column; gap: 4px;">
                                  <div style="display: flex; justify-content: space-between; font-size: 0.7rem; color: var(--otis-text-muted);">
                                    <span>${this._escapeHtml(maxVolEnt.name)}</span>
                                    <span class="companion-num-val" data-num-label="${this._escapeHtml(maxVolEnt.entity_id)}">${Number.isFinite(val) ? val : 100}%</span>
                                  </div>
                                  <input type="range" class="media-companion-number" data-entity-id="${this._escapeHtml(maxVolEnt.entity_id)}" min="${minV}" max="${maxV}" step="${stepV}" value="${Number.isFinite(val) ? val : 100}" style="width: 100%; accent-color: var(--otis-primary);" />
                                </div>
                              `;
                            })()
                          : ""}
                      </div>

                      ${eqBands.length > 0
                        ? `
                          <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px;">
                            ${eqBands
                              .map((band) => {
                                const liveSt = this._hass?.states?.[band.entity_id];
                                const val = Number(liveSt?.state ?? band.state ?? 0);
                                const minV = Number(liveSt?.attributes?.min ?? band.min ?? -12);
                                const maxV = Number(liveSt?.attributes?.max ?? band.max ?? 12);
                                const stepV = Number(liveSt?.attributes?.step ?? band.step ?? 0.5);
                                const unit = liveSt?.attributes?.unit_of_measurement || band.unit_of_measurement || "dB";
                                const shortLabel = String(band.name || "").replace(/^Matrix Amp \d+\s+/i, "").replace(new RegExp(`^${selectedZone.name}\\s+`, "i"), "");
                                return `
                                  <div style="padding: 6px 8px; border-radius: 8px; background: rgba(0,0,0,0.2); border: 1px solid rgba(255,255,255,0.06); display: flex; flex-direction: column; gap: 4px;">
                                    <div style="display: flex; justify-content: space-between; font-size: 0.68rem; color: var(--otis-text-muted);">
                                      <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${this._escapeHtml(shortLabel)}</span>
                                      <span class="companion-num-val" data-num-label="${this._escapeHtml(band.entity_id)}" style="color: var(--otis-primary); font-weight: 700;">${Number.isFinite(val) ? val : 0}${this._escapeHtml(unit)}</span>
                                    </div>
                                    <input type="range" class="media-companion-number" data-entity-id="${this._escapeHtml(band.entity_id)}" data-unit="${this._escapeHtml(unit)}" min="${minV}" max="${maxV}" step="${stepV}" value="${Number.isFinite(val) ? val : 0}" style="width: 100%; accent-color: var(--otis-primary);" />
                                  </div>
                                `;
                              })
                              .join("")}
                          </div>
                        `
                        : ""}

                      ${toneSwitches.length > 0
                        ? `
                          <div style="display: flex; flex-wrap: wrap; gap: 6px;">
                            ${toneSwitches
                              .map((sw) => {
                                const liveSt = this._hass?.states?.[sw.entity_id];
                                const isOn = (liveSt?.state || sw.state) === "on";
                                return `
                                  <button type="button" class="btn-toolbar btn-media-companion-switch" data-entity-id="${this._escapeHtml(sw.entity_id)}" data-is-on="${isOn ? "true" : "false"}" style="padding: 4px 10px; font-size: 0.72rem; ${isOn ? "background: rgba(16,185,129,0.22); border-color: #10b981; color: #34d399;" : ""}">
                                    ${isOn ? "✓ " : ""}${this._escapeHtml(sw.name)}
                                  </button>
                                `;
                              })
                              .join("")}
                          </div>
                        `
                        : ""}
                    </div>
                  `
                  : ""}

                <!-- Admin: Physical Matrix Input-to-Player Mappings & Input Gains -->
                ${isAdmin
                  ? `
                    <div style="display: flex; flex-direction: column; gap: 10px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.06);">
                      <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">
                        <span style="font-size: 0.76rem; font-weight: 700; color: var(--otis-primary);">
                          🔗 Physical Matrix Input Wiring
                        </span>
                        <button type="button" class="btn-toolbar" id="btn-save-media-mappings" style="background: var(--otis-primary); color: #fff; border-color: var(--otis-primary); font-weight: 700; padding: 4px 12px; font-size: 0.72rem;">
                          💾 Save Wiring
                        </button>
                      </div>
                      <div style="display: flex; flex-direction: column; gap: 6px; max-height: 240px; overflow-y: auto; padding-right: 4px;">
                        ${allInputs
                          .filter((inp) => inp.toLowerCase() !== "none")
                          .map((inpName) => {
                            const mappedEid = effectiveMappings[inpName] || "";
                            return `
                              <div style="display: grid; grid-template-columns: minmax(110px, 1fr) 2fr; gap: 8px; align-items: center; background: rgba(0,0,0,0.22); padding: 6px 10px; border-radius: 8px;">
                                <span style="font-size: 0.74rem; font-weight: 600; color: var(--otis-text);">🔌 ${this._escapeHtml(inpName)}</span>
                                <select class="studio-media-mapping-select" data-input-name="${this._escapeHtml(inpName)}" style="width: 100%; padding: 5px 8px; border-radius: 6px; background: var(--otis-surface); color: var(--otis-text); border: 1px solid var(--otis-surface-border); font-size: 0.74rem;">
                                  <option value="">-- Auto-Detect --</option>
                                  ${candidatePlayers
                                    .map(
                                      (p) => `
                                    <option value="${this._escapeHtml(p.entity_id)}" ${p.entity_id === mappedEid ? "selected" : ""}>
                                      ${this._escapeHtml(p.name)} (${this._escapeHtml(p.entity_id)})
                                    </option>
                                  `
                                    )
                                    .join("")}
                                </select>
                              </div>
                            `;
                          })
                          .join("")}
                      </div>
                      <input type="hidden" id="studio-media-unjoin-input" value="${this._escapeHtml(unjoinInput)}" />
                      <input type="hidden" id="studio-media-default-zone" value="${this._escapeHtml(studioData.default_zone || selectedZone.entity_id)}" />

                      ${inputGains.length > 0
                        ? `
                          <div style="display: flex; flex-direction: column; gap: 6px; padding-top: 6px;">
                            <span style="font-size: 0.72rem; font-weight: 700; color: var(--otis-text-muted);">🎚️ Chassis Input Gains</span>
                            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px;">
                              ${inputGains
                                .map((ig) => {
                                  const liveSt = this._hass?.states?.[ig.entity_id];
                                  const val = Number(liveSt?.state ?? ig.state ?? 0);
                                  const minV = Number(liveSt?.attributes?.min ?? ig.min ?? -12);
                                  const maxV = Number(liveSt?.attributes?.max ?? ig.max ?? 12);
                                  const stepV = Number(liveSt?.attributes?.step ?? ig.step ?? 1);
                                  const unit = liveSt?.attributes?.unit_of_measurement || ig.unit_of_measurement || "dB";
                                  return `
                                    <div style="padding: 6px 8px; border-radius: 8px; background: rgba(0,0,0,0.2); display: flex; flex-direction: column; gap: 3px;">
                                      <div style="display: flex; justify-content: space-between; font-size: 0.68rem; color: var(--otis-text-muted);">
                                        <span>${this._escapeHtml(ig.source_label || ig.name)}</span>
                                        <span class="companion-num-val" data-num-label="${this._escapeHtml(ig.entity_id)}" style="color: var(--otis-primary); font-weight: 700;">${Number.isFinite(val) ? val : 0}${this._escapeHtml(unit)}</span>
                                      </div>
                                      <input type="range" class="media-companion-number" data-entity-id="${this._escapeHtml(ig.entity_id)}" data-unit="${this._escapeHtml(unit)}" min="${minV}" max="${maxV}" step="${stepV}" value="${Number.isFinite(val) ? val : 0}" style="width: 100%; accent-color: var(--otis-primary);" />
                                    </div>
                                  `;
                                })
                                .join("")}
                            </div>
                          </div>
                        `
                        : ""}
                    </div>
                  `
                  : ""}
              </div>
            `
            : ""}
        </div>
      `
      : "";

    const isCompact = Boolean(this._config?.compact);
    const compactTab = this._compactMediaTab || "favorites";

    return `
      <div class="media-studio-wrapper" style="display: flex; flex-direction: column; gap: 14px;">
        ${roomPillsHtml}
        ${browsePanelHtml}
        ${activeMode === "watch"
          ? watchModeHtml
          : isCompact
            ? `
              <div style="display: flex; flex-direction: column; gap: 10px;">
                ${nowPlayingHtml}
                <div class="compact-media-tabs"${this._config?.show_header === false ? ' style="grid-template-columns: repeat(3, 1fr) auto;"' : ""}>
                  <button type="button" class="compact-media-tab btn-compact-media-tab ${compactTab === "favorites" ? "active" : ""}" data-compact-tab="favorites">
                    ★ Favorites${favorites.length ? ` (${favorites.length})` : ""}
                  </button>
                  <button type="button" class="compact-media-tab btn-compact-media-tab ${compactTab === "volumes" ? "active" : ""}" data-compact-tab="volumes">
                    🎚️ Rooms (${mixerZones.length})
                  </button>
                  <button type="button" class="compact-media-tab btn-compact-media-tab ${compactTab === "pro" ? "active" : ""}" data-compact-tab="pro">
                    🎛️ Pro
                  </button>
                  ${this._config?.show_header === false
                    ? `<button type="button" class="compact-media-tab" id="btn-open-themes" title="Personalize Theme" style="padding: 6px 9px;">🎨</button>`
                    : ""}
                </div>
                <div class="compact-media-tab-panel">
                  ${compactTab === "volumes" ? mixerAndJoinHtml : compactTab === "pro" ? proDrawerHtml : favoritesHtml}
                </div>
              </div>
            `
            : `
              <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; align-items: start;">
                <div style="display: flex; flex-direction: column; gap: 14px;">
                  ${nowPlayingHtml}
                  ${mixerAndJoinHtml}
                </div>
                <div style="display: flex; flex-direction: column; gap: 14px;">
                  ${favoritesHtml}
                </div>
              </div>
              ${proDrawerHtml}
            `}
      </div>
    `;
  },

  _renderVisionTab() {
    const fusedSensorId = this._resolveOtisEntityId("sensor.otis_fused_presence");
    const fusedSensor = this._hass?.states?.[fusedSensorId];
    const fusedAttrs = fusedSensor?.attributes || {};
    const visionTopo = this._capabilityMap?.vision_topology || {};
    const pres = fusedAttrs.rooms ? fusedAttrs : (visionTopo.presence || {});
    const rooms = pres.rooms || {};
    const cameras = visionTopo.cameras || [];
    const recentAudits = visionTopo.recent_audits || [];
    const occCount = pres.occupied_count ?? 0;
    const microCount = pres.micro_presence_count ?? 0;
    const likelyCount = pres.likely_count ?? 0;
    const vacantCount = pres.vacant_count ?? 0;
    const roomEntries = Object.values(rooms);
    const sentinelSensorId = this._resolveOtisEntityId("sensor.otis_perimeter_sentinel");
    const lastVoiceAnnouncement = this._hass?.states?.[sentinelSensorId]?.attributes?.last_voice_announcement;

    return `
      <div class="vision-panel">
        ${this._renderPreconditioningChip()}
        ${lastVoiceAnnouncement
        ? `
            <div style="margin-bottom: 12px; padding: 10px 14px; border-radius: 10px; background: rgba(14, 165, 233, 0.12); border: 1px solid rgba(14, 165, 233, 0.35); font-size: 0.8rem; display: flex; align-items: center; justify-content: space-between; gap: 10px;">
              <div style="display: flex; align-items: center; gap: 8px;">
                <span style="font-size: 1.15rem;">🔊</span>
                <div>
                  <div style="font-weight: 700; color: var(--otis-primary, #38bdf8);">Latest Proactive Voice Alert:</div>
                  <div style="color: var(--otis-text); margin-top: 2px;">
                    "${this._escapeHtml(lastVoiceAnnouncement)}"
                  </div>
                </div>
              </div>
              <button type="button" class="subview-chip btn-repeat-alert-voice" title="Re-broadcast announcement across household speakers" style="padding: 4px 10px; font-size: 0.72rem; white-space: nowrap; cursor: pointer; background: rgba(14, 165, 233, 0.25); border: 1px solid rgba(14, 165, 233, 0.45); color: #fff;">
                📢 Re-announce
              </button>
            </div>
            `
        : ""
      }
        <div class="vision-overview-card">
          <div class="vision-stats-row">
            <span style="font-weight: 700; font-size: 0.88rem; color: var(--otis-primary);">👁️ Presence Status:</span>
            <span class="vision-stat-chip ${pres.household_present !== false ? 'occupied' : 'vacant'}">
              ${pres.household_present !== false ? "🏠 Household Present" : "🚪 Away Mode"}
            </span>
            <span class="vision-stat-chip occupied">🟢 ${occCount} Occupied</span>
            ${microCount > 0 ? `<span class="vision-stat-chip micro_presence">🟣 ${microCount} Micro-Presence</span>` : ""}
            ${likelyCount > 0 ? `<span class="vision-stat-chip likely">🟡 ${likelyCount} Likely</span>` : ""}
            <span class="vision-stat-chip vacant">⚪ ${vacantCount} Vacant</span>
          </div>
          <button type="button" class="btn-toolbar" id="btn-refresh-vision" style="font-size: 0.76rem; padding: 4px 10px;">
            🔄 Fuse Presence
          </button>
        </div>

        <div class="vision-section-title">
          <span>📡 Multimodal Presence Fusion (BLE Trilateration + mmWave Radar + Thermal + Acoustic)</span>
        </div>

        <div class="presence-grid">
          ${roomEntries.length === 0
        ? `<div style="grid-column: 1/-1; padding: 20px; text-align: center; color: var(--otis-text-muted);">
                  Scanning presence sensors and spatial areas...
                </div>`
        : roomEntries
          .map((r) => {
            const statusClass = r.status || "vacant";
            const pct = r.confidence_percent ?? 0;
            const s = r.modalities || r.sensors || {};
            const mmwave = s.mmwave || {};
            const thermal = s.thermal || {};
            const ble = s.ble || s.ble_beacon || {};
            const acoustic = s.acoustic || {};
            const pir = s.pir || {};
            const media = s.media || {};
            const lightsOn = s.lights_on || 0;

            let badgeText = "⚪ VACANT";
            if (statusClass === "micro_presence") {
              badgeText = "🟣 MICRO-PRESENCE";
            } else if (statusClass === "occupied") {
              badgeText = "🟢 OCCUPIED";
            } else if (statusClass === "likely_occupied" || statusClass === "likely") {
              badgeText = "🟡 LIKELY";
            }

            let pirText = pir.active ? "Motion Active" : pir.seconds_since_motion ? `${Math.round(pir.seconds_since_motion / 60) || 1}m ago` : "Idle";

            return `
                    <div class="presence-card">
                      <div class="presence-card-head">
                        <span class="presence-room-name">
                          ${this._escapeHtml(r.area_name)}
                          ${r.attributed_user ? `<span style="font-size: 0.72rem; color: #38bdf8; margin-left: 6px; font-weight: 600;">👤 ${this._escapeHtml(r.attributed_user)}</span>` : ""}
                        </span>
                        <span class="presence-badge ${statusClass}">
                          ${badgeText} • ${pct}%
                        </span>
                      </div>
                      <div class="presence-bar-track">
                        <div class="presence-bar-fill ${statusClass}" style="width: ${Math.max(4, pct)}%;"></div>
                      </div>
                      <div class="presence-sensors-row">
                        <span class="presence-sensor-pill ${mmwave.active ? 'active' : ''}" title="mmWave Micro-movement Radar (breathing / stationary / moving targets)">
                          📡 mmWave: ${mmwave.mode && mmwave.mode !== 'clear' ? this._escapeHtml(mmwave.mode) : (mmwave.active ? 'Active' : 'Idle')}
                        </span>
                        <span class="presence-sensor-pill ${thermal.detected ? 'active' : ''}" title="Thermal Infrared Heat Signature (human body vs pets/appliances)">
                          🌡️ Thermal: ${thermal.detected ? `Body Heat (${Number.isFinite(Number(thermal.delta_c)) && Number(thermal.delta_c) !== 0 ? '+' + Number(thermal.delta_c) + '°C' : 'Human'})` : (thermal.target_type === 'pet_or_appliance' ? 'Pet Filtered' : 'None')}
                        </span>
                        ${ble.active || r.attributed_user ? `
                        <span class="presence-sensor-pill active" title="BLE Beacon Proximity &amp; Trilateration">
                          📍 BLE: ${this._escapeHtml(r.attributed_user || ble.user || (ble.distance_m ? ble.distance_m + 'm' : 'Near'))}
                        </span>` : ""}
                        ${acoustic.detected ? `
                        <span class="presence-sensor-pill active" title="Acoustic Footprinting (speech / footsteps / decibel spike)">
                          🎙️ Sound: ${this._escapeHtml(acoustic.event_type || 'Active')}
                        </span>` : ""}
                        <span class="presence-sensor-pill ${pir.active ? 'active' : ''}" title="PIR Motion Sensor">
                          🏃 PIR: ${pirText}
                        </span>
                        <span class="presence-sensor-pill ${media.playing || media.active ? 'active' : ''}" title="Audio/Video Playback Presence">
                          🎵 Media: ${media.playing || media.active ? 'Playing' : 'Off'}
                        </span>
                        ${lightsOn > 0 ? `<span class="presence-sensor-pill active" title="Lights On">💡 ${lightsOn} On</span>` : ""}
                      </div>
                    </div>
                  `;
          })
          .join("")
      }
        </div>

        <div class="vision-section-title" style="margin-top: 10px;">
          <span>📷 Security Cameras &amp; Gemini Vision Anomaly Analysis</span>
        </div>

        <div class="camera-grid">
          ${cameras.length === 0
        ? `<div style="grid-column: 1/-1; padding: 20px; text-align: center; color: var(--otis-text-muted);">
                  No security cameras discovered in Home Assistant.
                </div>`
        : cameras
          .map((cam) => {
            const audit = this._cameraAudits[cam.entity_id] || recentAudits.find((a) => a.camera === cam.entity_id);
            const isAnalyzing = this._analyzingCamera === cam.entity_id;
            const tagList = audit?.detected_objects || [];

            const camState = this._hass?.states?.[cam.entity_id];
            const token = camState?.attributes?.access_token || cam.access_token;
            const entityPic = camState?.attributes?.entity_picture || cam.entity_picture;
            let imgSrc = entityPic;
            if (!imgSrc && token) {
              imgSrc = `/api/camera_proxy/${encodeURIComponent(cam.entity_id)}?token=${encodeURIComponent(token)}&time=${Date.now()}`;
            }

            return `
                    <div class="camera-card">
                      <div class="camera-preview-container" data-cam-id="${this._escapeHtml(cam.entity_id)}" title="Click to view live stream" style="cursor: pointer;">
                        ${imgSrc
                ? `<img class="camera-preview-img" 
                                   src="${this._escapeHtml(imgSrc)}" 
                                   alt="${this._escapeHtml(cam.name)}" 
                                   loading="lazy" 
                                   data-img-fallback="sibling" />`
                : ""
              }
                        <div class="camera-preview-fallback" style="display: ${imgSrc ? "none" : "flex"}; align-items: center; justify-content: center; height: 100%; min-height: 140px; background: #0f172a; color: var(--otis-text-muted);">
                          <span>📹 Live Camera Ready</span>
                        </div>
                        <span class="camera-cam-badge">
                          ${cam.is_doorbell ? "🔔 Doorbell" : cam.is_perimeter ? "🛡️ Perimeter" : "📹 Interior"}
                        </span>
                      </div>
                      <div class="camera-card-body">
                        <div class="camera-card-title">
                          <span>${this._escapeHtml(cam.name)}</span>
                          <span style="font-size: 0.72rem; color: var(--otis-text-muted);">${this._escapeHtml(cam.area_name || "")}</span>
                        </div>
                        <button type="button" 
                                class="btn-analyze-camera" 
                                data-camera="${this._escapeHtml(cam.entity_id)}" 
                                ${isAnalyzing ? "disabled" : ""}>
                          ${isAnalyzing ? "⏳ Analyzing Frame..." : "✨ Analyze with Gemini Vision"}
                        </button>
                        ${audit
                ? `
                            <div class="vision-audit-result">
                              <div style="display: flex; align-items: center; justify-content: space-between;">
                                <strong style="color: ${audit.status === 'normal' ? '#34d399' : '#fbbf24'};">
                                  ${this._escapeHtml(audit.status?.toUpperCase() || 'AUDIT')}
                                </strong>
                                <span style="font-size: 0.66rem; color: var(--otis-text-muted);">
                                  ${new Date(audit.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                                </span>
                              </div>
                              <div>${this._escapeHtml(audit.summary || audit.safety_assessment || '')}</div>
                              ${tagList.length > 0
                  ? `<div style="display: flex; gap: 4px; flex-wrap: wrap; margin-top: 4px;">
                                      ${tagList.map((t) => `<span class="tag-pill">${t === 'package' ? '📦 package' : t === 'person' ? '👤 person' : t === 'vehicle' ? '🚗 vehicle' : this._escapeHtml(t)}</span>`).join('')}
                                    </div>`
                  : ''
                }
                            </div>
                          `
                : ""
              }
                      </div>
                    </div>
                  `;
          })
          .join("")
      }
        </div>
      </div>
    `;
  },

  _applianceGlyphKey(kind) {
    const map = {
      smoke_co: "detector", leak_sensor: "drop", gas_detector: "flame", oven: "flame",
      thermostat: "dial", fan: "fan", air_purifier: "fan", humidifier: "drop", dehumidifier: "drop",
      lock: "lock", garage: "garage", cover: "garage",
      ev_charger: "bolt", smart_plug: "bolt", ups: "bolt",
      access_point: "wifi", network_switch: "wifi", nas: "box", printer: "box",
      washer: "drum", dryer: "drum", dishwasher: "drum",
    };
    return map[String(kind || "")] || "gear";
  },

  _applianceGlyphSvg(kind) {
    // Theme-aware vector glyphs: stroke/fill come from CSS variables, animation from `.tone-*` classes.
    const g = this._applianceGlyphKey(kind);
    const shapes = {
      detector: '<circle class="g-stroke" cx="24" cy="24" r="14"/><circle class="g-fill g-pulse" cx="24" cy="24" r="4.5"/><path class="g-stroke g-wave" d="M14 24a10 10 0 0 1 20 0M18 24a6 6 0 0 1 12 0"/>',
      drop: '<path class="g-stroke g-fillsoft" d="M24 7c6 8 11 13 11 20a11 11 0 0 1-22 0c0-7 5-12 11-20z"/><path class="g-stroke g-wave" d="M18 29a6 6 0 0 0 6 6"/>',
      flame: '<path class="g-stroke g-fillsoft g-flicker" d="M24 6c1 7 9 10 9 20a9 9 0 0 1-18 0c0-5 3-7 4-11 2 2 3 3 5-9z"/>',
      dial: '<circle class="g-stroke" cx="24" cy="24" r="15"/><path class="g-stroke g-needle" d="M24 24l7-8"/><circle class="g-fill" cx="24" cy="24" r="2.5"/>',
      fan: '<g class="g-spin"><path class="g-fillsoft g-stroke" d="M24 24c-1-9 3-14 8-13 3 1 3 6-2 9zM24 24c8-4 14-1 14 4 0 3-5 4-10 0zM24 24c1 9-3 14-8 13-3-1-3-6 2-9z"/></g><circle class="g-fill" cx="24" cy="24" r="2.5"/>',
      lock: '<rect class="g-stroke g-fillsoft" x="12" y="21" width="24" height="18" rx="4"/><path class="g-stroke" d="M17 21v-5a7 7 0 0 1 14 0v5"/><circle class="g-fill" cx="24" cy="30" r="2.5"/>',
      garage: '<path class="g-stroke" d="M8 40V18l16-9 16 9v22"/><path class="g-stroke g-fillsoft g-slide" d="M14 40V24h20v16M14 29h20M14 34h20"/>',
      bolt: '<path class="g-stroke g-fillsoft g-pulse" d="M27 6L13 27h9l-2 15 14-21h-9z"/>',
      wifi: '<path class="g-stroke g-wave" d="M8 19a23 23 0 0 1 32 0M13 26a16 16 0 0 1 22 0M18 33a8 8 0 0 1 12 0"/><circle class="g-fill" cx="24" cy="39" r="2.5"/>',
      drum: '<rect class="g-stroke" x="9" y="7" width="30" height="34" rx="5"/><circle class="g-stroke g-fillsoft" cx="24" cy="26" r="9"/><path class="g-stroke g-wave g-spin" d="M18 26a6 6 0 0 1 12 0"/><circle class="g-fill" cx="15" cy="13" r="1.6"/>',
      box: '<rect class="g-stroke g-fillsoft" x="9" y="12" width="30" height="24" rx="4"/><path class="g-stroke" d="M15 20h18M15 26h10"/><circle class="g-fill g-pulse" cx="33" cy="30" r="2"/>',
      gear: '<circle class="g-stroke g-fillsoft" cx="24" cy="24" r="7"/><path class="g-stroke g-spin" d="M24 8v5M24 35v5M8 24h5M35 24h5M13 13l3.5 3.5M31.5 31.5L35 35M13 35l3.5-3.5M31.5 16.5L35 13"/>',
    };
    return `<svg class="appliance-glyph glyph-${g}" viewBox="0 0 48 48" aria-hidden="true">${shapes[g] || shapes.gear}</svg>`;
  },

  _renderApplianceCard(overrideCfg = null, cardKey = "single") {
    const cfg = overrideCfg || this._config || {};
    const emap = cfg.entities || {};
    const detailsOpenMap = this._applianceDetailsOpenMap || {};
    const isDetailsOpen = cardKey === "single"
      ? Boolean(this._applianceDetailsOpen || detailsOpenMap[cardKey])
      : Boolean(detailsOpenMap[cardKey]);
    const states = this._hass?.states || {};
    const getSt = (eid) => (eid && states[eid] ? states[eid] : null);
    const fmtName = (eid, st) => {
      const raw = st?.attributes?.friendly_name || (eid ? eid.split(".")[1].replace(/_/g, " ") : "");
      return String(raw || eid || "");
    };
    const fmtVal = (st) => {
      if (!st) return "—";
      const val = String(st.state ?? "unknown");
      const unit = st.attributes?.unit_of_measurement ? ` ${st.attributes.unit_of_measurement}` : "";
      return `${val}${unit}`;
    };

    const statusEid = emap.status || null;
    const statusSt = getSt(statusEid);
    const statusRaw = String(statusSt?.state || "idle");
    const extraStatusIds = Array.isArray(emap.extra_status) ? emap.extra_status : [];
    const jobEid = extraStatusIds[0] || null;
    const jobSt = getSt(jobEid);
    const jobRaw = jobSt ? String(jobSt.state || "") : "";

    const runningEid = emap.running || null;
    const runningSt = getSt(runningEid);
    const powerEid = emap.power || null;
    const powerSt = getSt(powerEid);
    const powerNum = powerSt ? Number(powerSt.state) : NaN;
    const energyEid = emap.energy || null;
    const energySt = getSt(energyEid);

    const progressEid = emap.progress || null;
    const progressSt = getSt(progressEid);
    const rawPct = progressSt ? Number(progressSt.state) : NaN;
    const hasPct = Number.isFinite(rawPct) && rawPct >= 0 && rawPct <= 100;

    const isRunning =
      runningSt?.state === "on" ||
      ["run", "running", "drying", "washing", "cooling", "heating", "active", "cleaning", "charging"].includes(
        statusRaw.toLowerCase()
      ) ||
      (jobRaw && !["none", "idle", "stop", "stopped", "off", "unknown", "unavailable", "finish", "finished"].includes(jobRaw.toLowerCase())) ||
      (Number.isFinite(powerNum) && powerNum >= 15);

    const etaEid = emap.eta || null;
    const etaSt = getSt(etaEid);
    let etaDisplay = "";
    if (etaSt && etaSt.state && !["unknown", "unavailable", "none"].includes(String(etaSt.state).toLowerCase())) {
      const parsedMs = Date.parse(etaSt.state);
      if (Number.isFinite(parsedMs)) {
        const diffMin = Math.round((parsedMs - Date.now()) / 60000);
        const timeStr = new Date(parsedMs).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        if (diffMin > 0 && diffMin < 1440) {
          const hrs = Math.floor(diffMin / 60);
          const mins = diffMin % 60;
          etaDisplay = hrs > 0 ? `${hrs}h ${mins}m left • ${timeStr}` : `${mins}m left • ${timeStr}`;
        } else if (isRunning) {
          etaDisplay = `Finishes ${timeStr}`;
        }
      } else {
        etaDisplay = String(etaSt.state);
      }
    }

    // Safety devices: any triggered safety/problem binary_sensor flips the whole card into alert tone.
    const safetyClasses = ["smoke", "carbon_monoxide", "moisture", "gas", "safety", "heat", "problem", "tamper"];
    const alertWords = ["alarm", "smoke", "detected", "leak", "wet", "danger", "emergency"];
    const isAlert = [statusEid, ...extraStatusIds].some((eid) => {
      const st = getSt(eid);
      if (!st) return false;
      const stateLow = String(st.state || "").toLowerCase();
      if (String(eid).startsWith("binary_sensor.")) {
        return stateLow === "on" && safetyClasses.includes(String(st.attributes?.device_class || ""));
      }
      return alertWords.some((w) => stateLow === w);
    });
    const isOffline = !isAlert && [statusSt, runningSt].every((st) => !st || ["unavailable", "unknown"].includes(String(st.state)));
    const tone = isAlert ? "alert" : isRunning ? "run" : isOffline ? "offline" : "ok";
    const category = String(cfg.device_category || "appliance").replace(/[^a-z_]/g, "");
    const kindClass = String(cfg.appliance_kind || "appliance").replace(/[^a-z_]/g, "");

    const radius = 27;
    const circumference = 2 * Math.PI * radius;
    const ringPct = hasPct ? rawPct : isRunning || isAlert ? 100 : 0;
    const dashOffset = circumference * (1 - ringPct / 100);
    const pctBadge = hasPct && (isRunning || rawPct > 0) ? `${Math.round(rawPct)}%` : "";

    const controlIds = [
      ...(Array.isArray(emap.controls) ? emap.controls : []),
      ...(Array.isArray(emap.settings) ? emap.settings : []),
    ];
    const telemetryIds = Array.isArray(emap.telemetry) ? emap.telemetry : [];
    const detailIds = [
      ...extraStatusIds.slice(1),
      ...telemetryIds,
      ...(Array.isArray(emap.details) ? emap.details : []),
    ].filter((eid) => Boolean(eid));

    const fmtOption = (rawOpt) => {
      const s = String(rawOpt ?? "").trim();
      if (!s) return "";
      // Preserve options that already have human spaces/mixed case (e.g. "Zero G", "TV")
      if (/[A-Z]/.test(s) && !s.includes("_")) return s;
      return s
        .replace(/[_-]+/g, " ")
        .replace(/\s+/g, " ")
        .trim()
        .split(" ")
        .map((w) => {
          const low = w.toLowerCase();
          if (["tv", "ac", "hd", "led", "uv", "eco", "auto"].includes(low) && low.length <= 2) {
            return low.toUpperCase();
          }
          return w.charAt(0).toUpperCase() + w.slice(1);
        })
        .join(" ");
    };
    const rawCardTitle = String(cfg.title || "").replace(/^[^\w]+/, "").trim();
    const cleanControlLabel = (rawLabel) => {
      let lbl = String(rawLabel || "").trim();
      if (!lbl) return lbl;
      // Strip repeated device title / brand prefix tokens (e.g. "Super Sleep SleepNumber Super Sleep Amy Firmness" -> "Amy Firmness")
      if (rawCardTitle) {
        const escapedTitle = rawCardTitle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        lbl = lbl.replace(new RegExp(`^(?:${escapedTitle}\\s+)+`, "i"), "").trim();
      }
      lbl = lbl.replace(/^(?:sleep\s*number|sleepnumber)\s+/i, "").trim();
      if (rawCardTitle) {
        const escapedTitle = rawCardTitle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        lbl = lbl.replace(new RegExp(`^(?:${escapedTitle}\\s+)+`, "i"), "").trim();
      }
      return lbl || String(rawLabel || "").trim();
    };

    const controlsHtml = controlIds
      .map((eid) => {
        const st = getSt(eid);
        const dom = String(eid).split(".")[0];
        const label = cleanControlLabel(fmtName(eid, st));
        const val = String(st?.state ?? "unknown");
        if (dom === "select" || dom === "input_select") {
          const opts = Array.isArray(st?.attributes?.options) ? st.attributes.options : [];
          if (opts.length > 0 && opts.length <= 5) {
            return `
              <div class="appliance-control-row">
                <span class="appliance-control-label">${this._escapeHtml(label)}</span>
                <div class="appliance-pill-group">
                  ${opts
                    .map(
                      (opt) => `
                    <button type="button" class="appliance-pill-btn appliance-select-pill ${String(opt) === val ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-option="${this._escapeHtml(opt)}">
                      ${this._escapeHtml(fmtOption(opt))}
                    </button>`
                    )
                    .join("")}
                </div>
              </div>`;
          }
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <select class="appliance-select-dropdown" data-entity-id="${this._escapeHtml(eid)}">
                ${opts.map((opt) => `<option value="${this._escapeHtml(opt)}" ${String(opt) === val ? "selected" : ""}>${this._escapeHtml(fmtOption(opt))}</option>`).join("")}
              </select>
            </div>`;
        }
        if (dom === "switch" || dom === "input_boolean" || dom === "light") {
          const isOn = val === "on";
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <button type="button" class="appliance-pill-btn appliance-switch-toggle ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
                ${isOn ? "● ON" : "○ OFF"}
              </button>
            </div>`;
        }
        if (dom === "button" || dom === "input_button") {
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <button type="button" class="appliance-pill-btn appliance-button-press" data-entity-id="${this._escapeHtml(eid)}">
                ▶ Press
              </button>
            </div>`;
        }
        if (dom === "number" || dom === "input_number") {
          const minV = Number.isFinite(Number(st?.attributes?.min)) ? Number(st.attributes.min) : 0;
          const maxV = Number.isFinite(Number(st?.attributes?.max)) ? Number(st.attributes.max) : 100;
          const stepV = Number.isFinite(Number(st?.attributes?.step)) ? Number(st.attributes.step) : 1;
          const curV = Number.isFinite(Number(val)) ? Number(val) : minV;
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}: <strong>${this._escapeHtml(fmtVal(st))}</strong></span>
              <input type="range" class="appliance-number-slider" data-entity-id="${this._escapeHtml(eid)}" min="${minV}" max="${maxV}" step="${stepV}" value="${curV}" />
            </div>`;
        }
        if (dom === "vacuum") {
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <div class="appliance-pill-group">
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="start">▶ Start</button>
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="stop">■ Stop</button>
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="return_to_base">🏠 Dock</button>
              </div>
            </div>`;
        }
        if (dom === "lawn_mower") {
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <div class="appliance-pill-group">
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="start_mowing">▶ Mow</button>
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="pause">⏸ Pause</button>
                <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="dock">🏠 Dock</button>
              </div>
            </div>`;
        }
        if (dom === "valve") {
          const isOpen = val === "open" || val === "opening";
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <button type="button" class="appliance-pill-btn room-domain-action ${isOpen ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-domain="valve" data-service="${isOpen ? "close_valve" : "open_valve"}">
                ${isOpen ? "Close" : "Open"}
              </button>
            </div>`;
        }
        const domSvcs = this._hass?.services?.[dom] || {};
        if (domSvcs.toggle || domSvcs.turn_on || ["water_heater", "siren", "remote", "humidifier", "fan"].includes(dom)) {
          const isOn = ["on", "open", "playing", "cleaning", "heating", "cooling", "mowing"].includes(val.toLowerCase());
          const svc = domSvcs.toggle ? "toggle" : (isOn && domSvcs.turn_off ? "turn_off" : "turn_on");
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <button type="button" class="appliance-pill-btn room-domain-action ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-domain="${this._escapeHtml(dom)}" data-service="${this._escapeHtml(svc)}">
                ${isOn ? "● ON" : "○ OFF"}
              </button>
            </div>`;
        }
        if (domSvcs.press) {
          return `
            <div class="appliance-control-row">
              <span class="appliance-control-label">${this._escapeHtml(label)}</span>
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="${this._escapeHtml(dom)}" data-service="press">
                ▶ Press
              </button>
            </div>`;
        }
        return `
          <div class="appliance-control-row">
            <span class="appliance-control-label">${this._escapeHtml(label)}</span>
            <button type="button" class="appliance-pill-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              ${this._escapeHtml(val)}
            </button>
          </div>`;
      })
      .join("");

    const statusIsSafetyBinary =
      String(statusEid || "").startsWith("binary_sensor.") && safetyClasses.includes(String(statusSt?.attributes?.device_class || ""));
    const primaryLabel = statusIsSafetyBinary
      ? isAlert ? "⚠ Alert" : isOffline ? "Offline" : "✓ All clear"
      : jobRaw && !["none", "unknown", "unavailable"].includes(jobRaw.toLowerCase())
        ? `${statusRaw} • ${jobRaw}`
        : statusRaw;

    return `
      <div class="otis-appliance-card tone-${tone} cat-${category} kind-${kindClass}">
        <div class="appliance-hero">
          <div class="appliance-ring-wrap appliance-more-info" data-entity-id="${this._escapeHtml(progressEid || statusEid || "")}" title="Click for details">
            <svg class="appliance-ring-svg" viewBox="0 0 68 68">
              <circle class="appliance-ring-bg" cx="34" cy="34" r="${radius}"></circle>
              <circle class="appliance-ring-fg ${isRunning ? "is-running" : ""}" cx="34" cy="34" r="${radius}" stroke-dasharray="${circumference.toFixed(2)}" stroke-dashoffset="${dashOffset.toFixed(2)}"></circle>
            </svg>
            <div class="appliance-ring-center">
              ${this._applianceGlyphSvg(cfg.appliance_kind)}
              ${pctBadge ? `<span class="appliance-pct">${this._escapeHtml(pctBadge)}</span>` : ""}
            </div>
          </div>
          <div class="appliance-meta">
            <div class="appliance-title-row">
              <span class="appliance-title">${this._escapeHtml(cfg.title || "Appliance")}</span>
              <span class="appliance-status-badge appliance-more-info ${isRunning ? "is-running" : ""} ${isAlert ? "is-alert" : ""}" data-entity-id="${this._escapeHtml(statusEid || runningEid || "")}">
                ${this._escapeHtml(primaryLabel)}
              </span>
            </div>
            <div class="appliance-chips">
              ${etaDisplay ? `<span class="appliance-chip appliance-more-info" data-entity-id="${this._escapeHtml(etaEid)}">⏱️ ${this._escapeHtml(etaDisplay)}</span>` : ""}
              ${powerSt ? `<span class="appliance-chip appliance-more-info" data-entity-id="${this._escapeHtml(powerEid)}">⚡ ${this._escapeHtml(fmtVal(powerSt))}</span>` : ""}
              ${energySt ? `<span class="appliance-chip appliance-more-info" data-entity-id="${this._escapeHtml(energyEid)}">🔋 ${this._escapeHtml(fmtVal(energySt))}</span>` : ""}
              ${runningSt && !powerSt ? `<span class="appliance-chip appliance-more-info" data-entity-id="${this._escapeHtml(runningEid)}">⏻ ${this._escapeHtml(runningSt.state)}</span>` : ""}
            </div>
          </div>
        </div>
        ${controlsHtml ? `<div class="appliance-controls">${controlsHtml}</div>` : ""}
        ${detailIds.length > 0
          ? `
          <button type="button" class="appliance-details-toggle" data-appl-key="${this._escapeHtml(cardKey)}" ${cardKey === "single" ? 'id="btn-appliance-details-toggle"' : ""}>
            <span>Details &amp; Diagnostics (${detailIds.length})</span>
            <span>${isDetailsOpen ? "▴ Hide" : "▾ Show"}</span>
          </button>
          ${isDetailsOpen
            ? `
            <div class="appliance-details-grid">
              ${detailIds
                .map((eid) => {
                  const st = getSt(eid);
                  return `
                  <div class="appliance-detail-row appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                    <span class="appliance-detail-name" title="${this._escapeHtml(fmtName(eid, st))}">${this._escapeHtml(fmtName(eid, st))}</span>
                    <span class="appliance-detail-val">${this._escapeHtml(fmtVal(st))}</span>
                  </div>`;
                })
                .join("")}
            </div>`
            : ""}`
          : ""}
      </div>
    `;
  },

  _roomGlyphSvg(kind, isActive = false) {
    const activeCls = isActive ? "is-active" : "";
    const shapes = {
      light: '<path class="rg-stroke rg-fillsoft" d="M18 30c-4-3-6-7-6-11a12 12 0 1 1 24 0c0 4-2 8-6 11v4H18v-4z"/><line class="rg-stroke" x1="19" y1="38" x2="29" y2="38"/><line class="rg-stroke" x1="21" y1="42" x2="27" y2="42"/><path class="rg-accent rg-rays" d="M24 2v4M7 11l3 2M41 11l-3 2M4 22h4M40 22h4"/>',
      media: '<rect class="rg-stroke rg-fillsoft" x="6" y="10" width="36" height="24" rx="4"/><line class="rg-stroke" x1="16" y1="40" x2="32" y2="40"/><line class="rg-stroke" x1="24" y1="34" x2="24" y2="40"/><path class="rg-accent rg-wave" d="M16 25v-6M21 27v-10M27 26v-8M32 24v-4"/>',
      speaker: '<rect class="rg-stroke rg-fillsoft" x="12" y="6" width="24" height="36" rx="4"/><circle class="rg-stroke" cx="24" cy="15" r="3"/><circle class="rg-stroke rg-accent" cx="24" cy="29" r="7"/><circle class="rg-fill" cx="24" cy="29" r="2.2"/>',
      climate: '<path class="rg-stroke rg-fillsoft" d="M28 28.5V12a4 4 0 0 0-8 0v16.5a8 8 0 1 0 8 0z"/><circle class="rg-accent rg-fill" cx="24" cy="34" r="4"/><line class="rg-accent" x1="24" y1="20" x2="24" y2="32"/>',
      fan: '<circle class="rg-stroke" cx="24" cy="24" r="3"/><path class="rg-stroke rg-fillsoft rg-spin" d="M24 21c-2-7 1-13 5-13s6 5 2 10M27 24c7-2 13 1 13 5s-5 6-10 2M24 27c2 7-1 13-5 13s-6-5-2-10M21 24c-7 2-13-1-13-5s5-6 10-2"/>',
      lock: '<rect class="rg-stroke rg-fillsoft" x="11" y="21" width="26" height="20" rx="4"/><path class="rg-stroke rg-shackle" d="M16 21v-5a8 8 0 0 1 16 0v5"/><circle class="rg-accent rg-fill" cx="24" cy="31" r="2.8"/>',
      cover: '<rect class="rg-stroke rg-fillsoft" x="8" y="8" width="32" height="32" rx="3"/><line class="rg-stroke" x1="8" y1="16" x2="40" y2="16"/><line class="rg-accent" x1="8" y1="23" x2="40" y2="23"/><line class="rg-accent" x1="8" y1="30" x2="40" y2="30"/>',
      camera: '<rect class="rg-stroke rg-fillsoft" x="6" y="14" width="26" height="20" rx="4"/><polygon class="rg-stroke rg-fillsoft" points="32,20 42,14 42,34 32,28"/><circle class="rg-accent rg-fill" cx="15" cy="24" r="3"/>',
      shield: '<path class="rg-stroke rg-fillsoft" d="M24 6l15 6v11c0 10-6.5 16-15 19-8.5-3-15-9-15-19V12l15-6z"/><path class="rg-accent" d="M17 24l5 5 9-10"/>',
      valve: '<line class="rg-stroke" x1="6" y1="28" x2="42" y2="28"/><rect class="rg-stroke rg-fillsoft" x="16" y="22" width="16" height="12" rx="2"/><line class="rg-accent" x1="24" y1="12" x2="24" y2="22"/><line class="rg-accent" x1="15" y1="12" x2="33" y2="12"/>',
      plug: '<path class="rg-stroke rg-fillsoft" d="M15 18h18v7a9 9 0 0 1-18 0v-7z"/><line class="rg-stroke" x1="19" y1="10" x2="19" y2="18"/><line class="rg-stroke" x1="29" y1="10" x2="29" y2="18"/><line class="rg-accent" x1="24" y1="34" x2="24" y2="42"/>',
      scene: '<polygon class="rg-stroke rg-fillsoft" points="24,6 28.5,17.5 41,19 31.5,27 34.5,39.5 24,33 13.5,39.5 16.5,27 7,19 19.5,17.5"/>',
      sensor: '<circle class="rg-stroke rg-fillsoft" cx="24" cy="24" r="6"/><path class="rg-accent" d="M13 13a15.5 15.5 0 0 0 0 22M35 13a15.5 15.5 0 0 1 0 22"/>',
    };
    return `<svg class="room-glyph glyph-${this._escapeHtml(kind)} ${activeCls}" viewBox="0 0 48 48" aria-hidden="true">${shapes[kind] || shapes.plug}</svg>`;
  },

  _renderRoomView() {
    const cfg = this._config || {};
    const rd = cfg.room_data || {};
    const states = this._hass?.states || {};
    const getSt = (eid) => (eid && states[eid] ? states[eid] : null);
    const fmtName = (eid, st) => {
      const raw = st?.attributes?.friendly_name || (eid ? String(eid).split(".").slice(1).join(".").replace(/_/g, " ") : "");
      return String(raw || eid || "");
    };
    const fmtVal = (st) => {
      if (!st) return "—";
      const val = String(st.state ?? "unknown");
      const unit = st.attributes?.unit_of_measurement ? ` ${st.attributes.unit_of_measurement}` : "";
      return `${val}${unit}`;
    };

    const lights = Array.isArray(rd.lights) ? rd.lights : [];
    const media = rd.media && typeof rd.media === "object" ? rd.media : {};
    const mediaPlayers = Array.isArray(media.players) ? media.players : [];
    const mediaRemotes = Array.isArray(media.remotes) ? media.remotes : [];
    const dspEntities = Array.isArray(media.dsp_entities) ? media.dsp_entities : [];
    const dspByPlayer = media.dsp_by_player && typeof media.dsp_by_player === "object" ? media.dsp_by_player : {};
    const climate = rd.climate && typeof rd.climate === "object" ? rd.climate : {};
    const thermostats = Array.isArray(climate.thermostats) ? climate.thermostats : [];
    const fans = Array.isArray(climate.fans) ? climate.fans : [];
    const climateSensors = Array.isArray(climate.sensors) ? climate.sensors : [];
    const security = rd.security && typeof rd.security === "object" ? rd.security : {};
    const locks = Array.isArray(security.locks) ? security.locks : [];
    const covers = Array.isArray(security.covers) ? security.covers : [];
    const alarms = Array.isArray(security.alarms) ? security.alarms : [];
    const valves = Array.isArray(security.valves) ? security.valves : [];
    const secSensors = Array.isArray(security.sensors) ? security.sensors : [];
    const cameras = Array.isArray(rd.cameras) ? rd.cameras : [];
    const appliances = Array.isArray(rd.appliances) ? rd.appliances : [];
    const controls = rd.controls && typeof rd.controls === "object" ? rd.controls : {};
    const switches = Array.isArray(controls.switches) ? controls.switches : [];
    const poolSpa = Array.isArray(controls.pool_spa) ? controls.pool_spa : [];
    const miscAppliances = Array.isArray(controls.appliances_misc) ? controls.appliances_misc : [];
    const presets = Array.isArray(controls.presets) ? controls.presets : [];
    const extraControls = Array.isArray(controls.extra) ? controls.extra : [];
    const sensorsObj = rd.sensors && typeof rd.sensors === "object" ? rd.sensors : {};
    const telemetry = Array.isArray(sensorsObj.telemetry) ? sensorsObj.telemetry : [];
    const statusSensors = Array.isArray(sensorsObj.status) ? sensorsObj.status : [];
    const badges = Array.isArray(cfg.badges) ? cfg.badges : [];
    const dspOpenMap = this._roomDspOpen || {};

    // Quick summary pills for the slim header
    const lightsOnCount = lights.filter((eid) => getSt(eid)?.state === "on").length;
    const headerBadgesHtml = badges
      .map((b) => {
        const eid = typeof b === "string" ? b : b?.entity;
        if (!eid) return "";
        const st = getSt(eid);
        if (!st) return "";
        const dc = String(st.attributes?.device_class || "").toLowerCase();
        const prefix = dc === "temperature" ? "🌡️" : dc === "humidity" ? "💧" : dc === "power" ? "⚡" : dc === "occupancy" || dc === "motion" ? "🚶" : "•";
        return `<button type="button" class="room-header-pill appliance-more-info" data-entity-id="${this._escapeHtml(eid)}" title="${this._escapeHtml(fmtName(eid, st))}">
          <span>${prefix}</span>
          <span>${this._escapeHtml(fmtVal(st))}</span>
        </button>`;
      })
      .join("");

    const winPath = typeof window !== "undefined" && window.location ? String(window.location.pathname || "") : "";
    const isGuestRoomView =
      Boolean(cfg.guest_mode_view) ||
      String(cfg.dashboard_url_path || "").toLowerCase() === "otis-guest" ||
      winPath.toLowerCase().startsWith("/otis-guest");
    const roomUrlSegMatch = winPath.match(/^\/([^/]+)/);
    const roomUrlDash = roomUrlSegMatch && roomUrlSegMatch[1] ? roomUrlSegMatch[1] : "";
    const activeRoomDashPath =
      isGuestRoomView && roomUrlDash
        ? roomUrlDash
        : String(cfg.dashboard_url_path || "").toLowerCase() === "otis-ai" && roomUrlDash && roomUrlDash.toLowerCase() !== "otis-ai"
          ? roomUrlDash
          : String(cfg.dashboard_url_path || roomUrlDash || "command-center");
    const studioNavItems = isGuestRoomView
      ? [
          ["home", "🏠 Home"],
          ["media", "🎵 Media"],
          ["climate", "🌡️ Climate"],
        ]
      : [
          ["home", "🏠 Home"],
          ["floorplan", "🗺️ Floor Plan"],
          ["media", "🎵 Media"],
          ["security", "🛡️ Security"],
          ["climate", "🌡️ Climate"],
          ["energy", "⚡ Energy"],
        ];
    const studioNavHtml = cfg.show_studio_nav
      ? `<div class="room-studio-nav-bar">
          ${studioNavItems
            .map(
              ([slug, label]) =>
                `<button type="button" class="room-nav-pill" data-nav-path="/${this._escapeHtml(activeRoomDashPath)}/${this._escapeHtml(slug)}">${label}</button>`
            )
            .join("")}
        </div>`
      : "";

    // 1. Lights cards (brightness + color temp sliders)
    const renderLightCard = (eid) => {
      const st = getSt(eid);
      const isOn = st?.state === "on";
      const dom = String(eid).split(".")[0];
      const attrs = st?.attributes || {};
      const modes = Array.isArray(attrs.supported_color_modes) ? attrs.supported_color_modes : [];
      const hasBri =
        dom === "light" &&
        (Number.isFinite(Number(attrs.brightness)) ||
          modes.some((m) => ["brightness", "color_temp", "hs", "rgb", "rgbw", "rgbww", "xy", "white"].includes(String(m))));
      const briPct = Number.isFinite(Number(attrs.brightness))
        ? Math.round((Number(attrs.brightness) / 255) * 100)
        : isOn
          ? 100
          : 0;
      const hasKelvin =
        dom === "light" &&
        (modes.includes("color_temp") || Number.isFinite(Number(attrs.color_temp_kelvin)));
      const minK = Number.isFinite(Number(attrs.min_color_temp_kelvin)) ? Number(attrs.min_color_temp_kelvin) : 2200;
      const maxK = Number.isFinite(Number(attrs.max_color_temp_kelvin)) ? Number(attrs.max_color_temp_kelvin) : 6500;
      const curK = Number.isFinite(Number(attrs.color_temp_kelvin)) ? Number(attrs.color_temp_kelvin) : Math.round((minK + maxK) / 2);
      const effectList = Array.isArray(attrs.effect_list) ? attrs.effect_list.filter((x) => String(x || "").trim()) : [];
      const curEffect = String(attrs.effect || "");

      return `
        <div class="room-tile room-light-card ${isOn ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <button type="button" class="room-tile-icon-btn room-light-toggle" data-entity-id="${this._escapeHtml(eid)}" title="Toggle ${this._escapeHtml(fmtName(eid, st))}">
              ${this._roomGlyphSvg("light", isOn)}
            </button>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${isOn ? (hasBri ? `${briPct}% brightness` : "On") : "Off"}${isOn && curEffect ? ` • ${this._escapeHtml(curEffect)}` : ""}</div>
            </div>
            <button type="button" class="room-toggle-pill room-light-toggle ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
              ${isOn ? "ON" : "OFF"}
            </button>
          </div>
          ${hasBri
            ? `<div class="room-slider-row">
                <span class="room-slider-lbl">☀️ ${briPct}%</span>
                <input type="range" class="room-range room-light-brightness" data-entity-id="${this._escapeHtml(eid)}" min="1" max="100" step="1" value="${Math.max(1, briPct)}" />
              </div>`
            : ""}
          ${hasKelvin && isOn
            ? `<div class="room-slider-row">
                <span class="room-slider-lbl">🌡️ ${curK}K</span>
                <input type="range" class="room-range room-range-kelvin room-light-kelvin" data-entity-id="${this._escapeHtml(eid)}" min="${minK}" max="${maxK}" step="50" value="${curK}" />
              </div>`
            : ""}
          ${isOn && effectList.length > 0
            ? `<div class="room-slider-row">
                <span class="room-slider-lbl">🌈</span>
                <select class="room-light-effect-select" data-entity-id="${this._escapeHtml(eid)}" aria-label="Light effect for ${this._escapeHtml(fmtName(eid, st))}">
                  <option value="" ${!curEffect ? "selected" : ""}>Effect…</option>
                  ${effectList.map((eff) => `<option value="${this._escapeHtml(eff)}" ${String(eff) === curEffect ? "selected" : ""}>${this._escapeHtml(eff)}</option>`).join("")}
                </select>
              </div>`
            : ""}
        </div>`;
    };

    // 2. Media / TV cards + Collapsible Pro Audio DSP Drawer
    const isTvMediaPlayer = (eid) => {
      const stObj = getSt(eid);
      if (String(stObj?.attributes?.device_class || "").toLowerCase() === "tv") return true;
      const hay = `${String(eid || "")} ${String(stObj?.attributes?.friendly_name || "")}`;
      return /(?:^|[^a-z0-9])(tv|display|projector|theater|cinema|shield|apple_tv|roku|fire_tv|chromecast|webos|samsungtv|bravia|vizio)(?:$|[^a-z0-9])/i.test(hay);
    };
    const assignedDsp = new Set();
    Object.values(dspByPlayer).forEach((list) => {
      if (Array.isArray(list)) list.forEach((d) => assignedDsp.add(d));
    });
    const nonTvPlayers = mediaPlayers.filter((eid) => !isTvMediaPlayer(eid));
    const dspFallbackPlayer =
      nonTvPlayers.find((eid) => /(control4|c4_amp|matrix_amp|amp|zone|speaker|audio|sonos|denon|yamaha|anthem|russound|htd|monoprice)/i.test(String(eid))) ||
      nonTvPlayers[0] ||
      null;
    const renderDspControl = (eid) => {
      const st = getSt(eid);
      const dom = String(eid).split(".")[0];
      const label = fmtName(eid, st);
      const val = String(st?.state ?? "unknown");
      if (dom === "number" || dom === "input_number") {
        const minV = Number.isFinite(Number(st?.attributes?.min)) ? Number(st.attributes.min) : -10;
        const maxV = Number.isFinite(Number(st?.attributes?.max)) ? Number(st.attributes.max) : 10;
        const stepV = Number.isFinite(Number(st?.attributes?.step)) ? Number(st.attributes.step) : 1;
        const curV = Number.isFinite(Number(val)) ? Number(val) : minV;
        return `
          <div class="appliance-control-row">
            <span class="appliance-control-label">${this._escapeHtml(label)}: <strong>${this._escapeHtml(fmtVal(st))}</strong></span>
            <input type="range" class="appliance-number-slider" data-entity-id="${this._escapeHtml(eid)}" min="${minV}" max="${maxV}" step="${stepV}" value="${curV}" />
          </div>`;
      }
      if (dom === "select" || dom === "input_select") {
        const opts = Array.isArray(st?.attributes?.options) ? st.attributes.options : [];
        return `
          <div class="appliance-control-row">
            <span class="appliance-control-label">${this._escapeHtml(label)}</span>
            <select class="appliance-select-dropdown" data-entity-id="${this._escapeHtml(eid)}">
              ${opts.map((opt) => `<option value="${this._escapeHtml(opt)}" ${String(opt) === val ? "selected" : ""}>${this._escapeHtml(opt)}</option>`).join("")}
            </select>
          </div>`;
      }
      if (dom === "switch" || dom === "input_boolean") {
        const isOn = val === "on";
        return `
          <div class="appliance-control-row">
            <span class="appliance-control-label">${this._escapeHtml(label)}</span>
            <button type="button" class="appliance-pill-btn appliance-switch-toggle ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
              ${isOn ? "● ON" : "○ OFF"}
            </button>
          </div>`;
      }
      if (dom === "button" || dom === "input_button") {
        return `
          <div class="appliance-control-row">
            <span class="appliance-control-label">${this._escapeHtml(label)}</span>
            <button type="button" class="appliance-pill-btn appliance-button-press" data-entity-id="${this._escapeHtml(eid)}">▶ Run</button>
          </div>`;
      }
      return `
        <div class="appliance-detail-row appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
          <span class="appliance-detail-name">${this._escapeHtml(label)}</span>
          <span class="appliance-detail-val">${this._escapeHtml(fmtVal(st))}</span>
        </div>`;
    };

    const renderMediaCard = (eid, isPrimary = false) => {
      const st = getSt(eid);
      const stateStr = String(st?.state || "off").toLowerCase();
      const isPlaying = stateStr === "playing";
      const isOn = !["off", "standby", "unavailable", "unknown"].includes(stateStr);
      const attrs = st?.attributes || {};
      const title = attrs.media_title || attrs.app_name || (isOn ? stateStr.charAt(0).toUpperCase() + stateStr.slice(1) : "Off");
      const artist = attrs.media_artist || attrs.source || "";
      const volPct = Number.isFinite(Number(attrs.volume_level)) ? Math.round(Number(attrs.volume_level) * 100) : null;
      const isMuted = Boolean(attrs.is_volume_muted);
      const sources = Array.isArray(attrs.source_list) ? attrs.source_list : [];
      const curSource = String(attrs.source || "");
      const isTv = isTvMediaPlayer(eid);

      const playerDsp = !isTv && Array.isArray(dspByPlayer[eid]) ? [...dspByPlayer[eid]] : [];
      if (!isTv && eid === dspFallbackPlayer) {
        dspEntities.forEach((d) => {
          if (!assignedDsp.has(d)) {
            playerDsp.push(d);
            assignedDsp.add(d);
          }
        });
      }
      const dspOpen = Boolean(dspOpenMap[eid]);

      return `
        <div class="room-tile room-media-card ${isPrimary ? "room-card-wide" : ""} ${isPlaying ? "is-playing" : isOn ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg(isTv ? "media" : "speaker", isPlaying || isOn)}
            </div>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${this._escapeHtml(String(title))}${artist ? ` • ${this._escapeHtml(String(artist))}` : ""}</div>
            </div>
            <button type="button" class="room-toggle-pill room-media-cmd ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-cmd="${isOn ? "turn_off" : "turn_on"}">
              ${isOn ? "⏻ ON" : "⏻ OFF"}
            </button>
          </div>
          <div class="room-media-transport">
            <button type="button" class="room-icon-chip room-media-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="media_previous_track" title="Previous">⏮</button>
            <button type="button" class="room-icon-chip primary room-media-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="media_play_pause" title="Play / Pause">${isPlaying ? "⏸" : "▶"}</button>
            <button type="button" class="room-icon-chip room-media-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="media_next_track" title="Next">⏭</button>
            <button type="button" class="room-icon-chip room-media-cmd ${isMuted ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-cmd="volume_mute" data-mute="${isMuted ? "false" : "true"}" title="Mute">${isMuted ? "🔇" : "🔊"}</button>
            ${volPct !== null
              ? `<input type="range" class="room-range room-media-vol" data-entity-id="${this._escapeHtml(eid)}" min="0" max="100" step="1" value="${volPct}" aria-label="Volume" />
                 <span class="room-vol-val">${volPct}%</span>`
              : ""}
          </div>
          ${sources.length > 0
            ? `<div class="room-slider-row">
                <span class="room-slider-lbl">Input</span>
                <select class="room-select room-media-source" data-entity-id="${this._escapeHtml(eid)}">
                  ${sources.map((s) => `<option value="${this._escapeHtml(s)}" ${String(s) === curSource ? "selected" : ""}>${this._escapeHtml(s)}</option>`).join("")}
                </select>
              </div>`
            : ""}
          ${playerDsp.length > 0
            ? `<button type="button" class="appliance-details-toggle room-dsp-toggle" data-dsp-key="${this._escapeHtml(eid)}">
                <span>🎛️ Pro Audio DSP (${playerDsp.length})</span>
                <span>${dspOpen ? "▴ Hide" : "▾ Tune"}</span>
              </button>
              ${dspOpen ? `<div class="room-dsp-drawer">${playerDsp.map(renderDspControl).join("")}</div>` : ""}`
            : ""}
        </div>`;
    };

    // 3. Climate & Fan cards
    const renderClimateCard = (eid) => {
      const st = getSt(eid);
      const attrs = st?.attributes || {};
      const hvacMode = String(st?.state || "off").toLowerCase();
      const isActive = hvacMode !== "off" && hvacMode !== "unavailable";
      const curTemp = attrs.current_temperature;
      const targetTemp = attrs.temperature;
      const modes = Array.isArray(attrs.hvac_modes) ? attrs.hvac_modes : [];
      const unit = this._hass?.config?.unit_system?.temperature || "°";
      return `
        <div class="room-tile room-climate-card ${isActive ? `is-on mode-${this._escapeHtml(hvacMode)}` : "is-off"}">
          <div class="room-tile-head">
            <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg("climate", isActive)}
            </div>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${curTemp !== undefined && curTemp !== null && Number.isFinite(Number(curTemp)) ? `Now ${this._escapeHtml(String(curTemp))}${this._escapeHtml(unit)} • ` : ""}${this._escapeHtml(hvacMode)}</div>
            </div>
            ${targetTemp !== undefined && targetTemp !== null && Number.isFinite(Number(targetTemp))
              ? `<div class="room-temp-stepper">
                  <button type="button" class="room-step-btn room-climate-step" data-entity-id="${this._escapeHtml(eid)}" data-delta="-1" aria-label="Decrease">−</button>
                  <span class="room-temp-target">${this._escapeHtml(String(targetTemp))}${this._escapeHtml(unit)}</span>
                  <button type="button" class="room-step-btn room-climate-step" data-entity-id="${this._escapeHtml(eid)}" data-delta="1" aria-label="Increase">+</button>
                </div>`
              : attrs.target_temp_low != null && attrs.target_temp_high != null
                ? `<span class="room-header-meta appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._escapeHtml(String(attrs.target_temp_low))}–${this._escapeHtml(String(attrs.target_temp_high))}${this._escapeHtml(unit)}</span>`
                : ""}
          </div>
          ${modes.length > 0
            ? `<div class="appliance-pill-group">
                ${modes
                  .map(
                    (m) =>
                      `<button type="button" class="appliance-pill-btn room-climate-mode ${String(m) === hvacMode ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-mode="${this._escapeHtml(m)}">${this._escapeHtml(String(m).replace(/_/g, " "))}</button>`
                  )
                  .join("")}
              </div>`
            : ""}
        </div>`;
    };

    const renderFanCard = (eid) => {
      const st = getSt(eid);
      const isOn = st?.state === "on";
      const dom = String(eid).split(".")[0];
      const pct = Number.isFinite(Number(st?.attributes?.percentage)) ? Number(st.attributes.percentage) : null;
      return `
        <div class="room-tile room-fan-card ${isOn ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <button type="button" class="room-tile-icon-btn room-fan-toggle" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg("fan", isOn)}
            </button>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${isOn ? (pct !== null ? `${pct}% speed` : "Running") : "Off"}</div>
            </div>
            <button type="button" class="room-toggle-pill room-fan-toggle ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">${isOn ? "ON" : "OFF"}</button>
          </div>
          ${dom === "fan" && pct !== null
            ? `<div class="room-slider-row">
                <span class="room-slider-lbl">🌀 ${pct}%</span>
                <input type="range" class="room-range room-fan-pct" data-entity-id="${this._escapeHtml(eid)}" min="0" max="100" step="10" value="${pct}" />
              </div>`
            : ""}
        </div>`;
    };

    // 4. Security, Locks, Covers, Valves & Alarms
    const renderLockCard = (eid) => {
      const st = getSt(eid);
      const isLocked = st?.state === "locked";
      return `
        <div class="room-tile room-security-card ${isLocked ? "is-secure" : "is-alert"}">
          <div class="room-tile-head">
            <button type="button" class="room-tile-icon-btn room-lock-toggle" data-entity-id="${this._escapeHtml(eid)}" data-action="${isLocked ? "unlock" : "lock"}">
              ${this._roomGlyphSvg("lock", isLocked)}
            </button>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${isLocked ? "Locked" : this._escapeHtml(String(st?.state || "Unlocked"))}</div>
            </div>
            <button type="button" class="room-toggle-pill room-lock-toggle ${isLocked ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-action="${isLocked ? "unlock" : "lock"}">
              ${isLocked ? "Unlock" : "Lock"}
            </button>
          </div>
        </div>`;
    };

    const renderCoverCard = (eid) => {
      const st = getSt(eid);
      const stateStr = String(st?.state || "closed").toLowerCase();
      const isOpen = stateStr === "open" || stateStr === "opening";
      const pos = st?.attributes?.current_position;
      return `
        <div class="room-tile room-security-card ${isOpen ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg("cover", isOpen)}
            </div>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${this._escapeHtml(stateStr)}${Number.isFinite(Number(pos)) ? ` • ${Number(pos)}%` : ""}</div>
            </div>
          </div>
          <div class="appliance-pill-group">
            <button type="button" class="appliance-pill-btn room-cover-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="open_cover">▲ Open</button>
            <button type="button" class="appliance-pill-btn room-cover-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="stop_cover">■ Stop</button>
            <button type="button" class="appliance-pill-btn room-cover-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="close_cover">▼ Close</button>
          </div>
        </div>`;
    };

    const renderValveOrAlarmCard = (eid, kind) => {
      const st = getSt(eid);
      const stateStr = String(st?.state || "unknown").toLowerCase();
      const isActive = !["off", "closed", "disarmed", "unavailable", "unknown"].includes(stateStr);
      return `
        <div class="room-tile room-security-card ${isActive ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg(kind, isActive)}
            </div>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${this._escapeHtml(stateStr.replace(/_/g, " "))}</div>
            </div>
            ${kind === "valve"
              ? `<button type="button" class="room-toggle-pill room-valve-cmd ${isActive ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-cmd="${isActive ? "close_valve" : "open_valve"}">${isActive ? "Close" : "Open"}</button>`
              : `<button type="button" class="room-toggle-pill appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">Inspect</button>`}
          </div>
        </div>`;
    };

    // 5. Cameras
    const renderCameraCard = (eid) => {
      const st = getSt(eid);
      const pic = st?.attributes?.entity_picture || "";
      const stateStr = String(st?.state || "idle");
      return `
        <div class="room-tile room-camera-card appliance-more-info" data-entity-id="${this._escapeHtml(eid)}" title="Open live stream">
          <div class="room-camera-frame">
            ${pic
              ? `<img class="room-camera-img" src="${this._escapeHtml(pic)}" alt="${this._escapeHtml(fmtName(eid, st))}" loading="lazy" />`
              : `<div class="room-camera-placeholder">${this._roomGlyphSvg("camera", true)}</div>`}
            <span class="room-camera-badge">${this._escapeHtml(stateStr)}</span>
          </div>
          <div class="room-camera-footer">
            <span class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</span>
            <span class="room-tile-sub">Live ▸</span>
          </div>
        </div>`;
    };

    // 6. Universal domain-aware control card (vacuum, lawn_mower, select, number, button, scene, dynamic catch-all)
    const renderControlCard = (eid, glyph = "plug") => {
      const st = getSt(eid);
      const dom = String(eid).split(".")[0];
      const stateStr = String(st?.state || "off").toLowerCase();
      const isOn = ["on", "playing", "cleaning", "heating", "open", "mowing"].includes(stateStr);
      const isSceneOrScript = dom === "scene" || dom === "script";
      if (dom === "vacuum") {
        return `
          <div class="room-tile room-control-card ${isOn ? "is-on" : "is-off"}">
            <div class="room-tile-head">
              <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg("plug", isOn)}</div>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
                <div class="room-tile-sub">${this._escapeHtml(stateStr.replace(/_/g, " "))}</div>
              </div>
            </div>
            <div class="appliance-pill-group">
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="start">▶ Start</button>
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="stop">■ Stop</button>
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="vacuum" data-service="return_to_base">🏠 Dock</button>
            </div>
          </div>`;
      }
      if (dom === "lawn_mower") {
        return `
          <div class="room-tile room-control-card ${isOn ? "is-on" : "is-off"}">
            <div class="room-tile-head">
              <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg("plug", isOn)}</div>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
                <div class="room-tile-sub">${this._escapeHtml(stateStr.replace(/_/g, " "))}</div>
              </div>
            </div>
            <div class="appliance-pill-group">
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="start_mowing">▶ Mow</button>
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="pause">⏸ Pause</button>
              <button type="button" class="appliance-pill-btn room-domain-action" data-entity-id="${this._escapeHtml(eid)}" data-domain="lawn_mower" data-service="dock">🏠 Dock</button>
            </div>
          </div>`;
      }
      if (dom === "select" || dom === "input_select") {
        const opts = Array.isArray(st?.attributes?.options) ? st.attributes.options : [];
        return `
          <div class="room-tile room-control-card">
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
            </div>
            <select class="appliance-select-dropdown" data-entity-id="${this._escapeHtml(eid)}" style="margin-top:6px;width:100%;">
              ${opts.map((opt) => `<option value="${this._escapeHtml(opt)}" ${String(opt) === String(st?.state ?? "") ? "selected" : ""}>${this._escapeHtml(String(opt))}</option>`).join("")}
            </select>
          </div>`;
      }
      if (dom === "number" || dom === "input_number") {
        const minV = Number.isFinite(Number(st?.attributes?.min)) ? Number(st.attributes.min) : 0;
        const maxV = Number.isFinite(Number(st?.attributes?.max)) ? Number(st.attributes.max) : 100;
        const stepV = Number.isFinite(Number(st?.attributes?.step)) ? Number(st.attributes.step) : 1;
        const curV = Number.isFinite(Number(st?.state)) ? Number(st.state) : minV;
        return `
          <div class="room-tile room-control-card">
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${this._escapeHtml(fmtVal(st))}</div>
            </div>
            <input type="range" class="appliance-number-slider" data-entity-id="${this._escapeHtml(eid)}" min="${minV}" max="${maxV}" step="${stepV}" value="${curV}" style="width:100%;margin-top:6px;" />
          </div>`;
      }
      if (dom === "button" || dom === "input_button") {
        return `
          <div class="room-tile room-control-card">
            <div class="room-tile-head">
              <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg(glyph, false)}</div>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              </div>
              <button type="button" class="room-toggle-pill appliance-button-press" data-entity-id="${this._escapeHtml(eid)}">▶ Press</button>
            </div>
          </div>`;
      }
      const domSvcs = this._hass?.services?.[dom] || {};
      const canToggle = Boolean(isSceneOrScript || domSvcs.toggle || domSvcs.turn_on || ["switch", "input_boolean", "light", "fan", "remote", "siren", "water_heater", "humidifier"].includes(dom));
      const btnCls = isSceneOrScript ? "room-scene-activate" : (canToggle ? "room-entity-toggle" : "appliance-more-info");
      return `
        <div class="room-tile room-control-card ${isOn ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <button type="button" class="room-tile-icon-btn ${btnCls}" data-entity-id="${this._escapeHtml(eid)}">
              ${this._roomGlyphSvg(isSceneOrScript ? "scene" : glyph, isOn)}
            </button>
            <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
              <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
              <div class="room-tile-sub">${this._escapeHtml(stateStr.replace(/_/g, " "))}</div>
            </div>
            <button type="button" class="room-toggle-pill ${btnCls} ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
              ${isSceneOrScript ? "▶ Run" : canToggle ? (isOn ? "ON" : "OFF") : "Inspect"}
            </button>
          </div>
        </div>`;
    };

    // 7. Sensor / Telemetry chip
    const renderSensorChip = (eid) => {
      const st = getSt(eid);
      const isActive = st?.state === "on" || st?.state === "detected";
      return `
        <button type="button" class="room-sensor-chip appliance-more-info ${isActive ? "is-active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
          <span class="room-sensor-dot"></span>
          <span class="room-sensor-name">${this._escapeHtml(fmtName(eid, st))}</span>
          <strong class="room-sensor-val">${this._escapeHtml(fmtVal(st))}</strong>
        </button>`;
    };

    const section = (title, icon, contentHtml, extraClass = "") =>
      contentHtml
        ? `<section class="room-section ${extraClass}">
            <div class="room-section-head"><span>${icon}</span><span>${this._escapeHtml(title)}</span></div>
            <div class="otis-room-grid">${contentHtml}</div>
          </section>`
        : "";

    const appliancesHtml = appliances
      .map((appCfg, idx) => this._renderApplianceCard(appCfg, `room_appl_${idx}`))
      .join("");
    const lightsHtml = lights.map(renderLightCard).join("");
    const mediaHtml = [
      ...mediaPlayers.map((eid, idx) => renderMediaCard(eid, idx === 0)),
      ...mediaRemotes.map((eid) => renderControlCard(eid, "media")),
    ].join("");
    const climateHtml = [
      ...thermostats.map(renderClimateCard),
      ...fans.map(renderFanCard),
    ].join("");
    const securityHtml = [
      ...locks.map(renderLockCard),
      ...covers.map(renderCoverCard),
      ...alarms.map((eid) => renderValveOrAlarmCard(eid, "shield")),
      ...valves.map((eid) => renderValveOrAlarmCard(eid, "valve")),
    ].join("");
    const camerasHtml = cameras.map(renderCameraCard).join("");
    const controlsHtml = [
      ...switches.map((eid) => renderControlCard(eid, "plug")),
      ...poolSpa.map((eid) => renderControlCard(eid, "climate")),
      ...miscAppliances.map((eid) => renderControlCard(eid, "plug")),
      ...presets.map((eid) => renderControlCard(eid, "scene")),
      ...extraControls.map((eid) => renderControlCard(eid, "plug")),
    ].join("");

    const allSensors = [...climateSensors, ...secSensors, ...telemetry, ...statusSensors];
    const sensorsHtml = allSensors.length > 0
      ? `<section class="room-section room-section-sensors">
          <div class="room-section-head"><span>📊</span><span>Sensors &amp; Telemetry</span></div>
          <div class="room-sensor-grid">${allSensors.map(renderSensorChip).join("")}</div>
        </section>`
      : "";

    // Restyled Overview views may also carry weather, calendars, and people entities
    const rdWeather = Array.isArray(rd.weather) ? rd.weather : [];
    const rdCalendars = Array.isArray(rd.calendars) ? rd.calendars : [];
    const rdPeople = Array.isArray(rd.people) ? rd.people : [];
    const overviewGlanceHtml =
      rdWeather.length > 0 || rdCalendars.length > 0 || rdPeople.length > 0
        ? this._renderGlanceAndPeopleSection(rdWeather[0] || null, rdCalendars, rdPeople)
        : "";

    // Restyled dashboard navigation shortcuts (rendered as sleek Otis nav cards instead of stock HA buttons)
    const navShortcuts = Array.isArray(rd.nav_shortcuts) ? rd.nav_shortcuts : [];
    const navShortcutsHtml =
      navShortcuts.length > 0
        ? `<section class="room-section">
            <div class="room-section-head"><span>🧭</span><span>Views &amp; Shortcuts</span></div>
            <div class="home-nav-grid">
              ${navShortcuts
                .map((sc) => {
                  const scName = this._escapeHtml(String(sc?.name || "View"));
                  const scPath = this._escapeHtml(String(sc?.path || ""));
                  const scIcon = String(sc?.icon || "").trim();
                  const iconHtml = scIcon.startsWith("mdi:")
                    ? `<ha-icon icon="${this._escapeHtml(scIcon)}" style="--mdc-icon-size: 18px; color: var(--otis-primary, #38bdf8);"></ha-icon>`
                    : `<span class="home-nav-icon">${this._escapeHtml(scIcon || "🧭")}</span>`;
                  return `<button type="button" class="home-nav-card" data-nav-path="${scPath}">
                    ${iconHtml}
                    <span class="home-nav-label">${scName}</span>
                    <span class="home-nav-arrow">▸</span>
                  </button>`;
                })
                .join("")}
            </div>
          </section>`
        : "";

    const bodyHtml =
      navShortcutsHtml +
      overviewGlanceHtml +
      section("Devices & Appliances", "⚙️", appliancesHtml) +
      section("Lighting", "💡", lightsHtml) +
      section("Media & Audio", "🎵", mediaHtml) +
      section("Climate & Comfort", "🌡️", climateHtml) +
      section("Security & Access", "🛡️", securityHtml) +
      section("Cameras", "📷", camerasHtml) +
      section("Controls & Presets", "⚡", controlsHtml) +
      sensorsHtml;

    return `
      <div class="otis-room-canvas">
        <div class="otis-room-header">
          <div class="room-header-left">
            ${cfg.show_back !== false
              ? `<button type="button" class="btn-toolbar" id="btn-back-dashboard" title="Return to Dashboard">← Back</button>`
              : ""}
            <div class="room-header-title-wrap">
              <span class="room-header-title">${this._escapeHtml(cfg.title || "📍 Room View")}</span>
              ${lights.length > 0 ? `<span class="room-header-meta">💡 ${lightsOnCount}/${lights.length} on</span>` : ""}
            </div>
          </div>
          <div class="room-header-right">
            ${headerBadgesHtml ? `<div class="room-header-badges">${headerBadgesHtml}</div>` : ""}
            ${lights.length > 0 ? `<button type="button" class="icon-btn btn-open-room-lighting-effects" data-area-id="${this._escapeHtml(cfg.room_data?.area_id || "")}" data-light-eids="${this._escapeHtml(lights.join(","))}" title="Dynamic AI Lighting Effects Studio">✨ Effects</button>` : ""}
            <button type="button" class="icon-btn" id="btn-open-themes" title="Dynamic AI Theme Studio">🎨 Themes</button>
          </div>
        </div>
        ${studioNavHtml}
        <div class="otis-room-body">
          ${bodyHtml || `<div class="room-empty-state">No active controls found for this room.</div>`}
        </div>
      </div>
    `;
  },

  _renderHomeOverview() {
    const cfg = this._config || {};
    const hd = cfg.home_data || {};
    const states = this._hass?.states || {};
    const getSt = (eid) => (eid && states[eid] ? states[eid] : null);
    const dashPath = String(cfg.dashboard_url_path || "command-center");
    const studios = Array.isArray(hd.studios) ? hd.studios : [];
    const people = Array.isArray(hd.people) ? hd.people : [];
    const rooms = Array.isArray(hd.rooms) ? hd.rooms : [];
    const weatherEid = hd.weather_entity || null;
    const calEids = Array.isArray(hd.calendar_entities) ? hd.calendar_entities : [];
    const houseModeEid = hd.house_mode_entity || null;
    const focus = String(
      this._userRules?.primary_content_focus || cfg.content_focus || "balanced"
    ).toLowerCase();
    const calViewMode = String(this._userRules?.calendar_view || "listDay").toLowerCase();
    const presenceEnabled =
      this._userRules?.presence_room_cards !== undefined
        ? Boolean(this._userRules.presence_room_cards)
        : Boolean(hd.presence_enabled);

    // Global live stats for slim header
    const allLights = [];
    for (const r of rooms) {
      for (const l of Array.isArray(r.lights) ? r.lights : []) {
        if (!allLights.includes(l)) allLights.push(l);
      }
    }
    const lightsOnTotal = allLights.filter((eid) => getSt(eid)?.state === "on").length;
    const peopleHomeCount = people.filter((eid) => String(getSt(eid)?.state || "").toLowerCase() === "home").length;

    const houseModeSt = getSt(houseModeEid);
    const houseModeOpts = Array.isArray(houseModeSt?.attributes?.options) ? houseModeSt.attributes.options : [];
    const houseModeHtml =
      houseModeEid && houseModeSt && houseModeOpts.length > 0
        ? `<select class="home-house-mode-select" data-entity-id="${this._escapeHtml(houseModeEid)}" aria-label="House Mode">
            ${houseModeOpts
              .map(
                (opt) =>
                  `<option value="${this._escapeHtml(opt)}" ${String(opt) === String(houseModeSt.state) ? "selected" : ""}>🏠 ${this._escapeHtml(opt)}</option>`
              )
              .join("")}
          </select>`
        : "";

    // 1. Studios Launchpad
    const studioGlyph = (key) => {
      if (key === "floorplan") return "scene";
      if (key === "energy") return "plug";
      if (key === "media") return "media";
      if (key === "security") return "shield";
      if (key === "climate") return "climate";
      return "sensor";
    };
    const studiosSection =
      studios.length > 0
        ? `<section class="room-section">
            <div class="room-section-head"><span>✨</span><span>Studios</span></div>
            <div class="home-studios-grid">
              ${studios
                .map((st) => {
                  const rawStPath = String(st.path || st.key || "").trim();
                  const stNavPath = rawStPath.startsWith("/") ? rawStPath : `/${dashPath}/${rawStPath}`;
                  return `
                <button type="button" class="home-studio-card home-nav-card" data-nav-path="${this._escapeHtml(stNavPath)}">
                  <span class="home-studio-icon">${this._roomGlyphSvg(studioGlyph(st.key), true)}</span>
                  <span class="home-studio-name">${this._escapeHtml(st.name || st.key)}</span>
                  <span class="home-studio-arrow">▸</span>
                </button>`;
                })
                .join("")}
            </div>
          </section>`
        : "";

    // 2. Glance & People Row
    const wSt = getSt(weatherEid);
    const wAttrs = wSt?.attributes || {};
    const wTemp = wAttrs.temperature;
    const wUnit = wAttrs.temperature_unit || this._hass?.config?.unit_system?.temperature || "°F";
    const wCond = wSt ? String(wSt.state || "").replace(/-/g, " ") : "";
    const wHum = wAttrs.humidity;
    const calEvents = calEids
      .map((cid) => {
        const cst = getSt(cid);
        const msg = cst?.attributes?.message;
        const start = cst?.attributes?.start_time;
        if (!msg) return null;
        return { eid: cid, message: String(msg), start: start ? String(start) : "" };
      })
      .filter(Boolean);

    const renderMonthGrid = () => {
      const now = new Date();
      const year = now.getFullYear();
      const month = now.getMonth();
      const todayDate = now.getDate();
      const monthLabel = now.toLocaleString(undefined, { month: "long", year: "numeric" });
      const firstDay = new Date(year, month, 1).getDay();
      const daysInMonth = new Date(year, month + 1, 0).getDate();
      const eventDays = new Set();
      for (const ev of calEvents) {
        if (!ev.start) continue;
        const d = new Date(ev.start);
        if (!Number.isNaN(d.getTime()) && d.getFullYear() === year && d.getMonth() === month) {
          eventDays.add(d.getDate());
        }
      }
      const headers = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
        .map((d) => `<span class="home-cal-dow">${d}</span>`)
        .join("");
      const cells = [];
      for (let i = 0; i < firstDay; i++) {
        cells.push(`<span class="home-cal-day is-empty"></span>`);
      }
      for (let day = 1; day <= daysInMonth; day++) {
        const isToday = day === todayDate;
        const hasEv = eventDays.has(day);
        cells.push(
          `<span class="home-cal-day ${isToday ? "is-today" : ""} ${hasEv ? "has-event" : ""}">${day}${hasEv ? `<span class="home-cal-day-dot"></span>` : ""}</span>`
        );
      }
      return `<div class="home-cal-month appliance-more-info" data-entity-id="${this._escapeHtml(calEids[0] || "")}">
        <div class="home-cal-month-head">📅 ${this._escapeHtml(monthLabel)}</div>
        <div class="home-cal-month-grid">${headers}${cells.join("")}</div>
      </div>`;
    };

    const calendarBlockHtml =
      calEids.length === 0
        ? ""
        : `${calViewMode === "month" ? renderMonthGrid() : ""}${
            calEvents.length > 0
              ? `<div class="home-cal-list">
                  ${calEvents
                    .map(
                      (ev) => `
                    <div class="home-cal-item appliance-more-info" data-entity-id="${this._escapeHtml(ev.eid)}">
                      <span class="home-cal-dot"></span>
                      <span class="home-cal-msg">${this._escapeHtml(ev.message)}</span>
                      ${ev.start ? `<span class="home-cal-time">${this._escapeHtml(ev.start.slice(0, 16).replace("T", " "))}</span>` : ""}
                    </div>`
                    )
                    .join("")}
                </div>`
              : calViewMode !== "month"
                ? `<div class="room-tile-sub appliance-more-info" data-entity-id="${this._escapeHtml(calEids[0])}" style="cursor:pointer;">📅 No upcoming events • Tap to open calendar</div>`
                : ""
          }`;

    const weatherScheduleCard =
      wSt || calEids.length > 0
        ? `<div class="room-tile home-glance-card">
            ${wSt
              ? `<div class="home-weather-row appliance-more-info" data-entity-id="${this._escapeHtml(weatherEid)}">
                  <div class="room-tile-icon-btn">${this._roomGlyphSvg("climate", true)}</div>
                  <div class="home-weather-main">
                    <div class="home-weather-temp">${Number.isFinite(Number(wTemp)) ? `${this._escapeHtml(String(wTemp))}${this._escapeHtml(String(wUnit))}` : "—"}</div>
                    <div class="room-tile-sub">${this._escapeHtml(wCond)}${Number.isFinite(Number(wHum)) ? ` • 💧 ${Number(wHum)}%` : ""}</div>
                  </div>
                </div>`
              : ""}
            ${calendarBlockHtml}
          </div>`
        : "";

    const peopleCard =
      people.length > 0
        ? `<div class="room-tile home-people-card">
            <div class="home-card-eyebrow">👥 People &amp; Pets (${peopleHomeCount}/${people.length} home)</div>
            <div class="home-people-grid">
              ${people
                .map((eid) => {
                  const pst = getSt(eid);
                  const stateLow = String(pst?.state || "unknown").toLowerCase();
                  const isHome = stateLow === "home";
                  const pic = pst?.attributes?.entity_picture || "";
                  const pname = pst?.attributes?.friendly_name || String(eid).split(".")[1]?.replace(/_/g, " ") || eid;
                  const initials = String(pname).trim().slice(0, 2).toUpperCase();
                  return `
                    <button type="button" class="home-person-pill appliance-more-info ${isHome ? "is-home" : ""}" data-entity-id="${this._escapeHtml(eid)}">
                      <span class="home-person-avatar">
                        ${pic ? `<img src="${this._escapeHtml(pic)}" alt="${this._escapeHtml(pname)}" />` : `<span>${this._escapeHtml(initials)}</span>`}
                        <span class="home-person-dot"></span>
                      </span>
                      <span class="home-person-meta">
                        <span class="home-person-name">${this._escapeHtml(pname)}</span>
                        <span class="home-person-state">${this._escapeHtml(String(pst?.state || "unknown").replace(/_/g, " "))}</span>
                      </span>
                    </button>`;
                })
                .join("")}
            </div>
          </div>`
        : "";

    const glanceSection =
      weatherScheduleCard || peopleCard
        ? `<section class="room-section">
            <div class="home-glance-grid">${weatherScheduleCard}${peopleCard}</div>
          </section>`
        : "";

    // 3. Room Summary Card builder (shared by Active Rooms & All Rooms)
    const renderRoomSummaryCard = (room) => {
      const rLights = Array.isArray(room.lights) ? room.lights : [];
      const rLightsOn = rLights.filter((eid) => getSt(eid)?.state === "on").length;
      const rMedia = Array.isArray(room.media_players) ? room.media_players : [];
      const playingMedia = rMedia.find((eid) => getSt(eid)?.state === "playing");
      const presSt = getSt(room.presence_entity);
      const isOccupied = presSt?.state === "on";
      const tempSt = getSt(room.temp_entity);
      const tempVal =
        tempSt && Number.isFinite(Number(tempSt.state))
          ? `${tempSt.state}${tempSt.attributes?.unit_of_measurement || "°"}`
          : "";
      const isActive = isOccupied || rLightsOn > 0 || Boolean(playingMedia);

      return `
        <div class="room-tile home-room-card ${isActive ? "is-on" : "is-off"}">
          <div class="room-tile-head">
            <button type="button" class="room-tile-icon-btn home-nav-card" data-nav-path="${this._escapeHtml(room.path || `/${dashPath}/area_${room.slug}`)}" title="Open ${this._escapeHtml(room.name)}">
              ${this._roomGlyphSvg(rLightsOn > 0 ? "light" : playingMedia ? "media" : "sensor", isActive)}
            </button>
            <div class="room-tile-info home-nav-card" data-nav-path="${this._escapeHtml(room.path || `/${dashPath}/area_${room.slug}`)}">
              <div class="room-tile-name">${this._escapeHtml(room.name || room.id)}</div>
              <div class="room-tile-sub">
                ${isOccupied ? "● Occupied" : "Clear"}${tempVal ? ` • ${this._escapeHtml(tempVal)}` : ""}${playingMedia ? " • 🎵 Playing" : ""}
              </div>
            </div>
            ${rLights.length > 0
              ? `<button type="button" class="room-toggle-pill home-room-lights-toggle ${rLightsOn > 0 ? "active" : ""}" data-light-eids="${this._escapeHtml(rLights.join(","))}" data-action="${rLightsOn > 0 ? "turn_off" : "turn_on"}" title="Toggle room lights">
                  💡 ${rLightsOn}/${rLights.length}
                </button>`
              : `<button type="button" class="room-toggle-pill home-nav-card" data-nav-path="${this._escapeHtml(room.path || `/${dashPath}/area_${room.slug}`)}">Open ▸</button>`}
          </div>
        </div>`;
    };

    const activeRooms = presenceEnabled
      ? rooms.filter((r) => {
          const presOn = getSt(r.presence_entity)?.state === "on";
          const lightsOn = (r.lights || []).some((eid) => getSt(eid)?.state === "on");
          const mediaOn = (r.media_players || []).some((eid) => getSt(eid)?.state === "playing");
          return presOn || lightsOn || mediaOn;
        })
      : [];

    const activeRoomsSection =
      activeRooms.length > 0
        ? `<section class="room-section">
            <div class="room-section-head"><span>🟢</span><span>Active Rooms (${activeRooms.length})</span></div>
            <div class="otis-room-grid">${activeRooms.map(renderRoomSummaryCard).join("")}</div>
          </section>`
        : "";

    const allRoomsSection =
      rooms.length > 0
        ? `<section class="room-section">
            <div class="room-section-head"><span>🏠</span><span>Rooms (${rooms.length})</span></div>
            <div class="otis-room-grid">${rooms.map(renderRoomSummaryCard).join("")}</div>
          </section>`
        : "";

    let orderedBody = "";
    if (focus === "glance_first") {
      orderedBody = glanceSection + activeRoomsSection + studiosSection + allRoomsSection;
    } else if (focus === "studios_first") {
      orderedBody = studiosSection + activeRoomsSection + allRoomsSection + glanceSection;
    } else {
      orderedBody = studiosSection + glanceSection + activeRoomsSection + allRoomsSection;
    }

    return `
      <div class="otis-room-canvas otis-home-canvas">
        <div class="otis-room-header">
          <div class="room-header-left">
            <div class="room-header-title-wrap">
              <span class="room-header-title">${this._escapeHtml(cfg.title || "🏠 Command Center")}</span>
              ${allLights.length > 0 ? `<span class="room-header-meta">💡 ${lightsOnTotal}/${allLights.length} on</span>` : ""}
              ${people.length > 0 ? `<span class="room-header-meta">👥 ${peopleHomeCount}/${people.length} home</span>` : ""}
            </div>
          </div>
          <div class="room-header-right">
            ${houseModeHtml}
            <button type="button" class="icon-btn" id="btn-open-themes" title="Dynamic AI Theme Studio">🎨 Themes</button>
          </div>
        </div>
        <div class="otis-room-body">
          ${orderedBody || `<div class="room-empty-state">No rooms or studios discovered yet.</div>`}
        </div>
      </div>
    `;
  },

  _renderGlanceAndPeopleSection(weatherEid, calEids = [], people = []) {
    const states = this._hass?.states || {};
    const getSt = (eid) => (eid && states[eid] ? states[eid] : null);
    const wSt = getSt(weatherEid);
    const wAttrs = wSt?.attributes || {};
    const wTemp = wAttrs.temperature;
    const wUnit = wAttrs.temperature_unit || this._hass?.config?.unit_system?.temperature || "°F";
    const wCond = wSt ? String(wSt.state || "").replace(/-/g, " ") : "";
    const wHum = wAttrs.humidity;
    const calEvents = (calEids || [])
      .map((cid) => {
        const cst = getSt(cid);
        const msg = cst?.attributes?.message;
        const start = cst?.attributes?.start_time;
        if (!msg) return null;
        return { eid: cid, message: String(msg), start: start ? String(start) : "" };
      })
      .filter(Boolean);
    const weatherCard =
      wSt || calEids.length > 0
        ? `<div class="room-tile home-glance-card">
            ${wSt
              ? `<div class="home-weather-row appliance-more-info" data-entity-id="${this._escapeHtml(weatherEid)}">
                  <div class="room-tile-icon-btn">${this._roomGlyphSvg("climate", true)}</div>
                  <div class="home-weather-main">
                    <div class="home-weather-temp">${Number.isFinite(Number(wTemp)) ? `${this._escapeHtml(String(wTemp))}${this._escapeHtml(String(wUnit))}` : "—"}</div>
                    <div class="room-tile-sub">${this._escapeHtml(wCond)}${Number.isFinite(Number(wHum)) ? ` • 💧 ${Number(wHum)}%` : ""}</div>
                  </div>
                </div>`
              : ""}
            ${calEvents.length > 0
              ? `<div class="home-cal-list">${calEvents
                  .map(
                    (ev) => `<div class="home-cal-item appliance-more-info" data-entity-id="${this._escapeHtml(ev.eid)}"><span class="home-cal-dot"></span><span class="home-cal-msg">${this._escapeHtml(ev.message)}</span></div>`
                  )
                  .join("")}</div>`
              : ""}
          </div>`
        : "";
    const peopleHomeCount = people.filter((eid) => String(getSt(eid)?.state || "").toLowerCase() === "home").length;
    const peopleCard =
      people.length > 0
        ? `<div class="room-tile home-people-card">
            <div class="home-card-eyebrow">👥 People &amp; Pets (${peopleHomeCount}/${people.length} home)</div>
            <div class="home-people-grid">
              ${people
                .map((eid) => {
                  const pst = getSt(eid);
                  const isHome = String(pst?.state || "").toLowerCase() === "home";
                  const pic = pst?.attributes?.entity_picture || "";
                  const pname = pst?.attributes?.friendly_name || String(eid).split(".")[1]?.replace(/_/g, " ") || eid;
                  return `<button type="button" class="home-person-pill appliance-more-info ${isHome ? "is-home" : ""}" data-entity-id="${this._escapeHtml(eid)}">
                    <span class="home-person-avatar">${pic ? `<img src="${this._escapeHtml(pic)}" alt="${this._escapeHtml(pname)}" />` : `<span>${this._escapeHtml(String(pname).slice(0, 2).toUpperCase())}</span>`}<span class="home-person-dot"></span></span>
                    <span class="home-person-meta"><span class="home-person-name">${this._escapeHtml(pname)}</span><span class="home-person-state">${this._escapeHtml(String(pst?.state || "unknown").replace(/_/g, " "))}</span></span>
                  </button>`;
                })
                .join("")}
            </div>
          </div>`
        : "";
    if (!weatherCard && !peopleCard) return "";
    return `<section class="room-section"><div class="home-glance-grid">${weatherCard}${peopleCard}</div></section>`;
  },

  _renderStudioCanvas(mode) {
    const cfg = this._config || {};
    const sd = cfg.studio_data || {};
    const states = this._hass?.states || {};
    const getSt = (eid) => (eid && states[eid] ? states[eid] : null);
    const fmtName = (eid, st) => String(st?.attributes?.friendly_name || (eid ? String(eid).split(".").slice(1).join(".").replace(/_/g, " ") : "") || eid || "");
    const fmtVal = (st) => {
      if (!st) return "—";
      const unit = st.attributes?.unit_of_measurement ? ` ${st.attributes.unit_of_measurement}` : "";
      return `${st.state ?? "unknown"}${unit}`;
    };
    const stWinPath = typeof window !== "undefined" && window.location ? String(window.location.pathname || "") : "";
    const isGuestStudioView =
      Boolean(cfg.guest_mode_view) ||
      String(cfg.dashboard_url_path || "").toLowerCase() === "otis-guest" ||
      stWinPath.toLowerCase().startsWith("/otis-guest");
    const stUrlSegMatch = stWinPath.match(/^\/([^/]+)/);
    const stUrlDash = stUrlSegMatch && stUrlSegMatch[1] ? stUrlSegMatch[1] : "";
    const dashPath =
      isGuestStudioView && stUrlDash
        ? stUrlDash
        : String(cfg.dashboard_url_path || "").toLowerCase() === "otis-ai" && stUrlDash && stUrlDash.toLowerCase() !== "otis-ai"
          ? stUrlDash
          : String(cfg.dashboard_url_path || stUrlDash || "command-center");
    const navItems = isGuestStudioView
      ? [
          ["home", "🏠 Home"],
          ["media", "🎵 Media"],
          ["climate", "🌡️ Climate"],
        ]
      : [
          ["home", "🏠 Overview"],
          ["floorplan", "🗺️ Floor Plan"],
          ["energy", "⚡ Energy"],
          ["media", "🎵 Media"],
          ["security", "🛡️ Security"],
          ["climate", "🌡️ Climate"],
        ];

    const studioNavBar = `
      <div class="room-studio-nav-bar">
        ${navItems
          .map(
            ([slug, label]) =>
              `<button type="button" class="room-nav-pill ${slug === mode ? "active" : ""}" data-nav-path="/${this._escapeHtml(dashPath)}/${this._escapeHtml(slug)}">${label}</button>`
          )
          .join("")}
      </div>`;

    const sensorChip = (eid) => {
      const st = getSt(eid);
      const active = st?.state === "on" || st?.state === "detected";
      return `<button type="button" class="room-sensor-chip appliance-more-info ${active ? "is-active" : ""}" data-entity-id="${this._escapeHtml(eid)}">
        <span class="room-sensor-dot"></span>
        <span class="room-sensor-name">${this._escapeHtml(fmtName(eid, st))}</span>
        <strong class="room-sensor-val">${this._escapeHtml(fmtVal(st))}</strong>
      </button>`;
    };

    const toggleCard = (eid, glyph = "plug") => {
      const st = getSt(eid);
      const attrs = st?.attributes || {};
      const dom = String(eid).split(".")[0];
      const stateLow = String(st?.state || "off").toLowerCase();
      const isOn = !["off", "closed", "idle", "unavailable", "unknown"].includes(stateLow);
      const isToggleable = ["switch", "light", "fan", "input_boolean"].includes(dom);
      const isButton = ["button", "input_button"].includes(dom);
      const isSelect = ["select", "input_select"].includes(dom) && Array.isArray(attrs.options) && attrs.options.length > 0;
      const isNumber = ["number", "input_number"].includes(dom) && Number.isFinite(Number(st?.state));

      const fmtSelectOption = (rawOpt) => {
        const s = String(rawOpt ?? "").trim();
        if (!s) return "";
        if (/[A-Z]/.test(s) && !s.includes("_")) return s;
        return s
          .replace(/[_-]+/g, " ")
          .replace(/\s+/g, " ")
          .trim()
          .split(" ")
          .map((w) => (["tv", "ac", "hd", "uv"].includes(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)))
          .join(" ");
      };

      let extraControlHtml = "";
      if (isSelect) {
        const curVal = String(st?.state ?? "");
        extraControlHtml = `<div style="margin-top: 6px;">
          <select class="appliance-select-dropdown" data-entity-id="${this._escapeHtml(eid)}" style="width: 100%; background: rgba(15,23,42,0.75); color: #e2e8f0; border: 1px solid rgba(148,163,184,0.3); border-radius: 8px; padding: 5px 8px; font-size: 0.78rem;">
            ${attrs.options
              .map(
                (opt) =>
                  `<option value="${this._escapeHtml(String(opt))}" ${String(opt) === curVal ? "selected" : ""}>${this._escapeHtml(fmtSelectOption(opt))}</option>`
              )
              .join("")}
          </select>
        </div>`;
      } else if (isNumber) {
        const minV = Number.isFinite(Number(attrs.min)) ? Number(attrs.min) : 0;
        const maxV = Number.isFinite(Number(attrs.max)) ? Number(attrs.max) : 100;
        const stepV = Number.isFinite(Number(attrs.step)) && Number(attrs.step) > 0 ? Number(attrs.step) : 1;
        const curNum = Number(st?.state);
        extraControlHtml = `<div style="margin-top: 6px; display: flex; align-items: center; gap: 8px;">
          <input type="range" class="appliance-number-slider" data-entity-id="${this._escapeHtml(eid)}" min="${minV}" max="${maxV}" step="${stepV}" value="${curNum}" style="flex: 1; accent-color: var(--primary-color, #38bdf8);" />
        </div>`;
      }

      return `<div class="room-tile ${isOn ? "is-on" : "is-off"}">
        <div class="room-tile-head">
          <button type="button" class="room-tile-icon-btn ${isToggleable ? "room-entity-toggle" : isButton ? "appliance-button-press" : "appliance-more-info"}" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg(glyph, isOn)}</button>
          <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
            <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
            <div class="room-tile-sub">${this._escapeHtml(fmtVal(st))}</div>
          </div>
          ${isToggleable
            ? `<button type="button" class="room-toggle-pill room-entity-toggle ${isOn ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}">${isOn ? "ON" : "OFF"}</button>`
            : isButton
              ? `<button type="button" class="room-toggle-pill appliance-button-press" data-entity-id="${this._escapeHtml(eid)}">Press</button>`
              : `<button type="button" class="room-toggle-pill appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">Inspect</button>`}
        </div>
        ${extraControlHtml}
      </div>`;
    };

    const thermostatCard = (eid) => {
      const st = getSt(eid);
      const attrs = st?.attributes || {};
      const hvacMode = String(st?.state || "off").toLowerCase();
      const isActive = hvacMode !== "off" && hvacMode !== "unavailable";
      const curTemp = attrs.current_temperature;
      const targetTemp = attrs.temperature;
      const modes = Array.isArray(attrs.hvac_modes) ? attrs.hvac_modes : [];
      const unit = this._hass?.config?.unit_system?.temperature || "°";
      return `<div class="room-tile room-climate-card ${isActive ? `is-on mode-${this._escapeHtml(hvacMode)}` : "is-off"}">
        <div class="room-tile-head">
          <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg("climate", isActive)}</div>
          <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
            <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
            <div class="room-tile-sub">${curTemp !== undefined && curTemp !== null && Number.isFinite(Number(curTemp)) ? `Now ${this._escapeHtml(String(curTemp))}${this._escapeHtml(unit)} • ` : ""}${this._escapeHtml(hvacMode)}</div>
          </div>
          ${targetTemp !== undefined && targetTemp !== null && Number.isFinite(Number(targetTemp))
            ? `<div class="room-temp-stepper">
                <button type="button" class="room-step-btn room-climate-step" data-entity-id="${this._escapeHtml(eid)}" data-delta="-1">−</button>
                <span class="room-temp-target">${this._escapeHtml(String(targetTemp))}${this._escapeHtml(unit)}</span>
                <button type="button" class="room-step-btn room-climate-step" data-entity-id="${this._escapeHtml(eid)}" data-delta="1">+</button>
              </div>`
            : attrs.target_temp_low != null && attrs.target_temp_high != null
              ? `<span class="room-header-meta appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._escapeHtml(String(attrs.target_temp_low))}–${this._escapeHtml(String(attrs.target_temp_high))}${this._escapeHtml(unit)}</span>`
              : ""}
        </div>
        ${modes.length > 0
          ? `<div class="appliance-pill-group">${modes
              .map(
                (m) => `<button type="button" class="appliance-pill-btn room-climate-mode ${String(m) === hvacMode ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-mode="${this._escapeHtml(m)}">${this._escapeHtml(String(m).replace(/_/g, " "))}</button>`
              )
              .join("")}</div>`
          : ""}
      </div>`;
    };

    let headerMetaHtml = "";
    let bodyHtml = "";

    if (mode === "energy") {
      const tariff = sd.tariff || {};
      const solar = sd.solar || {};
      const energyApps = Array.isArray(sd.energy_appliances) ? sd.energy_appliances : [];
      const powerSensors = Array.isArray(sd.power_sensors) ? sd.power_sensors : [];
      const loads = Array.isArray(sd.controllable_loads) ? sd.controllable_loads : [];
      const batteries = Array.isArray(sd.batteries_ups) ? sd.batteries_ups : [];
      const meters = Array.isArray(sd.energy_meters) ? sd.energy_meters : [];
      headerMetaHtml = `
        <span class="room-header-meta">⚡ ${this._escapeHtml(String(sd.total_power_w ?? 0))} W</span>
        <span class="room-header-meta">${this._escapeHtml(String(tariff.period || "standard").toUpperCase())}</span>
        ${sd.has_solar ? `<span class="room-header-meta">☀️ ${this._escapeHtml(String(solar.production_w ?? 0))} W</span>` : ""}
      `;
      bodyHtml = `
        <section class="room-section">
          <div class="room-section-head"><span>⚡</span><span>Dynamic Load Shedding &amp; Rate Controls</span></div>
          <div class="otis-room-grid">
            <div class="room-tile is-on">
              <div class="room-tile-head">
                <div class="room-tile-icon-btn">${this._roomGlyphSvg("plug", true)}</div>
                <div class="room-tile-info">
                  <div class="room-tile-name">Shed Non-Essential Loads</div>
                  <div class="room-tile-sub">${this._escapeHtml(String(tariff.peak_window_description || "Time-Of-Use"))} • ${this._escapeHtml(String(tariff.hours_until_change ?? 0))}h to change</div>
                </div>
                <button type="button" class="room-toggle-pill active studio-service-btn" data-domain="otis_ai" data-service="load_shed" data-tier="1">Shed Tier 1</button>
              </div>
            </div>
            <div class="room-tile">
              <div class="room-tile-head">
                <div class="room-tile-icon-btn">${this._roomGlyphSvg("scene", true)}</div>
                <div class="room-tile-info">
                  <div class="room-tile-name">Restore Shedded Loads</div>
                  <div class="room-tile-sub">Return shedded circuits to normal operation</div>
                </div>
                <button type="button" class="room-toggle-pill studio-service-btn" data-domain="otis_ai" data-service="restore_shed_loads">Restore</button>
              </div>
            </div>
          </div>
        </section>
        ${energyApps.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🔋</span><span>Power, UPS &amp; Energy Devices</span></div><div class="otis-room-grid">${energyApps.map((ac, idx) => this._renderApplianceCard(ac, `energy_appl_${idx}`)).join("")}</div></section>` : ""}
        ${loads.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🎛️</span><span>High-Draw Controllable Circuits</span></div><div class="otis-room-grid">${loads.map((e) => (e.startsWith("climate.") ? thermostatCard(e) : toggleCard(e, "plug"))).join("")}</div></section>` : ""}
        ${powerSensors.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🔌</span><span>Live Power Monitoring Circuits</span></div><div class="room-sensor-grid">${powerSensors.map(sensorChip).join("")}</div></section>` : ""}
        ${batteries.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🔋</span><span>Battery Storage &amp; UPS Status</span></div><div class="room-sensor-grid">${batteries.map(sensorChip).join("")}</div></section>` : ""}
        ${meters.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>📊</span><span>Cumulative Energy Meters</span></div><div class="room-sensor-grid">${meters.map(sensorChip).join("")}</div></section>` : ""}
      `;
    } else if (mode === "security") {
      const alarms = Array.isArray(sd.alarms) ? sd.alarms : [];
      const locks = Array.isArray(sd.locks) ? sd.locks : [];
      const garages = Array.isArray(sd.garages) ? sd.garages : [];
      const cameras = Array.isArray(sd.cameras) ? sd.cameras : [];
      const contacts = Array.isArray(sd.contacts) ? sd.contacts : [];
      const persons = Array.isArray(sd.persons) ? sd.persons : [];
      const beds = Array.isArray(sd.beds) ? sd.beds : [];
      const secApps = Array.isArray(sd.security_appliances) ? sd.security_appliances : [];
      const lockedCnt = locks.filter((e) => getSt(e)?.state === "locked").length;
      headerMetaHtml = locks.length > 0 ? `<span class="room-header-meta">🔒 ${lockedCnt}/${locks.length} locked</span>` : "";

      const alarmCards = alarms
        .map((eid) => {
          const st = getSt(eid);
          const stateLow = String(st?.state || "disarmed").toLowerCase();
          const armed = stateLow !== "disarmed";
          return `<div class="room-tile room-security-card ${armed ? "is-secure" : "is-off"}">
            <div class="room-tile-head">
              <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg("shield", armed)}</div>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
                <div class="room-tile-sub">${this._escapeHtml(stateLow.replace(/_/g, " "))}</div>
              </div>
            </div>
            <div class="appliance-pill-group">
              <button type="button" class="appliance-pill-btn studio-alarm-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="alarm_arm_home">Arm Home</button>
              <button type="button" class="appliance-pill-btn studio-alarm-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="alarm_arm_away">Arm Away</button>
              <button type="button" class="appliance-pill-btn studio-alarm-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="alarm_disarm">Disarm</button>
            </div>
          </div>`;
        })
        .join("");

      const lockCards = locks
        .map((eid) => {
          const st = getSt(eid);
          const isLocked = st?.state === "locked";
          return `<div class="room-tile room-security-card ${isLocked ? "is-secure" : "is-alert"}">
            <div class="room-tile-head">
              <button type="button" class="room-tile-icon-btn room-lock-toggle" data-entity-id="${this._escapeHtml(eid)}" data-action="${isLocked ? "unlock" : "lock"}">${this._roomGlyphSvg("lock", isLocked)}</button>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
                <div class="room-tile-sub">${isLocked ? "Locked" : this._escapeHtml(String(st?.state || "Unlocked"))}</div>
              </div>
              <button type="button" class="room-toggle-pill room-lock-toggle ${isLocked ? "active" : ""}" data-entity-id="${this._escapeHtml(eid)}" data-action="${isLocked ? "unlock" : "lock"}">${isLocked ? "Unlock" : "Lock"}</button>
            </div>
          </div>`;
        })
        .join("");

      const garageCards = garages
        .map((eid) => {
          const st = getSt(eid);
          const isOpen = String(st?.state || "").toLowerCase() === "open";
          return `<div class="room-tile room-security-card ${isOpen ? "is-alert" : "is-secure"}">
            <div class="room-tile-head">
              <div class="room-tile-icon-btn appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">${this._roomGlyphSvg("cover", isOpen)}</div>
              <div class="room-tile-info appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
                <div class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</div>
                <div class="room-tile-sub">${this._escapeHtml(String(st?.state || "closed"))}</div>
              </div>
            </div>
            <div class="appliance-pill-group">
              <button type="button" class="appliance-pill-btn room-cover-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="open_cover">▲ Open</button>
              <button type="button" class="appliance-pill-btn room-cover-cmd" data-entity-id="${this._escapeHtml(eid)}" data-cmd="close_cover">▼ Close</button>
            </div>
          </div>`;
        })
        .join("");

      const camCards = cameras
        .map((eid) => {
          const st = getSt(eid);
          const pic = st?.attributes?.entity_picture || "";
          return `<div class="room-tile room-camera-card appliance-more-info" data-entity-id="${this._escapeHtml(eid)}">
            <div class="room-camera-frame">${pic ? `<img class="room-camera-img" src="${this._escapeHtml(pic)}" alt="${this._escapeHtml(fmtName(eid, st))}" loading="lazy" />` : `<div class="room-camera-placeholder">${this._roomGlyphSvg("camera", true)}</div>`}<span class="room-camera-badge">${this._escapeHtml(String(st?.state || "idle"))}</span></div>
            <div class="room-camera-footer"><span class="room-tile-name">${this._escapeHtml(fmtName(eid, st))}</span><span class="room-tile-sub">Live ▸</span></div>
          </div>`;
        })
        .join("");

      const sentinelRow = [sd.voice_switch, sd.sentinel_sensor].filter(Boolean);
      bodyHtml = `
        ${sentinelRow.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🛡️</span><span>Perimeter Sentinel</span></div><div class="otis-room-grid">${sentinelRow.map((e) => toggleCard(e, "shield")).join("")}</div></section>` : ""}
        ${alarmCards || lockCards || garageCards ? `<section class="room-section"><div class="room-section-head"><span>🔒</span><span>Alarms, Locks &amp; Garage Doors</span></div><div class="otis-room-grid">${alarmCards}${lockCards}${garageCards}</div></section>` : ""}
        ${secApps.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🚨</span><span>Safety &amp; Life-Safety Devices</span></div><div class="otis-room-grid">${secApps.map((ac, idx) => this._renderApplianceCard(ac, `sec_appl_${idx}`)).join("")}</div></section>` : ""}
        ${camCards ? `<section class="room-section"><div class="room-section-head"><span>📷</span><span>Live Perimeter Cameras</span></div><div class="otis-room-grid">${camCards}</div></section>` : ""}
        ${contacts.length > 0 || persons.length > 0 || beds.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🚪</span><span>Perimeter Contacts &amp; Presence</span></div><div class="room-sensor-grid">${[...contacts, ...persons, ...beds].map(sensorChip).join("")}</div></section>` : ""}
      `;
    } else if (mode === "climate") {
      const hvac = Array.isArray(sd.hvac_climates) ? sd.hvac_climates : [];
      const fans = Array.isArray(sd.fans) ? sd.fans : [];
      const poolClim = Array.isArray(sd.pool_climates) ? sd.pool_climates : [];
      const spaClim = Array.isArray(sd.spa_climates) ? sd.spa_climates : [];
      const poolApps = Array.isArray(sd.pool_appliances) ? sd.pool_appliances : [];
      const poolCtrls = Array.isArray(sd.pool_controls) ? sd.pool_controls : [];
      const spaCtrls = Array.isArray(sd.spa_controls) ? sd.spa_controls : [];
      const chem = Array.isArray(sd.pool_chemistry) ? sd.pool_chemistry : [];
      const poolTel = Array.isArray(sd.pool_telemetry) ? sd.pool_telemetry : [];
      const sleepCtrls = Array.isArray(sd.sleep_controls) ? sd.sleep_controls : [];
      const sleepApps = Array.isArray(sd.sleep_appliances) ? sd.sleep_appliances : [];
      headerMetaHtml = hvac.length > 0 ? `<span class="room-header-meta">🌡️ ${hvac.length} HVAC zones</span>` : "";

      const sleepSectionHtml =
        sleepApps.length > 0
          ? `<section class="room-section"><div class="room-section-head"><span>🛏️</span><span>Sleep Comfort</span></div><div class="otis-room-grid">${sleepApps
              .map((ac, idx) => this._renderApplianceCard(ac, `sleep_appl_${idx}`))
              .join("")}</div></section>`
          : sleepCtrls.length > 0
            ? `<section class="room-section"><div class="room-section-head"><span>🛏️</span><span>Sleep Comfort</span></div><div class="otis-room-grid">${sleepCtrls
                .map((e) => toggleCard(e, "climate"))
                .join("")}</div></section>`
            : "";

      bodyHtml = `
        ${hvac.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🌡️</span><span>HVAC Thermostats</span></div><div class="otis-room-grid">${hvac.map(thermostatCard).join("")}</div></section>` : ""}
        ${fans.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🌀</span><span>Ceiling &amp; Ventilation Fans</span></div><div class="otis-room-grid">${fans.map((e) => toggleCard(e, "fan")).join("")}</div></section>` : ""}
        ${poolClim.length > 0 || spaClim.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🏊</span><span>Pool &amp; Spa Heaters</span></div><div class="otis-room-grid">${[...poolClim, ...spaClim].map(thermostatCard).join("")}</div></section>` : ""}
        ${poolApps.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🏊</span><span>Pool &amp; Spa Systems</span></div><div class="otis-room-grid">${poolApps.map((ac, idx) => this._renderApplianceCard(ac, `pool_appl_${idx}`)).join("")}</div></section>` : ""}
        ${poolCtrls.length > 0 || spaCtrls.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>💧</span><span>Pool &amp; Spa Equipment</span></div><div class="otis-room-grid">${[...poolCtrls, ...spaCtrls].map((e) => toggleCard(e, "climate")).join("")}</div></section>` : ""}
        ${chem.length > 0 || poolTel.length > 0 ? `<section class="room-section"><div class="room-section-head"><span>🧪</span><span>Water Chemistry &amp; Telemetry</span></div><div class="room-sensor-grid">${[...chem, ...poolTel].map(sensorChip).join("")}</div></section>` : ""}
        ${sleepSectionHtml}
      `;
    }

    return `
      <div class="otis-room-canvas otis-studio-canvas">
        <div class="otis-room-header">
          <div class="room-header-left">
            ${cfg.show_back !== false
              ? `<button type="button" class="btn-toolbar" id="btn-back-dashboard" title="Return to Dashboard">← Back</button>`
              : ""}
            <div class="room-header-title-wrap">
              <span class="room-header-title">${this._escapeHtml(cfg.title || "Studio")}</span>
              ${headerMetaHtml}
            </div>
          </div>
          <div class="room-header-right">
            <button type="button" class="icon-btn" id="btn-open-themes" title="Dynamic AI Theme Studio">🎨 Themes</button>
          </div>
        </div>
        ${studioNavBar}
        <div class="otis-room-body">
          ${bodyHtml || `<div class="room-empty-state">No entities discovered for this studio yet.</div>`}
        </div>
      </div>
    `;
  },

};
