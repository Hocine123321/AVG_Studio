import { useRef } from "react";
import { IconCheck } from "./Icons";
import { PALETTE_ORDER, usePalette, type Palette } from "./theme";

/**
 * Settings → Appearance (SPEC §4.13/§6.6): four palette swatch cards in
 * picker order (Midnight, Orchid Noir, Mono Noir, Daylight). Clicking (or
 * arrow-keying to) a card applies that palette immediately via
 * `usePalette` - it is saved on this device, never through the settings
 * save bar. Each mini preview is painted with the PREVIEWED palette's own
 * colours (inline styles from the table below, values from the handoff's
 * palettes.json), including in Daylight; the three "thumbnails" are static
 * media-toned gradients, not fetched images.
 */

interface PalettePreview {
  id: Palette;
  name: string;
  badge?: string;
  feel: string;
  bg: string;
  panel: string;
  raised: string;
  accent: string;
  text: string;
  line: string;
  lineStrong: string;
  tint2: string;
  done: string;
  failed: string;
}

const PREVIEWS: Record<Palette, PalettePreview> = {
  midnight: {
    id: "midnight",
    name: "Midnight",
    feel: "Blue-black ink with a cool periwinkle accent. Calm and cinematic; warm and cool footage both pop.",
    bg: "#0E1320",
    panel: "#151B2B",
    raised: "#1D2538",
    accent: "#86A8FF",
    text: "#EEF2FA",
    line: "rgba(255,255,255,0.08)",
    lineStrong: "rgba(255,255,255,0.14)",
    tint2: "rgba(255,255,255,0.08)",
    done: "#5FD3A0",
    failed: "#F2706F",
  },
  orchid: {
    id: "orchid",
    name: "Orchid Noir",
    feel: "Plum-black with a hot orchid accent. Expressive and a little editorial, like a colour-grading suite.",
    bg: "#17101B",
    panel: "#201727",
    raised: "#2B2034",
    accent: "#EE82D6",
    text: "#F6EEF8",
    line: "rgba(255,255,255,0.08)",
    lineStrong: "rgba(255,255,255,0.14)",
    tint2: "rgba(255,255,255,0.08)",
    done: "#62D69A",
    failed: "#FF6A4D",
  },
  mono: {
    id: "mono",
    name: "Mono Noir",
    badge: "Default",
    feel: "True black and pure neutrals with a white accent. The chrome disappears; only footage and status carry colour.",
    bg: "#0A0A0B",
    panel: "#131315",
    raised: "#1C1C1F",
    accent: "#F5F5F7",
    text: "#F5F5F6",
    line: "rgba(255,255,255,0.08)",
    lineStrong: "rgba(255,255,255,0.14)",
    tint2: "rgba(255,255,255,0.08)",
    done: "#5FD68F",
    failed: "#FF6B5E",
  },
  daylight: {
    id: "daylight",
    name: "Daylight",
    badge: "Light",
    feel: "Warm paper white with a deep teal accent. For bright rooms and daytime editing; footage keeps its dark letterbox.",
    bg: "#F4F2EE",
    panel: "#FFFFFF",
    raised: "#EFECE6",
    accent: "#0B7285",
    text: "#1B1F2A",
    line: "rgba(27,31,42,0.12)",
    lineStrong: "rgba(27,31,42,0.22)",
    tint2: "rgba(27,31,42,0.09)",
    done: "#2F7D32",
    failed: "#C23B2E",
  },
};

/** Static media-toned gradients standing in for footage stills. */
const THUMBS = [
  "linear-gradient(150deg, #274b63 0%, #10151c 65%)",
  "linear-gradient(150deg, #6b4a2f 0%, #1c1410 65%)",
  "linear-gradient(150deg, #3d5a43 0%, #121a14 65%)",
];

function PalettePreviewArt({ pv }: { pv: PalettePreview }) {
  return (
    <div className="pv" style={{ background: pv.bg, borderColor: pv.lineStrong }} aria-hidden="true">
      <div className="pv__rail" style={{ background: pv.bg, borderRightColor: pv.line }}>
        <b style={{ background: pv.accent }} />
        <u style={{ background: pv.raised }} />
        <u style={{ background: pv.raised }} />
      </div>
      <div className="pv__main">
        <div className="pv__head">
          <em style={{ background: pv.text }} />
          <span style={{ background: pv.accent }} />
        </div>
        <div className="pv__cards">
          {THUMBS.map((bg, i) => (
            <div key={i} style={{ background: pv.panel, borderColor: pv.line }}>
              <div style={{ width: "100%", height: "100%", background: bg }} />
            </div>
          ))}
        </div>
        <div className="pv__bar" style={{ background: pv.tint2 }}>
          <i style={{ background: pv.accent }} />
        </div>
      </div>
    </div>
  );
}

export default function AppearanceCard() {
  const { palette, setPalette } = usePalette();
  const cardRefs = useRef<Array<HTMLButtonElement | null>>([]);

  function onKeyDown(e: React.KeyboardEvent, index: number) {
    const last = PALETTE_ORDER.length - 1;
    let next: number | null = null;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = index === last ? 0 : index + 1;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = index === 0 ? last : index - 1;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = last;
    if (next === null) return;
    e.preventDefault();
    setPalette(PALETTE_ORDER[next]);
    cardRefs.current[next]?.focus();
  }

  return (
    <section className="appearance-card" aria-label="Appearance">
      <div className="appearance-card__head">
        <span className="appearance-card__title">Appearance</span>
        <span className="appearance-card__sub">App-wide · applies to every channel</span>
        <span className="appearance-card__saved">Saved on this device</span>
      </div>
      <div className="pal" role="radiogroup" aria-label="Colour palette">
        {PALETTE_ORDER.map((id, i) => {
          const pv = PREVIEWS[id];
          const selected = palette === id;
          return (
            <button
              key={id}
              type="button"
              role="radio"
              aria-checked={selected}
              ref={(el) => {
                cardRefs.current[i] = el;
              }}
              className={`swc${selected ? " is-sel" : ""}`}
              onClick={() => setPalette(id)}
              onKeyDown={(e) => onKeyDown(e, i)}
            >
              <PalettePreviewArt pv={pv} />
              <span className="swc__name">
                <span className="swc__radio" aria-hidden="true" />
                <b>{pv.name}</b>
                {pv.badge && (
                  <span className={`swc__badge${pv.badge === "Default" ? " swc__badge--accent" : ""}`}>
                    {pv.badge}
                  </span>
                )}
                <span className="sp" />
                {selected && (
                  <span className="swc__on">
                    <IconCheck size={11} /> Selected
                  </span>
                )}
              </span>
              <span className="swc__feel">{pv.feel}</span>
              <span className="swc__chips" aria-hidden="true">
                <i style={{ background: pv.bg }} title="Background" />
                <i style={{ background: pv.panel }} title="Panel" />
                <i style={{ background: pv.accent }} title="Accent" />
                <i style={{ background: pv.done }} title="Done" />
                <i style={{ background: pv.failed }} title="Failed" />
              </span>
            </button>
          );
        })}
      </div>
    </section>
  );
}
