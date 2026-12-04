/** Tailwind is additive here: the pages already carry a hand-written design system,
 *  so preflight is disabled. Utilities are used for new markup and for the responsive
 *  phone layout; the canvas geometry stays in the page's own CSS/JS. */
module.exports = {
  content: ["./web/*.html"],
  corePlugins: {preflight: false},
  theme: {
    extend: {
      screens: {ph: "480px", tab: "820px", desk: "1100px"},
      colors: {
        ink: "#141a26",
        muted: "#6b7385",
        line: "#d9dee6",
        up: "#2f9e5f",
        down: "#d6455d",
        paper: "#edf0f3",
      },
      fontFamily: {
        cond: ['"Barlow Condensed"', "sans-serif"],
        mono: ['"JetBrains Mono"', "ui-monospace", "monospace"],
      },
    },
  },
  plugins: [],
};
