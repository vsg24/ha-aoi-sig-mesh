/* Show battery level inside Home Assistant hui-tile-card pills for any light that reports battery. */
(() => {
  if (window.__aoiTileBatteryLoaded) return;
  window.__aoiTileBatteryLoaded = true;

  const STYLE_ID = "aoi-tile-battery-style";
  const BADGE_CLASS = "aoi-tile-battery";
  const HAS_BADGE_ATTR = "data-aoi-has-battery";

  const CSS = `
    ha-tile-container, ha-card {
      position: relative;
    }
    ha-tile-info[${HAS_BADGE_ATTR}] {
      padding-inline-end: 58px;
    }
    .${BADGE_CLASS} {
      position: absolute;
      inset-inline-end: 14px;
      top: var(--aoi-bat-top, 50%);
      transform: translateY(-50%);
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 12px;
      font-weight: 500;
      line-height: 1;
      letter-spacing: 0.01em;
      pointer-events: none;
      user-select: none;
      z-index: 1;
      color: var(--aoi-bat-color, var(--secondary-text-color, rgba(255, 255, 255, 0.72)));
      font-variant-numeric: tabular-nums;
    }
    .${BADGE_CLASS} svg {
      width: 18px;
      height: 12px;
      display: block;
      flex-shrink: 0;
    }
  `;

  function findBatteryInfo(hass, entityId) {
    if (!hass || !entityId || !entityId.startsWith("light.")) return null;

    let pct = null;
    let charging = false;

    const entityReg = hass.entities;
    const deviceId = entityReg && entityReg[entityId] ? entityReg[entityId].device_id : null;

    if (deviceId && entityReg) {
      for (const [id, entry] of Object.entries(entityReg)) {
        if (!entry || entry.device_id !== deviceId || entry.disabled_by) continue;
        const st = hass.states?.[id];
        if (!st) continue;
        const dc = st.attributes?.device_class;
        if (dc === "battery" && pct === null) {
          const val = Number(st.state);
          if (Number.isFinite(val) && st.state !== "" && st.state !== "unknown" && st.state !== "unavailable") {
            pct = Math.max(0, Math.min(100, Math.round(val)));
          }
          if (st.attributes?.charging === true) {
            charging = true;
          }
        } else if (dc === "battery_charging" && st.state === "on") {
          charging = true;
        }
      }
    }

    if (pct === null) {
      const lightState = hass.states?.[entityId];
      if (lightState && lightState.state !== "unavailable" && lightState.state !== "unknown") {
        const attrVal = lightState.attributes?.battery_level ?? lightState.attributes?.battery;
        if (attrVal !== undefined && attrVal !== null && attrVal !== "") {
          const val = Number(attrVal);
          if (Number.isFinite(val)) {
            pct = Math.max(0, Math.min(100, Math.round(val)));
          }
        }
      }
    }

    if (pct === null) return null;
    return { pct, charging };
  }

  function batteryColor(pct, charging) {
    if (charging) return "#4ade80";
    if (pct <= 15) return "#f87171";
    if (pct <= 30) return "#fbbf24";
    return "var(--secondary-text-color, rgba(255, 255, 255, 0.72))";
  }

  function batterySvg(pct, charging) {
    const fillWidth = Math.max(0, Math.min(11, Math.round((pct / 100) * 11)));
    const bolt = charging
      ? '<path d="M9.4 2.4L6.2 6.5h2.2L7.6 9.6l3.2-4.1H8.6l.8-3.1z" fill="currentColor"/>'
      : `<rect x="2.2" y="2.6" width="${fillWidth}" height="6.8" rx="1" fill="currentColor"/>`;
    return (
      '<svg viewBox="0 0 18 12" aria-hidden="true">' +
      '<rect x="0.9" y="1.2" width="13.8" height="9.6" rx="2.2" fill="none" stroke="currentColor" stroke-width="1.3" opacity="0.85"/>' +
      '<rect x="15.4" y="3.8" width="1.8" height="4.4" rx="0.8" fill="currentColor" opacity="0.85"/>' +
      bolt +
      "</svg>"
    );
  }

  function updateTile(card) {
    const root = card.renderRoot || card.shadowRoot;
    if (!root) return;

    const entityId = card._config?.entity || card.config?.entity;
    const info = findBatteryInfo(card.hass, entityId);

    const existing = root.querySelector(`.${BADGE_CLASS}`);
    const tileInfo = root.querySelector("ha-tile-info");

    if (!info) {
      if (existing) existing.remove();
      if (tileInfo) tileInfo.removeAttribute(HAS_BADGE_ATTR);
      return;
    }

    const host = root.querySelector("ha-card");
    if (!host) return;

    if (!root.getElementById(STYLE_ID)) {
      const style = document.createElement("style");
      style.id = STYLE_ID;
      style.textContent = CSS;
      root.appendChild(style);
    }

    let badge = existing;
    if (!badge || badge.parentElement !== host) {
      if (badge) badge.remove();
      badge = document.createElement("span");
      badge.className = BADGE_CLASS;
      host.appendChild(badge);
    }

    const hasFeatures = Boolean(root.querySelector("hui-card-features"));
    badge.style.setProperty("--aoi-bat-top", hasFeatures ? "28px" : "50%");

    const key = `${info.pct}:${info.charging ? 1 : 0}`;
    if (badge.dataset.key !== key) {
      badge.dataset.key = key;
      badge.style.setProperty("--aoi-bat-color", batteryColor(info.pct, info.charging));
      badge.innerHTML = `${batterySvg(info.pct, info.charging)}<span>${info.pct}%</span>`;
    }

    if (tileInfo) {
      tileInfo.setAttribute(HAS_BADGE_ATTR, "");
    }
  }

  function walkShadow(root, cb) {
    if (!root) return;
    const nodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of nodes) {
      if (el.tagName === "HUI-TILE-CARD") cb(el);
      if (el.shadowRoot) walkShadow(el.shadowRoot, cb);
    }
  }

  function patchTileCard() {
    const Cls = customElements.get("hui-tile-card");
    if (!Cls || Cls.prototype.__aoiBatteryPatched) return;
    Cls.prototype.__aoiBatteryPatched = true;

    const origUpdated = Cls.prototype.updated;
    Cls.prototype.updated = function (...args) {
      if (origUpdated) origUpdated.apply(this, args);
      try {
        updateTile(this);
      } catch (_err) {
        // Never break tile rendering
      }
    };

    try {
      walkShadow(document, updateTile);
    } catch (_err) {
      // Ignore initial sweep errors
    }
  }

  if (customElements.get("hui-tile-card")) {
    patchTileCard();
  } else {
    customElements.whenDefined("hui-tile-card").then(patchTileCard);
  }
})();
