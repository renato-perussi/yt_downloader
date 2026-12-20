/** Tailwind CSS build config (Onda 3b — CSS pré-compilado local). */
module.exports = {
  content: ["./static/**/*.{html,js}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        accent: "#ff005e",
        "accent-ink": "#be123c",
      },
    },
  },
  plugins: [],
};
