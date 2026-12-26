// Fasbalanserare – kort med en stapel per fas: okontrollerad last, styrda enheter och det som är kvar.
const CARD_VERSION = "0.6.0";

const STATUS_TEXT = { ok: "OK", begransar: "Begränsar", failsafe: "Failsafe", startar: "Startar" };
const CLASS_TEXT = { maste: "Måste", planerad: "Planerad", komfort: "Komfort", overskott: "Överskott" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const COLORS = ["#4c9be8", "#e8a33c", "#7cc47c", "#c77cd6", "#e86d6d", "#4cc7c7", "#b5a642", "#8a8ae0"];

class PhaseBalancerCard extends HTMLElement {
  setConfig(config) {
    this._config = { entity: "sensor.fasbalanserare_status", ...config };
  }

  set hass(hass) {
    const st = hass.states[this._config.entity];
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    if (!st) {
      this.shadowRoot.innerHTML = `<ha-card><div class="p">Hittar inte ${this._config.entity}</div></ha-card>`;
      return;
    }
    const key = st.last_updated;
    if (key === this._key) return;
    this._key = key;
    const open = this.shadowRoot.querySelector("details.log");
    if (open) this._logOpen = open.open;
    this.shadowRoot.innerHTML = this._render(st);
  }

  _render(st) {
    const a = st.attributes;
    const fuse = a.sakring_a || 16;
    const target = a.mal_a ?? fuse - 1;
    const cur = a.faser_a || [0, 0, 0];
    const base = a.okontrollerad_a || [0, 0, 0];
    const left = a.kvar_a || [0, 0, 0];
    const devs = a.enheter || [];
    const scale = Math.max(fuse * 1.15, ...cur) || 1;
    const pct = (x) => Math.max(0, (100 * x) / scale);

    const rows = [0, 1, 2].map((i) => {
      const name = `L${i + 1}`;
      let segs = `<div class="seg base" style="width:${pct(Math.max(0, base[i]))}%" title="Okontrollerad ${base[i].toFixed(1)} A"></div>`;
      devs.forEach((d, j) => {
        if (!d.faser.includes(name)) return;
        const amp = (d.drar_kw * 1000) / (230 * d.faser.length);
        if (amp > 0.05) segs += `<div class="seg" style="width:${pct(amp)}%;background:${COLORS[j % COLORS.length]}" title="${d.namn} ${amp.toFixed(1)} A"></div>`;
      });
      if (left[i] > 0) segs += `<div class="seg left" style="width:${pct(left[i])}%" title="Kvar ${left[i].toFixed(1)} A"></div>`;
      return `<div class="row"><span class="ph">${name}</span>
        <div class="bar">${segs}
          <div class="line target" style="left:${pct(target)}%"></div>
          <div class="line fuse" style="left:${pct(fuse)}%"></div></div>
        <span class="val">${cur[i].toFixed(1)} A</span></div>`;
    }).join("");

    const showOrder = this._config.show_order !== false;
    const list = devs.map((d, j) => `<div class="dev">
        ${showOrder && d.ordning ? `<span class="ord">${d.ordning}</span>` : ""}
        <span class="dot" style="background:${COLORS[j % COLORS.length]}"></span>
        <span class="dn">${esc(d.namn)} <small>${d.faser.join(" ")}${showOrder && d.klass ? ` · ${CLASS_TEXT[d.klass] || d.klass} ${d.prioritet}` : ""}${d.styrs ? " · styrs" : ""}</small>
          ${d.lastbalanserad ? `<span class="lb" title="${esc(d.styrning)}">Lastbalanserad${d.styrning ? ` · ${esc(d.styrning)}` : ""}</span>` : ""}</span>
        <span class="dv ${d.begransad ? "lim" : ""}">${d.drar_kw.toFixed(2)} kW${d.begransad ? ` · får ${d.tilldelad_kw.toFixed(2)} av ${d.begart_kw.toFixed(2)}` : ""}</span>
      </div>`).join("");

    const logRows = this._config.log_rows ?? 10;
    const log = (a.logg || []).slice(0, logRows);
    const hhmm = (t) => { const d = new Date(t); return isNaN(d) ? esc(t) : d.toLocaleString("sv-SE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); };
    const logHtml = logRows > 0 ? `<details class="log" ${this._logOpen ? "open" : ""}>
        <summary>Logg${log.length ? ` · senast ${hhmm(log[0].tid)}` : " · inget lastbalanserat än"}</summary>
        ${log.map((e) => `<div class="le"><span class="lt">${hhmm(e.tid)}</span><span class="ln">${esc(e.enhet)}</span>
          <span class="la">${esc(e.handling)}</span><span class="lf">${(e.faser_a || []).map((x) => Number(x).toFixed(1)).join(" / ")} A</span></div>`).join("")}
      </details>` : "";

    const today = a.idag || {};
    return `<style>
        .p{padding:16px} .head{display:flex;justify-content:space-between;align-items:baseline}
        .title{font-size:1.1em;font-weight:600} .st{font-size:.9em;color:var(--secondary-text-color,#727272)}
        .st.begransar{color:var(--warning-color,#ff9800)} .st.failsafe{color:var(--error-color,#db4437)}
        .res{margin-top:6px;font-size:.85em;color:var(--warning-color,#ff9800)}
        .row{display:flex;align-items:center;gap:8px;margin:8px 0}
        .ph{width:24px;font-weight:600} .val{width:56px;text-align:right;font-variant-numeric:tabular-nums}
        .bar{position:relative;flex:1;height:18px;display:flex;background:var(--secondary-background-color,#eee);border-radius:4px;overflow:hidden}
        .seg{height:100%} .seg.base{background:var(--disabled-text-color,#999)}
        .seg.left{background:transparent;border:1px dashed var(--success-color,#4caf50);box-sizing:border-box}
        .line{position:absolute;top:0;bottom:0;width:2px} .line.target{background:var(--warning-color,#ff9800)} .line.fuse{background:var(--error-color,#db4437)}
        .dev{display:flex;align-items:center;gap:8px;font-size:.9em;margin:4px 0}
        .dot{width:10px;height:10px;border-radius:50%} .ord{width:16px;text-align:right;font-variant-numeric:tabular-nums;color:var(--secondary-text-color,#727272)} .dn{flex:1} .dv{font-variant-numeric:tabular-nums}
        .dv.lim{color:var(--warning-color,#ff9800)} small{color:var(--secondary-text-color,#727272)}
        .lb{display:inline-block;margin-left:4px;padding:0 6px;border-radius:8px;font-size:.8em;background:var(--warning-color,#ff9800);color:#fff}
        details.log{margin-top:10px;font-size:.85em} summary{cursor:pointer;color:var(--secondary-text-color,#727272)}
        .le{display:grid;grid-template-columns:auto 1fr auto;column-gap:8px;margin:3px 0}
        .lt{color:var(--secondary-text-color,#727272);font-variant-numeric:tabular-nums} .ln{font-weight:500}
        .la{grid-column:2} .lf{grid-row:1;grid-column:3;color:var(--secondary-text-color,#727272);font-variant-numeric:tabular-nums}
        .lh{margin-top:10px;font-size:.8em;color:var(--secondary-text-color,#727272)} .foot{margin-top:8px;font-size:.85em;color:var(--secondary-text-color,#727272)}
      </style>
      <ha-card><div class="p">
        <div class="head"><span class="title">${this._config.title || "Fasbalanserare"}</span>
          <span class="st ${st.state}">${STATUS_TEXT[st.state] || st.state} · ${a.lage || ""}</span></div>
        ${a.matning === "nat" ? `<div class="res">Fassensorerna är tysta. Strömmen per fas uppskattas från nätets effekt.</div>` : ""}
        ${rows}
        ${showOrder && devs.length ? `<div class="lh">Turordning: överst får plats först och stängs av sist</div>` : ""}
        ${list}
        <div class="foot">Kvar ${a.kvar_a ? Math.min(...a.kvar_a).toFixed(1) : "–"} A på fullaste fasen ·
          idag över målet ${(today.over_mal_min || 0).toFixed(0)} min, över säkringen ${(today.over_sakring_min || 0).toFixed(0)} min</div>
        ${logHtml}
      </div></ha-card>`;
  }

  getCardSize() { return 4; }
  static getStubConfig() { return { entity: "sensor.fasbalanserare_status" }; }
}

customElements.define("phase-balancer-card", PhaseBalancerCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "phase-balancer-card", name: "Fasbalanserare", description: `Faser och enheter (v${CARD_VERSION})` });
