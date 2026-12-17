/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: { extend: { colors: { ink: "#17212f", muted: "#778394", canvas: "#f6f7f9", line: "#e7ebf0", brand: "#315efb" }, boxShadow: { panel: "0 8px 30px rgba(20,35,60,.06)" } } },
  plugins: [],
};