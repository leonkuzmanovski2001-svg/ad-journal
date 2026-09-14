/* The theme table, carried over from the design mock unchanged.
 *
 * Five complete palettes, transcribed rather than redesigned.
 *
 * ONE documented deviation from the source, listed here so an audit
 * does not have to find it by diffing:
 *
 *   daylight.v.dimmer   #8695AF -> #5F6E86
 *
 * The original put tertiary text at 2.70:1 against a raised surface and
 * 3.03:1 against a panel -- below the readability threshold, in the one
 * theme whose entire purpose is being legible in bright light. Every
 * other theme puts the same token on a dark ground where it measures
 * fine; Daylight is the only palette where it lands on white, and the
 * only one where the value was not darkened to compensate.
 *
 * The replacement measures 5.17 / 4.60 / 4.65 on panel, panel2 and
 * void. Nothing else in any palette is touched. `tests/
 * test_theme_contrast.py` holds every pair to its recorded ratio so
 * this cannot silently drift back.
 */

const THEMES = {
  neon: {
    label: "Neon",
    note: "Electric cyan on deep indigo. Everything glows a little.",
    sans: "'Space Grotesk'", mono: "'JetBrains Mono'", display: "'Space Grotesk'",
    v: {
      void: "#070A14", panel: "#0D1220", panel2: "#151B2D", panel3: "#1E2742",
      line: "#1E2740", line2: "#2F3C60",
      bone: "#EAF0FF", dim: "#93A3C7", dimmer: "#5F6E96",
      accent: "#22D3EE", accentHi: "#67E8F9", accentRgb: "34,211,238",
      win: "#4ADE80", winRgb: "74,222,128",
      loss: "#FB4570", lossRgb: "251,69,112",
      warn: "#FBBF24", warnRgb: "251,191,36",
      onAccent: "#04121A", grad2: "#A78BFA",
      hatchA: "#0B1020", hatchB: "#080D1A",
      shadow: "none", glow: "0 0 42px rgba(34,211,238,.22)",
    },
    hues: ["#22D3EE", "#A78BFA", "#4ADE80", "#FBBF24", "#FB4570", "#FB923C"],
  },
  miami: {
    label: "Miami",
    note: "Hot pink and turquoise over deep ocean. Loud on purpose.",
    sans: "'Outfit'", mono: "'JetBrains Mono'", display: "'Outfit'",
    v: {
      void: "#06182A", panel: "#0B2136", panel2: "#122B44", panel3: "#1B3856",
      line: "#193850", line2: "#28516F",
      bone: "#EAF6FF", dim: "#89ADC8", dimmer: "#5A82A0",
      accent: "#FF3D7F", accentHi: "#FF5F97", accentRgb: "255,61,127",
      win: "#25E0C8", winRgb: "37,224,200",
      loss: "#FF3D7F", lossRgb: "255,61,127",
      warn: "#FFD23F", warnRgb: "255,210,63",
      onAccent: "#FFFFFF", grad2: "#25E0C8",
      hatchA: "#0A1E31", hatchB: "#08192A",
      shadow: "none", glow: "0 0 42px rgba(255,61,127,.24)",
    },
    hues: ["#FF3D7F", "#25E0C8", "#FFD23F", "#7C6BFF", "#FF8A3D", "#4FC3F7"],
  },
  aurora: {
    label: "Aurora",
    note: "Violet, emerald and sky over a purple-black sky.",
    sans: "'Inter Tight'", mono: "'JetBrains Mono'", display: "'Inter Tight'",
    v: {
      void: "#0A0616", panel: "#130C24", panel2: "#1B1233", panel3: "#251949",
      line: "#241640", line2: "#3B2765",
      bone: "#F0EAFF", dim: "#A695C7", dimmer: "#726196",
      accent: "#A855F7", accentHi: "#C084FC", accentRgb: "168,85,247",
      win: "#34D399", winRgb: "52,211,153",
      loss: "#F43F5E", lossRgb: "244,63,94",
      warn: "#FBBF24", warnRgb: "251,191,36",
      onAccent: "#FFFFFF", grad2: "#38BDF8",
      hatchA: "#110A20", hatchB: "#0D0719",
      shadow: "none", glow: "0 0 44px rgba(168,85,247,.26)",
    },
    hues: ["#A855F7", "#34D399", "#38BDF8", "#FBBF24", "#F43F5E", "#F472B6"],
  },
  daylight: {
    label: "Daylight",
    note: "Bright white with saturated ink. The one you can read at noon.",
    sans: "'Inter Tight'", mono: "'IBM Plex Mono'", display: "'Inter Tight'",
    v: {
      void: "#EFF3FA", panel: "#FFFFFF", panel2: "#EDF2FA", panel3: "#E1E9F6",
      line: "#DCE4F1", line2: "#BFCEE4",
      bone: "#0F172A", dim: "#556781", dimmer: "#5F6E86", // see the header: raised from #8695AF for contrast
      accent: "#4F46E5", accentHi: "#6366F1", accentRgb: "79,70,229",
      win: "#059669", winRgb: "5,150,105",
      loss: "#E11D48", lossRgb: "225,29,72",
      warn: "#D97706", warnRgb: "217,119,6",
      onAccent: "#FFFFFF", grad2: "#0891B2",
      hatchA: "#F6F9FE", hatchB: "#EFF4FC",
      shadow: "0 1px 3px rgba(15,23,42,.07)", glow: "none",
    },
    hues: ["#4F46E5", "#059669", "#E11D48", "#D97706", "#0891B2", "#7C3AED"],
  },
  solar: {
    label: "Solar",
    note: "Tangerine and lime on burnt umber. Warm without going brown.",
    sans: "'Archivo'", mono: "'IBM Plex Mono'", display: "'Archivo'",
    v: {
      void: "#120C06", panel: "#1A120A", panel2: "#231810", panel3: "#2F2117",
      line: "#2B1E12", line2: "#44321F",
      bone: "#FFF1DC", dim: "#C4A177", dimmer: "#8E7250",
      accent: "#FF8A1F", accentHi: "#FFA345", accentRgb: "255,138,31",
      win: "#A3E635", winRgb: "163,230,53",
      loss: "#F43F5E", lossRgb: "244,63,94",
      warn: "#FACC15", warnRgb: "250,204,21",
      onAccent: "#120C06", grad2: "#FACC15",
      hatchA: "#170F08", hatchB: "#130C06",
      shadow: "none", glow: "0 0 42px rgba(255,138,31,.24)",
    },
    hues: ["#FF8A1F", "#A3E635", "#FACC15", "#F43F5E", "#38BDF8", "#FB923C"],
  },
};

export default THEMES;
